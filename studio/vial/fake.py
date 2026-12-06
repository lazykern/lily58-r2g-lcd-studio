"""The firmware side of the VIA and Vial protocols, byte for byte, without a keyboard.

Everything above the socket is tested against this, so it has to be wrong in the same places
the firmware is, not merely "reasonable". The sources are vial-qmk's `quantum/via.c`,
`quantum/vial.c`, `quantum/qmk_settings.c`, `quantum/vialrgb.c` and
`quantum/nvm/eeprom/nvm_dynamic_keymap.c`; each quirk below names the function it copies.

Things a host actually notices, all of them modelled here:

* a VIA command nobody handles sets `reply[0] = 0xFF`, a Vial sub-command nobody handles
  changes nothing at all (so `reply[0]` stays `0xFE`): that untouched `0xFE` is the only
  "not supported" signal Vial has;
* the reply is the request buffer, mutated in place -- every byte the firmware does not write
  comes back exactly as it was sent;
* `0x12`/`0x0E`/`0x0F` with a size above 28 do nothing, and a keymap buffer write whose
  offset is past the end is dropped;
* macros cannot be written while locked (silently: the reply still looks successful), and the
  last byte of the macro buffer is a validity flag -- non-zero means an interrupted write, so
  playback does nothing;
* the matrix read (`0x02 0x03`) returns no matrix bytes at all while locked, and its packing
  is dropped entirely when `(cols // 8 + 1) * rows` does not fit in 28 bytes;
* `QK_BOOT` is rewritten to 0 by the encoder set, the four tap-dance fields, the combo output,
  the key-override replacement and both alt-repeat keycodes -- but not by `0x05`
  (`dynamic_keymap_set_keycode` has no firewall; this asymmetry is real and known);
* unlock needs `FE 06` and then 50 polls of `FE 07` on which the reported keys are held and
  more than 100 ms elapsed since the previous accepted poll; one poll without them resets the
  counter, and while it is in progress only `FE 00/01/02/05/06/07` are answered;
* settings replies are not zero-padded, a query returns the little-endian ids above the cursor
  followed by `0xFFFF`, and every set reaches EEPROM immediately;
* the definition is LZMA, served in 32-byte pages, and the last page only overwrites as many
  bytes as it has.

Values that the firmware fixes but this file has to pick (the factory keymap, the synthetic
vial.json) are marked as ours where they appear.

`send` takes `(dev, packet, retries)` like `util_base.hid_send`, so a test installs it with
`util_base.set_transport(fake.send)` and the vendored `Keyboard` drives it unmodified.

SPDX-License-Identifier: GPL-2.0-or-later
"""

import json
import lzma
import struct
import time

from .upstream.protocol import constants as C

MSG_LEN = 32

QK_BOOT = 0x7C00
KC_NO = 0x0000
KC_TRNS = 0x0001

VIA_PROTOCOL_VERSION = 9
VIAL_PROTOCOL_VERSION = 6

VIAL_UNLOCK_COUNTER_MAX = 50
VIAL_UNLOCK_INTERVAL_MS = 100

VIALRGB_PROTOCOL_VERSION = 1

# id_uptime / id_layout_options / id_switch_matrix_state, from `enum via_keyboard_value_id`
VIA_UPTIME = 0x01
VIA_LAYOUT_OPTIONS = 0x02
VIA_SWITCH_MATRIX_STATE = 0x03

# Vial's permission whitelist while an unlock is in progress (`vial_handle_cmd` callers).
UNLOCK_IN_PROGRESS_ALLOWED = (C.CMD_VIAL_GET_KEYBOARD_ID, C.CMD_VIAL_GET_SIZE, C.CMD_VIAL_GET_DEFINITION,
                              C.CMD_VIAL_GET_UNLOCK_STATUS, C.CMD_VIAL_UNLOCK_START, C.CMD_VIAL_UNLOCK_POLL)

# (get op, set op, bytes on the wire, little-endian u16 offsets the QK_BOOT firewall rewrites);
# sizes are the _Static_asserts in quantum/vial.h and the field order of each struct.
ENTRY_LAYOUTS = {
    "tap_dance": (C.DYNAMIC_VIAL_TAP_DANCE_GET, C.DYNAMIC_VIAL_TAP_DANCE_SET, 10, (0, 2, 4, 6)),
    "combo": (C.DYNAMIC_VIAL_COMBO_GET, C.DYNAMIC_VIAL_COMBO_SET, 10, (8,)),
    "key_override": (C.DYNAMIC_VIAL_KEY_OVERRIDE_GET, C.DYNAMIC_VIAL_KEY_OVERRIDE_SET, 10, (2,)),
    "alt_repeat": (C.DYNAMIC_VIAL_ALT_REPEAT_KEY_GET, C.DYNAMIC_VIAL_ALT_REPEAT_KEY_SET, 6, (0, 2)),
}

# qsid -> (field width in bytes, bit within the field or None, what qmk_settings_reset() writes).
# The qsids and widths are the `protos` table in quantum/qmk_settings.c; the defaults are the
# QMK config defaults it resets to (TAPPING_TERM 200, COMBO_TERM 50, mousekey values from
# quantum/mousekey.h, ...). qmk_settings.json still lists qsid 8 (the pre-`tapping_v2`
# permissive hold), which this firmware does not have, so the query never reports it.
SETTINGS = {
    1: (1, None, 0),      # grave_esc_override
    2: (2, None, 50),     # combo_term
    3: (1, None, 0),      # auto_shift
    4: (2, None, 175),    # auto_shift_timeout, uint16_t in qmk_settings.h
    5: (1, None, 5),      # osk_tap_toggle
    6: (2, None, 5000),   # osk_timeout
    7: (2, None, 200),    # tapping_term
    9: (2, None, 10),     # mousekey_delay
    10: (2, None, 20),    # mousekey_interval
    11: (2, None, 8),     # mousekey_move_delta
    12: (2, None, 10),    # mousekey_max_speed
    13: (2, None, 30),    # mousekey_time_to_max
    14: (2, None, 10),    # mousekey_wheel_delay
    15: (2, None, 80),    # mousekey_wheel_interval
    16: (2, None, 8),     # mousekey_wheel_max_speed
    17: (2, None, 40),    # mousekey_wheel_time_to_max
    18: (2, None, 10),    # tap_code_delay
    19: (2, None, 80),    # tap_hold_caps_delay
    20: (1, None, 5),     # tapping_toggle
    21: (4, None, 0),     # magic: keymap_config flags
    22: (1, 0, 0),        # tapping_v2 bit 0: permissive hold
    23: (1, 1, 0),        # tapping_v2 bit 1: hold on other key press
    24: (1, 2, 0),        # tapping_v2 bit 2: retro tapping
    25: (2, None, 200),   # quick_tap_term
    26: (1, 3, 0),        # tapping_v2 bit 3: chordal hold
    27: (2, None, 0),     # flow_tap_term
}

# A plausible set for an RGB Matrix board; VialRGB ids are the enum order in
# quantum/vialrgb_effects.inc and are never renumbered upstream.
DEFAULT_EFFECTS = (0, 1, 2, 4, 5, 6, 13, 14, 15, 19, 20)


def _kle_encoder_key(index, direction):
    # vial.json puts the encoder index and direction in label 0 and the marker "e" in label 4;
    # KLE's label order is body-order (align 4), which maps the 10th line onto position 4.
    return f"{index},{direction}" + "\n" * 9 + "e"


class FakeKeyboard:
    """One half of a Vial keyboard, at the raw HID layer."""

    def __init__(self, uid=b"\x61\xa3\x70\xea\xd8\xf2\x6f\x5b", rows=10, cols=6, encoders=2, layers=4,
                 tap_dance=32, combos=32, key_overrides=32, alt_repeat=32,
                 macro_count=16, macro_size=2351, lighting="vialrgb", features=(),
                 unlock_keys=((0, 0), (1, 0)), keymap_buffer_firewall=True,
                 clock=time.monotonic, definition=None):
        self.uid = bytes(uid)
        self.rows, self.cols, self.encoders, self.layers = rows, cols, encoders, layers
        self.tap_dance_count, self.combo_count = tap_dance, combos
        self.key_override_count, self.alt_repeat_count = key_overrides, alt_repeat
        self.macro_count, self.macro_size = macro_count, macro_size
        self.lighting = lighting
        self.features = tuple(features)
        self.unlock_keys = tuple(unlock_keys)
        # Older firmwares wrote `0x13` without the firewall; the current one does not.
        self.keymap_buffer_firewall = keymap_buffer_firewall
        self._clock = clock

        self.via_protocol = VIA_PROTOCOL_VERSION
        self.vial_protocol = VIAL_PROTOCOL_VERSION

        # Inspection surface.
        self.packets = []
        self.matrix = {}
        self.unlocked = False
        self.unlock_in_progress = False
        self.unlock_counter = 0
        self._unlock_timer = 0.0
        self.bootloader_jumps = 0
        self.eeprom_resets = 0
        self.lighting_saves = 0
        self.saved_rgb = None
        self.led_count = rows * cols

        # VialRGB state; the values are the board's power-on defaults (_vialrgb_set_mode in
        # keyboard_comm writes exactly this shape).
        self.rgb_on = True
        self.rgb_mode = 2
        self.rgb_speed = 128
        self.rgb_hsv = (0, 255, 200)
        self.rgb_maximum_brightness = 255
        self.supported_effects = list(DEFAULT_EFFECTS)

        raw = definition if definition is not None else self._synthetic_definition()
        if not isinstance(raw, (bytes, bytearray)):
            raw = json.dumps(raw).encode()
        self.definition = lzma.compress(bytes(raw))

        self.reset_factory()

    # ------------------------------------------------------------------ inspection surface

    @property
    def keymap(self):
        """`keymap[layer][row][col]`, the u16 the firmware stores (big-endian on the wire)."""
        return [[[self._read_keycode(layer, row, col) for col in range(self.cols)]
                 for row in range(self.rows)] for layer in range(self.layers)]

    @property
    def keymap_bytes(self):
        return bytes(self._keymap)

    @property
    def encoder_map(self):
        """`encoder_map[layer][index] = (clockwise, counter_clockwise)`."""
        return [[(self._read_encoder(layer, index, 0), self._read_encoder(layer, index, 1))
                 for index in range(self.encoders)] for layer in range(self.layers)]

    @property
    def macros(self):
        return bytes(self._macros)

    @property
    def settings(self):
        return dict(self._settings)

    @property
    def tap_dance_entries(self):
        return [bytes(entry) for entry in self._entries["tap_dance"]]

    @property
    def combo_entries(self):
        return [bytes(entry) for entry in self._entries["combo"]]

    @property
    def key_override_entries(self):
        return [bytes(entry) for entry in self._entries["key_override"]]

    @property
    def alt_repeat_entries(self):
        return [bytes(entry) for entry in self._entries["alt_repeat"]]

    @property
    def layout_options(self):
        return self._layout_options

    def press(self, row, col):
        self.matrix[(row, col)] = True

    def release(self, row, col):
        self.matrix[(row, col)] = False

    def reset_factory(self):
        """What `eeconfig_init_via()` + `dynamic_keymap_reset()` + `qmk_settings_reset()` leave.

        The factory keymap is ours (a real keyboard's comes from its flash keymap): row-major
        A, B, C ... on layer 0 and transparent everywhere else, so a test can tell "unchanged"
        from "wiped" without depending on a keymap definition.
        """

        self._keymap = bytearray(self.layers * self.rows * self.cols * 2)
        for layer in range(self.layers):
            for row in range(self.rows):
                for col in range(self.cols):
                    self._write_keycode(layer, row, col, 0x04 + row * self.cols + col if layer == 0 else KC_TRNS)

        self._encoders = bytearray(self.layers * self.encoders * 4)
        for layer in range(self.layers):
            for index in range(self.encoders):
                self._write_encoder(layer, index, 0, 0x0080)  # KC_AUDIO_MUTE
                self._write_encoder(layer, index, 1, 0x0081)  # KC_AUDIO_VOL_UP

        self._layout_options = 0
        self._macros = bytearray(self.macro_size)

        self._settings = {qsid: default for qsid, (_, _, default) in SETTINGS.items()}

        self._entries = {
            "tap_dance": [bytearray(struct.pack("<HHHHH", KC_NO, KC_NO, KC_NO, KC_NO, 200))
                          for _ in range(self.tap_dance_count)],
            "combo": [bytearray(10) for _ in range(self.combo_count)],
            "key_override": [bytearray(struct.pack("<HHHBBBB", KC_NO, KC_NO, 0xFFFF, 0, 0, 0, 0x07))
                             for _ in range(self.key_override_count)],
            "alt_repeat": [bytearray(6) for _ in range(self.alt_repeat_count)],
        }

    # ------------------------------------------------------------------ macro playback

    def macro_send(self, index):
        """The bytes a `QK_MACRO` key would replay, or None when the firmware refuses.

        The last byte of the buffer is the validity flag documented in dynamic_keymap.h: a
        non-zero value means an interrupted write, and `dynamic_keymap_macro_send` then does
        nothing at all, whatever the index.
        """

        if index >= self.macro_count or self._macros[self.macro_size - 1] != 0:
            return None
        offset, remaining = 0, index
        while remaining > 0:
            if offset >= self.macro_size:
                return None
            if self._macros[offset] == 0:
                remaining -= 1
            offset += 1
        end = offset
        while end < self.macro_size and self._macros[end] != 0:
            end += 1
        return bytes(self._macros[offset:end])

    # ------------------------------------------------------------------ the wire

    def send(self, dev, packet: bytes, retries: int = 1) -> bytes:
        """`util_base.hid_send`'s shape: pad, answer by mutating the request, always 32 bytes."""

        frame = bytes(packet).ljust(MSG_LEN, b"\x00")
        self.packets.append(frame)
        reply = bytearray(frame)
        self._raw_hid_receive(reply)
        return bytes(reply)

    def _raw_hid_receive(self, msg):
        """`raw_hid_receive()` in quantum/via.c: route, then echo the buffer back."""

        if self.unlock_in_progress and not (msg[0] == C.CMD_VIA_VIAL_PREFIX
                                            and msg[1] in UNLOCK_IN_PROGRESS_ALLOWED):
            return  # `goto skip`: not even the unhandled marker is written

        cmd = msg[0]
        if cmd == C.CMD_VIA_GET_PROTOCOL_VERSION:
            msg[1], msg[2] = VIA_PROTOCOL_VERSION >> 8, VIA_PROTOCOL_VERSION & 0xFF
        elif cmd == C.CMD_VIA_GET_KEYBOARD_VALUE:
            self._get_keyboard_value(msg)
        elif cmd == C.CMD_VIA_SET_KEYBOARD_VALUE:
            self._set_keyboard_value(msg)
        elif cmd == C.CMD_VIA_GET_KEYCODE:
            keycode = self._read_keycode(msg[1], msg[2], msg[3])
            msg[4], msg[5] = keycode >> 8, keycode & 0xFF
        elif cmd == C.CMD_VIA_SET_KEYCODE:
            self._write_keycode(msg[1], msg[2], msg[3], (msg[4] << 8) | msg[5])
        elif cmd == C.CMD_VIA_LIGHTING_GET_VALUE:
            self._lighting_get(msg)
        elif cmd == C.CMD_VIA_LIGHTING_SET_VALUE:
            self._lighting_set(msg)
        elif cmd == C.CMD_VIA_LIGHTING_SAVE:
            self._lighting_save(msg)
        elif cmd == 0x0A:  # id_eeprom_reset, behind VIA_EEPROM_ALLOW_RESET
            self.eeprom_resets += 1
            self.reset_factory()
        elif cmd == 0x0B:  # id_bootloader_jump, only in secure builds
            if not self.unlocked:
                return  # `goto skip`
            self.bootloader_jumps += 1
        elif cmd == C.CMD_VIA_MACRO_GET_COUNT:
            msg[1] = self.macro_count
        elif cmd == C.CMD_VIA_MACRO_GET_BUFFER_SIZE:
            msg[1], msg[2] = self.macro_size >> 8, self.macro_size & 0xFF
        elif cmd == C.CMD_VIA_MACRO_GET_BUFFER:
            self._buffer_read(msg, self._macros, self.macro_size)
        elif cmd == C.CMD_VIA_MACRO_SET_BUFFER:
            if not self.unlocked:
                return  # `goto skip`: the write is refused but the reply looks successful
            self._buffer_write(msg, self._macros, self.macro_size)
        elif cmd == 0x10:  # id_dynamic_keymap_macro_reset
            self._macros[:] = bytes(self.macro_size)
        elif cmd == C.CMD_VIA_GET_LAYER_COUNT:
            msg[1] = self.layers
        elif cmd == C.CMD_VIA_KEYMAP_GET_BUFFER:
            self._buffer_read(msg, self._keymap, len(self._keymap))
        elif cmd == 0x13:  # id_dynamic_keymap_set_buffer
            self._buffer_write(msg, self._keymap, len(self._keymap), firewall=self.keymap_buffer_firewall)
        elif cmd == C.CMD_VIA_VIAL_PREFIX:
            self._vial(msg)
        else:
            msg[0] = 0xFF  # id_unhandled, as raw_hid_receive_kb() leaves it

    # ------------------------------------------------------------------ VIA commands

    def _get_keyboard_value(self, msg):
        value = msg[1]
        if value == VIA_UPTIME:
            msg[2:6] = (int(self._clock() * 1000) & 0xFFFFFFFF).to_bytes(4, "big")
        elif value == VIA_LAYOUT_OPTIONS:
            msg[2:6] = self._layout_options.to_bytes(4, "big")
        elif value == VIA_SWITCH_MATRIX_STATE:
            if not self.unlocked:
                return  # no matrix bytes at all: the firmware drops the whole reply
            if (self.cols // 8 + 1) * self.rows > 28:
                return  # MATRIX_COLS / MATRIX_ROWS too large for one report
            width = max(1, (self.cols + 7) // 8)
            for row in range(self.rows):
                bits = 0
                for (r, c), down in self.matrix.items():
                    if r == row and down:
                        bits |= 1 << c
                msg[2 + row * width:2 + (row + 1) * width] = bits.to_bytes(width, "big")
        else:
            msg[0] = 0xFF  # raw_hid_receive_kb()

    def _set_keyboard_value(self, msg):
        if msg[1] == VIA_LAYOUT_OPTIONS:
            self._layout_options = int.from_bytes(msg[2:6], "big")
        else:
            msg[0] = 0xFF

    def _buffer_read(self, msg, buffer, size):
        offset = (msg[1] << 8) | msg[2]
        count = msg[3]
        if count > 28:
            return  # `if (size <= 28)`, otherwise the command is a no-op
        for i in range(count):
            msg[4 + i] = buffer[offset + i] if offset + i < size else 0x00

    def _buffer_write(self, msg, buffer, size, firewall=False):
        offset = (msg[1] << 8) | msg[2]
        count = msg[3]
        if count > 28:
            return
        if offset >= size or size - offset < count:
            return  # nvm_dynamic_keymap_update_buffer bails out instead of clamping
        data = bytearray(msg[4:4 + count])
        if firewall and not self.unlocked:
            # The firmware also inspects the two split keycodes at a misaligned edge (first byte
            # with the byte before it in EEPROM, last byte with the byte after); hosts only ever
            # write aligned 28-byte chunks, so only the aligned loop matters here.
            first = 1 if offset % 2 else 0
            last = count - 1 if (offset + count) % 2 else count
            for i in range(first, last - 1, 2):
                if int.from_bytes(data[i:i + 2], "big") == QK_BOOT:
                    data[i], data[i + 1] = 0xFF, 0xFF
        buffer[offset:offset + count] = data

    def _keymap_offset(self, layer, row, col):
        # `dynamic_keymap_key_to_eeprom_address`: layer-major, then row, then column, two bytes
        # per keycode, big-endian so the EEPROM can be read straight off the host side.
        return (layer * self.rows + row) * self.cols * 2 + col * 2

    def _read_keycode(self, layer, row, col):
        if layer >= self.layers or row >= self.rows or col >= self.cols:
            return KC_NO
        offset = self._keymap_offset(layer, row, col)
        return int.from_bytes(self._keymap[offset:offset + 2], "big")

    def _write_keycode(self, layer, row, col, keycode):
        if layer >= self.layers or row >= self.rows or col >= self.cols:
            return
        offset = self._keymap_offset(layer, row, col)
        self._keymap[offset:offset + 2] = keycode.to_bytes(2, "big")

    # ------------------------------------------------------------------ VialRGB

    def _rgb_bytes(self):
        mode = self.rgb_mode if self.rgb_on else 0
        return bytes([mode & 0xFF, mode >> 8, self.rgb_speed, *self.rgb_hsv])

    def _lighting_get(self, msg):
        if self.lighting != "vialrgb":
            msg[0] = 0xFF  # nothing compiled in answers this
            return
        cmd = msg[1]
        if cmd == C.VIALRGB_GET_INFO:
            msg[2], msg[3], msg[4] = (VIALRGB_PROTOCOL_VERSION & 0xFF, VIALRGB_PROTOCOL_VERSION >> 8,
                                      self.rgb_maximum_brightness)
        elif cmd == C.VIALRGB_GET_MODE:
            msg[2:8] = self._rgb_bytes()
        elif cmd == C.VIALRGB_GET_SUPPORTED:
            cursor = msg[2] | (msg[3] << 8)
            filled = 0
            msg[2:MSG_LEN] = b"\xff" * (MSG_LEN - 2)
            for effect in self.supported_effects:
                if effect > cursor and filled + 2 <= MSG_LEN - 2:
                    msg[2 + filled:4 + filled] = effect.to_bytes(2, "little")
                    filled += 2
        elif cmd == 0x43:  # vialrgb_get_number_leds
            msg[2], msg[3] = self.led_count & 0xFF, self.led_count >> 8

    def _lighting_set(self, msg):
        if self.lighting != "vialrgb":
            msg[0] = 0xFF
            return
        if msg[1] == C.VIALRGB_SET_MODE:
            mode = msg[2] | (msg[3] << 8)
            self.rgb_on = mode != 0
            if mode:
                self.rgb_mode = mode
            self.rgb_speed = msg[4]
            self.rgb_hsv = (msg[5], msg[6], msg[7])

    def _lighting_save(self, msg):
        if self.lighting != "vialrgb":
            msg[0] = 0xFF
            return
        self.lighting_saves += 1
        self.saved_rgb = self._rgb_bytes()

    # ------------------------------------------------------------------ Vial commands

    def _vial(self, msg):
        """`vial_handle_cmd()`: leave the buffer alone for anything it does not know."""

        sub = msg[1]
        if sub == C.CMD_VIAL_GET_KEYBOARD_ID:
            msg[0:MSG_LEN] = bytes(MSG_LEN)
            msg[0:4] = VIAL_PROTOCOL_VERSION.to_bytes(4, "little")
            msg[4:12] = self.uid
            msg[12] = 1 if self.lighting == "vialrgb" else 0
        elif sub == C.CMD_VIAL_GET_SIZE:
            msg[0:4] = len(self.definition).to_bytes(4, "little")
        elif sub == C.CMD_VIAL_GET_DEFINITION:
            page = msg[2] + (msg[3] << 8)
            start = page * MSG_LEN
            if start >= len(self.definition):
                return
            chunk = self.definition[start:start + MSG_LEN]
            msg[0:len(chunk)] = chunk
        elif sub == C.CMD_VIAL_GET_ENCODER:
            cw = self._read_encoder(msg[2], msg[3], 0)
            ccw = self._read_encoder(msg[2], msg[3], 1)
            msg[0], msg[1] = cw >> 8, cw & 0xFF
            msg[2], msg[3] = ccw >> 8, ccw & 0xFF
        elif sub == C.CMD_VIAL_SET_ENCODER:
            self._write_encoder(msg[2], msg[3], msg[4], self._firewall((msg[5] << 8) | msg[6]))
        elif sub == C.CMD_VIAL_GET_UNLOCK_STATUS:
            msg[0:MSG_LEN] = b"\xff" * MSG_LEN
            msg[0] = int(self.unlocked)
            msg[1] = int(self.unlock_in_progress)
            for i, (row, col) in enumerate(self.unlock_keys[:15]):
                msg[2 + i * 2], msg[3 + i * 2] = row, col
        elif sub == C.CMD_VIAL_UNLOCK_START:
            self.unlock_in_progress = True
            self.unlock_counter = VIAL_UNLOCK_COUNTER_MAX
            self._unlock_timer = self._clock()
        elif sub == C.CMD_VIAL_UNLOCK_POLL:
            self._unlock_poll()
            msg[0] = int(self.unlocked)
            msg[1] = int(self.unlock_in_progress)
            msg[2] = self.unlock_counter
        elif sub == C.CMD_VIAL_LOCK:
            self.unlocked = False
        elif sub == C.CMD_VIAL_QMK_SETTINGS_QUERY:
            cursor = msg[2] | (msg[3] << 8)
            filled = 0
            msg[0:MSG_LEN] = b"\xff" * MSG_LEN
            for qsid in sorted(SETTINGS):
                if qsid > cursor and filled + 2 <= MSG_LEN:
                    msg[filled:filled + 2] = qsid.to_bytes(2, "little")
                    filled += 2
        elif sub == C.CMD_VIAL_QMK_SETTINGS_GET:
            qsid = msg[2] | (msg[3] << 8)
            msg[0] = self._settings_get(qsid, msg, 1, MSG_LEN - 1)
        elif sub == C.CMD_VIAL_QMK_SETTINGS_SET:
            qsid = msg[2] | (msg[3] << 8)
            msg[0] = self._settings_set(qsid, msg[4:], MSG_LEN - 4)
        elif sub == C.CMD_VIAL_QMK_SETTINGS_RESET:
            self._settings = {qsid: default for qsid, (_, _, default) in SETTINGS.items()}
        elif sub == C.CMD_VIAL_DYNAMIC_ENTRY_OP:
            self._dynamic_entry(msg)

    def _firewall(self, keycode):
        """`vial_keycode_firewall()`: only a bootloader keycode, only while locked."""

        return 0 if keycode == QK_BOOT and not self.unlocked else keycode

    def _unlock_poll(self):
        if not self.unlock_in_progress:
            return
        held = all(self.matrix.get(key, False) for key in self.unlock_keys)
        elapsed_ms = (self._clock() - self._unlock_timer) * 1000
        if elapsed_ms > VIAL_UNLOCK_INTERVAL_MS and held:
            self._unlock_timer = self._clock()
            self.unlock_counter -= 1
            if self.unlock_counter == 0:
                self.unlock_in_progress = False
                self.unlocked = True
        else:
            self.unlock_counter = VIAL_UNLOCK_COUNTER_MAX

    def _encoder_offset(self, layer, index, direction):
        # Clockwise is the first of the pair in EEPROM and in `vial_get_encoder`'s reply.
        return (layer * self.encoders + index) * 4 + direction * 2

    def _read_encoder(self, layer, index, direction):
        if layer >= self.layers or index >= self.encoders:
            return KC_NO
        offset = self._encoder_offset(layer, index, direction)
        return int.from_bytes(self._encoders[offset:offset + 2], "big")

    def _write_encoder(self, layer, index, direction, keycode):
        if layer >= self.layers or index >= self.encoders:
            return
        offset = self._encoder_offset(layer, index, direction)
        self._encoders[offset:offset + 2] = keycode.to_bytes(2, "big")

    def _settings_get(self, qsid, msg, at, maxsz):
        if qsid not in SETTINGS:
            return 0xFF  # -1: no such setting
        width, bit, _ = SETTINGS[qsid]
        if bit is not None:
            if maxsz < 1:
                return 0xFF
            msg[at] = self._settings[qsid] & 1
            return 0
        if width > maxsz:
            return 0xFF
        msg[at:at + width] = self._settings[qsid].to_bytes(width, "little")
        return 0

    def _settings_set(self, qsid, data, maxsz):
        if qsid not in SETTINGS:
            return 0xFF
        width, bit, _ = SETTINGS[qsid]
        if bit is not None:
            if maxsz < 1:
                return 0xFF
            self._settings[qsid] = data[0] & 1
            return 0
        if width > maxsz:
            return 0xFF
        self._settings[qsid] = int.from_bytes(data[:width], "little")
        return 0

    def _dynamic_entry(self, msg):
        op = msg[2]
        if op == C.DYNAMIC_VIAL_GET_NUMBER_OF_ENTRIES:
            msg[0:MSG_LEN] = bytes(MSG_LEN)
            msg[0], msg[1] = self.tap_dance_count, self.combo_count
            msg[2], msg[3] = self.key_override_count, self.alt_repeat_count
            # The last byte carries the optional feature bits; the host reads no other bit.
            msg[MSG_LEN - 1] = (1 if "caps_word" in self.features else 0) \
                | (2 if "layer_lock" in self.features else 0)
            return

        for name, (get_op, set_op, size, firewall_offsets) in ENTRY_LAYOUTS.items():
            if op not in (get_op, set_op):
                continue
            index = msg[3]
            if index >= len(self._entries[name]):
                msg[0] = 0xFF  # -1 from dynamic_keymap_get_*/set_*
                return
            if op == get_op:
                msg[0] = 0
                msg[1:1 + size] = self._entries[name][index]
            else:
                entry = bytearray(msg[4:4 + size])
                for offset in firewall_offsets:
                    keycode = self._firewall(int.from_bytes(entry[offset:offset + 2], "little"))
                    entry[offset:offset + 2] = keycode.to_bytes(2, "little")
                self._entries[name][index][:] = entry
                msg[0] = 0
            return

    # ------------------------------------------------------------------ the definition

    def _synthetic_definition(self):
        """A minimal vial.json.

        Ours, not the firmware's: the real keyboard_definition is generated from the board's
        own JSON, but the host only parses it (matrix size, KLE geometry, lighting, layout
        labels), so a key per matrix cell plus one KLE entry per encoder direction is enough
        to exercise every code path -- including the LZMA page walk and the short last page.
        """

        rows = [[f"{row},{col}" for col in range(self.cols)] for row in range(self.rows)]
        encoders = [[_kle_encoder_key(index, direction) for index in range(self.encoders)
                     for direction in (0, 1)]]
        definition = {
            "name": "FakeKeyboard",
            "vendorId": "0x7171",
            "productId": "0x0012",
            "matrix": {"rows": self.rows, "cols": self.cols},
            "layouts": {"labels": ["Encoder layout"], "keymap": rows + encoders},
            "vial": {"vibl": False},
        }
        if self.lighting:
            definition["lighting"] = self.lighting
        return definition
