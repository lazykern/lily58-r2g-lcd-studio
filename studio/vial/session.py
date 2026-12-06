"""One live connection to a Vial keyboard: the vendored `Keyboard`, plus our write policy.

`studio/vial/upstream/` knows the protocol; it does not know what a browser wants. This module
owns the difference:

* **One connection, one snapshot.** `open()` takes the transport, installs it, loads the vendored
  `Keyboard`, and then builds the two expensive things once and keeps them for the life of the
  session: the geometry (`definition.geometry`) and the keycode catalogue
  (`catalog.keycodes`). The catalogue has to come first because it re-runs
  `recreate_keyboard_keycodes`, which rebuilds the global `Keycode` tables every decode depends
  on -- see `CONTRACTS.md`, correction 5.
* **Batched writes with a firewall exception.** Ordinary keycodes go to EEPROM through `0x13`
  (`id_dynamic_keymap_set_buffer`), 14 cells per 32-byte report, because a per-key `0x05` costs
  one round trip per key. `0x13` is the one path that applies the firmware's QK_BOOT firewall
  (`nvm_dynamic_keymap_update_buffer` rewrites `0x7C00` to `0xFFFF`), so bootloader, EEPROM-clear
  and reboot keycodes are never batched: they go one at a time through `0x05`, which skips the
  firewall, and only while the keyboard is unlocked. See `CONTRACTS.md`, correction 1.
* **Idempotent.** A cell that already holds the value we would write is not written at all; EEPROM
  cells have a finite write budget and a browser that re-sends a whole layer should not spend it.
* **Verified, never hopeful.** Every write region is read back before it is reported as applied;
  a cell whose read-back disagrees lands in `rejected` instead of silently vanishing. A firmware
  refusal of a setting or a dynamic entry raises; it never comes back as `{"ok": true}`.
* **A journal.** Each verified write is recorded as `{layer, row, col, before, after, pushed}` so
  the UI can undo by writing `before` back through the same verified path. Bootloader-class writes
  are recorded with `undo: false`: they are deliberately outside undo (correction 1).
* **Unlock as a request, not a dialog.** Vial's `Unlocker.unlock(keyboard)` is a Qt dialog that
  blocks a worker thread. Ours is a handler this module registers: hold the keys the firmware
  asks for, poll `FE 07` every 110 ms (the firmware needs >= 100 ms between accepted polls), and
  return whether it opened. The one global hook routes by `Keyboard` instance, so two sessions --
  or a closing one -- cannot take the handler away from each other.
* **A stuck unlock is not a silent one.** The firmware keeps refusing everything except the six
  unlock commands after an attempt that timed out, and a refused command comes back looking like
  a successful reply. `unlock_pending` turns that into a `Locked` error instead of a read of
  zeros.

Nothing here reads hardware directly: `open()` takes a link factory (default
`transport.open_link`, and a test may pass `FakeKeyboard.send`) and everything else goes through
the vendored protocol layer with `util_base.set_transport` installed -- plus a sender bound to
this session's link, so a second session cannot re-point this one's reports.

SPDX-License-Identifier: GPL-2.0-or-later
"""

import hashlib
import json
import struct
import threading
import time

from . import catalog, definition, transport
from .upstream import util_base
from .upstream.keycodes.keycodes import Keycode
from .upstream.protocol import constants as C
from .upstream.protocol.alt_repeat_key import AltRepeatKeyEntry
from .upstream.protocol.key_override import KeyOverrideEntry
from .upstream.protocol.keyboard_comm import Keyboard, ProtocolError
from .upstream.qmk_settings_compat import QmkSettings
from .upstream.unlocker import Unlocker

MSG_LEN = 32

# `id_dynamic_keymap_set_buffer`. Vial itself never writes the keymap this way (it sends one 0x05
# per key), so the vendored `constants.py` has no name for it; the firmware does, and it is the
# only way to write more than one cell per round trip.
CMD_VIA_KEYMAP_SET_BUFFER = 0x13

# The firmware ignores any buffer command whose count does not fit in one report (`if (size <= 28)`),
# so a keymap read or write is cut at 28 bytes: 14 keycodes per packet.
BUFFER_CHUNK = 28

# Keycodes that must never travel through 0x13. Resolved against the vendored table once the
# catalogue has been built (their numeric values depend on the tables `recreate_keyboard_keycodes`
# installs), and asserted in tests/test_kb_session.py.
RESET_KEYCODE_IDS = ("QK_BOOT", "QK_CLEAR_EEPROM", "QK_REBOOT")

# While an unlock is in progress the firmware answers only these and drops everything else
# (`vial_handle_cmd`'s whitelist in quantum/vial.c) -- a dropped command comes back as the request
# echoed, so a read would look successful and hold junk. A timed-out unlock therefore parks the
# session: nothing outside this list is sent until an unlock succeeds.
UNLOCK_WHITELIST = (C.CMD_VIAL_GET_KEYBOARD_ID, C.CMD_VIAL_GET_SIZE, C.CMD_VIAL_GET_DEFINITION,
                    C.CMD_VIAL_GET_UNLOCK_STATUS, C.CMD_VIAL_UNLOCK_START, C.CMD_VIAL_UNLOCK_POLL)

# The firmware resets the unlock counter unless more than 100 ms passed since the accepted poll.
UNLOCK_POLL_INTERVAL = 0.11
UNLOCK_TIMEOUT = 10.0

# Retries per built-in exchange. `HidLink.send` gives up on its own deadline, so a large number
# buys patience without hanging: 20 is what the vendored layer asks for on bulk reads.
RETRIES = 20

# Length of `catalogRev`. Short enough to eyeball in a JSON dump, long enough that a collision
# between two catalogues is not a thing that happens.
CATALOG_REV_LEN = 12


# --------------------------------------------------------------------------------------------
# errors: the HTTP layer maps `status`, nothing else

class SessionError(RuntimeError):
    """Anything a request can get wrong. `status` is the HTTP code the answer deserves."""

    status = 400

    def __init__(self, message, *, status=None, detail=""):
        super().__init__(message)
        if status is not None:
            self.status = int(status)
        self.detail = detail


class Invalid(SessionError):
    """Bad request data: an out-of-range cell, an unknown layout option, a malformed .vil."""

    status = 400


class NotConnected(SessionError):
    """No keyboard: never opened, or the device went away mid-session."""

    status = 409


class Locked(SessionError):
    """The firmware refuses this until the user holds the unlock keys; nothing was written."""

    status = 409


class Refused(SessionError):
    """The firmware answered, and the answer was no. Never reported as a success."""

    status = 409


# --------------------------------------------------------------------------------------------
# the Unlocker hook
#
# Vial's `Unlocker.unlock(keyboard)` is one global class attribute, and it hands us the `Keyboard`
# it wants opened. So the hook is a router: the sessions register the keyboards they own, and a
# session closing cannot leave another one without a handler.

_LIVE: dict = {}


def _register(sess) -> None:
    _LIVE[id(sess.kb)] = sess
    Unlocker.set_handler(_dispatch_unlock)


def _unregister(sess) -> None:
    _LIVE.pop(id(sess.kb), None)
    if not _LIVE:
        Unlocker.set_handler(None)


def _dispatch_unlock(keyboard) -> bool:
    sess = _LIVE.get(id(keyboard))
    if sess is None:
        raise Locked("the keyboard is locked and no session owns it any more: reconnect")
    return sess.unlock_for_firmware(keyboard)


# --------------------------------------------------------------------------------------------
# links

class _CallableLink:
    """An object with `send`/`close` around a bare `send(dev, packet, retries)` function.

    Lets a test write `Session(open_link=lambda: keyboard.send)`; `transport.open_link` returns a
    real `HidLink`, which already has this shape.
    """

    path = "<injected>"

    def __init__(self, send):
        self.send = send

    def close(self):
        pass


def _as_link(candidate):
    if callable(getattr(candidate, "send", None)):
        return candidate
    if callable(candidate):
        return _CallableLink(candidate)
    raise Invalid("link factory returned neither a link nor a send function")


def detect_half(send) -> str | None:
    """'L'/'R' for a studio firmware, None for stock or older firmware.

    The same `FD 01` ping `server.py::live_hid` uses, read with `vialkeep.which_half` so the
    studio has one definition of "which half am I looking at".
    """

    from .. import vialkeep

    try:
        return vialkeep.which_half(vialkeep.Vial(send))
    except (vialkeep.VialError, OSError):
        # Stock firmware has no FD handler (the reply is 0xFF), a busy one does not answer: both
        # mean "cannot tell", which is exactly what None says.
        return None


# --------------------------------------------------------------------------------------------
# catalogue identity

def catalog_inputs(kb) -> dict:
    """Everything `catalog.keycodes` / `catalog.settings` read out of a `Keyboard`.

    Deliberately not the catalogue JSON: the same inputs must give the same revision, and two
    keyboards with the same shapes but a different keymap are still the same catalogue.
    """

    return {
        "viaProtocol": int(getattr(kb, "via_protocol", 0) or 0),
        "vialProtocol": int(getattr(kb, "vial_protocol", 0) or 0),
        "layers": int(getattr(kb, "layers", 0) or 0),
        "tapDance": int(getattr(kb, "tap_dance_count", 0) or 0),
        "combos": int(getattr(kb, "combo_count", 0) or 0),
        "keyOverrides": int(getattr(kb, "key_override_count", 0) or 0),
        "altRepeat": int(getattr(kb, "alt_repeat_key_count", 0) or 0),
        "macros": int(getattr(kb, "macro_count", 0) or 0),
        "midi": bool(getattr(kb, "midi", None)),
        "customKeycodes": list(getattr(kb, "custom_keycodes", None) or []),
        "features": sorted(getattr(kb, "supported_features", None) or ()),
        "supportedSettings": sorted(int(q) for q in (getattr(kb, "supported_settings", None) or ())),
        "settings": {str(int(q)): int(v) for q, v in sorted((getattr(kb, "settings", None) or {}).items())},
    }


def catalog_rev(kb) -> str:
    """A short, stable hash of `catalog_inputs`; the UI refetches when it changes."""

    blob = json.dumps(catalog_inputs(kb), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:CATALOG_REV_LEN]


# --------------------------------------------------------------------------------------------

class Session:
    """One connection. Not thread-safe in the sense of being re-entrant across devices: the lock
    serialises every exchange, and a blocked unlock poll holds it for at most `unlock_timeout`."""

    def __init__(self, open_link=None, clock=time.monotonic, sleep=time.sleep,
                 unlock_timeout=UNLOCK_TIMEOUT, retries=RETRIES):
        self._open_link = open_link or transport.open_link
        self._clock = clock
        self._sleep = sleep
        self._unlock_timeout = float(unlock_timeout)
        self._retries = int(retries)
        self._lock = threading.RLock()

        self.link = None
        self.kb = None
        self.half = None
        self.uid = b""
        # Built once per session (see the module docstring).
        self.geometry = None
        self.catalog = None
        self.settings_catalog = None
        self.catalog_rev = ""
        self.reset_keycodes = frozenset()
        # Device state we keep as the reference for idempotent writes and for undo.
        self.keymap = []
        self.encoder_map = []
        self.layout_options = 0
        self.journal = []
        self.rejected = []
        # True between a failed unlock and the next successful one: see UNLOCK_WHITELIST.
        self.unlock_pending = False

    # ------------------------------------------------------------------ lifecycle

    @property
    def connected(self) -> bool:
        return self.kb is not None

    def open(self):
        """Transport, protocol, geometry, catalogue. Raises `SessionError` on any failure."""

        with self._lock:
            if self.kb is not None:
                return self
            try:
                candidate = self._open_link()
            except transport.TransportError as exc:
                raise NotConnected(_busy_message(exc), detail=getattr(exc, "detail", "")) from None
            except OSError as exc:  # a transport that failed some other way
                raise NotConnected(f"cannot open the keyboard: {exc}") from None

            link = _as_link(candidate)
            try:
                # Both: the module-level transport the vendored layer reaches for by default, and a
                # sender bound to this link, so a second session (or a closed one) cannot re-point
                # this keyboard's reports.
                util_base.set_transport(link.send)
                kb = Keyboard(link, usb_send=_sender(link))
                self.kb = kb
                _register(self)
                try:
                    kb.reload()
                except ProtocolError:
                    raise NotConnected("this keyboard speaks a VIA/Vial protocol version we do not support") from None
                except transport.TransportError as exc:
                    raise NotConnected(_busy_message(exc), detail=getattr(exc, "detail", "")) from None
                except OSError as exc:
                    raise NotConnected(f"the keyboard stopped answering during reload: {exc}") from None
            except BaseException:
                self.kb = None
                _unregister(self)
                util_base.set_transport(None)
                try:
                    link.close()
                except Exception:  # noqa: BLE001 -- closing twice is not an error worth reporting
                    pass
                raise

            self.link = link
            self._build()
            return self

    def _build(self) -> None:
        """The once-per-session work: geometry, catalogues, the device's own keymap."""

        kb = self.kb
        self.uid = int(kb.keyboard_id).to_bytes(8, "little")
        self.half = detect_half(self._ping)
        # Catalogue first: it rebuilds the global Keycode tables that every decode below needs.
        self.catalog = catalog.keycodes(kb)
        self.settings_catalog = catalog.settings(kb)
        self.reset_keycodes = self._resolve_reset_keycodes()
        self.geometry = definition.geometry(kb)
        self.keymap = self._read_keymap()
        self.encoder_map = [[list(pair) for pair in layer] for layer in self._read_encoders()]
        self.layout_options = self._read_layout_options()
        kb.layout_options = self.layout_options
        self.catalog_rev = catalog_rev(kb)

    def _ping(self, packet: bytes) -> bytes:
        return self.kb.usb_send(self.kb.dev, packet)

    def _resolve_reset_keycodes(self) -> frozenset:
        codes = set()
        for name in RESET_KEYCODE_IDS:
            try:
                codes.add(int(Keycode.deserialize(name)))
            except (RuntimeError, KeyError, TypeError, ValueError):
                continue  # a table without that keycode: nothing to refuse
        return frozenset(codes)

    def close(self) -> None:
        """Drop the connection and everything cached with it."""

        with self._lock:
            link = self.link
            self.link = None
            self.kb = None
            self.geometry = self.catalog = self.settings_catalog = None
            self.catalog_rev = ""
            self.keymap, self.encoder_map = [], []
            self.journal, self.rejected = [], []
            self.half, self.uid, self.layout_options = None, b"", 0
            self.unlock_pending = False
            _unregister(self)
            util_base.set_transport(None)
            if link is not None:
                try:
                    link.close()
                except Exception:  # noqa: BLE001 -- a device that is already gone
                    pass

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc_info):
        self.close()
        return False

    # ------------------------------------------------------------------ raw exchanges

    def _require(self) -> Keyboard:
        if self.kb is None:
            raise NotConnected("no keyboard is connected: POST /api/kb/connect first")
        return self.kb

    def _xfer(self, payload: bytes) -> bytes:
        """One padded report through the vendored transport, with transport failures translated."""

        kb = self._require()
        if not _unlock_allowed(payload):
            self._check_parked()
        try:
            reply = kb.usb_send(kb.dev, bytes(payload), retries=self._retries)
        except transport.TransportError as exc:
            raise NotConnected(_busy_message(exc), detail=getattr(exc, "detail", "")) from None
        except OSError as exc:
            raise NotConnected(f"the keyboard stopped answering: {exc}") from None
        if not reply or len(reply) < MSG_LEN:
            raise NotConnected("the keyboard returned a short report")
        return bytes(reply[:MSG_LEN])

    def _check_parked(self) -> None:
        """Refuse a command the firmware would silently drop (see UNLOCK_WHITELIST)."""

        if self.unlock_pending:
            raise Locked("an earlier unlock attempt timed out and the keyboard is still waiting for "
                         "the keys; hold them and POST /api/kb/unlock again")

    def _read_keymap_bytes(self, offset: int, count: int) -> bytes:
        out = bytearray()
        for start in range(offset, offset + count, BUFFER_CHUNK):
            size = min(BUFFER_CHUNK, offset + count - start)
            reply = self._xfer(struct.pack(">BHB", C.CMD_VIA_KEYMAP_GET_BUFFER, start, size))
            if reply[0] == 0xFF:
                raise Refused("this firmware does not report its keymap buffer (0x12 was not handled)")
            out += reply[4:4 + size]
        return bytes(out)

    def _read_keymap(self) -> list:
        kb = self._require()
        size = kb.layers * kb.rows * kb.cols * 2
        buf = self._read_keymap_bytes(0, size) if size else b""
        keymap = []
        for layer in range(kb.layers):
            rows = []
            for row in range(kb.rows):
                start = (layer * kb.rows + row) * kb.cols * 2
                rows.append([int.from_bytes(buf[start + col * 2:start + col * 2 + 2], "big")
                             for col in range(kb.cols)])
            keymap.append(rows)
        return keymap

    def _read_encoders(self) -> list:
        kb = self._require()
        out = []
        for layer in range(kb.layers):
            pairs = []
            for index in range(kb.encoder_count):
                reply = self._xfer(struct.pack("BBBB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_ENCODER, layer, index))
                pairs.append([int.from_bytes(reply[0:2], "big"), int.from_bytes(reply[2:4], "big")])
            out.append(pairs)
        return out

    def _read_layout_options(self) -> int:
        kb = self._require()
        reply = self._xfer(struct.pack("BB", C.CMD_VIA_GET_KEYBOARD_VALUE, C.VIA_LAYOUT_OPTIONS))
        if reply[0] == 0xFF:
            return int(getattr(kb, "layout_options", 0) or 0)
        return int.from_bytes(reply[2:6], "big")

    def refresh(self) -> dict:
        """Re-read the device's own view: keymap, encoders, layout options.

        Used after a bulk restore (`.vil` load), where the writes went through the vendored
        `set_key`/`set_encoder` and our caches would otherwise describe the keyboard we loaded
        onto, not the one the firmware now holds.
        """

        with self._lock:
            kb = self._require()
            self.keymap = self._read_keymap()
            self.encoder_map = [[list(pair) for pair in layer] for layer in self._read_encoders()]
            self.layout_options = self._read_layout_options()
            kb.layout_options = self.layout_options
            for layer in range(kb.layers):
                for row in range(kb.rows):
                    for col in range(kb.cols):
                        self._remember(layer, row, col, self.keymap[layer][row][col])
            for layer, pairs in enumerate(self.encoder_map):
                for index, pair in enumerate(pairs):
                    for direction in (0, 1):
                        try:
                            kb.encoder_layout[(layer, index, direction)] = Keycode.serialize(pair[direction])
                        except (RuntimeError, KeyError, TypeError, ValueError):
                            continue
            return {"keymap": self.keymap, "encoder_map": self.encoder_map,
                    "layout_options": self.layout_options}

    def read_settings(self, qsids) -> dict:
        """Read the firmware's value for each qsid; raises `Refused` for one it does not implement."""

        values = {}
        for qsid in qsids:
            qsid = int(qsid)
            reply = self._xfer(struct.pack("<BBH", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_GET, qsid))
            if reply[0] != 0:
                raise Refused(f"the firmware does not report QMK setting {qsid}")
            values[qsid] = QmkSettings.qsid_deserialize(qsid, reply[1:])
        return values

    # ------------------------------------------------------------------ capabilities and state

    def capabilities(self) -> dict:
        """What this keyboard can do, probed -- never guessed from the platform or a model name."""

        kb = self._require()
        # The firmware drops the whole matrix reply when MATRIX_COLS/MATRIX_ROWS do not fit: same
        # arithmetic as `via.c::id_switch_matrix_state`.
        matrix = int(kb.via_protocol) >= 0 and (kb.cols // 8 + 1) * kb.rows <= 28
        return {
            "keymap": int(kb.via_protocol) >= 0,
            "macros": int(getattr(kb, "macro_count", 0) or 0) > 0,
            "dynamic": int(kb.vial_protocol) >= C.VIAL_PROTOCOL_DYNAMIC,
            "settings": bool((self.settings_catalog or {}).get("supported")),
            "lighting": str((getattr(kb, "definition", None) or {}).get("lighting") or ""),
            "matrix": bool(matrix),
            "bootloader": int(kb.via_protocol) >= 0,
            "definition": bool(getattr(kb, "definition", None)),
        }

    def unlocked(self) -> bool:
        self._require()
        return bool(self.kb.get_unlock_status())

    def unlock_keys(self) -> list:
        self._require()
        return [[int(row), int(col)] for row, col in self.kb.get_unlock_keys()]

    def dirty(self) -> list:
        """Changes that are on the keyboard and can still be undone, newest last."""

        latest = {}
        for entry in self.journal:
            if entry["pushed"] and entry["undo"]:
                latest[(entry["layer"], entry["row"], entry["col"])] = entry
        return [{"layer": cell[0], "row": cell[1], "col": cell[2],
                 "before": entry["before"], "keycode": entry["after"]}
                for cell, entry in sorted(latest.items())]

    def state(self) -> dict:
        """The snapshot `GET /api/kb/state` returns, in the shape `CONTRACTS.md` fixes.

        `half` is "L"/"R" when the studio firmware's ping says so, and "?" when it does not (stock
        firmware, or a build older than the ping). A caller that switches on "L"/"R" lands in its
        unknown branch; a caller that assumes a half would be guessing, so we do not.
        """

        with self._lock:
            kb = self._require()
            return {
                "connected": True,
                "half": self.half or "?",
                "locked": not self.unlocked(),
                "protocol": {"via": int(kb.via_protocol), "vial": int(kb.vial_protocol)},
                "uid": self.uid.hex(),
                "capabilities": self.capabilities(),
                "layers": int(kb.layers),
                "rows": int(kb.rows),
                "cols": int(kb.cols),
                "encoders": int(kb.encoder_count),
                "geometry": self.geometry,
                "keymap": [[list(row) for row in layer] for layer in self.keymap],
                "encoder_map": [[list(pair) for pair in layer] for layer in self.encoder_map],
                "layout_options": int(self.layout_options),
                "dirty": self.dirty(),
                "rejected": list(self.rejected),
                "catalogRev": self.catalog_rev,
            }

    # ------------------------------------------------------------------ unlock / lock

    def unlock(self, timeout=None) -> dict:
        """Poll until the firmware opens up. Raises `Locked` when it does not."""

        with self._lock:
            kb = self._require()
            if kb.vial_protocol < 0:
                return {"ok": True, "unlocked": True, "keys": [], "polls": 0, "via": True}
            keys = self.unlock_keys()
            if self.unlocked():
                return {"ok": True, "unlocked": True, "keys": keys, "polls": 0}
            timeout = self._unlock_timeout if timeout is None else float(timeout)
            opened, polls = self._poll_unlock(timeout)
            if not opened:
                raise Locked(f"the keyboard is still locked after {timeout:g}s; hold "
                             f"{_keys_text(keys)} and try again", detail=json.dumps(keys))
            return {"ok": True, "unlocked": True, "keys": keys, "polls": polls}

    def lock(self) -> dict:
        with self._lock:
            kb = self._require()
            if kb.vial_protocol < 0:
                return {"ok": True, "locked": False, "via": True}
            self.kb.lock()
        return {"ok": True, "locked": True, "unlocked": self.unlocked()}

    def _poll_unlock(self, timeout: float):
        """The loop behind both `unlock()` and Vial's `Unlocker.unlock()` call sites."""

        started = self._clock()
        self._xfer(struct.pack("BB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_UNLOCK_START))
        polls = 0
        while True:
            reply = self._xfer(struct.pack("BB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_UNLOCK_POLL))
            polls += 1
            if reply[0] == 1:
                self.unlock_pending = False
                return True, polls
            if self._clock() - started >= timeout:
                self.unlock_pending = True
                return False, polls
            self._sleep(UNLOCK_POLL_INTERVAL)

    def unlock_for_firmware(self, keyboard=None) -> bool:
        """What the `Unlocker` hook calls: upstream calls it from inside its write paths.

        Returns whether the keyboard opened; a timeout is not an exception here because the
        vendored call site has nowhere to put one, but `unlock_pending` then makes every later
        command that the firmware would drop raise `Locked` instead of being sent into the void.
        """

        with self._lock:
            if self.kb is None:
                return False
            if self.unlocked():
                return True
            opened, _ = self._poll_unlock(self._unlock_timeout)
            return opened

    # ------------------------------------------------------------------ keymap writes

    def _cell(self, layer, row, col, keycode):
        kb = self._require()

        def whole(name, value, limit):
            if isinstance(value, bool) or not isinstance(value, int):
                raise Invalid(f"{name} {value!r} is not an integer")
            if not 0 <= value < limit:
                raise Invalid(f"{name} {value} is outside 0..{limit - 1}")
            return value

        layer = whole("layer", layer, int(kb.layers))
        row = whole("row", row, int(kb.rows))
        col = whole("col", col, int(kb.cols))
        if isinstance(keycode, bool) or not isinstance(keycode, int):
            raise Invalid(f"keycode {keycode!r} is not an integer")
        if not 0 <= keycode <= 0xFFFF:
            raise Invalid(f"keycode {keycode} does not fit in 16 bits")
        return layer, row, col, keycode

    def validate_changes(self, changes) -> list:
        """The request's `changes` as validated `(layer, row, col, keycode)` tuples.

        Everything is checked before anything is written, so a bad cell in the middle of a batch
        cannot leave the keyboard half-updated.
        """

        if not isinstance(changes, (list, tuple)) or not changes:
            raise Invalid("expected a non-empty 'changes' array")
        cells = []
        for index, change in enumerate(changes):
            if not isinstance(change, dict):
                raise Invalid(f"change {index} is not an object")
            for field in ("layer", "row", "col", "keycode"):
                if field not in change:
                    raise Invalid(f"change {index} has no '{field}'")
            cells.append(self._cell(change["layer"], change["row"], change["col"], change["keycode"]))
        return cells

    def apply_keymap(self, changes) -> dict:
        """Push a change set: batch the ordinary keycodes, isolate the bootloader-class ones."""

        return self._apply(self.validate_changes(changes))

    def undo(self, layer, row, col) -> dict:
        """Write the value a pushed change replaced back, through the same verified path."""

        with self._lock:
            kb = self._require()
            layer, row, col, _unused = self._cell(layer, row, col, 0)
            entry = None
            for candidate in reversed(self.journal):
                if (candidate["layer"], candidate["row"], candidate["col"]) == (layer, row, col):
                    entry = candidate
                    break
            if entry is None or not entry["pushed"]:
                raise Invalid(f"nothing to undo at layer {layer}, row {row}, col {col}")
            if not entry["undo"]:
                raise Invalid("bootloader, EEPROM-clear and reboot writes are outside the undo journal")
            result = self._apply([(layer, row, col, entry["before"])], journal=False)
            if not result["ok"]:
                return result
            self.journal = [item for item in self.journal if item is not entry]
            return {**result, "dirty": self.dirty(),
                    "undone": {"layer": layer, "row": row, "col": col,
                               "restored": entry["before"], "was": entry["after"]}}

    def _apply(self, cells, journal=True) -> dict:
        with self._lock:
            kb = self._require()
            reset = [cell for cell in cells if cell[3] in self.reset_keycodes]
            batch = [cell for cell in cells if cell[3] not in self.reset_keycodes]

            # Gate on unlock before the first write: a locked keyboard must not get a partial
            # change set, and it is the reset writes that the firmware actually cares about.
            if reset and not self.unlocked():
                raise Locked("bootloader/reset keycodes need an unlocked keyboard: "
                             "hold the unlock keys (POST /api/kb/unlock) and push again")

            current = self.keymap
            todo = [cell for cell in batch if current[cell[0]][cell[1]][cell[2]] != cell[3]]
            skipped = len(batch) - len(todo)

            writes = []          # (layer, row, col, before, after, undoable)
            packets = 0
            spans = []           # (offset, count) read back for verification
            for offset, chunk, run in self._batched(todo):
                reply = self._xfer(struct.pack(">BHB", CMD_VIA_KEYMAP_SET_BUFFER, offset, len(chunk)) + chunk)
                packets += 1
                if reply[0] == 0xFF:
                    raise Refused("this firmware does not accept batched keymap writes (0x13 was not handled)")
                spans.append((offset, len(chunk)))
                for layer, row, col, keycode in run:
                    writes.append((layer, row, col, current[layer][row][col], keycode, True))

            for layer, row, col, keycode in reset:
                before = current[layer][row][col]
                if before == keycode:
                    skipped += 1
                    continue
                self._xfer(struct.pack(">BBBBH", C.CMD_VIA_SET_KEYCODE, layer, row, col, keycode))
                packets += 1
                offset = self._offset(layer, row, col)
                spans.append((offset, 2))
                writes.append((layer, row, col, before, keycode, False))

            self.rejected = self._verify(spans, writes)
            if journal:
                for layer, row, col, before, after, undoable in writes:
                    self.journal.append({"layer": layer, "row": row, "col": col,
                                         "before": before, "after": after,
                                         "pushed": True, "undo": undoable})

            applied = sum(1 for write in writes
                          if not any(item["layer"] == write[0] and item["row"] == write[1]
                                     and item["col"] == write[2] for item in self.rejected))
            for layer, row, col, _before, after, _undoable in writes:
                if any(item["layer"] == layer and item["row"] == row and item["col"] == col
                       for item in self.rejected):
                    continue
                self._remember(layer, row, col, after)
            return {
                "ok": not self.rejected,
                "applied": applied,
                "skipped": skipped,
                "rejected": list(self.rejected),
                "packets": packets,
                "dirty": self.dirty(),
            }

    def _offset(self, layer, row, col) -> int:
        kb = self._require()
        return (layer * kb.rows + row) * kb.cols * 2 + col * 2

    def _batched(self, todo):
        """`todo` as aligned 0x13 writes: contiguous cells per offsets, cut at `BUFFER_CHUNK`."""

        runs = []
        for cell in sorted(todo, key=lambda item: self._offset(item[0], item[1], item[2])):
            offset = self._offset(cell[0], cell[1], cell[2])
            if runs and runs[-1][-1][0] + 2 == offset:
                runs[-1].append((offset, cell))
            else:
                runs.append([(offset, cell)])
        for run in runs:
            data = bytearray()
            cells = [cell for _offset, cell in run]
            for cell in cells:
                data += cell[3].to_bytes(2, "big")
            start = run[0][0]
            chunked = [(start + at, bytes(data[at:at + BUFFER_CHUNK]),
                        cells[at // 2:(at + BUFFER_CHUNK) // 2])
                       for at in range(0, len(data), BUFFER_CHUNK)]
            # Only the very last chunk can be short, and a short one still ends on a cell boundary.
            for item in chunked:
                yield item

    def _verify(self, spans, writes) -> list:
        """Read every written span back and report the cells whose value did not stick."""

        if not spans:
            return []
        start = min(offset for offset, _count in spans)
        end = max(offset + count for offset, count in spans)
        buf = self._read_keymap_bytes(start, end - start)
        rejected = []
        for layer, row, col, _before, after, _undoable in writes:
            at = self._offset(layer, row, col) - start
            read = int.from_bytes(buf[at:at + 2], "big")
            self.keymap[layer][row][col] = read
            if read != after:
                rejected.append({"layer": layer, "row": row, "col": col,
                                 "keycode": after, "read": read,
                                 "reason": "the keyboard did not keep this value"})
        return rejected

    def _remember(self, layer, row, col, keycode) -> None:
        """Keep the device view and the vendored `Keyboard`'s view in step.

        The vendored `save_layout` serialises `kb.layout` / `kb.encoder_layout` / `kb.settings`, so
        our writes have to land there too or a `.vil` would carry the keymap we started from.
        """

        self.keymap[layer][row][col] = keycode
        try:
            self.kb.layout[(layer, row, col)] = Keycode.serialize(keycode)
        except (RuntimeError, KeyError, TypeError, ValueError):  # an id this table cannot name
            self.kb.layout[(layer, row, col)] = keycode

    # ------------------------------------------------------------------ encoders, options

    def set_encoder(self, layer, index, direction, keycode) -> dict:
        with self._lock:
            kb = self._require()
            layer, index, direction, keycode = self._encoder_cell(layer, index, direction, keycode)
            if keycode in self.reset_keycodes and not self.unlocked():
                raise Locked("bootloader/reset keycodes need an unlocked keyboard")
            before = self.encoder_map[layer][index][direction]
            if before == keycode:
                return {"ok": True, "applied": 0, "skipped": 1, "rejected": [], "packets": 0,
                        "value": keycode}
            self._xfer(struct.pack(">BBBBBH", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_SET_ENCODER,
                                   layer, index, direction, keycode))
            reply = self._xfer(struct.pack("BBBB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_ENCODER, layer, index))
            read = int.from_bytes(reply[0:2] if direction == 0 else reply[2:4], "big")
            self.encoder_map[layer][index][direction] = read
            try:
                kb.encoder_layout[(layer, index, direction)] = Keycode.serialize(keycode)
            except (RuntimeError, KeyError, TypeError, ValueError):
                pass
            if read != keycode:
                self.rejected = [{"layer": layer, "index": index, "direction": direction,
                                  "keycode": keycode, "read": read,
                                  "reason": "the keyboard did not keep this value"}]
                return {"ok": False, "applied": 0, "skipped": 0, "rejected": list(self.rejected),
                        "packets": 2, "value": read}
            self.rejected = []
            return {"ok": True, "applied": 1, "skipped": 0, "rejected": [], "packets": 2,
                    "value": keycode}

    def _encoder_cell(self, layer, index, direction, keycode):
        kb = self._require()

        def whole(name, value, limit):
            if isinstance(value, bool) or not isinstance(value, int):
                raise Invalid(f"{name} {value!r} is not an integer")
            if not 0 <= value < limit:
                raise Invalid(f"{name} {value} is outside 0..{limit - 1}")
            return value

        layer = whole("layer", layer, int(kb.layers))
        index = whole("index", index, int(kb.encoder_count))
        direction = whole("direction", direction, 2)
        if isinstance(keycode, bool) or not isinstance(keycode, int) or not 0 <= keycode <= 0xFFFF:
            raise Invalid(f"keycode {keycode!r} is not a 16-bit keycode")
        return layer, index, direction, keycode

    def set_options(self, value=None, choices=None) -> dict:
        """Write the layout-option bitfield, either packed (`value`) or as choices per option."""

        with self._lock:
            kb = self._require()
            if choices is not None:
                try:
                    value = definition.pack_options(choices, kb.layout_labels)
                except ValueError as exc:
                    raise Invalid(str(exc)) from None
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
                raise Invalid(f"layout options {value!r} is not a u32")
            if value == self.layout_options:
                return {"ok": True, "applied": 0, "skipped": 1, "rejected": [], "value": value}
            self._xfer(struct.pack(">BBI", C.CMD_VIA_SET_KEYBOARD_VALUE, C.VIA_LAYOUT_OPTIONS, value))
            read = self._read_layout_options()
            if read != value:
                self.rejected = [{"value": value, "read": read,
                                  "reason": "the keyboard did not keep the layout options"}]
                return {"ok": False, "applied": 0, "skipped": 0, "rejected": list(self.rejected),
                        "value": read}
            self.layout_options = read
            kb.layout_options = read
            self.rejected = []
            return {"ok": True, "applied": 1, "skipped": 0, "rejected": [], "value": read}

    # ------------------------------------------------------------------ settings, dynamic entries

    def set_settings(self, changes) -> dict:
        """Write QMK Settings; a refusal from the firmware raises instead of reporting success."""

        with self._lock:
            kb = self._require()
            self._check_parked()
            if not isinstance(changes, (list, tuple)) or not changes:
                raise Invalid("expected a non-empty 'changes' array")
            planned = []
            for index, change in enumerate(changes):
                if not isinstance(change, dict) or "qsid" not in change or "value" not in change:
                    raise Invalid(f"change {index} needs 'qsid' and 'value'")
                qsid, value = change["qsid"], change["value"]
                if isinstance(qsid, bool) or not isinstance(qsid, int) or qsid < 0:
                    raise Invalid(f"qsid {qsid!r} is not an integer")
                if isinstance(value, bool) or not isinstance(value, int):
                    raise Invalid(f"value {value!r} for qsid {qsid} is not an integer")
                if not QmkSettings.is_qsid_supported(qsid):
                    raise Invalid(f"qsid {qsid} is not a QMK setting this studio knows")
                if qsid not in set(getattr(kb, "supported_settings", None) or ()):
                    raise Invalid(f"this keyboard does not implement QMK setting {qsid}")
                planned.append((qsid, value))

            applied, skipped, packets = 0, 0, 0
            for qsid, value in planned:
                if kb.settings.get(qsid) == value and self._settings_match(qsid, value):
                    skipped += 1
                    continue
                try:
                    status = kb.qmk_settings_set(qsid, value)
                except RuntimeError as exc:  # unsupported wire type in qmk_settings.json
                    raise Invalid(f"cannot encode QMK setting {qsid}: {exc}") from None
                packets += 1
                if status != 0:
                    kb.settings.pop(qsid, None)
                    raise Refused(f"the keyboard refused QMK setting {qsid} = {value}")
                read = self.read_settings([qsid])[qsid]
                kb.settings[qsid] = read
                if read != value:
                    self.rejected = [{"qsid": qsid, "value": value, "read": read,
                                      "reason": "the keyboard did not keep this value"}]
                    return {"ok": False, "applied": applied, "skipped": skipped,
                            "rejected": list(self.rejected), "packets": packets}
                applied += 1
                packets += 1  # the read-back
            self.rejected = []
            self._refresh_settings_catalog()
            return {"ok": True, "applied": applied, "skipped": skipped, "rejected": [],
                    "packets": packets}

    def _settings_match(self, qsid, value) -> bool:
        try:
            return self.read_settings([qsid])[qsid] == value
        except Refused:
            return False

    def _refresh_settings_catalog(self) -> None:
        self.settings_catalog = catalog.settings(self.kb)
        self.catalog_rev = catalog_rev(self.kb)

    def set_dynamic(self, kind, index, entry) -> dict:
        """Write one tap-dance, combo, key-override or alt-repeat entry, and verify it."""

        with self._lock:
            kb = self._require()
            self._check_parked()
            kind = str(kind or "")
            counts = {"tap_dance": int(getattr(kb, "tap_dance_count", 0) or 0),
                      "combo": int(getattr(kb, "combo_count", 0) or 0),
                      "key_override": int(getattr(kb, "key_override_count", 0) or 0),
                      "alt_repeat": int(getattr(kb, "alt_repeat_key_count", 0) or 0)}
            if kind not in counts:
                raise Invalid(f"unknown dynamic entry kind {kind!r}; expected one of {sorted(counts)}")
            if isinstance(index, bool) or not isinstance(index, int):
                raise Invalid(f"index {index!r} is not an integer")
            if not 0 <= index < counts[kind]:
                raise Invalid(f"index {index} is outside 0..{counts[kind] - 1} for {kind}")
            if not isinstance(entry, (list, tuple)):
                raise Invalid(f"entry for {kind} must be an array")

            encoded, packet, undoable = self._encode_entry(kind, entry)
            if not undoable and not self.unlocked():
                raise Locked("this entry holds a bootloader/reset keycode, which needs an unlocked keyboard")

            sender = {"tap_dance": kb.tap_dance_set, "combo": kb.combo_set,
                      "key_override": kb.key_override_set, "alt_repeat": kb.alt_repeat_key_set}[kind]
            sender(index, encoded)
            read = self._read_dynamic(kind, index)
            if read != packet:
                self.rejected = [{"kind": kind, "index": index, "entry": list(entry),
                                  "read": read.hex(), "reason": "the keyboard did not keep this entry"}]
                return {"ok": False, "applied": 0, "skipped": 0, "rejected": list(self.rejected),
                        "packets": 2}
            self.rejected = []
            return {"ok": True, "applied": 1, "skipped": 0, "rejected": [], "packets": 2}

    def _encode_entry(self, kind, entry):
        """(what the vendored sender wants, the bytes we expect on the wire, undoable)."""

        reset = self.reset_keycodes
        if kind == "tap_dance":
            if len(entry) != 5:
                raise Invalid("a tap dance entry is [on_tap, on_hold, on_double_tap, on_tap_hold, tapping_term]")
            values = [self._keycode_id(item) for item in entry[:4]]
            term = entry[4]
            if isinstance(term, bool) or not isinstance(term, int) or not 0 <= term <= 0xFFFF:
                raise Invalid(f"tapping term {term!r} is not a u16")
            packet = struct.pack("<HHHHH", *[self._keycode_code(item) for item in values], term)
            return (values[0], values[1], values[2], values[3], term), packet, not (set(self._codes(values)) & reset)
        if kind == "combo":
            if len(entry) != 5:
                raise Invalid("a combo entry is [input1, input2, input3, input4, output]")
            values = [self._keycode_id(item) for item in entry]
            packet = struct.pack("<HHHHH", *[self._keycode_code(item) for item in values])
            return tuple(values), packet, not (set(self._codes(values)) & reset)
        if kind == "alt_repeat":
            if len(entry) != 4:
                raise Invalid("an alt-repeat entry is [keycode, alt_keycode, allowed_mods, options]")
            values = [self._keycode_id(entry[0]), self._keycode_id(entry[1])]
            for item in entry[2:]:
                if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 0xFF:
                    raise Invalid(f"{item!r} is not a byte")
            parsed = AltRepeatKeyEntry([values[0], values[1], int(entry[2]), int(entry[3])])
            return parsed, parsed.serialize(), not (set(self._codes(values)) & reset)
        if len(entry) != 7:
            raise Invalid("a key override entry is [trigger, replacement, layers, trigger_mods, "
                          "negative_mod_mask, suppressed_mods, options]")
        values = [self._keycode_id(entry[0]), self._keycode_id(entry[1])]
        for item in entry[2:]:
            if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item <= 0xFF:
                raise Invalid(f"{item!r} is not a byte")
        parsed = KeyOverrideEntry([values[0], values[1], *[int(item) for item in entry[2:]]])
        return parsed, parsed.serialize(), not (set(self._codes(values)) & reset)

    def _keycode_id(self, item):
        """A keycode as Vial names it: an id string, or the number a caller already resolved."""

        if isinstance(item, bool):
            raise Invalid(f"{item!r} is not a keycode")
        if isinstance(item, int):
            if not 0 <= item <= 0xFFFF:
                raise Invalid(f"keycode {item} does not fit in 16 bits")
            try:
                return Keycode.serialize(item)
            except (RuntimeError, KeyError, TypeError, ValueError) as exc:
                raise Invalid(f"keycode {item} cannot be named: {exc}") from None
        if isinstance(item, str) and item:
            try:
                Keycode.deserialize(item)
            except (RuntimeError, KeyError, TypeError, ValueError) as exc:
                raise Invalid(f"unknown keycode {item!r}: {exc}") from None
            return item
        raise Invalid(f"{item!r} is not a keycode")

    def _keycode_code(self, item) -> int:
        return int(Keycode.deserialize(item))

    def _codes(self, values) -> list:
        return [self._keycode_code(item) for item in values]

    def _read_dynamic(self, kind: str, index: int) -> bytes:
        get_op, size = {"tap_dance": (C.DYNAMIC_VIAL_TAP_DANCE_GET, 10),
                        "combo": (C.DYNAMIC_VIAL_COMBO_GET, 10),
                        "key_override": (C.DYNAMIC_VIAL_KEY_OVERRIDE_GET, 10),
                        "alt_repeat": (C.DYNAMIC_VIAL_ALT_REPEAT_KEY_GET, 6)}[kind]
        reply = self._xfer(struct.pack("BBBB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_DYNAMIC_ENTRY_OP, get_op, index))
        if reply[0] == 0xFF:
            raise Refused(f"the firmware does not report {kind} entry {index}")
        return reply[1:1 + size]


def _sender(link):
    """`hid_send`'s contract (`(dev, msg, retries) -> 32 bytes`) bound to one link."""

    def send(dev, msg, retries=1):
        if len(msg) > MSG_LEN:
            raise RuntimeError("message must be less than 32 bytes")
        return link.send(dev, bytes(msg).ljust(MSG_LEN, b"\x00"), retries)

    return send


def _unlock_allowed(payload: bytes) -> bool:
    """Is this one of the commands the firmware still answers while an unlock is in progress?"""

    return (len(payload) > 1 and payload[0] == C.CMD_VIA_VIAL_PREFIX
            and payload[1] in UNLOCK_WHITELIST)


def _busy_message(exc) -> str:
    """One sentence the browser can show, from a `TransportError`."""

    reason = getattr(exc, "reason", "")
    if reason == "busy":
        return "another app has the keyboard open (quit Vial.app or stop the companion), so Vial cannot read it"
    if reason == "gone":
        return "the keyboard is not on USB"
    return f"the keyboard is not reachable ({exc})"


def _keys_text(keys) -> str:
    if not keys:
        return "the unlock keys"
    return " and ".join(f"{row},{col}" for row, col in keys)
