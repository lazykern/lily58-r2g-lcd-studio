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
* **Layer operations rewrite meaning, not just cells.** Moving a layer moves what `MO(2)`,
  `LT(3,KC_A)`, a key override's layer mask and every encoder cell *mean*, so `duplicate_layer`,
  `clear_layer`, `swap_layers` and `move_layer` compute the whole new state (keymap, encoders, the
  four dynamic-entry tables, macros) from one old-index-to-new-index mapping, write it through the
  same batched+verified path as any other edit, and put the previous state back if the read-back
  disagrees. `layer_of` / `rewrite_keycode` / `rewrite_layer_mask` are the pure functions that
  decide what "follows the layer" means; the tests drive them over every keycode form there is.
* **A reset is the firmware's, not a replay.** "Reset to defaults" is one `0xFE 0x0C`
  (`qmk_settings_reset`), never a write of values this host believes are the defaults: the compiled
  defaults live in the firmware's own `config.h`, so the command is the only honest way to reach
  them. What it left behind is then read back setting by setting, which is also the only evidence
  the caller gets -- the command has no reply of its own.
* **The read-back is the acknowledgement.** Macros and the matrix have no useful reply: a locked
  firmware drops a macro write and returns the request untouched, and a locked matrix read
  returns an empty matrix that looks exactly like "no keys down". So a macro write is verified
  against a fresh read of the whole buffer (with the firmware's last-byte validity flag ordered
  around the payload), and a matrix read refuses up front -- `Locked` with the keys to hold --
  instead of reporting keys that are not there.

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
from .upstream.macro.macro_action import ActionDelay, ActionDown, ActionTap, ActionText, ActionUp
from .upstream.protocol import constants as C
from .upstream.protocol.alt_repeat_key import AltRepeatKeyEntry
from .upstream.protocol.key_override import KeyOverrideEntry
from .upstream.protocol.keyboard_comm import Keyboard, ProtocolError
from .upstream.qmk_settings_compat import QmkSettings
from .upstream.unlocker import Unlocker

MSG_LEN = 32

KC_NO = 0x0000
KC_TRNS = 0x0001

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

# Macro buffer chunk. Same 28-byte `if (size <= 28)` rule as the keymap buffer: one macro byte per
# byte, so 28 per report rather than the keymap's 14 keycodes.
MACRO_CHUNK = BUFFER_CHUNK

# The matrix tester. The plan's 25-40 Hz band is a browser-comfort decision, not a protocol one:
# one `0x02 0x03` per frame, and a heartbeat so a stream that has nothing to say still writes
# something -- a write is the only way to find out that the client hung up.
MATRIX_HZ_RANGE = (25, 40)
MATRIX_POLL_INTERVAL = 1.0 / 30
MATRIX_HEARTBEAT = 1.0

# Everything that carries a layer index inside a keycode. The masks are QMK's own packing
# (`quantum/quantum_keycodes.h`): LT puts the layer in bits 8-11, LM in bits 5-8, the six layer
# commands in their low five bits. `QK_ONE_SHOT_MOD` (0x52A0) sits in the middle of the last group
# and carries mods, not a layer, so it is deliberately absent.
QK_LAYER_TAP = 0x4000        # LT(layer, kc): 0x4000-0x4FFF
QK_LAYER_MOD = 0x5000        # LM(layer, mod): 0x5000-0x51FF
LAYER_COMMAND_BASES = (0x5200,  # TO(layer)
                       0x5220,  # MO(layer)
                       0x5240,  # DF(layer)
                       0x5260,  # TG(layer)
                       0x5280,  # OSL(layer)
                       0x52C0)  # TT(layer)
MAX_LAYERS_IN_TAP = 16       # 4 bits of layer in LT and LM
MAX_LAYERS_IN_COMMAND = 32   # 5 bits of layer in the 0x52xx commands

# The four dynamic-entry tables, as they appear on the wire: payload width, the byte offsets of
# every u16 keycode in it, and the byte offset of a layer *mask* (a key override's `layers` field,
# bit per layer, 0xFFFF for "any layer"), or None. `quantum/vial.h`'s structs, little-endian.
DYNAMIC_LAYOUTS = {
    "tap_dance": (10, (0, 2, 4, 6), None),
    "combo": (10, (0, 2, 4, 6, 8), None),
    "key_override": (10, (0, 2), 4),
    "alt_repeat": (6, (0, 2), None),
}

# VialRGB effect ids, from `quantum/vialrgb_effects.inc` -- "never reorder or remove these, only add
# new animations at the end", so an id means the same effect on every firmware. The firmware only
# reports *which* ids it supports (0x42); the names are ours, kept here because the protocol has
# nowhere to put them. A board with more effects than this table is named "Effect <id>".
VIALRGB_EFFECTS = (
    (0, "Off"), (1, "Direct"), (2, "Solid Color"), (3, "Alphas Mods"),
    (4, "Gradient Up Down"), (5, "Gradient Left Right"), (6, "Breathing"), (7, "Band Sat"),
    (8, "Band Val"), (9, "Band Pinwheel Sat"), (10, "Band Pinwheel Val"),
    (11, "Band Spiral Sat"), (12, "Band Spiral Val"), (13, "Cycle All"),
    (14, "Cycle Left Right"), (15, "Cycle Up Down"), (16, "Rainbow Moving Chevron"),
    (17, "Cycle Out In"), (18, "Cycle Out In Dual"), (19, "Cycle Pinwheel"), (20, "Cycle Spiral"),
    (21, "Dual Beacon"), (22, "Rainbow Beacon"), (23, "Rainbow Pinwheels"), (24, "Raindrops"),
    (25, "Jellybean Raindrops"), (26, "Hue Breathing"), (27, "Hue Pendulum"), (28, "Hue Wave"),
    (29, "Typing Heatmap"), (30, "Digital Rain"), (31, "Solid Reactive Simple"),
    (32, "Solid Reactive"), (33, "Solid Reactive Wide"), (34, "Solid Reactive Multiwide"),
    (35, "Solid Reactive Cross"), (36, "Solid Reactive Multicross"),
    (37, "Solid Reactive Nexus"), (38, "Solid Reactive Multinexus"), (39, "Splash"),
    (40, "Multisplash"), (41, "Solid Splash"), (42, "Solid Multisplash"), (43, "Pixel Rain"),
    (44, "Pixel Fractal"),
)

# QMK's `qmk_rgblight` modes, from the mode table in `quantum/rgblight/rgblight.h`: base mode, name,
# and how many numbered variants follow it. Unlike VialRGB there is no query for "which of these
# does this build have", so the list is a naming table, not a capability claim.
QMK_RGBLIGHT_MODES = ((1, "Static Light", 1), (2, "Breathing", 4), (6, "Rainbow Mood", 3),
                      (9, "Rainbow Swirl", 6), (15, "Snake", 6), (21, "Knight", 3),
                      (24, "Christmas", 1), (25, "Static Gradient", 10), (35, "RGB Test", 1),
                      (36, "Alternating", 1), (37, "Twinkle", 4))

# `via_qmk_backlight_get_value`'s effect id is the breathing flag, not an effect list.
QMK_BACKLIGHT_EFFECTS = ((0, "Steady"), (1, "Breathing"))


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
# layer indices hiding inside keycodes and masks
#
# These are pure: no device, no session. `tests/test_kb_layers.py` drives them over every form
# QMK has, which is the only way to be sure a reordered keymap still means the same thing.

def layer_of(code) -> int | None:
    """The layer index a keycode refers to, or None when it carries none.

    LT(layer, kc) and LM(layer, mod) pack the layer in different bit fields, and the six 0x52xx
    layer commands share one range with `QK_ONE_SHOT_MOD`, which is a mod and therefore None.
    """

    if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= 0xFFFF:
        return None
    if QK_LAYER_TAP <= code <= QK_LAYER_TAP + 0x0FFF:
        return (code >> 8) & 0x0F
    if QK_LAYER_MOD <= code <= QK_LAYER_MOD + 0x01FF:
        return (code >> 5) & 0x0F
    if (code & 0xFFE0) in LAYER_COMMAND_BASES:
        return code & 0x1F
    return None


def rewrite_keycode(code, mapping) -> int:
    """`code` with its layer index replaced through `mapping` (old index -> new index).

    A layer the mapping does not mention keeps its number, so a caller can pass a partial
    mapping. A keycode that cannot express the new layer raises rather than wrapping: an
    LT(20, ...) is not representable (4 bits) and a silent `& 0x0F` would point at the wrong one.
    """

    index = layer_of(code)
    if index is None:
        return int(code)
    new = mapping.get(index, index)
    if new == index:
        return int(code)
    if QK_LAYER_TAP <= code <= QK_LAYER_TAP + 0x0FFF:
        if not 0 <= new < MAX_LAYERS_IN_TAP:
            raise Invalid(f"LT cannot name layer {new}: it has four bits for the layer")
        return (code & 0xF0FF) | (new << 8)
    if QK_LAYER_MOD <= code <= QK_LAYER_MOD + 0x01FF:
        if not 0 <= new < MAX_LAYERS_IN_TAP:
            raise Invalid(f"LM cannot name layer {new}: it has four bits for the layer")
        return (code & ~0x01E0) | (new << 5)
    if not 0 <= new < MAX_LAYERS_IN_COMMAND:
        raise Invalid(f"this layer command cannot name layer {new}")
    return (code & 0xFFE0) | new


def rewrite_layer_mask(mask, mapping) -> int:
    """A bit-per-layer mask (a key override's `layers`) with its bits permuted.

    0xFFFF ("any layer") stays 0xFFFF under any permutation, and bits for layers the keyboard
    does not have are carried through untouched instead of being reinterpreted.
    """

    if isinstance(mask, bool) or not isinstance(mask, int) or not 0 <= mask <= 0xFFFF:
        raise Invalid(f"{mask!r} is not a layer mask")
    out = 0
    for bit in range(16):
        if mask >> bit & 1:
            new = mapping.get(bit, bit)
            if not 0 <= new < 16:
                raise Invalid(f"the layer mask cannot name layer {new}")
            out |= 1 << new
    return out


def layer_mapping(order) -> dict:
    """Old index -> new index for a layer `order` (the new sequence of old indices)."""

    return {old: new for new, old in enumerate(order)}


def move_order(count, from_index, to_index) -> list:
    """Layer `from_index` taken out and put back at `to_index`, as a new sequence of old indices."""

    order = list(range(count))
    order.insert(to_index, order.pop(from_index))
    return order


def swap_order(count, first, second) -> list:
    """The layer order with `first` and `second` exchanged."""

    order = list(range(count))
    order[first], order[second] = order[second], order[first]
    return order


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
        # The last VialRGB effect this keyboard actually played: mode 0 means off, so turning the
        # lights back on has nothing else to go by.
        self.rgb_last_mode = 0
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
            self.rgb_last_mode = 0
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

    def reset_settings(self) -> dict:
        """Put every QMK setting back to the firmware's compiled default; return what it kept.

        `0xFE 0x0C` writes the firmware's own defaults to EEPROM and echoes the request, so the
        report it comes back with says nothing: the answer here is a fresh `0x0A` read per setting,
        which is what `applied`/`skipped` count (a setting that already held its default was not
        changed by the reset) and what `values` carries.

        Locked is a refusal even though the firmware itself does not gate this command: it is a
        blank `qmk_settings_set` for every setting the board has, and a write that replaces all of
        them deserves the same confirmation a bootloader keycode gets. The 409 carries the keys to
        hold, so the UI opens its hold-keys dialog instead of printing a sentence.
        """

        with self._lock:
            kb = self._require()
            if int(getattr(kb, "vial_protocol", -1)) < C.VIAL_PROTOCOL_QMK_SETTINGS:
                raise Refused("this keyboard's Vial protocol has no QMK Settings reset "
                              f"(needs {C.VIAL_PROTOCOL_QMK_SETTINGS} or newer)")
            qsids = sorted(int(qsid) for qsid in (getattr(kb, "supported_settings", None) or ()))
            if not qsids:
                raise Refused("this keyboard reports no QMK settings, so there are none to reset")
            before = {qsid: kb.settings.get(qsid) for qsid in qsids}
            self._require_unlocked("resetting the QMK settings")

            # The vendored `qmk_settings_reset` sends this once with no retry and drops the reply;
            # going through `_xfer` gives it the session's retry budget and turns a dead transport
            # into a 409 instead of a silent no-op.
            reply = self._xfer(struct.pack("BB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_RESET))
            if reply[0] != C.CMD_VIA_VIAL_PREFIX:
                raise Refused("this firmware does not answer the Vial command prefix (0xFE), "
                              "so it cannot have reset its settings")

            values, packets = self._settings_after_reset(qsids)
            if not values:
                raise Refused("the keyboard reports no QMK settings after the reset, so it is "
                              "impossible to say what it holds now")
            kb.settings.update(values)
            self.rejected = []
            self._refresh_settings_catalog()
            changed = [qsid for qsid in qsids if before.get(qsid) != values.get(qsid)]
            return {
                "ok": True,
                "applied": len(changed),
                "skipped": len(qsids) - len(changed),
                "rejected": [],
                "packets": packets + 1,
                "values": {str(qsid): value for qsid, value in values.items()},
                "settings": self.settings_catalog,
                "rev": self.catalog_rev,
            }

    def _settings_after_reset(self, qsids):
        """Read every qsid back: (values, packets). One the firmware will not report is left out.

        `read_settings` raises on a qsid the firmware refuses, but by now the reset has already
        happened: one unreadable setting must not turn a write that did succeed into a reported
        failure. The values that did come back are the answer.
        """

        values = {}
        packets = 0
        for qsid in qsids:
            packets += 1
            try:
                values[qsid] = self.read_settings([qsid])[qsid]
            except Refused:
                continue
        return values, packets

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

    def _write_dynamic(self, kind: str, index: int, packet: bytes) -> dict:
        """Write one dynamic entry from raw bytes and check what the firmware kept.

        `set_dynamic` is the friendly face of this (Vial ids in, verification out); a layer rewrite
        already holds the wire bytes and must not round-trip them through keycode names that Vial's
        table may not have for a renumbered layer.
        """

        size = DYNAMIC_LAYOUTS[kind][0]
        if len(packet) != size:
            raise Invalid(f"{kind} entry {index} must be {size} bytes, not {len(packet)}")
        set_op = {"tap_dance": C.DYNAMIC_VIAL_TAP_DANCE_SET, "combo": C.DYNAMIC_VIAL_COMBO_SET,
                  "key_override": C.DYNAMIC_VIAL_KEY_OVERRIDE_SET,
                  "alt_repeat": C.DYNAMIC_VIAL_ALT_REPEAT_KEY_SET}[kind]
        reply = self._xfer(struct.pack("BBBB", C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_DYNAMIC_ENTRY_OP,
                                       set_op, index) + bytes(packet))
        if reply[0] == 0xFF:
            raise Refused(f"the firmware refused {kind} entry {index}")
        read = self._read_dynamic(kind, index)
        if read != packet:
            return {"ok": False, "packets": 2,
                    "rejected": [{"kind": kind, "index": index, "entry": bytes(packet).hex(),
                                  "read": read.hex(), "reason": "the keyboard did not keep this entry"}]}
        return {"ok": True, "packets": 2, "rejected": []}

    # ------------------------------------------------------------------ the unlock gate for reads

    def _locked(self, what: str) -> Locked:
        """A 409 that says which keys to hold, so the UI can open its dialog instead of a wall."""

        keys = self.unlock_keys()
        return Locked(f"{what} needs an unlocked keyboard: hold {_keys_text(keys)} (row,col), "
                      f"then POST /api/kb/unlock and try again", detail=json.dumps(keys))

    def _require_unlocked(self, what: str) -> None:
        if not self.unlocked():
            raise self._locked(what)

    # ------------------------------------------------------------------ macros

    def read_macros(self) -> dict:
        """Every macro slot as the `.vil` tag form, plus the size meter the Macros tab draws.

        The firmware has no "give me macro n" command -- only a buffer -- so this reads the whole
        thing and splits it on NUL the way `dynamic_keymap_macro_send` counts slots. `used` is the
        buffer up to its last non-zero byte; `usable` is one byte less than `capacity` because the
        last byte is the firmware's validity flag and has to stay zero. Each slot reports the bytes
        it occupies and how much bigger it could get, which is the two numbers a size meter needs.
        """

        with self._lock:
            kb = self._require()
            count, size = _macro_shape(kb)
            buffer = self._read_macro_buffer()
            slots = _macro_slots(buffer, count)
            actions = [[_action_tag(action) for action in kb.macro_deserialize(slot)] for slot in slots]
            used = _macro_used(buffer)
            return {
                "count": count,
                "capacity": size,
                "protocol": int(kb.vial_protocol),
                "usable": max(0, size - 1),
                "used": used,
                "free": max(0, size - used),
                "valid": buffer[size - 1] == 0,
                "unlocked": bool(self.unlocked()),
                "slots": _macro_slot_report(actions, slots, size, used),
            }

    def write_macros(self, entries) -> dict:
        """Replace the macro buffer: invalidate the flag, write the payload, clear it, verify.

        A macro write has no acknowledgement -- `0x0F` echoes the request whether the bytes landed
        or the firmware skipped them because the keyboard is locked -- so the read-back is the only
        thing that can call this a success. A payload the keyboard did not keep comes back as
        `ok: false` naming the bytes that disagree, never as an applied write.
        """

        with self._lock:
            kb = self._require()
            count, size = _macro_shape(kb)
            if not isinstance(entries, (list, tuple)):
                raise Invalid("expected an 'entries' (or 'slots') array of macro action lists")
            self._require_unlocked("writing macros")
            actions = [self._macro_actions(entry) for entry in entries][:count]
            actions += [[] for _ in range(count - len(actions))]
            try:
                payload = bytes(kb.macros_serialize(actions))
            except RuntimeError as exc:
                raise Invalid(f"these macros cannot be serialised: {exc}") from None
            if len(payload) > size:
                raise Invalid(f"these macros need {len(payload)} bytes and this keyboard has {size}: "
                              f"{len(payload) - size} bytes too many (see the size meter)")
            packets = self._write_macro_buffer(payload)
            read = self._read_macro_buffer()
            packets += 1
            expected = payload.ljust(size, b"\x00")
            used = _macro_used(expected)  # one definition of "used" for writing and for reading
            if read != expected:
                differing = [{"index": expected[:index].count(b"\x00"), "offset": index,
                              "wrote": expected[index], "read": read[index],
                              "reason": "the keyboard did not keep this macro byte"}
                             for index in range(size) if read[index] != expected[index]]
                self.rejected = differing[:16]
                return {"ok": False, "applied": 0, "skipped": 0, "packets": packets,
                        "used": used, "free": max(0, size - used),
                        "rejected": list(self.rejected),
                        "error": f"the keyboard ignored the macro write from byte "
                                 f"{differing[0]['offset']}; hold the unlock keys and try again"}
            kb.macro = _macro_normalise(read, count)
            self.rejected = []
            tags = [[_action_tag(action) for action in macro] for macro in actions]
            return {"ok": True, "applied": 1, "skipped": 0, "packets": packets,
                    "used": used, "free": max(0, size - used), "rejected": [],
                    "slots": _macro_slot_report(tags, _macro_slots(expected, count), size, used)}

    def _macro_actions(self, entry) -> list:
        """One slot -> the vendored `Action` objects that serialise it.

        A slot is a list of actions, or `{"actions": [...]}` as the panel sends it; the actions
        themselves may be `{"tap": "KC_A"}`, `{"kind": "tap", "keys": [...]}` or `["tap", "KC_A"]`.
        """

        if isinstance(entry, dict) and isinstance(entry.get("actions"), (list, tuple)):
            entry = entry["actions"]
        if not isinstance(entry, (list, tuple)):
            raise Invalid(f"macro {entry!r} is not a list of actions")
        return [self._macro_action(item) for item in entry]

    def _macro_action(self, item):
        tag, value = _action_parts(item)
        if tag == "text":
            if not isinstance(value, str):
                raise Invalid(f"a text action takes a string, not {value!r}")
            return ActionText(value)
        if tag == "delay":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 65024:
                raise Invalid(f"a delay is 0..65024 ms (255*255-1), not {value!r}")
            return ActionDelay(value)
        if tag not in _ACTION_TAGS:
            raise Invalid(f"unknown macro action {tag!r}: expected one of "
                          f"{', '.join(MACRO_TAGS)}")
        keys = list(value) if isinstance(value, (list, tuple)) else [value]
        if not keys:
            raise Invalid(f"a {tag} action needs at least one keycode")
        return _ACTION_TAGS[tag]([self._macro_key(key) for key in keys])

    def _macro_key(self, key):
        """A keycode as the API writes it: an id string, a number, or `{"id", "code"}`."""

        if isinstance(key, dict):
            if isinstance(key.get("id"), str):
                return self._keycode_id(key["id"])
            return self._keycode_id(key.get("code"))
        return self._keycode_id(key)

    def _read_macro_buffer(self) -> bytes:
        """The whole macro buffer, 28 bytes per `0x0E`."""

        kb = self._require()
        size = int(getattr(kb, "macro_memory", 0) or 0)
        out = bytearray()
        for offset in range(0, size, MACRO_CHUNK):
            count = min(MACRO_CHUNK, size - offset)
            reply = self._xfer(struct.pack(">BHB", C.CMD_VIA_MACRO_GET_BUFFER, offset, count))
            if reply[0] == 0xFF:
                raise Refused("this firmware does not report its macro buffer (0x0E was not handled)")
            out += reply[4:4 + count]
        return bytes(out)

    def _write_macro_buffer(self, payload: bytes) -> int:
        """`0x0F` in the order that keeps an interrupted write harmless; the packet count.

        The last byte of the buffer is a validity flag: non-zero means "this write was cut off, play
        nothing". So it goes non-zero first, the payload second, zero last -- an interrupted write
        leaves no macro playable instead of half of one.
        """

        size = int(getattr(self._require(), "macro_memory", 0) or 0)
        writes = [(size - 1, b"\x01")]
        writes += [(at, payload[at:at + MACRO_CHUNK]) for at in range(0, len(payload), MACRO_CHUNK)]
        writes.append((size - 1, b"\x00"))
        for offset, chunk in writes:
            reply = self._xfer(struct.pack(">BHB", C.CMD_VIA_MACRO_SET_BUFFER, offset, len(chunk))
                               + bytes(chunk))
            if reply[0] == 0xFF:
                raise Refused("this firmware does not accept macro writes (0x0F was not handled)")
        return len(writes)

    # ------------------------------------------------------------------ lighting

    def read_lighting(self) -> dict:
        """What the keyboard's lighting is now, in the families its definition declares.

        Only the families `definition["lighting"]` names are read: a board without VialRGB answers
        nothing to `0x08 0x40`, and asking would turn a working Lighting tab into an error.
        """

        with self._lock:
            kb = self._require()
            families = _lighting_families(kb)
            if not families:
                raise Refused("this keyboard's definition declares no lighting, so there is nothing to set")
            values = {"ok": True,
                      "lighting": str((getattr(kb, "definition", None) or {}).get("lighting") or ""),
                      "family": str((getattr(kb, "definition", None) or {}).get("lighting") or ""),
                      # Which single family a one-at-a-time panel should open, and all of them for
                      # anything that can show more (a `qmk_backlight_rgblight` board has two).
                      "kind": _primary_family(families),
                      "families": families, "protocol": int(kb.vial_protocol),
                      "served": _served_effects(families),
                      "supported": None, "current": {}, "maxBrightness": 255,
                      "backlight": None, "rgblight": None, "vialrgb": None}
            if "backlight" in families:
                values["backlight"] = {
                    "brightness": self._lighting_byte(C.QMK_BACKLIGHT_BRIGHTNESS),
                    "effect": self._lighting_byte(C.QMK_BACKLIGHT_EFFECT),
                    "effects": [{"id": i, "name": name} for i, name in QMK_BACKLIGHT_EFFECTS],
                    "enumerated": False,
                }
            if "rgblight" in families:
                color = self._lighting_bytes(C.QMK_RGBLIGHT_COLOR, 2)
                values["rgblight"] = {
                    "brightness": self._lighting_byte(C.QMK_RGBLIGHT_BRIGHTNESS),
                    "effect": self._lighting_byte(C.QMK_RGBLIGHT_EFFECT),
                    "speed": self._lighting_byte(C.QMK_RGBLIGHT_EFFECT_SPEED),
                    "hue": color[0], "sat": color[1],
                    "effects": _rgblight_effects(),
                    "enumerated": False,
                }
            if "vialrgb" in families:
                mode = self._lighting_bytes(C.VIALRGB_GET_MODE, 6)
                effect = int.from_bytes(mode[0:2], "little")
                if effect:
                    self.rgb_last_mode = effect
                info = self._lighting_bytes(C.VIALRGB_GET_INFO, 3)
                values["vialrgb"] = {
                    "mode": effect, "effect": effect, "on": effect != 0,
                    "lastMode": int(getattr(self, "rgb_last_mode", 0) or 0),
                    "speed": mode[2], "hsv": [mode[3], mode[4], mode[5]],
                    "hue": mode[3], "sat": mode[4], "val": mode[5],
                    "protocol": info[0] | (info[1] << 8), "maxBrightness": info[2],
                    "leds": self._vialrgb_leds(),
                    "effects": _vialrgb_effects(getattr(kb, "rgb_supported_effects", None), effect),
                    "enumerated": True,
                }
                values["supported"] = [item["id"] for item in values["vialrgb"]["effects"]]
                values["maxBrightness"] = info[2]
                values["current"] = {"on": effect != 0, "mode": effect, "effect": effect,
                                     "speed": mode[2], "brightness": mode[5],
                                     "hsv": {"h": mode[3], "s": mode[4], "v": mode[5]}}
            elif "rgblight" in families:
                values["current"] = {key: values["rgblight"][key]
                                     for key in ("brightness", "effect", "speed", "hue", "sat")}
                values["current"]["on"] = values["rgblight"]["brightness"] > 0
                values["current"]["hsv"] = {"h": values["rgblight"]["hue"],
                                            "s": values["rgblight"]["sat"],
                                            "v": values["rgblight"]["brightness"]}
            else:
                values["current"] = dict(values["backlight"])
                values["current"]["on"] = values["backlight"]["brightness"] > 0
            return values

    def _lighting_bytes(self, value_id: int, count: int) -> bytes:
        reply = self._xfer(struct.pack(">BB", C.CMD_VIA_LIGHTING_GET_VALUE, value_id))
        if reply[0] == 0xFF:
            raise Refused(f"the firmware does not report lighting value 0x{value_id:02X}")
        return reply[2:2 + count]

    def _lighting_byte(self, value_id: int) -> int:
        return self._lighting_bytes(value_id, 1)[0]

    def _vialrgb_leds(self):
        """`0x43` is newer than the rest of VialRGB; a firmware that predates it says nothing."""

        try:
            return int.from_bytes(self._lighting_bytes(0x43, 2), "little") or None
        except Refused:
            return None

    def write_lighting(self, values) -> dict:
        """Set the fields the request names, read back, then persist with `0x09` when asked.

        Reading back is not ceremony: `0x07` has no reply the firmware writes, so a value the board
        clamped (or a family it does not have) would otherwise be reported as applied.
        """

        with self._lock:
            kb = self._require()
            if not isinstance(values, dict):
                raise Invalid("expected a lighting object")
            current = self.read_lighting()
            request = _lighting_request(values)
            family = request["family"] or current["families"][0]
            if family not in current["families"]:
                raise Invalid(f"this keyboard has no {family} lighting; it has "
                              f"{', '.join(current['families'])}")
            target, reports = self._apply_lighting(family, request, current[family])
            packets = reports
            saved = False
            if request["save"]:
                kb.save_rgb()  # 0x09: the firmware does not answer, so there is nothing to verify
                packets += 1
                saved = True
            after_all = self.read_lighting()
            after = after_all[family]
            rejected = [{"field": field, "wrote": wanted, "read": after.get(field),
                        "reason": "the keyboard did not keep this lighting value"}
                        for field, wanted in target.items() if after.get(field) != wanted]
            report = {"applied": reports, "skipped": 0, "packets": packets,
                      "persisted": saved, "saved": saved, "fields": sorted(target)}
            # The whole current state comes back, so a panel can redraw from one answer.
            if rejected:
                self.rejected = rejected
                return {**after_all, **report, "ok": False, "applied": 0, "rejected": rejected}
            self.rejected = []
            return {**after_all, **report, "ok": True, "rejected": []}

    def _apply_lighting(self, family: str, values: dict, current: dict):
        """Send the `0x07` reports `values` asks for; returns (expected field values, packets)."""

        kb = self._require()

        def byte(name, default):
            value = values.get(name)
            value = default if value is None else value
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFF:
                raise Invalid(f"{family} {name} is a byte, not {value!r}")
            return value

        packets = 0
        if family == "backlight":
            brightness = byte("brightness", current["brightness"])
            effect = byte("effect", current["effect"])
            if brightness != current["brightness"]:
                kb.set_qmk_backlight_brightness(brightness)
                packets += 1
            if effect != current["effect"]:
                kb.set_qmk_backlight_effect(effect)
                packets += 1
            return {"brightness": brightness, "effect": effect}, packets

        if family == "rgblight":
            brightness = byte("brightness", current["brightness"])
            effect = byte("effect", current["effect"])
            speed = byte("speed", current["speed"])
            hue = byte("hue", current["hue"])
            sat = byte("sat", current["sat"])
            if brightness != current["brightness"]:
                kb.set_qmk_rgblight_brightness(brightness)
                packets += 1
            if effect != current["effect"]:
                kb.set_qmk_rgblight_effect(effect)
                packets += 1
            if speed != current["speed"]:
                kb.set_qmk_rgblight_effect_speed(speed)
                packets += 1
            if (hue, sat) != (current["hue"], current["sat"]):
                kb.set_qmk_rgblight_color(hue, sat, brightness)
                packets += 1
            return {"brightness": brightness, "effect": effect, "speed": speed,
                    "hue": hue, "sat": sat}, packets

        mode = current["effect"]
        if values.get("effect") is not None:
            mode = _u16("effect", values["effect"])
        if values.get("on") is False:
            mode = 0
        elif values.get("on") is True and mode == 0:
            mode = int(current.get("lastMode") or 0)
            if mode == 0:
                raise Invalid("the keyboard is dark and no effect is remembered: pass an 'effect' id")
        speed = byte("speed", current["speed"])
        hue = byte("hue", current["hue"])
        sat = byte("sat", current["sat"])
        val = byte("val", current["val"])
        if mode != current["effect"]:
            kb.set_vialrgb_mode(mode)
            packets += 1
        if speed != current["speed"]:
            kb.set_vialrgb_speed(speed)
            packets += 1
        if [hue, sat, val] != list(current["hsv"]):
            kb.set_vialrgb_color(hue, sat, val)
            packets += 1
        if mode:
            self.rgb_last_mode = mode
        return ({"effect": mode, "on": mode != 0, "speed": speed,
                 "hue": hue, "sat": sat, "val": val}, packets)

    # ------------------------------------------------------------------ matrix

    def matrix_state(self) -> dict:
        """One frame: which cells are down right now. `Locked` when the keyboard is locked.

        A locked firmware drops the whole matrix reply, so a snapshot taken anyway would show a
        keyboard nobody is touching -- indistinguishable on the wire from a real empty matrix,
        which is why the lock is checked first instead of inferred from zeroes.
        """

        with self._lock:
            kb = self._require()
            # The capability first: a matrix that does not fit has no tester whatever the lock says.
            self._require_matrix()
            self._require_unlocked("reading the matrix")
            pressed = self._matrix_bits()
            return {"rows": int(kb.rows), "cols": int(kb.cols),
                    "pressed": [[row, col] for row, col in sorted(pressed)],
                    "count": len(pressed), "t": int(time.time() * 1000)}

    def matrix_edges(self, interval=None):
        """Press/release edges for an SSE stream: one dict per change, plus a heartbeat.

        `interval` is the poll period (the plan's 25-40 Hz band); a frame costs one report, so the
        real rate is `1 / (interval + one exchange)`. The generator *is* the loop: a caller that
        stops iterating because its client hung up leaves nothing running, which is why the stream
        lives in the request thread rather than a thread of its own. The heartbeat is what notices
        a client that went away while no key was moving -- a write to a closed socket is the only
        signal HTTP gives us.
        """

        with self._lock:
            self._require_matrix()
            self._require_unlocked("reading the matrix")
            previous = self._matrix_bits()
        interval = MATRIX_POLL_INTERVAL if interval is None else max(0.005, float(interval))
        seq = 0
        last_check = self._clock()
        while True:
            self._sleep(interval)
            beat = self._clock() - last_check >= MATRIX_HEARTBEAT
            with self._lock:
                if beat:
                    # A keyboard locked mid-stream answers an empty matrix from here on: a lie that
                    # looks exactly like "nobody is typing", so say what happened instead. Once a
                    # second is also as often as the extra 0xFE 0x05 exchange is worth paying for.
                    self._require_unlocked("reading the matrix")
                    last_check = self._clock()
                current = self._matrix_bits()
            now = int(time.time() * 1000)
            for row, col in sorted(current - previous):
                seq += 1
                yield {"event": "press", "row": row, "col": col, "t": now, "seq": seq,
                       "pressed": len(current)}
            for row, col in sorted(previous - current):
                seq += 1
                yield {"event": "release", "row": row, "col": col, "t": now, "seq": seq,
                       "pressed": len(current)}
            previous = current
            if beat:
                yield {"event": "ping", "t": now, "seq": seq, "pressed": len(current)}

    def _require_matrix(self) -> None:
        """The firmware drops the whole matrix reply when MATRIX_COLS/ROWS do not fit in one report
        (`via.c::id_switch_matrix_state`), so this is a capability, not a runtime failure."""

        kb = self._require()
        if int(kb.via_protocol) < 0 or (kb.cols // 8 + 1) * kb.rows > 28:
            raise Refused("this keyboard's matrix does not fit in one 32-byte report, so it has "
                          "no matrix tester")

    def _matrix_bits(self):
        """The pressed cells as a set of `(row, col)`. The lock is the caller's job."""

        kb = self._require()
        self._require_matrix()
        reply = self._xfer(struct.pack("BB", C.CMD_VIA_GET_KEYBOARD_VALUE, C.VIA_SWITCH_MATRIX_STATE))
        if reply[0] == 0xFF:
            raise Refused("this firmware does not report its switch matrix")
        width = max(1, (kb.cols + 7) // 8)
        pressed = set()
        for row in range(kb.rows):
            bits = int.from_bytes(reply[2 + row * width:2 + (row + 1) * width], "big")
            for col in range(kb.cols):
                if bits >> col & 1:
                    pressed.add((row, col))
        return pressed

    # ------------------------------------------------------------------ layer operations
    #
    # A layer index is not only a position in the keymap: it lives inside keycodes (TO/MO/DF/TG/
    # OSL/TT/LT/LM), inside a key override's layer mask, inside every encoder cell, inside the four
    # dynamic-entry tables and inside macro actions. So an operation computes the whole new state
    # from one old-to-new mapping and writes it through the verified paths: `_layer_state` reads,
    # `_commit_layer_state` writes or puts the previous state back.

    def duplicate_layer(self, src, dst) -> dict:
        """Copy a layer (keymap and encoders) over another. No index changes hands."""

        with self._lock:
            kb = self._require()
            src = _layer_index("src", src, kb)
            dst = _layer_index("dst", dst, kb)
            if src == dst:
                raise Invalid("duplicating a layer onto itself would write nothing")
            before = self._layer_state()
            after = _copy_layers(before, {dst: src})
            return self._commit_layer_state(before, after, list(range(int(kb.layers))))

    def clear_layer(self, index) -> dict:
        """Empty a layer: transparent everywhere, except layer 0, which becomes `KC_NO`.

        `KC_TRNS` on layer 0 would leave the key doing whatever the layer below does, and there is
        no layer below 0 -- the firmware would resolve it to nothing anyway -- so the base layer is
        cleared to "no key" and says so.
        """

        with self._lock:
            kb = self._require()
            index = _layer_index("layer", index, kb)
            before = self._layer_state()
            after = _copy_layers(before, {index: None}, KC_NO if index == 0 else KC_TRNS)
            return self._commit_layer_state(before, after, list(range(int(kb.layers))))

    def swap_layers(self, first, second) -> dict:
        """Exchange two layers and rewrite every reference so each still means its own layer."""

        with self._lock:
            kb = self._require()
            first = _layer_index("a", first, kb)
            second = _layer_index("b", second, kb)
            if first == second:
                raise Invalid("swapping a layer with itself would write nothing")
            return self._reorder_layers(swap_order(int(kb.layers), first, second))

    def move_layer(self, from_index, to_index) -> dict:
        """Take a layer out and put it back at another index, rewriting every reference."""

        with self._lock:
            kb = self._require()
            from_index = _layer_index("from", from_index, kb)
            to_index = _layer_index("to", to_index, kb)
            if from_index == to_index:
                raise Invalid("moving a layer onto its own index would write nothing")
            return self._reorder_layers(move_order(int(kb.layers), from_index, to_index))

    def _reorder_layers(self, order) -> dict:
        before = self._layer_state()
        counts = {}
        after = _rewrite_layers(before, order, self._macro_rewrite(counts), counts)
        return self._commit_layer_state(before, after, list(order), counts)

    def _layer_state(self) -> dict:
        """Everything a layer index lives in, as the keyboard has it now.

        The macro buffer comes from the vendored `Keyboard`'s copy: it was read at `reload()` and is
        only ever written through this session, so re-reading 2 kB (84 reports) on every layer move
        would buy nothing. The keymap, the encoders and the dynamic tables are read fresh -- those
        are the bytes another app could plausibly have moved.
        """

        with self._lock:
            kb = self._require()
            dynamic = {kind: [self._read_dynamic(kind, index)
                              for index in range(_dynamic_count(kb, kind))]
                       for kind in DYNAMIC_LAYOUTS}
            return {
                "keymap": self._read_keymap(),
                "encoder_map": [[list(pair) for pair in layer] for layer in self._read_encoders()],
                "dynamic": dynamic,
                "macros": bytes(getattr(kb, "macro", b"") or b""),
                "macro_count": int(getattr(kb, "macro_count", 0) or 0),
            }

    def _macro_rewrite(self, counts):
        """The macro half of the rewrite pass, as a decoder over this session's `Keyboard`."""

        kb = self._require()

        def rewrite(buffer, mapping):
            if not buffer or not mapping:
                return buffer
            count = int(getattr(kb, "macro_count", 0) or 0)
            try:
                macros = kb.macros_deserialize(buffer)
            except (RuntimeError, KeyError, TypeError, ValueError) as exc:
                raise Refused(f"this keyboard's macros cannot be read back for rewriting: {exc}") from None
            changed = False
            for macro in macros:
                for action in macro:
                    sequence = getattr(action, "sequence", None)
                    if not sequence:
                        continue
                    moved = []
                    for item in sequence:
                        code = int(Keycode.deserialize(item))
                        mapped = rewrite_keycode(code, mapping)
                        if mapped != code:
                            counts["macros"] = counts.get("macros", 0) + 1
                            changed = True
                        moved.append(Keycode.serialize(mapped))
                    action.sequence = moved
            if not changed:
                return buffer
            return bytes(kb.macros_serialize(macros[:count] if count else macros))

        return rewrite

    def _commit_layer_state(self, before, after, order, counts=None) -> dict:
        """Write `after` over `before`, or put `before` back and say why.

        Everything is checked before the first write: reboot keycodes need an unlock, and so do the
        macros (the firmware drops `0x0F` while locked). A device failure after that point -- a
        refused entry, a read-back that disagrees -- rolls the whole operation back through the same
        verified path and drops the journal entries it produced, so the keymap is never left
        half-moved and undo never offers a change that is not there.
        """

        with self._lock:
            kb = self._require()
            touched = {after["keymap"][layer][row][col]
                       for layer, rows in enumerate(after["keymap"])
                       for row, cells in enumerate(rows)
                       for col, code in enumerate(cells)
                       if code != before["keymap"][layer][row][col]}
            touched |= {pair[direction]
                        for layer, pairs in enumerate(after["encoder_map"])
                        for index, pair in enumerate(pairs)
                        for direction in (0, 1)
                        if pair[direction] != before["encoder_map"][layer][index][direction]}
            if touched & self.reset_keycodes:
                self._require_unlocked("moving a layer that holds a bootloader/reset keycode")
            if after["macros"] != before["macros"]:
                self._require_unlocked("moving a layer that macros refer to")

            mark = len(self.journal)
            try:
                result = self._write_layer_state(before, after)
            except SessionError as exc:
                self._rollback(after, before, mark)
                raise Refused(f"{exc}; the layer operation was undone, the keyboard is unchanged") from None
            if not result["ok"]:
                rejected = result["rejected"]
                self._rollback(after, before, mark)
                raise Refused(f"the keyboard did not keep the new layer order "
                              f"({len(rejected)} cells); the previous keymap was written back",
                              detail=json.dumps(rejected[:16]))
            self.rejected = []
            return {
                "ok": True,
                "applied": result["applied"],
                "skipped": result["skipped"],
                "rejected": [],
                "packets": result["packets"],
                "order": list(order),
                "layers": int(kb.layers),
                "remapped": {**empty_counts(), **(counts or {})},
                "keymap": [[list(row) for row in layer] for layer in self.keymap],
                "encoder_map": [[list(pair) for pair in layer] for layer in self.encoder_map],
                "dirty": self.dirty(),
            }

    def _rollback(self, written, wanted, mark: int) -> None:
        """Put `wanted` back over what `written` left behind, and forget the journal entries."""

        try:
            self._write_layer_state(written, wanted, journal=False)
        except Exception:  # noqa: BLE001 -- the device is the problem; the caller reports it
            pass
        finally:
            del self.journal[mark:]
            self.rejected = []

    def _write_layer_state(self, src, dst, journal=True) -> dict:
        """Write every cell, encoder, dynamic entry and macro that differs between `src` and `dst`."""

        with self._lock:
            kb = self._require()
            result = {"ok": True, "applied": 0, "skipped": 0, "packets": 0, "rejected": []}

            cells = [(layer, row, col, dst["keymap"][layer][row][col])
                     for layer, rows in enumerate(dst["keymap"])
                     for row, values in enumerate(rows)
                     for col, code in enumerate(values)
                     if code != src["keymap"][layer][row][col]]
            if cells:
                written = self._apply(cells, journal=journal)
                result["applied"] += written["applied"]
                result["skipped"] += written["skipped"]
                result["packets"] += written["packets"]
                result["rejected"] += written["rejected"]
                result["ok"] = result["ok"] and written["ok"]

            for layer, pairs in enumerate(dst["encoder_map"]):
                for index, pair in enumerate(pairs):
                    for direction in (0, 1):
                        if src["encoder_map"][layer][index][direction] == pair[direction]:
                            continue
                        written = self.set_encoder(layer, index, direction, pair[direction])
                        result["applied"] += written["applied"]
                        result["skipped"] += written["skipped"]
                        result["packets"] += written["packets"]
                        result["rejected"] += written["rejected"]
                        result["ok"] = result["ok"] and written["ok"]

            for kind, entries in dst["dynamic"].items():
                for index, packet in enumerate(entries):
                    if src["dynamic"].get(kind, [None] * len(entries))[index] == packet:
                        continue
                    written = self._write_dynamic(kind, index, packet)
                    result["applied"] += 1
                    result["packets"] += written["packets"]
                    result["rejected"] += written["rejected"]
                    result["ok"] = result["ok"] and written["ok"]

            if dst["macros"] != src["macros"] and dst["macros"]:
                payload = dst["macros"]
                size = int(getattr(kb, "macro_memory", 0) or 0)
                if len(payload) > size:
                    raise Refused(f"the rewritten macros need {len(payload)} bytes and the keyboard "
                                  f"has {size}")
                result["packets"] += self._write_macro_buffer(payload)
                result["packets"] += 1
                read = self._read_macro_buffer()
                if read != bytes(payload).ljust(size, b"\x00"):
                    result["ok"] = False
                    result["rejected"] += [{"kind": "macros",
                                            "reason": "the keyboard did not keep the rewritten macros"}]
                else:
                    kb.macro = _macro_normalise(read, int(getattr(kb, "macro_count", 0) or 0))
                    result["applied"] += 1
            return result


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


# --------------------------------------------------------------------------------------------
# macros: wire buffer <-> the .vil tag form
#
# The vendored `Action` objects are the codec (a 16-bit keycode needs the extended opcodes, a delay
# needs two bytes of 1-based arithmetic); what they do not have is a JSON face. Vial stores macro
# actions as `{"tap": "KC_A"}`, `{"text": "hi"}`, `{"delay": 10}`, so these three turn that into
# objects and back, and the `.vil` list form (`["tap", "KC_A"]`, which `restore_macros` reads) is
# accepted on the way in because a file copied out of Vial's own dialog uses it.

_ACTION_TAGS = {"tap": ActionTap, "down": ActionDown, "up": ActionUp}
MACRO_TAGS = ("text", "tap", "down", "up", "delay")


def _action_tag(action) -> dict:
    """One vendored action in the `.vil` tag form, plus the same action spelled for a renderer.

    `{"tap": "KC_A"}` is what Vial's `.vil` holds and what this API accepts back. `kind` and
    `keys` (a keycode as `{"id", "code"}`) are derived from it -- the words a panel switches on --
    so the two spellings of one action can never disagree.
    """

    if isinstance(action, ActionText):
        return {"text": action.text, "kind": "text"}
    if isinstance(action, ActionDelay):
        return {"delay": int(action.delay), "kind": "delay"}
    sequence = list(getattr(action, "sequence", None) or [])
    value = sequence[0] if len(sequence) == 1 else sequence
    keys = [{"id": key, "code": _keycode_code(key)} for key in sequence]
    return {action.tag: value, "kind": action.tag, "keys": keys}


def _keycode_code(item) -> int | None:
    """A keycode id as the number on the wire, or None when Vial's table cannot name it back."""

    try:
        return int(Keycode.deserialize(item))
    except (RuntimeError, KeyError, TypeError, ValueError):
        return None


def _macro_slot_report(actions, slots, size, used) -> list:
    """One row per slot: its actions, the bytes it occupies, and how big it could still grow."""

    return [{"index": index, "actions": actions[index] if index < len(actions) else [],
             "used": len(slot), "free": max(0, size - used + len(slot))}
            for index, slot in enumerate(slots)]


def _action_parts(item):
    """A macro action in any spelling -> `(tag, value)`.

    Three spellings are the same action: `{"tap": "KC_A"}` and `["tap", "KC_A"]` are Vial's, and
    `{"kind": "tap", "keys": [...]}` is how a panel holds it in memory. The extra `kind`/`keys` a
    read returns are ignored on the way back in, so a payload can round-trip unchanged.
    """

    if isinstance(item, dict):
        found = [tag for tag in MACRO_TAGS if tag in item]
        if len(found) > 1:
            raise Invalid(f"{item!r} names more than one macro action ({', '.join(found)})")
        tag = found[0] if found else item.get("kind")
        if tag not in MACRO_TAGS:
            raise Invalid(f"{item!r} is not a macro action: expected one of "
                          f"{', '.join('{'+name+'}' for name in MACRO_TAGS)}")
        if found:
            value = item[tag]
            if tag in _ACTION_TAGS and value in (None, []) and isinstance(item.get("keys"), list):
                value = item["keys"]
        elif tag == "text":
            value = item.get("text")
        elif tag == "delay":
            value = item.get("delay")
        else:
            value = item.get("keys")
        return tag, value
    if isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
        rest = list(item[1:])
        return item[0], (rest[0] if len(rest) == 1 else rest)
    raise Invalid(f"{item!r} is not a macro action: expected one of "
                  f"{', '.join('{'+tag+'}' for tag in MACRO_TAGS)}")


def _macro_shape(kb):
    """(slots, bytes). A keyboard without macros says so instead of reporting an empty buffer."""

    count = int(getattr(kb, "macro_count", 0) or 0)
    size = int(getattr(kb, "macro_memory", 0) or 0)
    if count <= 0 or size <= 0:
        raise Refused("this keyboard reports no macro slots")
    return count, size


def _macro_slots(buffer, count) -> list:
    """The buffer cut into `count` slots on NUL, the way `dynamic_keymap_macro_send` counts them."""

    slots = bytes(buffer).split(b"\x00")
    slots += [b""] * (count - len(slots))
    return slots[:count]


def _macro_used(buffer) -> int:
    """Bytes up to and including the last non-zero one: what the buffer actually holds."""

    data = bytes(buffer)
    for index in range(len(data) - 1, -1, -1):
        if data[index]:
            return index + 1
    return 0


def _macro_normalise(buffer, count) -> bytes:
    """What upstream's `reload_macros_late` leaves in `Keyboard.macro`: `count` NUL-joined slots."""

    return b"\x00".join(_macro_slots(buffer, count)) + b"\x00"


def _dynamic_count(kb, kind: str) -> int:
    return {"tap_dance": int(getattr(kb, "tap_dance_count", 0) or 0),
            "combo": int(getattr(kb, "combo_count", 0) or 0),
            "key_override": int(getattr(kb, "key_override_count", 0) or 0),
            "alt_repeat": int(getattr(kb, "alt_repeat_key_count", 0) or 0)}[kind]


# --------------------------------------------------------------------------------------------
# layer operations: the pure half
#
# `_rewrite_layers` is the single pass the plan asks for. It takes the state as read, the new order
# of old layer indices, and a macro rewriter (macros need the vendored codec, so the session passes
# one in); it returns the state to write. Nothing here touches a device, which is what makes it
# testable over every keycode form rather than over whatever a simulator happens to hold.

def _layer_index(name: str, value, kb) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Invalid(f"{name} {value!r} is not a layer index")
    if not 0 <= value < int(kb.layers):
        raise Invalid(f"{name} {value} is outside 0..{int(kb.layers) - 1}")
    return value


def _u16(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        raise Invalid(f"{name} is not a u16: {value!r}")
    return value


def _empty_state(state) -> dict:
    return {"keymap": [[list(row) for row in layer] for layer in state["keymap"]],
            "encoder_map": [[list(pair) for pair in layer] for layer in state["encoder_map"]],
            "dynamic": {kind: list(entries) for kind, entries in state["dynamic"].items()},
            "macros": state["macros"],
            "macro_count": state.get("macro_count", 0)}


def _copy_layers(state, sources, empty=KC_TRNS) -> dict:
    """`state` with some layer bodies replaced: `sources[dst] = src`, or None for "empty it".

    Copying a layer is the one operation that does not move an index, so nothing is rewritten --
    the copied keycodes mean the same layers they meant on the layer they came from.
    """

    out = _empty_state(state)
    for dst, src in sources.items():
        if src is None:
            out["keymap"][dst] = [[empty] * len(row) for row in out["keymap"][dst]]
            out["encoder_map"][dst] = [[empty, empty] for _pair in out["encoder_map"][dst]]
        else:
            out["keymap"][dst] = [list(row) for row in state["keymap"][src]]
            out["encoder_map"][dst] = [list(pair) for pair in state["encoder_map"][src]]
    return out


def _rewrite_entry(kind: str, packet: bytes, mapping: dict, counts: dict) -> bytes:
    """One dynamic entry with its keycodes -- and a key override's layer mask -- rewritten."""

    _size, offsets, mask_offset = DYNAMIC_LAYOUTS[kind]
    data = bytearray(packet)
    for offset in offsets:
        code = int.from_bytes(data[offset:offset + 2], "little")
        mapped = rewrite_keycode(code, mapping)
        if mapped != code:
            data[offset:offset + 2] = mapped.to_bytes(2, "little")
            counts[kind] += 1
    if mask_offset is not None:
        mask = int.from_bytes(data[mask_offset:mask_offset + 2], "little")
        mapped = rewrite_layer_mask(mask, mapping)
        if mapped != mask:
            data[mask_offset:mask_offset + 2] = mapped.to_bytes(2, "little")
            counts["keyOverrideLayers"] += 1
    return bytes(data)


REMAP_COUNTERS = ("keymap", "encoderMap", "keyOverrideLayers", "macros", *DYNAMIC_LAYOUTS)


def empty_counts() -> dict:
    """One counter per table the pass can rewrite; the API always answers with all of them."""

    return {name: 0 for name in REMAP_COUNTERS}


def _rewrite_layers(state, order, rewrite_macros, counts) -> dict:
    """The whole new state for a layer `order`: bodies permuted, every reference following them."""

    mapping = layer_mapping(order)
    for name in REMAP_COUNTERS:
        counts.setdefault(name, 0)

    keymap = []
    for layer in state["keymap"]:
        rows = []
        for row in layer:
            cells = []
            for code in row:
                mapped = rewrite_keycode(code, mapping)
                if mapped != code:
                    counts["keymap"] += 1
                cells.append(mapped)
            rows.append(cells)
        keymap.append(rows)

    encoder_map = []
    for layer in state["encoder_map"]:
        pairs = []
        for pair in layer:
            entry = []
            for code in pair:
                mapped = rewrite_keycode(code, mapping)
                if mapped != code:
                    counts["encoderMap"] += 1
                entry.append(mapped)
            pairs.append(entry)
        encoder_map.append(pairs)

    out = _empty_state(state)
    out["keymap"] = [keymap[old] for old in order]
    out["encoder_map"] = [encoder_map[old] for old in order]
    out["dynamic"] = {kind: [_rewrite_entry(kind, packet, mapping, counts) for packet in entries]
                      for kind, entries in state["dynamic"].items()}
    out["macros"] = rewrite_macros(state["macros"], mapping)
    return out


# --------------------------------------------------------------------------------------------
# lighting: names for the ids the protocol only numbers

def _lighting_families(kb) -> list:
    """What `definition["lighting"]` says this board has. Not asked from the firmware: a family
    the build does not include cannot answer, and asking would be an error on a healthy board."""

    families = []
    if getattr(kb, "lighting_qmk_backlight", False):
        families.append("backlight")
    if getattr(kb, "lighting_qmk_rgblight", False):
        families.append("rgblight")
    if getattr(kb, "lighting_vialrgb", False):
        families.append("vialrgb")
    return families


def _vialrgb_effects(supported, current) -> list:
    """The effect ids this firmware reports, with names. An id newer than our table keeps its
    number instead of being hidden: a name is a convenience, the number is the protocol."""

    names = dict(VIALRGB_EFFECTS)
    ids = {int(effect) for effect in (supported or ())}
    if not ids:
        ids = {0}
    ids.add(int(current))
    return [{"id": effect, "name": names.get(effect, f"Effect {effect}")} for effect in sorted(ids)]


def _primary_family(families) -> str:
    """The one family a panel that shows a single kind should open."""

    for name in ("vialrgb", "rgblight", "backlight"):
        if name in families:
            return name
    return ""


def _served_effects(families) -> list:
    """Every effect id we can put a name to, for the family a panel will show.

    Names only: for VialRGB the firmware reports which ids it actually has (`supported`), and for
    the two QMK families there is no query, so this list is a naming table the panel can intersect
    with what `current` says.
    """

    primary = _primary_family(families)
    if primary == "vialrgb":
        return [{"id": effect, "name": name} for effect, name in VIALRGB_EFFECTS]
    if primary == "rgblight":
        return _rgblight_effects()
    if primary == "backlight":
        return [{"id": effect, "name": name} for effect, name in QMK_BACKLIGHT_EFFECTS]
    return []


def _lighting_request(values) -> dict:
    """A lighting request in either of the two spellings this studio accepts -> one flat dict.

    Flat, as `CONTRACTS.md` documents it: `{"family": "vialrgb", "effect": 5, "save": true}`. What
    the Lighting panel sends: `{"kind": "vialrgb", "fields": {"effect": 5}, "hsv": {"h": 10, "s":
    20, "v": 30}, "mode": 5, "persist": true}`. A field the request does not name stays None, which
    is what tells `_apply_lighting` not to send a report for it.
    """

    fields = values.get("fields") if isinstance(values.get("fields"), dict) else {}
    hsv = values.get("hsv")
    if isinstance(hsv, dict):
        hsv = (hsv.get("h"), hsv.get("s"), hsv.get("v"))
    elif isinstance(hsv, (list, tuple)) and len(hsv) == 3:
        hsv = tuple(hsv)
    else:
        hsv = (None, None, None)

    def first(*candidates):
        for candidate in candidates:
            if candidate is not None:
                return candidate
        return None

    return {
        "family": str(values.get("family") or values.get("kind") or ""),
        "effect": first(values.get("effect"), values.get("mode"), fields.get("effect")),
        "speed": first(values.get("speed"), fields.get("speed")),
        "brightness": first(values.get("brightness"), fields.get("brightness")),
        "hue": first(values.get("hue"), hsv[0]),
        "sat": first(values.get("sat"), hsv[1]),
        "val": first(values.get("val"), hsv[2]),
        "on": values.get("on") if isinstance(values.get("on"), bool) else None,
        "save": bool(values.get("save") or values.get("persist")),
    }


def _rgblight_effects() -> list:
    """QMK's rgblight mode names. A naming table, not a capability claim: `qmk_rgblight` has no
    command that reports which modes a build was compiled with."""

    effects = [{"id": 0, "name": "Off"}]
    for base, name, variants in QMK_RGBLIGHT_MODES:
        for step in range(variants):
            effects.append({"id": base + step,
                            "name": name if variants == 1 else f"{name} {step + 1}"})
    return effects
