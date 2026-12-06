"""M0: the vendored Vial protocol layer imports headless and drives it over our transport hook.

    python3 tests/test_vial_upstream.py

Checks the seam the rest of the plan depends on: no Qt and no hidapi anywhere in the
import graph, the keycode catalogue and expression evaluator work, `.vil` serialisation
has the documented shape, and a key write produces exactly the packet the firmware expects.
"""
import ast
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial.upstream import util_base
from studio.vial.upstream.any_keycode import AnyKeycode
from studio.vial.upstream.keycodes.keycodes import KEYCODES, Keycode
from studio.vial.upstream.kle_serial import Serial as KleSerial
from studio.vial.upstream.protocol.keyboard_comm import Keyboard

PKG = Path(__file__).resolve().parent.parent / "studio/vial"
FAILS = []


def ok(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


# ---------------------------------------------------------------- no Qt, no hidapi, ever
forbidden = {"PyQt5", "PyQt6", "sip", "hid", "hidproxy", "appctx"}
bad = []
for path in PKG.rglob("*.py"):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        for name in names:
            if name.split(".")[0] in forbidden:
                bad.append(f"{path.relative_to(PKG.parent)}:{node.lineno} imports {name}")
ok(not bad, f"studio/vial imports no Qt or hidapi ({len(list(PKG.rglob('*.py')))} files)" + (f": {bad}" if bad else ""))
ok(not ({"PyQt5", "hid", "sip"} & set(sys.modules)), "loading the package pulled in no Qt/hid modules")

# ---------------------------------------------------------------- keycode catalogue
ok(Keycode.deserialize("KC_A") == 0x04, "KC_A is 0x04")
ok(Keycode.serialize(0x04) == "KC_A", "0x04 serialises back to KC_A")
ok(len(KEYCODES) > 600, f"catalogue has {len(KEYCODES)} keycodes")
ok(Keycode.deserialize("LT1(KC_A)") == 0x4104, "LT1(KC_A) is QK_LAYER_TAP | 1 << 8 | KC_A")
ok(Keycode.serialize(0xBEEF) == "0xbeef", "an unknown keycode serialises as lowercase hex, as Vial writes it")

# ---------------------------------------------------------------- "Any" expression evaluator
any_kc = AnyKeycode()
ok(any_kc.decode("KC_A") == 4, "Any(KC_A) == 4")
ok(any_kc.decode("LCTL(KC_C)") == Keycode.deserialize("LCTL(KC_C)"), "Any agrees with the table for LCTL(KC_C)")
ok(any_kc.decode("LT1(KC_A)") == Keycode.deserialize("LT1(KC_A)"), "Any agrees with the table for LT1(KC_A)")
ok(any_kc.decode("KC_LSFT | KC_A") == (Keycode.deserialize("KC_LSFT") | 4), "bitwise or in an expression")

# ---------------------------------------------------------------- KLE geometry
kle = [["Row,Col", "0,0", "0,1"], [{"w": 2}, "1,0\n\n\n1,0"]]
ser = KleSerial().deserialize(kle)
ok(len(ser.keys) == 4, f"KLE parsed {len(ser.keys)} keys")
ok(ser.keys[0].labels[0] == "Row,Col" and abs(ser.keys[0].width - 1) < 1e-6, "KLE keeps labels and widths")

# ---------------------------------------------------------------- the transport seam
sent = []


def fake_send(dev, packet, retries=1):
    sent.append((dev, bytes(packet)))
    return bytes(32)


util_base.set_transport(fake_send)
kb = Keyboard(dev="handle")
kb.layout[(1, 2, 3)] = 0
kb.set_key(1, 2, 3, 0x04)
packet = sent[-1][1]
ok(sent[-1][0] == "handle", "the transport gets the device handle it was constructed with")
ok(len(packet) == 32, "packets are padded to 32 bytes")
ok(packet[:6] == bytes([0x05, 1, 2, 3, 0x00, 0x04]), "set_key sends VIA_SET_KEYCODE layer/row/col/be16")

sent.clear()
kb.layout[(0, 0, 0)] = 0x04
kb.set_key(0, 0, 0, 0x04)
ok(not sent, "writing the value already there sends nothing")

sent.clear()
kb.encoder_layout[(0, 0, 1)] = 0
kb.set_encoder(0, 0, 1, 0x00A5)
ok(sent[-1][1][:7] == bytes([0xFE, 0x04, 0x00, 0x00, 0x01, 0x00, 0xA5]), "set_encoder sends the Vial encoder packet")

# ---------------------------------------------------------------- .vil shape
kb.layers, kb.rows, kb.cols, kb.encoder_count = 1, 2, 2, 1
kb.layout = {(0, 0, 0): 0x04, (0, 1, 1): 0x2C}
kb.encoder_layout = {(0, 0, 0): 0x00A5, (0, 0, 1): 0x00A6}
kb.macro, kb.macro_count = b"\x00" * 16, 16
kb.layout_options = 1
kb.vial_protocol, kb.via_protocol = 6, 9
kb.tap_dance_entries, kb.combo_entries = [], []
kb.key_override_entries, kb.alt_repeat_key_entries = [], []
kb.tap_dance_count = kb.combo_count = kb.key_override_count = kb.alt_repeat_key_count = 0
kb.settings = {7: 200}
vil = json.loads(kb.save_layout())
ok(list(vil) == ["version", "uid", "layout", "encoder_layout", "layout_options", "macro", "vial_protocol",
                 "via_protocol", "tap_dance", "combo", "key_override", "alt_repeat_key", "settings"],
   "vil has Vial's key order")
ok(vil["layout"] == [[[4, -1], [-1, 0x2C]]], "vil holds the dense matrix with -1 for unassigned cells")
ok(vil["encoder_layout"] == [[[0xA5, 0xA6]]], "vil holds encoder CW/CCW pairs")

# ---------------------------------------------------------------- settings schema shim
from studio.vial.upstream.qmk_settings_compat import QmkSettings

ok(QmkSettings.is_qsid_supported(7) and not QmkSettings.is_qsid_supported(999),
   "the settings shim knows QMK's ids and does not invent new ones")
ok(QmkSettings.qsid_serialize(7, 200) == bytes([200, 0]), "a u16 setting serialises little endian")
ok(QmkSettings.qsid_deserialize(7, bytes([200, 0])) == 200, "and reads back")

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    sys.exit(1)
print("all good")
