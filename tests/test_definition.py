"""WS2: keyboard geometry from `vial.json`, and the layout-option bitfield.

    .venv/bin/python tests/test_definition.py

No hardware and no WS1 files: a `Keyboard` is assembled by hand from the real Mechboards
Lily58 Pro R2G `vial.json` (embedded below, verbatim) plus a small synthetic one that exercises
display legends, a select-style layout option and an encoder. Checks the numbers the UI draws
with, the layout variants a key can take, and that packing round-trips both ways.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial.definition import geometry, pack_options, unpack_options
from studio.vial.upstream.kle_serial import Serial as KleSerial
from studio.vial.upstream.protocol.keyboard_comm import Keyboard

FAILS = []


def ok(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def close(left, right, tol=1e-4):
    return abs(float(left) - float(right)) <= tol


# mechboards/lily58/r2g/keymaps/vial/vial.json, copied as it is (raw string: the labels
# contain literal \n separators).
LILY58_JSON = r"""{
    "lighting": "vialrgb",
    "matrix": {
        "rows": 10,
        "cols": 6
    },
    "layouts": {
        "labels": ["Left Encoder", "Right Encoder"],
        "keymap": [
            [{"x":3.5},"0,2",{"x":3.15,"d":true},"0,0\n\n\n0,0\n\n\n\n\n\ne",{"x":0.2,"d":true},"1,0\n\n\n1,0\n\n\n\n\n\ne",{"x":3.15},"5,3"],
            [{"x":2.5,"y":-0.875},"0,3",{"x":1},"0,1",{"x":6.5},"5,4",{"x":1},"5,2"],
            [{"x":5.5,"y":-0.875},"0,0",{"x":4.5},"5,5"],
            [{"x":1.5,"y":-0.875},"0,4",{"x":12.5},"5,1"],
            [{"x":0.5,"y":-0.875,"c":"#777777"},"0,5",{"x":14.5,"c":"#cccccc"},"5,0"],
            [{"x":3.5,"y":-0.5},"1,2",{"x":3.15,"d":true},"4,5\n\n\n0,0",{"x":0.2,"d":true},"9,0\n\n\n1,0",{"x":3.15},"6,3"],
            [{"x":2.5,"y":-0.875},"1,3",{"x":1},"1,1",{"x":6.5},"6,4",{"x":1},"6,2"],
            [{"x":5.5,"y":-0.875},"1,0",{"x":4.5},"6,5"],
            [{"x":1.5,"y":-0.875},"1,4",{"x":12.5},"6,1"],
            [{"x":0.5,"y":-0.875},"1,5",{"x":14.5},"6,0"],
            [{"x":3.5,"y":-0.5},"2,2",{"x":3.15,"d":true},"0,1\n\n\n0,0\n\n\n\n\n\ne",{"x":0.2,"d":true},"1,1\n\n\n1,0\n\n\n\n\n\ne",{"x":3.15},"7,3"],
            [{"x":2.5,"y":-0.875},"2,3",{"x":1},"2,1",{"x":6.5},"7,4",{"x":1},"7,2"],
            [{"x":5.5,"y":-0.875},"2,0",{"x":4.5},"7,5"],
            [{"x":1.5,"y":-0.875},"2,4",{"x":12.5},"7,1"],
            [{"x":0.5,"y":-0.875,"c":"#aaaaaa"},"2,5",{"x":14.5,"c":"#cccccc"},"7,0"],
            [{"x":6.5,"y":-0.75},"4,0",{"x":2.5},"9,5"],
            [{"x":3.5,"y":-0.75},"3,2",{"x":8.5},"8,3"],
            [{"x":2.5,"y":-0.875},"3,3",{"x":1},"3,1",{"x":6.5},"8,4",{"x":1},"8,2"],
            [{"x":5.5,"y":-0.875},"3,0",{"x":4.5},"8,5"],
            [{"x":1.5,"y":-0.875},"3,4",{"x":12.5},"8,1"],
            [{"x":0.5,"y":-0.875,"c":"#aaaaaa"},"3,5",{"x":14.5},"8,0"],
            [{"x":3,"y":-0.35},"4,4","4,3",{"x":7.5,"c":"#777777"},"9,2",{"c":"#aaaaaa"},"9,1"],
            [{"x":5,"y":-0.9,"c":"#777777"},"4,2",{"x":5.5},"9,3"],
            [{"x":0.5,"y":-0.25,"c":"#cccccc"},"0,0\n\n\n0,1\n\n\n\n\n\ne",{"x":14.5},"1,0\n\n\n1,1\n\n\n\n\n\ne"],
            [{"x":0.5},"4,5\n\n\n0,1",{"x":14.5},"9,0\n\n\n1,1"],
            [{"x":0.5},"0,1\n\n\n0,1\n\n\n\n\n\ne",{"x":14.5},"1,1\n\n\n1,1\n\n\n\n\n\ne"],
            [{"r":30,"rx":6.5,"ry":4.25,"x":0.1,"y":-0.4,"c":"#777777","h":1.5},"4,1"],
            [{"r":-30,"rx":10,"x":-0.25,"y":0.1,"h":1.5},"9,4"]
        ]
    }
}
"""

def keyboard(payload, split=False):
    """A Keyboard as `reload_layout` would leave it, without touching the transport.

    `split` mimics Vial: encoders move to `.encoders`, everything else stays in `.keys`. Both
    shapes must produce the same geometry, so callers can use whichever they have.
    """
    kb = Keyboard(dev=None)
    kb.definition = payload
    kb.rows = payload["matrix"]["rows"]
    kb.cols = payload["matrix"]["cols"]
    kb.layers = 4
    kb.vial_protocol, kb.via_protocol = 6, 9
    kb.layout_labels = payload["layouts"].get("labels")
    kb.custom_keycodes = payload.get("customKeycodes")
    kb.midi = (payload.get("vial") or {}).get("midi")
    kb.vibl = (payload.get("vial") or {}).get("vibl", False)
    parsed = KleSerial().deserialize(payload["layouts"]["keymap"]).keys
    if split:
        kb.keys, kb.encoders = [], []
        for key in parsed:
            (kb.encoders if key.labels[4] == "e" else kb.keys).append(key)
    else:
        kb.keys, kb.encoders = parsed, []
    return kb


def by_position(geom, row, col):
    found = [key for key in geom["keys"] if key["row"] == row and key["col"] == col]
    assert len(found) == 1, (row, col, len(found))
    return found[0]


# ------------------------------------------------------------------ the real Lily58
lily = json.loads(LILY58_JSON)
kb = keyboard(lily)
geom = geometry(kb)

ok(geom["rows"] == 10 and geom["cols"] == 6, f"matrix is {geom['rows']}x{geom['cols']}")
ok(geom["lighting"] == "vialrgb", f"lighting is {geom['lighting']!r}")
ok(geom["name"] is None, "Lily58 vial.json has no name, so name is null")
ok(geom["vibl"] is False and geom["midi"] is None, "no vibl, no MIDI")
ok(geom["encoder_count"] == 2, f"encoder_count is {geom['encoder_count']}")

matrix = [key for key in geom["keys"] if key["encoder"] is None]
knobs = [key for key in geom["keys"] if key["encoder"] is not None]
ok(len(matrix) == 60, f"{len(matrix)} matrix keys (58 switches, 2 cells drawn for two options)")
ok(sorted((key["row"], key["col"]) for key in matrix) == sorted({(key["row"], key["col"]) for key in matrix}),
   "every matrix cell appears exactly once")
ok(all(0 <= key["row"] < 10 and 0 <= key["col"] < 6 for key in matrix), "all cells inside 10x6")
ok(len(knobs) == 4, f"{len(knobs)} encoder entries (2 knobs x 2 directions)")
ok(geom["encoders"] == knobs, "encoders lists the same entries as keys")
ok(sorted({key["encoder"] for key in knobs}) == [0, 1], "knob indices are 0 and 1")
ok(sorted({(key["index"], key["direction"]) for key in knobs}) == [(0, 0), (0, 1), (1, 0), (1, 1)],
   "each knob has a CW and a CCW entry")
ok(all(key["row"] is None and key["col"] is None for key in knobs),
   "knobs have no matrix cell: vial.json labels them by index and direction, not row/col")

# extents: 0.5..17.0 across, 0..5.7606 down. The height comes from the rotated thumb keys.
ok(close(geom["width"], 17.0), f"width is {geom['width']} key units")
ok(close(geom["height"], 5.7606), f"height is {geom['height']} key units")
ok(geom["height"] > 5.25, "rotation widens the box past the lowest unrotated key (bottom 5.25)")

key = by_position(geom, 0, 2)
ok(close(key["x"], 3.5) and close(key["y"], 0.0), f"(0,2) sits at x={key['x']} y={key['y']}")
ok(close(key["w"], 1.0) and close(key["h"], 1.0), "(0,2) is 1u")
ok(key["labels"] == [] and key["alt"] == [], "(0,2) has no legend and no layout variant")

rotated = by_position(geom, 4, 1)
ok(close(rotated["rot"], 30.0) and close(rotated["rx"], 6.5) and close(rotated["ry"], 4.25),
   f"(4,1) is rotated {rotated['rot']} deg about ({rotated['rx']}, {rotated['ry']})")
ok(close(rotated["h"], 1.5), "(4,1) is 1.5u tall")

# (4,5) is drawn twice: a decal placeholder while the left encoder option is off, the real key
# when it is on. The default (choice 0) geometry is what a consumer that ignores `variants` gets.
moved = by_position(geom, 4, 5)
ok(moved["layout"] == [0, 0] and moved["decal"] is True, "(4,5) defaults to the decal variant")
ok(moved["alt"] == [[0, 1]], f"(4,5) alt is {moved['alt']}")
ok(len(moved["variants"]) == 2, "(4,5) has two variants")
option_zero, option_one = moved["variants"]
ok(close(option_zero["x"], 7.65) and close(option_zero["y"], 1.0), "variant 0 is the decal position")
ok(close(option_one["x"], 0.5) and close(option_one["y"], 6.0), "variant 1 is the outer position")
ok(option_one["layout"] == [0, 1] and option_one["decal"] is False, "variant 1 is the real key")

left = [entry for entry in geom["options"] if entry["title"] == "Left Encoder"][0]
ok(left["type"] == "bool" and left["bits"] == 1, "Left Encoder is a one-bit boolean option")
shift = left["shifts"][1]
ok(close(option_one["x"] + shift[0], option_zero["x"]) and close(option_one["y"] + shift[1], option_zero["y"]),
   f"option 1 shifted by {shift} lands on the option 0 position")

knob = [entry for entry in geom["encoders"] if entry["index"] == 1 and entry["direction"] == 0][0]
ok(close(knob["x"], 16.0) and close(knob["y"], 5.0), f"the right knob is drawn at x={knob['x']} y={knob['y']}")
ok(knob["decal"] is False, "the knob entry points at the real knob, not the decal placeholder")

ok(json.loads(json.dumps(geom)) == geom, "geometry round-trips through JSON unchanged")
ok(geometry(keyboard(lily, split=True)) == geom, "keys/encoders pre-split like Vial's reload give the same result")

# ------------------------------------------------------------------ legends, select options, encoder
SYNTHETIC = {
    "lighting": "none",
    "matrix": {"rows": 2, "cols": 2},
    "layouts": {
        "labels": [["Split Backspace", "ANSI", "ISO"], "Encoder"],
        "keymap": [
            ["0,0\nESC", {"x": 1}, "0,1\n\n\n0,1"],
            ["1,0\nTAB", {"x": 2}, "0,1\n\n\n0,2"],
            [{"x": 4}, "0,0\n\n\n\n\n\n\n\n\ne"],
        ],
    },
}
small = geometry(keyboard(SYNTHETIC))

ok(small["name"] is None and small["lighting"] == "none", "a definition without a name and lighting is fine")
ok(close(small["width"], 5.0) and close(small["height"], 3.0),
   f"extents span the keys: {small['width']} x {small['height']}")
escape = by_position(small, 0, 0)
ok(escape["labels"] == ["ESC"], f"legend from slot 0's second line: {escape['labels']}")
ok(escape["encoder"] is None and by_position(small, 1, 0)["labels"] == ["TAB"], "legends are per key")

split_backspace = small["options"][0]
ok(split_backspace["type"] == "select", "a nested label list is a select option")
ok(split_backspace["title"] == "Split Backspace", f"select title {split_backspace['title']!r}")
ok(split_backspace["choices"] == ["ANSI", "ISO"], f"select choices {split_backspace['choices']}")
ok(split_backspace["bits"] == 1, "two choices need one bit")
wide = geometry(keyboard({"lighting": "none", "matrix": {"rows": 1, "cols": 1},
                          "layouts": {"labels": [["T", "a", "b", "c"]], "keymap": [["0,0"]]}}))
ok(wide["options"][0]["bits"] == 2, f"four choices need {wide['options'][0]['bits']} bits")
ok(small["options"][1]["type"] == "bool" and small["options"][1]["bits"] == 1, "a bare string is a boolean option")

variant = by_position(small, 0, 1)
ok(variant["layout"] == [0, 1] and variant["alt"] == [[0, 2]], f"(0,1) variants: {variant['layout']} + alt {variant['alt']}")
ok(close(variant["x"], 2.0) and len(variant["variants"]) == 2, "(0,1) keeps the first variant's geometry")
ok(close(variant["variants"][1]["x"], 3.0), "the third choice is a variant further right")

knob = small["encoders"][0]
ok(knob["encoder"] == 0 and knob["direction"] == 0, "encoder index and direction come from labels[0]")
ok(close(knob["x"], 4.0) and close(knob["y"], 2.0), "the knob is at its KLE position")

# ------------------------------------------------------------------ packing
labels = lily["layouts"]["labels"]
ok(labels == ["Left Encoder", "Right Encoder"], "the Lily58 has two boolean options")
ok(pack_options([0, 0], labels) == 0, "both options off packs to 0")
ok(pack_options([1, 0], labels) == 2, "the first option occupies the high bit")
ok(pack_options([0, 1], labels) == 1, "the last option occupies the low bit")
ok(pack_options([1, 1], labels) == 3, "both options on packs to 3")
ok(unpack_options(2, labels) == [1, 0], "unpacking is the exact inverse")
ok(unpack_options(0xFFFFFFFF, labels) == [1, 1], "high bits past the options are ignored")
ok([pack_options(unpack_options(value, labels), labels) for value in range(4)] == [0, 1, 2, 3],
   "pack(unpack(v)) == v for every value")

# VIA stores the choices backwards: the last option owns the lowest bits, so a select after a
# boolean must be read from the right first.
mixed = ["Boolean", ["Select", "one", "two", "three", "four"]]
ok(pack_options([1, 3], mixed) == 0b111, "1 bit then 2 bits packs to 0b111")
ok(unpack_options(0b01, mixed) == [0, 1], "0b01 is select=1, not boolean=1")
ok(unpack_options(0b100, mixed) == [1, 0], "0b100 is boolean=1")
ok([pack_options(unpack_options(value, mixed), mixed) for value in range(8)] == list(range(8)),
   "round trip over every mixed value")

ok(pack_options([], []) == 0 and unpack_options(0, []) == [], "no layout options means no bits")
ok(pack_options([True, False], labels) == 2, "booleans are accepted as choices")

for bad, why in (([[0], labels], "too few values"),
                 (([0, 0, 0], labels), "too many values"),
                 (([2, 0], labels), "a choice wider than its bits"),
                 (([-1, 0], labels), "a negative choice"),
                 ((["1", 0], labels), "a non-integer choice")):
    try:
        pack_options(*bad)
        ok(False, f"{why} raises")
    except ValueError:
        ok(True, f"{why} raises ValueError")

try:
    unpack_options(-1, labels)
    ok(False, "a negative bitfield raises")
except ValueError:
    ok(True, "a negative bitfield raises ValueError")

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    sys.exit(1)
print("all good")
