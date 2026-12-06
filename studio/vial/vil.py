"""`.vil` files: Vial's own save/load format, pretty-printed and UID-guarded.

The format itself is the vendored `Keyboard.save_layout` / `restore_layout` -- the same JSON a
real Vial.app writes, version 1, with the keymap, encoder map, layout options, macros, the four
dynamic-entry tables, the QMK settings and both protocol versions. Two things upstream does not
do and we need:

* **Pretty print.** `save_layout` emits one line of JSON. Keyboard configs belong in git and a
  one-line diff is a diff of the whole file (vial-gui#405), so `save()` reformats with `indent=2`
  and a trailing newline. Reformatted bytes are still the same document: `load()` feeds the
  parsed object back through upstream, and a save/load/save round trip is byte-identical.
* **A UID guard.** Every Vial keyboard has a 64-bit id, so a `.vil` from another board (or from
  the other half of a split, if the halves were flashed separately) would load "successfully" and
  write nonsense keycodes. `load()` refuses unless the caller explicitly allows it.

`load()` also does what upstream does not: it reads the keymap, the encoders and the layout
options back and reports the cells that did not stick, so a restore can never look successful
when the firmware dropped half of it.

SPDX-License-Identifier: GPL-2.0-or-later
"""

import json
import re

from .session import Invalid, Locked, Refused
from .upstream.keycodes.keycodes import Keycode


class VilError(Invalid):
    """The file is not a `.vil` this studio can read."""


class UidMismatch(VilError):
    """The file belongs to a different keyboard; pass `allow_uid_mismatch` to load it anyway."""

    def __init__(self, message, want=None, got=None):
        super().__init__(message)
        self.want = want
        self.got = got


def _uid_of(value):
    """A `.vil` uid as an int. Vial writes a number; `vialkeep` backups write hex."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 16)
        except ValueError:
            return None
    return None


def _board_uid(session) -> int:
    """The connected keyboard's 64-bit id, the number a `.vil` carries."""

    return int(session.kb.keyboard_id)


# One keycode per line would be correct JSON and unreadable: a 4-layer 60-key board becomes a
# 1400-line file where no two related keys are adjacent. Collapsing the innermost arrays (a row of
# keycodes, an encoder's cw/ccw pair) puts one row on one line and leaves the layers and the
# dynamic tables expanded, which is the shape a human diffs.
_LEAF = re.compile(r"\[\n((?:[ \t]*(?:\"[^\"\\\n]*\"|-?[0-9.]+|true|false|null),?\n)+)[ \t]*\]")


def _collapse(text: str) -> str:
    """Put arrays of scalars on one line, innermost first."""

    while True:
        collapsed = _LEAF.sub(
            lambda m: "[" + ", ".join(line.strip().rstrip(",") for line in m.group(1).splitlines()) + "]",
            text)
        if collapsed == text:
            return collapsed
        text = collapsed


def save(session) -> str:
    """The connected keyboard as a `.vil` document, pretty-printed with a trailing newline."""

    with session._lock:  # noqa: SLF001 -- one connection, one writer
        session._require()  # noqa: SLF001 -- raises NotConnected with the message the UI shows
        raw = session.kb.save_layout()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:  # the vendored serialiser is ours to trust
        raise VilError(f"the keyboard's layout did not serialise to JSON: {exc}") from None
    return _collapse(json.dumps(data, indent=2)) + "\n"


def load(session, text, allow_uid_mismatch: bool = False) -> dict:
    """Read a `.vil` document into the connected keyboard, and report what actually stuck."""

    data = _parse(text)
    board = _board_uid(session)
    file_uid = _uid_of(data.get("uid"))
    if file_uid is not None and file_uid != board and not allow_uid_mismatch:
        raise UidMismatch(f"this .vil belongs to another keyboard (uid {file_uid:016x}, "
                          f"this one is {board:016x}); pass allowUidMismatch to load it anyway",
                          want=board, got=file_uid)

    _check_shape(data)
    _require_unlocked_for_reset(session, data)
    layout = data["layout"]
    layers = len(layout)
    rows = max((len(layer) for layer in layout), default=0)
    cols = max((len(row) for layer in layout for row in layer), default=0)

    kb = session.kb
    _fill_gaps(data, kb)

    try:
        kb.restore_layout(json.dumps(data).encode("utf-8"))
    except (KeyError, TypeError, AttributeError) as exc:
        raise VilError(f"this .vil is missing something a restore needs: {exc}") from None
    except RuntimeError as exc:  # Keycode.deserialize on something unknown
        raise VilError(f"this .vil holds a keycode we cannot resolve: {exc}") from None

    session.refresh()
    rejected = _verify(session, data, layers, rows, cols)
    session.rejected = rejected
    return {
        "ok": not rejected,
        "uid": f"{board:016x}",
        "layers": int(kb.layers),
        "rows": int(kb.rows),
        "cols": int(kb.cols),
        "encoders": int(kb.encoder_count),
        "cells": layers * rows * cols,
        "layoutOptions": int(session.layout_options),
        "rejected": rejected,
    }


# --------------------------------------------------------------------------------------------

def _parse(text):
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VilError(f"this .vil is not UTF-8: {exc}") from None
    if not isinstance(text, str) or not text.strip():
        raise VilError("expected the contents of a .vil file")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise VilError(f"this .vil is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise VilError("a .vil is a JSON object")
    return data


def _check_shape(data) -> None:
    for field in ("layout", "encoder_layout"):
        if field not in data:
            raise VilError(f"this .vil has no '{field}'")
        if not isinstance(data[field], list):
            raise VilError(f"this .vil's '{field}' is not an array")
    for layer in data["layout"]:
        if not isinstance(layer, list):
            raise VilError("this .vil's 'layout' is not [layer][row][col]")
        for row in layer:
            if not isinstance(row, list):
                raise VilError("this .vil's 'layout' is not [layer][row][col]")
    if "version" in data and data["version"] != 1:
        raise VilError(f"this .vil is version {data['version']}, which this studio does not know")


def _require_unlocked_for_reset(session, data) -> None:
    """A `.vil` that carries a bootloader-class keycode needs an unlocked keyboard -- up front.

    The vendored `set_key` asks `Unlocker.unlock()` for those cells, and a refused unlock leaves
    the firmware waiting for the keys with every other command dropped. Deciding before the first
    write keeps a restore from ending in a half-written keyboard.
    """

    reset = set(session.reset_keycodes)
    if not reset:
        return
    wanted = [code for layer in data["layout"] for row in layer for code in row]
    for layer in data.get("encoder_layout") or []:
        for pair in layer:
            wanted.extend(pair or [])
    for code in wanted:
        if code is None or code == -1:
            continue
        if _code(session, code) in reset:
            if not session.unlocked():
                raise Locked("this .vil holds a bootloader/reset keycode, which needs an unlocked "
                              "keyboard: hold the unlock keys (POST /api/kb/unlock) and load again")
            return


def _fill_gaps(data, kb) -> None:
    """Replace the "-1 means absent" cells with what the keyboard already holds.

    `restore_layout` writes every cell the file has and the keyboard knows about; a `-1` (Vial's
    "no key here", written for a layout option that hides a key) would be deserialised as a
    keycode and fail, or worse, land. Writing the current value instead makes it a no-op, since
    the vendored setters skip cells that already hold the value.
    """

    for layer_index, layer in enumerate(data["layout"]):
        for row_index, row in enumerate(layer):
            for col_index, code in enumerate(row):
                if code is not None and code != -1:
                    continue
                current = kb.layout.get((layer_index, row_index, col_index))
                if current is None:
                    row[col_index] = -1  # not on this keyboard: restore_layout skips it anyway
                    continue
                row[col_index] = _name(current)


def _name(value):
    """A keycode as an id if the table can name it, else as its number."""

    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return Keycode.serialize(value)
    except (RuntimeError, KeyError, TypeError, ValueError):
        return value


def _verify(session, data, layers, rows, cols) -> list:
    """What the keyboard holds now vs what the file asked for."""

    rejected = []
    keymap = session.keymap
    for layer_index in range(min(layers, len(keymap))):
        for row_index in range(min(len(data["layout"][layer_index]), len(keymap[layer_index]))):
            for col_index in range(min(len(data["layout"][layer_index][row_index]),
                                       len(keymap[layer_index][row_index]))):
                want = data["layout"][layer_index][row_index][col_index]
                if want is None or want == -1:
                    continue
                read = keymap[layer_index][row_index][col_index]
                if read != _code(session, want):
                    rejected.append({"layer": layer_index, "row": row_index, "col": col_index,
                                     "keycode": want, "read": read,
                                     "reason": "the keyboard did not keep this value"})

    for layer_index, layer in enumerate(data["encoder_layout"]):
        if layer_index >= len(session.encoder_map):
            break
        for index, pair in enumerate(layer):
            if index >= len(session.encoder_map[layer_index]):
                break
            for direction in range(min(2, len(pair))):
                want = pair[direction]
                if want is None or want == -1:
                    continue
                read = session.encoder_map[layer_index][index][direction]
                if read != _code(session, want):
                    rejected.append({"layer": layer_index, "index": index, "direction": direction,
                                     "keycode": want, "read": read,
                                     "reason": "the keyboard did not keep this value"})

    if "layout_options" in data and data["layout_options"] != session.layout_options:
        rejected.append({"layoutOptions": data["layout_options"], "read": session.layout_options,
                         "reason": "the keyboard did not keep the layout options"})

    for qsid, want in (data.get("settings") or {}).items():
        try:
            read = session.read_settings([int(qsid)])[int(qsid)]
        except (Refused, ValueError, TypeError):
            continue
        if read != want:
            rejected.append({"qsid": int(qsid), "value": want, "read": read,
                             "reason": "the keyboard did not keep this setting"})
    return rejected


def _code(session, want) -> int:
    """A `.vil` keycode as the u16 the firmware stores."""

    if isinstance(want, bool):
        raise VilError(f"{want!r} is not a keycode")
    if isinstance(want, int):
        if not 0 <= want <= 0xFFFF:
            raise VilError(f"keycode {want} does not fit in 16 bits")
        return want
    try:
        return int(Keycode.deserialize(want))
    except (RuntimeError, KeyError, TypeError, ValueError) as exc:
        raise VilError(f"this .vil holds a keycode we cannot resolve ({want!r}): {exc}") from None
