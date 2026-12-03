"""Check the browser preview logic in index.html against the firmware side.

Runs the page's <script> in Node with a stub DOM, then compares:
  - HSV->RGB against QMK's real quantum/color.c (compiled natively; pass the binary path as argv[1])
  - '#rrggbb' -> QMK HSV against codegen.qmk_hsv
  - element clamping against codegen.normalize on fuzzed elements
  - text width / sanitize against qff.py
    python3 test_preview.py /path/to/colortest
"""
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import server  # re-execs under qmk python
import codegen
import qff

HERE = Path(__file__).parent
colortest = sys.argv[1]
random.seed(7)

fonts = server.load_fonts()
font_list = [{"id": k, "name": v["name"], "builtin": True, **v["data"]} for k, v in fonts.items()]
images = {"a" * 40: {"w": 50, "h": 30, "frames": 3}, "b" * 40: {"w": 300, "h": 90, "frames": 1}}

# ---- fuzz elements ----
def rnd():
    return random.choice([random.randint(-50, 400), random.uniform(-5, 300), "abc", None, 0, 135, 240])

types = ["text", "value", "layer", "layername", "lock", "os", "rgbmode", "bar", "graph", "rect", "image"]
els = []
for i in range(600):
    t = random.choice(types)
    el = {"id": f"e{i}", "type": t, "x": rnd(), "y": rnd(), "w": rnd(), "h": rnd(), "font": random.choice(["px18", "px24", "nope"]),
          "count": rnd(), "cellW": rnd(), "step": rnd(), "lines": rnd(), "gap": rnd(), "style": random.choice(["box", "underline", "glyph"]), "mode": random.choice(["all", "current", None]), "rot": random.choice([0, 90, 180, 270, 45, None]), "flipH": random.choice([True, 0]),
          "max": rnd(), "every": rnd(), "scale": random.choice([0.5, 1, 2, 3, 7.3, 100, -1]), "asset": random.choice(list(images)),
          "text": random.choice(["Hello", "x" * 60, "café ☃", ""]), "source": "wpm"}
    els.append(el)

colors = ["#%06x" % random.randint(0, 0xFFFFFF) for _ in range(300)] + ["#000000", "#ffffff", "#ff0000", "#505050"]
texts = ["LAYER", "WPM:72", "Hello ☃ world", "~`!@#$%^&*()", "éè"]

script = re.search(r"<script>(.*)</script>", (HERE / "index.html").read_text(), re.S).group(1)
harness = """
const stub = new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : k === "then" ? undefined : stub), apply: () => stub, set: () => true });
globalThis.document = stub; globalThis.window = stub; globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.fetch = () => Promise.reject(new Error("offline")); globalThis.devicePixelRatio = 1;
globalThis.ImageData = class {}; globalThis.Image = class {};
""" + script + """
const input = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
S.fonts = Object.fromEntries(input.fonts.map((f) => [f.id, f])); S.images = input.images;
const out = {
  rgb: input.hsv.map((x) => hsvToRgb(x)),
  hsv: input.colors.map(hexToHsv),
  els: input.els.map((e) => clampEl(JSON.parse(JSON.stringify(e)))),
  widths: input.texts.map((t) => { const f = S.fonts.px18; const s = sanitize(f, t); return [s, textWidth(f, s)]; }),
};
console.log(JSON.stringify(out));
"""
hsv_rows = [list(map(int, ln.split())) for ln in subprocess.run([colortest], capture_output=True, text=True).stdout.splitlines()]
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "h.js").write_text(harness)
    (Path(td) / "in.json").write_text(json.dumps({"fonts": font_list, "images": images, "els": els, "colors": colors, "texts": texts, "hsv": [r[:3] for r in hsv_rows]}))
    res = subprocess.run(["node", str(Path(td) / "h.js"), str(Path(td) / "in.json")], capture_output=True, text=True)
    if res.returncode:
        sys.exit(res.stderr)
    out = json.loads(res.stdout.strip().splitlines()[-1])

# HSV -> RGB565: JS (color.c port + 565 expand) vs real color.c (+ same 565 expand)
def q565(r, g, b):
    r5, g6, b5 = r >> 3, g >> 2, b >> 3
    return [(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)]
bad = [(row, js) for row, js in zip(hsv_rows, out["rgb"]) if q565(*row[3:]) != js]
assert not bad, f"hsv_to_rgb mismatch e.g. {bad[:3]}"

for c, js in zip(colors, out["hsv"]):
    assert ", ".join(map(str, js)) == codegen.qmk_hsv(c), (c, js, codegen.qmk_hsv(c))

f18 = fonts["px18"]["data"]
for t, (s, w) in zip(texts, out["widths"]):
    assert s == qff.sanitize(f18, t) and w == qff.text_width(f18, t), (t, s, w)

checked = 0
for raw, js in zip(els, out["els"]):
    try:
        py = codegen._normalize_element(raw, fonts, images)
    except codegen.LayoutError:
        py = None  # python rejects oversize images; JS must have scaled it down instead
        assert js["w"] <= 135 and js["h"] <= 240, js
        continue
    if py is None:
        continue
    # the JS-clamped element must be a fixed point of the python normalizer, and agree on geometry
    py2 = codegen._normalize_element(js, fonts, images)
    for k in ("x", "y", "w", "h", "count", "step", "cellW", "lines", "gap"):
        if k in py2:
            assert js.get(k) == py2[k], (raw["type"], k, js.get(k), py2[k], raw)
    checked += 1
print(f"OK  preview matches firmware: {len(hsv_rows)} colors vs color.c, {len(colors)} hex->hsv, {len(texts)} text widths, {checked} fuzzed elements")
