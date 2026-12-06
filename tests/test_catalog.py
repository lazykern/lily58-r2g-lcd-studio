"""WS2: the keycode and QMK-settings catalogues the picker and the settings tab are built from.

    .venv/bin/python tests/test_catalog.py

No hardware and no WS1 files: a `Keyboard` is assembled by hand with the attributes `reload()`
would have set, so the only inputs are Vial's vendored keycode table and `qmk_settings.json`.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial import catalog
from studio.vial.upstream.protocol.keyboard_comm import Keyboard

FAILS = []

GROUPS = ["basic", "iso", "layers", "quantum", "backlight", "app-media-mouse", "midi",
          "tap-dance", "user", "macro"]


def ok(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def keyboard(**overrides):
    """A Keyboard as `reload()` leaves it, minus everything that needs a device."""
    kb = Keyboard(dev=None)
    kb.definition = {"lighting": "vialrgb", "matrix": {"rows": 10, "cols": 6}}
    kb.rows, kb.cols, kb.layers = 10, 6, 4
    kb.encoder_count = 2
    kb.vial_protocol, kb.via_protocol = 6, 9
    kb.custom_keycodes = None
    kb.midi = None
    kb.supported_features = set()
    kb.tap_dance_count = 32
    kb.macro_count = 16
    kb.supported_settings = {1, 3, 7, 8, 21}
    kb.settings = {7: 200, 8: 1, 21: 0b001}
    for name, value in overrides.items():
        setattr(kb, name, value)
    return kb


def group(catalogue, group_id):
    found = [entry for entry in catalogue["groups"] if entry["id"] == group_id]
    assert len(found) == 1, group_id
    return found[0]


def entry(catalogue, keycode_id):
    for group_entry in catalogue["groups"]:
        for item in group_entry["entries"]:
            if item["id"] == keycode_id:
                return item
    return None


def field(catalogue, tab_id, qsid, bit=None):
    for tab in catalogue["tabs"]:
        if tab["id"] != tab_id:
            continue
        for item in tab["fields"]:
            if item["qsid"] == qsid and (bit is None or item["bit"] == bit):
                return item
    return None


def dump(value):
    return json.dumps(value, allow_nan=False)


# ------------------------------------------------------------------ keycodes
kb = keyboard()
cat = catalog.keycodes(kb)

ok([entry["id"] for entry in cat["groups"]] == GROUPS, "the ten groups follow Vial's tab order")
ok(all(group(cat, name)["entries"] for name in GROUPS), "every group has entries")
ok(cat["protocol"] == 6, f"protocol is {cat['protocol']}")
ok(len(dump(cat)) > 1000 and json.loads(dump(cat)) == cat, "the catalogue round-trips through JSON")
ok(all(isinstance(item["code"], int) and not isinstance(item["code"], bool)
       for entry_group in cat["groups"] for item in entry_group["entries"]),
   "every entry has an integer code")

basic = entry(cat, "KC_A")
ok(basic == {"id": "KC_A", "label": "A", "title": "KC_A - a", "code": 4, "masked": False,
             "hidden": False},
   f"KC_A is {basic}")
ok(entry(cat, "KC_TRNS")["code"] == 1 and entry(cat, "KC_TRNS")["label"] == "▽",
   "transparent is 1 and keeps its triangle")
ok(entry(cat, "KC_MS_U")["code"] == 205, "codes follow the Vial protocol: KC_MS_U is 0xCD at v6")
ok(entry(cat, "KC_MS_U") in group(cat, "app-media-mouse")["entries"], "the mouse keycodes live in app/media/mouse")
ok(cat["aliases"]["KC_MS_UP"] == "KC_MS_U", "KC_MS_UP is an alias of KC_MS_U")
ok(entry(cat, "KC_ENT") is None, "KC_ENT is only an alias, not an entry of its own")
ok(cat["aliases"]["KC_ENT"] == "KC_ENTER", "the alias map says KC_ENT is KC_ENTER")
ok(cat["aliases"]["KC_TRANSPARENT"] == "KC_TRNS", "KC_TRANSPARENT is KC_TRNS")
ok(len(cat["aliases"]) > 100, f"{len(cat['aliases'])} aliases")

# Per-keyboard counts: 4 layers, 32 tap dances, 16 macros.
layers = [item["id"] for item in group(cat, "layers")["entries"]]
ok("MO(3)" in layers and "MO(4)" not in layers, "layer keycodes match the layer count")
ok("LT0(kc)" in layers and "LT3(kc)" in layers, "tap-hold-layer keycodes exist per layer")
ok(all(item["masked"] for item in group(cat, "layers")["entries"] if item["id"].startswith("LT")),
   "LT(n) is marked masked: it needs a sub-keycode")
ok("FN_MO13" in layers, "four layers bring the Fn1(Fn3) helper")

dances = [item["id"] for item in group(cat, "tap-dance")["entries"]]
ok("TD(0)" in dances and "TD(31)" in dances and "TD(32)" not in dances,
   f"tap dance entries stop at the keyboard's {kb.tap_dance_count}")
macros = [item["id"] for item in group(cat, "macro")["entries"]]
ok("M0" in macros and "M15" in macros and "M16" not in macros, "macro entries follow macro_count")

# Hidden: optional firmware features, MIDI, and user keycodes without customKeycodes.
caps = entry(cat, "QK_CAPS_WORD_TOGGLE")
ok(caps["hidden"] is True, "caps word is hidden while the firmware does not report caps_word")
ok(entry(cat, "QK_LAYER_LOCK")["hidden"] is True, "layer lock is hidden for the same reason")
ok(entry(cat, "QK_BOOT")["hidden"] is False, "bootloader is always available")

helped = catalog.keycodes(keyboard(supported_features={"caps_word", "layer_lock"}))
ok(entry(helped, "QK_CAPS_WORD_TOGGLE")["hidden"] is False, "caps word appears when supported")
ok(entry(cat, "QK_CAPS_WORD_TOGGLE")["hidden"] is True, "and the earlier catalogue is unaffected")

midi = group(cat, "midi")
ok(len(midi["entries"]) > 50, f"the MIDI tab is offered greyed out: {len(midi['entries'])} entries")
ok(midi["hidden"] is True and all(item["hidden"] for item in midi["entries"]),
   "every MIDI entry is hidden without kb.midi")
basic_midi = catalog.keycodes(keyboard(midi="basic"))
advanced_midi = catalog.keycodes(keyboard(midi="advanced"))
ok(group(basic_midi, "midi")["hidden"] is False, "MIDI becomes usable when the firmware has it")
ok(len(group(basic_midi, "midi")["entries"]) < len(group(advanced_midi, "midi")["entries"]),
   "midi=advanced adds the second page of MIDI keycodes")

user = group(cat, "user")
ok(len(user["entries"]) == 16 and user["hidden"] is True, "16 placeholder USER keycodes, all hidden")
custom = catalog.keycodes(keyboard(custom_keycodes=[
    {"name": "MY_MACRO", "title": "My macro", "shortName": "Mac"},
    {"name": "OTHER", "title": "Other", "shortName": "Oth"},
]))
ok(len(group(custom, "user")["entries"]) == 2 and group(custom, "user")["hidden"] is False,
   "customKeycodes replace the placeholders and are not hidden")
ok(entry(custom, "USER00")["label"] == "Mac", "the short name is the cap label")
ok(custom["aliases"]["MY_MACRO"] == "USER00", "the long name becomes an alias")

edge = catalog.keycodes(keyboard(layers=1, tap_dance_count=0, macro_count=0))
ok(group(edge, "tap-dance")["entries"] == [] and group(edge, "tap-dance")["hidden"] is True,
   "no tap dances means an empty, hidden tab")
ok([item["id"] for item in group(edge, "macro")["entries"]] ==
   ["DYN_REC_START1", "DYN_REC_START2", "DYN_REC_STOP", "DYN_MACRO_PLAY1", "DYN_MACRO_PLAY2"],
   "no macros leaves only the dynamic-macro recorder keycodes, which need no macro slot")
ok(not any(item["id"] == "MO(1)" for item in group(edge, "layers")["entries"]),
   "one layer means no MO(1)")

# ------------------------------------------------------------------ settings
kb = keyboard()
rules = catalog.settings(kb)

ok([tab["id"] for tab in rules["tabs"]] ==
   ["magic", "grave-escape", "tap-hold", "auto-shift", "combo", "one-shot-keys", "mouse-keys"],
   "tabs follow qmk_settings.json in order, with slug ids")
ok(rules["supported"] is True, "something is configurable")
ok(len(dump(rules)) > 1000 and json.loads(dump(rules)) == rules, "the schema round-trips through JSON")

term = field(rules, "tap-hold", 7)
ok(term == {"qsid": 7, "title": "Tapping Term", "type": "int", "min": 0, "max": 10000,
            "bit": None, "width": 2, "value": 200, "supported": True},
   f"tapping term is {term}")
ok(isinstance(term["value"], int) and not isinstance(term["value"], bool), "an int field holds an int")

permissive = field(rules, "tap-hold", 8, bit=0)
ignore = field(rules, "tap-hold", 8, bit=1)
ok(permissive["type"] == "bool" and permissive["value"] is True, "bit 0 of qsid 8 is set")
ok(ignore["value"] is False, "bit 1 of qsid 8 is clear")
ok(permissive["min"] is None and permissive["max"] is None, "a boolean has no range")
ok(permissive["width"] == 1, "a one-byte boolean says so")

magic = field(rules, "magic", 21, bit=0)
ok(magic["width"] == 4 and magic["value"] is True, "Magic shares one 4-byte value across its bits")
ok(field(rules, "magic", 21, bit=2)["value"] is False, "bit 2 of the same value is clear")

ok(field(rules, "magic", 21)["supported"] is True, "a reported qsid is supported")
ok(field(rules, "mouse-keys", 9)["supported"] is False, "an unreported qsid is kept, marked unsupported")
ok(field(rules, "mouse-keys", 9)["value"] == 0, "unsupported fields still carry a JSON-safe value")
for tab in rules["tabs"]:
    if tab["id"] == "mouse-keys":
        ok(tab["hidden"] is True and len(tab["fields"]) == 9,
           "a tab with nothing supported stays, hidden, with all 9 fields")
    if tab["id"] == "grave-escape":
        ok(tab["hidden"] is False, "a tab with one supported field is visible")

nothing = catalog.settings(keyboard(supported_settings=set(), settings={}))
ok(nothing["supported"] is False, "no supported settings means the tab is not offered")
ok(all(tab["hidden"] for tab in nothing["tabs"]), "every tab is hidden")
ok(len(nothing["tabs"]) == 7, "the schema is still complete, so the UI can explain what is missing")

odd = catalog.settings(keyboard(supported_settings={7}, settings={7: 65535}))
ok(field(odd, "tap-hold", 7)["value"] == 65535, "a value above the documented max is passed through")

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    sys.exit(1)
print("all good")
