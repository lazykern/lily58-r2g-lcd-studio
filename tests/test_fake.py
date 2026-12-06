"""WS1: the firmware simulator, proven by driving Vial's own protocol layer against it.

    .venv/bin/python tests/test_fake.py

No hardware and no mocking of the protocol: `FakeKeyboard.send` is installed with
`util_base.set_transport`, so every `Keyboard` call below is the packet sequence a real
keyboard would receive, and every assertion is about bytes on the wire. The quirks that are
easy to get wrong -- a locked macro write that looks successful, a matrix read with no matrix
bytes, the QK_BOOT firewall that `0x05` skips, settings replies that are not padded, the short
last definition page -- are each asserted against the firmware source they came from.
"""
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial import fake as firmware
from studio.vial.fake import FakeKeyboard
from studio.vial.upstream import util_base
from studio.vial.upstream.keycodes.keycodes import RESET_KEYCODE, Keycode
from studio.vial.upstream.protocol import constants as C
from studio.vial.upstream.protocol.alt_repeat_key import AltRepeatKeyEntry
from studio.vial.upstream.protocol.key_override import KeyOverrideEntry
from studio.vial.upstream.protocol.keyboard_comm import Keyboard
from studio.vial.upstream.unlocker import Unlocker

PKG = Path(__file__).resolve().parent.parent / "studio/vial"


def padded(packet):
    return bytes(packet).ljust(firmware.MSG_LEN, b"\x00")


def raw(keyboard, *bytes_):
    """One exchange as the transport sees it: pad to 32, hand it over, get 32 back."""

    return keyboard.send("dev", padded(bytes_))


class Clock:
    """The firmware's `timer_read()`; nothing here waits in real time."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, milliseconds):
        self.now += milliseconds / 1000.0


def unlock(keys, clock):
    """Hold `keys` and poll the way Vial's unlocker does; returns how many polls it took."""

    for key in keys:
        keyboard.press(*key)
    protocol.unlock_start()
    polls = 0
    while not keyboard.unlocked:
        clock.advance(firmware.VIAL_UNLOCK_INTERVAL_MS + 1)
        protocol.unlock_poll()
        polls += 1
        assert polls <= firmware.VIAL_UNLOCK_COUNTER_MAX, "unlock never finished"
    for key in keys:
        keyboard.release(*key)
    return polls



clock = Clock()
keyboard = FakeKeyboard(clock=clock, features=("caps_word", "layer_lock"))
util_base.set_transport(keyboard.send)
protocol = Keyboard("dev")
protocol.reload()

# ------------------------------------------------------------------ reload() over the wire
assert (protocol.layers, protocol.rows, protocol.cols, protocol.encoder_count) == (4, 10, 6, 2)
assert (protocol.via_protocol, protocol.vial_protocol) == (9, 6)
assert protocol.keyboard_id == int.from_bytes(keyboard.uid, "little")
assert protocol.check_protocol_version() is None
assert protocol.lighting_vialrgb and protocol.rgb_version == 1
assert protocol.rgb_maximum_brightness == keyboard.rgb_maximum_brightness
assert sorted(protocol.rgb_supported_effects) == sorted({0, *keyboard.supported_effects})
assert protocol.layout_labels == ["Encoder layout"]

# every layer, every matrix cell, both encoder directions
for layer in range(protocol.layers):
    for row in range(protocol.rows):
        for col in range(protocol.cols):
            assert protocol.layout[(layer, row, col)] == Keycode.serialize(keyboard.keymap[layer][row][col]), \
                (layer, row, col)
for layer in range(protocol.layers):
    for index in range(protocol.encoder_count):
        for direction in (0, 1):
            assert protocol.encoder_layout[(layer, index, direction)] == \
                Keycode.serialize(keyboard.encoder_map[layer][index][direction])

# FE 00 is version, UID, then byte 12 = 1 because this board has VialRGB
reply = raw(keyboard, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_KEYBOARD_ID)
assert reply[0:4] == firmware.VIAL_PROTOCOL_VERSION.to_bytes(4, "little") and reply[4:12] == keyboard.uid
assert reply[12] == 1 and reply[13:] == bytes(19)

# ------------------------------------------------------------------ writes
protocol.set_key(2, 3, 4, "KC_ESC")
assert keyboard.keymap[2][3][4] == Keycode.deserialize("KC_ESC")
protocol.set_encoder(1, 1, 1, "KC_MUTE")
assert keyboard.encoder_map[1][1][1] == Keycode.deserialize("KC_MUTE")
protocol.set_layout_options(1)
assert keyboard.layout_options == 1
assert protocol.layout_options == 1

# the request packets are recorded, padded, in order
assert keyboard.packets and all(len(packet) == 32 for packet in keyboard.packets)
assert keyboard.packets[-1][:6] == bytes([C.CMD_VIA_SET_KEYBOARD_VALUE, firmware.VIA_LAYOUT_OPTIONS,
                                          0, 0, 0, 1])

# ------------------------------------------------------------------ macros need an unlock
assert protocol.get_unlock_status() == 0
assert protocol.get_unlock_keys() == [(0, 0), (1, 0)]

macro = b"hello\x00" + b"\x00" * 6
before = keyboard.macros
packet = bytes([C.CMD_VIA_MACRO_SET_BUFFER, 0, 0, len(macro)]) + macro
assert raw(keyboard, *packet) == padded(packet), "a refused macro write is echoed back: it looks successful"
protocol.set_macro(macro)
assert keyboard.macros == before, "nothing reaches the buffer while the keyboard is locked"

polls = unlock(keyboard.unlock_keys, clock)
assert polls == firmware.VIAL_UNLOCK_COUNTER_MAX, f"unlock took {polls} polls"
assert protocol.get_unlock_status() == 1

protocol.set_macro(macro)
assert keyboard.macros[:len(macro)] == macro
assert keyboard.macros[-1] == 0 and keyboard.macro_send(0) == b"hello"

# the last byte of the buffer is a validity flag: non-zero and playback does nothing
valid_flag = len(keyboard.macros) - 1
raw(keyboard, C.CMD_VIA_MACRO_SET_BUFFER, valid_flag >> 8, valid_flag & 0xFF, 1, 0xFF)
assert keyboard.macros[-1] == 0xFF and keyboard.macro_send(0) is None
raw(keyboard, C.CMD_VIA_MACRO_SET_BUFFER, valid_flag >> 8, valid_flag & 0xFF, 1, 0x00)
assert keyboard.macro_send(0) == b"hello"

# a poll that does not see the combination held restarts the counter from the top
protocol.lock()
for key in keyboard.unlock_keys:
    keyboard.press(*key)
protocol.unlock_start()
clock.advance(firmware.VIAL_UNLOCK_INTERVAL_MS // 2)
protocol.unlock_poll()
assert keyboard.unlock_counter == firmware.VIAL_UNLOCK_COUNTER_MAX, "under 100 ms does not count"
clock.advance(firmware.VIAL_UNLOCK_INTERVAL_MS)
protocol.unlock_poll()
assert protocol.get_unlock_in_progress() == 1 and keyboard.unlock_counter == 49
clock.advance(firmware.VIAL_UNLOCK_INTERVAL_MS + 1)
keyboard.release(*keyboard.unlock_keys[0])
protocol.unlock_poll()
assert keyboard.unlock_counter == firmware.VIAL_UNLOCK_COUNTER_MAX, "a failed poll resets the counter"
for key in keyboard.unlock_keys:
    keyboard.release(*key)

# while the unlock is in progress only FE 00/01/02/05/06/07 are answered
packet = bytes([C.CMD_VIA_GET_LAYER_COUNT])
assert raw(keyboard, *packet) == padded(packet), "not a Vial command: dropped while unlocking"
packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_ENCODER, 0, 0])
assert raw(keyboard, *packet) == padded(packet), "FE 03 is not on the whitelist: dropped"

# ------------------------------------------------------------------ the matrix read
unlock(keyboard.unlock_keys, clock)  # only a successful unlock ends the in-progress state
assert protocol.get_unlock_in_progress() == 0
protocol.lock()
keyboard.press(2, 3)
reply = protocol.matrix_poll()
assert reply[0:2] == bytes([C.CMD_VIA_GET_KEYBOARD_VALUE, firmware.VIA_SWITCH_MATRIX_STATE])
assert reply[2:] == bytes(30), "locked: not one matrix byte comes back"

unlock(keyboard.unlock_keys, clock)
reply = protocol.matrix_poll()
assert reply[2] == 0 and reply[3] == 0 and reply[2 + 2] == 0x08, "row 2, col 3 is bit 3 of its row byte"
keyboard.release(2, 3)
assert protocol.matrix_poll()[2:] == bytes(30)

# ------------------------------------------------------------------ settings
assert protocol.supported_settings == set(firmware.SETTINGS)
assert protocol.settings[7] == 200 and protocol.settings[21] == 0

assert protocol.qmk_settings_set(7, 250) == 0
assert keyboard.settings[7] == 250, "a set reaches EEPROM immediately"
protocol.reload_settings()
assert protocol.settings[7] == 250

packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_GET]) + (7).to_bytes(2, "little") \
    + b"\xaa" * 28
reply = raw(keyboard, *packet)
assert reply[0] == 0 and reply[1:3] == (250).to_bytes(2, "little")
assert reply[4:] == b"\xaa" * 28, "the get reply is not zero-padded"

# a u8 setting fills one byte, not two
assert protocol.qmk_settings_set(18, 33) == 0
packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_GET]) + (18).to_bytes(2, "little") \
    + b"\xaa" * 28
reply = raw(keyboard, *packet)
assert reply[1] == 33 and reply[2] == 0 and reply[4:] == b"\xaa" * 28

packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_GET]) + (8).to_bytes(2, "little") \
    + b"\xaa" * 28
reply = raw(keyboard, *packet)
assert reply[0] == 0xFF and reply[1:] == packet[1:], "no such qsid: -1 and no bytes written"

# query: little-endian ids above the cursor, padded with 0xFFFF when it runs out
reply = raw(keyboard, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_QUERY, 0, 0)
ids = [int.from_bytes(reply[i:i + 2], "little") for i in range(0, 32, 2)]
assert ids == sorted(firmware.SETTINGS)[:16], ids
reply = raw(keyboard, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_QUERY, ids[-1], 0)
rest = [int.from_bytes(reply[i:i + 2], "little") for i in range(0, 32, 2)]
assert rest[:len(firmware.SETTINGS) - 16] == sorted(firmware.SETTINGS)[16:]
assert set(rest[len(firmware.SETTINGS) - 16:]) == {0xFFFF}
reply = raw(keyboard, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_QUERY,
            sorted(firmware.SETTINGS)[-1], 0)
assert reply == b"\xff" * 32, "past the last id the whole reply is the 0xFFFF terminator"

protocol.qmk_settings_reset()
assert keyboard.settings[7] == 200 and keyboard.settings[18] == 10, "FE 0C restores the defaults"

# ------------------------------------------------------------------ dynamic entries
reply = raw(keyboard, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_DYNAMIC_ENTRY_OP, C.DYNAMIC_VIAL_GET_NUMBER_OF_ENTRIES)
assert reply[0:4] == bytes([32, 32, 32, 32])
assert reply[4:31] == bytes(27) and reply[31] == 0b11, "feature bits live in the last byte"

protocol.tap_dance_set(0, ("KC_A", "KC_B", "KC_C", "KC_D", 250))
assert keyboard.tap_dance_entries[0] == struct.pack("<HHHHH", 4, 5, 6, 7, 250)
protocol.reload_tap_dance()
assert protocol.tap_dance_entries[0] == ("KC_A", "KC_B", "KC_C", "KC_D", 250)

protocol.combo_set(1, ("KC_A", "KC_B", "KC_C", "KC_D", "KC_ESC"))
assert keyboard.combo_entries[1] == struct.pack("<HHHHH", 4, 5, 6, 7, Keycode.deserialize("KC_ESC"))
protocol.reload_combo()
assert protocol.combo_entries[1] == ("KC_A", "KC_B", "KC_C", "KC_D", "KC_ESCAPE"), \
    "KC_ESC is KC_ESCAPE once it comes back from the device"

override = KeyOverrideEntry(["KC_A", "KC_B", 0x0003, 2, 0, 0, 0x87])
protocol.key_override_set(2, override)
assert keyboard.key_override_entries[2] == struct.pack("<HHHBBBB", 4, 5, 3, 2, 0, 0, 0x87)
protocol.reload_key_override()
assert protocol.key_override_get(2) == override

alt_repeat = AltRepeatKeyEntry(["KC_A", "KC_B", 0x0F, 0x0B])
protocol.alt_repeat_key_set(3, alt_repeat)
assert keyboard.alt_repeat_entries[3] == struct.pack("<HHBB", 4, 5, 0x0F, 0x0B)
protocol.reload_alt_repeat_key()
assert protocol.alt_repeat_key_get(3) == alt_repeat

# an index past the end is -1, not a crash
packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_DYNAMIC_ENTRY_OP, C.DYNAMIC_VIAL_COMBO_GET, 200])
assert raw(keyboard, *packet)[0] == 0xFF

# ------------------------------------------------------------------ QK_BOOT: the asymmetry
attempts = []
Unlocker.set_handler(lambda keyboard_: attempts.append(1) or False)
protocol.lock()

protocol.set_key(0, 1, 1, RESET_KEYCODE)
assert attempts, "the protocol layer asks for an unlock before writing a bootloader keycode"
assert keyboard.keymap[0][1][1] == firmware.QK_BOOT, "0x05 has no firewall: it lands while locked"

layer, row, col = 1, 1, 1
offset = (layer * keyboard.rows + row) * keyboard.cols * 2 + col * 2
packet = bytes([0x13, offset >> 8, offset & 0xFF, 2]) + firmware.QK_BOOT.to_bytes(2, "big")
raw(keyboard, *packet)
assert keyboard.keymap[layer][row][col] == 0xFFFF, "the keymap buffer path rewrites QK_BOOT while locked"

protocol.set_encoder(0, 0, 0, RESET_KEYCODE)
assert keyboard.encoder_map[0][0][0] == 0

protocol.tap_dance_set(1, (RESET_KEYCODE, RESET_KEYCODE, RESET_KEYCODE, RESET_KEYCODE, 200))
assert keyboard.tap_dance_entries[1][:8] == bytes(8)

protocol.combo_set(2, ("KC_A", "KC_B", "KC_C", "KC_D", RESET_KEYCODE))
assert keyboard.combo_entries[2][8:10] == bytes(2)

protocol.key_override_set(3, KeyOverrideEntry([RESET_KEYCODE, RESET_KEYCODE, 0xFFFF, 0, 0, 0, 0x87]))
assert keyboard.key_override_entries[3][2:4] == bytes(2)

protocol.alt_repeat_key_set(4, AltRepeatKeyEntry([RESET_KEYCODE, RESET_KEYCODE, 0, 0x08]))
assert keyboard.alt_repeat_entries[4][:4] == bytes(4)

# the same writes land once unlocked
protocol.unlock_start()
for key in keyboard.unlock_keys:
    keyboard.press(*key)
while not keyboard.unlocked:
    clock.advance(firmware.VIAL_UNLOCK_INTERVAL_MS + 1)
    protocol.unlock_poll()
packet = bytes([0x13, offset >> 8, offset & 0xFF, 2]) + firmware.QK_BOOT.to_bytes(2, "big")
raw(keyboard, *packet)
assert keyboard.keymap[layer][row][col] == firmware.QK_BOOT

# ------------------------------------------------------------------ VialRGB
protocol.set_vialrgb_mode(5)
assert keyboard.rgb_mode == 5
protocol.set_vialrgb_speed(200)
assert keyboard.rgb_speed == 200
protocol.set_vialrgb_color(10, 20, 30)
assert keyboard.rgb_hsv == (10, 20, 30)
protocol.set_vialrgb_brightness(90)
assert keyboard.rgb_hsv == (10, 20, 90)
protocol.reload_rgb()
assert (protocol.rgb_mode, protocol.rgb_speed, protocol.rgb_hsv) == (5, 200, (10, 20, 90))
protocol.save_rgb()
assert keyboard.lighting_saves == 1 and keyboard.saved_rgb == bytes([5, 0, 200, 10, 20, 90])

# ------------------------------------------------------------------ unhandled commands
packet = bytes([0x55, 1, 2, 3])
assert raw(keyboard, *packet)[0] == 0xFF, "unknown VIA command: id_unhandled"
assert raw(keyboard, *packet)[1:] == padded(packet)[1:], "everything else is echoed"

packet = bytes([C.CMD_VIA_VIAL_PREFIX, 0x7F, 1, 2, 3])
reply = raw(keyboard, *packet)
assert reply == padded(packet), "unknown Vial sub-command: the buffer is untouched and still starts 0xFE"

# ------------------------------------------------------------------ the definition
assert protocol.definition["matrix"] == {"rows": 10, "cols": 6}
assert [key.labels[0] for key in protocol.keys][:2] == ["0,0", "0,1"]
assert [(key.encoder_idx, key.encoder_dir) for key in protocol.encoders] == [(0, 0), (0, 1), (1, 0), (1, 1)]

pages = (len(keyboard.definition) + firmware.MSG_LEN - 1) // firmware.MSG_LEN
tail = len(keyboard.definition) - (pages - 1) * firmware.MSG_LEN
assert tail < firmware.MSG_LEN, "the fixture must have a short last page"
page = pages - 1
packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_DEFINITION, page & 0xFF, page >> 8])
reply = raw(keyboard, *packet)
assert reply[:tail] == keyboard.definition[page * firmware.MSG_LEN:]
assert reply[tail:] == bytes(firmware.MSG_LEN - tail), "the short page only overwrites what it has"

packet = bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_DEFINITION, 0xFF, 0xFF])
assert raw(keyboard, *packet) == padded(packet), "a page past the end of the definition changes nothing"

# ------------------------------------------------------------------ buffer size guards
packet = bytes([C.CMD_VIA_KEYMAP_GET_BUFFER, 0, 0, 29]) + b"\xaa" * 28
assert raw(keyboard, *packet) == padded(packet), "size > 28 on a buffer read is dropped, reply untouched"

before = keyboard.macros
packet = bytes([C.CMD_VIA_MACRO_SET_BUFFER, 0, 0, 29]) + b"\xaa" * 28
assert raw(keyboard, *packet) == padded(packet)
assert keyboard.macros == before, "size > 28 on a buffer write is dropped"

keymap_size = keyboard.layers * keyboard.rows * keyboard.cols * 2
before = keyboard.keymap_bytes
packet = bytes([0x13, keymap_size >> 8, keymap_size & 0xFF, 2]) + b"\x00\x04"
assert raw(keyboard, *packet) == padded(packet)
assert keyboard.keymap_bytes == before, "a keymap write at offset >= size is dropped, not clamped"

# a read beyond the end is zero-filled rather than dropped
end = keymap_size - 2
packet = bytes([C.CMD_VIA_KEYMAP_GET_BUFFER, end >> 8, end & 0xFF, 4]) + b"\xaa" * 28
reply = raw(keyboard, *packet)
assert reply[4:6] == keyboard.keymap_bytes[-2:] and reply[6:8] == b"\x00\x00"

# ------------------------------------------------------------------ a board without VialRGB
plain = FakeKeyboard(lighting=None)
reply = raw(plain, C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_GET_KEYBOARD_ID)
assert reply[12] == 0, "byte 12 of FE 00 is the VialRGB flag"
assert raw(plain, C.CMD_VIA_LIGHTING_GET_VALUE, C.VIALRGB_GET_INFO)[0] == 0xFF
assert raw(plain, C.CMD_VIA_LIGHTING_SAVE)[0] == 0xFF

# ------------------------------------------------------------------ factory reset
keyboard.reset_factory()
assert keyboard.layout_options == 0, "eeconfig_init_via() puts the layout options back"
assert keyboard.keymap[0][0][0] == 0x04 and keyboard.keymap[1][0][0] == firmware.KC_TRNS
assert keyboard.macros == bytes(keyboard.macro_size)
assert keyboard.settings == {qsid: default for qsid, (_, _, default) in firmware.SETTINGS.items()}
assert keyboard.tap_dance_entries[0] == struct.pack("<HHHHH", 0, 0, 0, 0, 200)
assert keyboard.key_override_entries[0] == struct.pack("<HHHBBBB", 0, 0, 0xFFFF, 0, 0, 0, 0x07)
assert keyboard.macro_send(0) == b""

print(f"fake: {len(keyboard.packets)} packets, {len(keyboard.definition)} byte definition, "
      f"{len(firmware.SETTINGS)} settings, {len(firmware.ENTRY_LAYOUTS)} dynamic entry types")
print("all good")
