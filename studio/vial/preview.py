"""The keyboard's own definition, without the keyboard.

Before anything is plugged in the pane still has to draw something, and drawing an invented
skeleton is worse than drawing nothing: it looks like a keyboard you do not own, with the wrong
number of keys and the wrong keycode catalogue behind it. `vial.json` sits in the keymap folder
and is exactly the file the firmware serves over LZMA, so this module feeds that file to the same
parser the device path uses -- a `FakeKeyboard` with a real definition -- and returns the state
and catalogue it produces. What the preview shows is therefore correct by construction: it is the
same code path as a connected keyboard, minus the hardware.

The keymap itself is the compiled default (or your latest Vial backup, when the studio has one), laid
out the way `keymap.c`'s `LAYOUT()` lists it: that is what the board would show with virgin EEPROM, so
the pane is worth reading before you plug anything in. `defaults` is the caller's, because the paths
and the `keyboard.json` order belong to the LCD half of the studio, not to this module.
"""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path

LAYERS = 4  # what the firmware is compiled with (DYNAMIC_KEYMAP_LAYER_COUNT)


def _hash(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(repr(part).encode())
    return h.hexdigest()[:12]


def place(defaults, rows: int, cols: int, layers: int = LAYERS) -> list[list[list[int]]]:
    """`keymap.c`'s flat `LAYOUT()` lists -> `keymap[layer][row][col]`.

    `defaults` is `{"layers": [[keycode, ...], ...], "positions": [(row, col), ...]}`: the keycodes in
    `keyboard.json` order, which is the order the `LAYOUT()` macro takes. A keycode that lands outside the
    matrix, or a layer the firmware does not have, is dropped rather than allowed to shift the rest.
    """
    defaults = defaults or {}
    flat = list(defaults.get("layers") or [])
    positions = [(int(row), int(col)) for row, col in defaults.get("positions") or []]
    grid = [[[0] * cols for _ in range(rows)] for _ in range(max(0, layers))]
    for layer, codes in enumerate(flat[:layers]):
        for (row, col), code in zip(positions, codes):
            if 0 <= row < rows and 0 <= col < cols:
                grid[layer][row][col] = int(code) & 0xFFFF
    return grid


def build(vial_json: Path, *, layers: int = LAYERS, defaults=None) -> dict:
    """`{"state", "catalog", "source"}` for the pane, built from one `vial.json`."""
    from . import catalog, definition
    from .fake import FakeKeyboard
    from .upstream.protocol.keyboard_comm import Keyboard

    text = Path(vial_json).read_bytes()
    doc = json.loads(text)
    rows, cols = int(doc["matrix"]["rows"]), int(doc["matrix"]["cols"])
    fake = FakeKeyboard(rows=rows, cols=cols, encoders=_encoder_count(doc), layers=layers, definition=text)
    kb = Keyboard(fake, usb_send=fake.send)
    kb.reload()
    encoders = kb.encoder_count  # what the definition parser says, not what the labels looked like

    geometry = definition.geometry(kb)
    settings = catalog.settings(kb)
    keycodes = catalog.keycodes(kb)
    lighting = geometry.get("lighting") or doc.get("lighting") or "none"
    keymap = place(defaults, rows, cols, kb.layers) if defaults else \
        [[[0] * cols for _ in range(rows)] for _ in range(kb.layers)]
    encoders_zero = [[[0, 0] for _ in range(encoders)] for _ in range(kb.layers)]

    state = {
        "connected": False,
        "preview": True,
        "half": "-",  # the pane's validator wants a non-empty string; no board is on USB to report one
        "locked": False,
        "protocol": {"via": 9, "vial": 6},
        "uid": "",
        "capabilities": {
            # "would this firmware answer if it were plugged in": the definition says what was compiled
            "keymap": True,
            "macros": True,
            "dynamic": True,
            "settings": bool(settings.get("supported")),
            "lighting": lighting,
            "matrix": True,
            "bootloader": bool(doc.get("vial", {}).get("vibl")),
            "definition": True,
        },
        "layers": kb.layers,
        "keymapFrom": (defaults or {}).get("source"),
        "rows": rows,
        "cols": cols,
        "encoders": encoders,
        "geometry": geometry,
        "keymap": keymap,
        "encoder_map": encoders_zero,
        "layout_options": 0,
        "dirty": [],
        "rejected": [],
        "catalogRev": _hash(text, kb.layers, kb.vial_protocol),
    }
    payload = {**keycodes, "rev": state["catalogRev"], "settings": settings}
    return {"state": state, "catalog": payload, "source": str(vial_json)}


def _encoder_count(doc: dict) -> int:
    """How many knobs the layout declares.

    `vial.json` marks a knob with an "e" in the last label slot and puts "index,direction" in the first,
    so the knob count is the number of distinct indexes -- counting entries instead gives one per
    direction per layout-option variant, which is four times too many.
    """
    indexes = set()
    for row in doc.get("layouts", {}).get("keymap") or []:
        for item in row:
            if not isinstance(item, str):
                continue
            slots = item.split("\n")
            if slots[-1].strip() == "e":
                indexes.add(slots[0].split(",")[0].strip())
    return len(indexes)


def cached(vial_json: Path, *, layers: int = LAYERS, defaults=None) -> dict:
    """`build()` behind an mtime check: the preview is built once per edit of `vial.json`, not per request.

    The keymap is part of the key: editing `keymap.c` (or saving a new Vial backup) has to show up in the
    pane, and `keymap_layers()` already caches its own read, so hashing what it returned is cheap.
    """
    path = Path(vial_json)
    stamp = path.stat().st_mtime if path.exists() else 0
    key = (str(path), stamp, layers, _hash((defaults or {}).get("source"), (defaults or {}).get("layers")))
    hit = _CACHE.get("key")
    if hit == key:
        return _CACHE["value"]
    value = build(path, layers=layers, defaults=defaults)
    _CACHE.update(key=key, value=value)
    return value


_CACHE: dict = {}
