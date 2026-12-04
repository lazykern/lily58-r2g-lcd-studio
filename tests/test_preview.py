"""Check the browser preview logic in web/*.js against the firmware side.

Runs the page's scripts in Node with a stub DOM, then compares:
  - HSV->RGB against QMK's real quantum/color.c (compiled natively; pass the binary path as argv[1])
  - '#rrggbb' -> QMK HSV against codegen.qmk_hsv
  - element clamping against codegen.normalize on fuzzed elements
  - text width / sanitize against qff.py
    python3 test_preview.py /path/to/colortest
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from studio import server  # re-execs under qmk python
from studio import codegen
from studio import qff

HERE = Path(__file__).resolve().parent.parent / "studio"
colortest = sys.argv[1]
random.seed(7)

fonts = server.load_fonts()
font_list = [{"id": k, "name": v["name"], "builtin": True, **v["data"]} for k, v in fonts.items()]
images = {"a" * 40: {"w": 50, "h": 30, "frames": 3}, "b" * 40: {"w": 300, "h": 90, "frames": 1}}

# ---- fuzz elements ----
def rnd():
    return random.choice([random.randint(-50, 400), random.uniform(-5, 300), "abc", None, 0, 135, 240])

types = ["text", "value", "layer", "layername", "lock", "os", "rgbmode", "bar", "graph", "rect", "image", "keymap"]
els = []
for i in range(600):
    t = random.choice(types)
    el = {"id": f"e{i}", "type": t, "x": rnd(), "y": rnd(), "w": rnd(), "h": rnd(), "font": random.choice(["px18", "px24", "nope"]),
          "count": rnd(), "cellW": rnd(), "step": rnd(), "lines": rnd(), "gap": rnd(), "style": random.choice(["box", "underline", "glyph"]), "mode": random.choice(["all", "current", None]), "rot": random.choice([0, 90, 180, 270, 45, None]), "flipH": random.choice([True, 0]),
          "max": rnd(), "every": rnd(), "scale": random.choice([0.5, 1, 2, 3, 7.3, 100, -1]), "asset": random.choice(list(images)),
          "text": random.choice(["Hello", "x" * 60, "café ☃", ""]), "source": "wpm",
          "scope": random.choice(["board", "left", "right", "both", None]), "pitch": rnd(), "legends": random.choice([True, 0, "yes", None]),
          "legendSize": random.choice([0, 1, 2, 3, 9, -1, "2", None]), "knobs": random.choice([True, False, 0, None])}
    els.append(el)

colors = ["#%06x" % random.randint(0, 0xFFFFFF) for _ in range(300)] + ["#000000", "#ffffff", "#ff0000", "#505050"]
texts = ["LAYER", "WPM:72", "Hello ☃ world", "~`!@#$%^&*()", "éè"]
clocks = ["HH:mm", "HH:mm:ss", "h:mm A", "hh A", "ddd D MMM", "DD/MM/YYYY", "YY-M-D", "[Today:] H.mm ☃ 5%", "[MMM]MMM"]


KEYMAPS = [(p, g, s, kn) for kn in (True, False) for s in ("board", "left", "right") for p in (4, 5, 6, 7, 8, 12, 17, 18) for g in (0, 1, 2)]
SCOPES = ["board", "left", "right"]
MIXES = [(random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)) for _ in range(400)] + [(0, 255, 255), (255, 0, 255), (10, 10, 128), (200, 40, 128)]
RINGS = [(40, 5, "gauge"), (60, 6, "full"), (31, 15, "half"), (8, 1, "gauge"), (135, 30, "gauge"), (51, 25, "full"), (21, 1, "full")]
POLAR = [(random.randint(0, 134), random.randint(0, 239), random.randint(0, 67), random.randint(-400, 800)) for _ in range(300)]
LINES = [(random.randint(0, 134), random.randint(0, 239), random.randint(0, 134), random.randint(0, 239)) for _ in range(120)] + [(5, 5, 5, 5), (0, 0, 134, 0), (3, 9, 3, 2)]
ACLOCKS = [(0, 0, 15), (10, 20, 51), (32, 100, 71), (0, 0, 135), (60, 150, 51)]
MARQ = [(t, w, st) for t in ("", "short", "Daft Punk - Harder, Better, Faster, Stronger", "x" * 60, "Meme ?") for w in (30, 70, 135) for st in (0, 1, 7, 19, 44, 120)]
SLIDES = [(random.randint(0, 2**31), 3) for _ in range(50)]


def ref_clock(fmt, t):  # reference for what the generated C prints (printf semantics of codegen.CLOCK_C)
    y, mo, d, wd, hr, mi, se = t
    h12 = hr % 12 or 12
    val = {"YYYY": f"{y:04d}", "YY": f"{y % 100:02d}", "MMM": codegen.MONTHS[mo - 1], "MM": f"{mo:02d}", "M": str(mo), "DD": f"{d:02d}", "D": str(d),
           "ddd": codegen.WDAYS[wd], "HH": f"{hr:02d}", "H": str(hr), "hh": f"{h12:02d}", "h": str(h12), "mm": f"{mi:02d}", "ss": f"{se:02d}",
           "A": "AM" if hr < 12 else "PM"}
    out, pos = "", 0
    for m in codegen.CLOCK_TOKEN.finditer(fmt):
        out += qff.sanitize(f18, fmt[pos:m.start()])
        out += qff.sanitize(f18, m.group(0)[1:-1]) if m.group(0).startswith("[") else val[m.group(0)]
        pos = m.end()
    return out + qff.sanitize(f18, fmt[pos:])


f18 = fonts["px18"]["data"]

script = "\n".join((HERE / "web" / f"{n}.js").read_text() for n in re.findall(r'<script src="/web/(\w+)\.js"', (HERE / "web" / "index.html").read_text()))
harness = """
const stub = new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : k === "then" ? undefined : stub), apply: () => stub, set: () => true });
globalThis.document = stub; globalThis.window = stub; globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.fetch = () => Promise.reject(new Error("offline")); globalThis.devicePixelRatio = 1;
globalThis.ImageData = class {}; globalThis.Image = class {};
""" + script + """
const input = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
S.fonts = Object.fromEntries(input.fonts.map((f) => [f.id, f])); S.images = input.images; S.keys = input.keys; S.meta.knobMatrix = input.knobMatrix;
const out = {
  rgb: input.hsv.map((x) => hsvToRgb(x)),
  hsv: input.colors.map(hexToHsv),
  els: input.els.map((e) => clampEl(JSON.parse(JSON.stringify(e)))),
  widths: input.texts.map((t) => { const f = S.fonts.px18; const s = sanitize(f, t); return [s, textWidth(f, s)]; }),
  keymaps: input.keymaps.map(([p, g, s, kn]) => keymapGeometry(p, g, s, kn)),
  maxPitch: [true, false].flatMap((kn) => ["board", "left", "right"].map((s) => [keymapMaxPitch(s, kn), keymapKeys(s, kn)])),
  mixes: input.mixes.map(([a, b, lv]) => mixU8(a, b, lv)),
  rings: input.rings.map(([d, t, shape]) => ringPixels(d, t, ...SHAPES[shape])),
  polar: input.polar.map(([cx, cy, len, deg]) => polar(cx, cy, len, deg)),
  lines: input.lines.map(([a, b, c, e]) => linePixels(a, b, c, e)),
  aclocks: input.aclocks.map(([x, y, d]) => aclockGeometry(x, y, d)),
  marquee: input.marquee.map(([text, maxw, step]) => marqueeWindow(S.fonts.px18, text, maxw, step)),
  slides: input.slides.map(([period]) => (Math.imul(period, 2654435761) >>> 0) >>> 12),
  clocks: input.clocks.map((f) => [clockText(f, S.fonts.px18, null), clockText(f, S.fonts.px18, new Date(2026, 0, 5, 9, 7, 3)),
                                   clockText(f, S.fonts.px18, new Date(2026, 11, 27, 23, 59, 59))]),
};
console.log(JSON.stringify(out));
"""
hsv_rows = [list(map(int, ln.split())) for ln in subprocess.run([colortest], capture_output=True, text=True).stdout.splitlines()]
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "h.js").write_text(harness)
    (Path(td) / "in.json").write_text(json.dumps({"fonts": font_list, "images": images, "els": els, "colors": colors, "texts": texts, "hsv": [r[:3] for r in hsv_rows], "clocks": clocks,
                                       "keys": [list(k) for k in codegen.KEYS], "knobMatrix": codegen.KNOB_MATRIX, "keymaps": KEYMAPS, "mixes": MIXES, "rings": RINGS, "polar": POLAR, "lines": LINES, "aclocks": ACLOCKS, "marquee": MARQ, "slides": SLIDES}))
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

# clock: placeholder == codegen's, and formatted text == what the C printf produces
for f, (ph, t1, t2) in zip(clocks, out["clocks"]):
    assert ph == codegen.clock_parts(f, f18)[2], (f, ph, codegen.clock_parts(f, f18)[2])
    assert t1 == ref_clock(f, (2026, 1, 5, 0, 9, 7, 3)), (f, t1)      # Mon 5 Jan 2026 09:07:03
    assert t2 == ref_clock(f, (2026, 12, 27, 6, 23, 59, 59)), (f, t2)  # Sun 27 Dec 2026 23:59:59

# key map geometry and colour mix
for (kn, s), (mp, keys) in zip([(kn, s) for kn in (True, False) for s in SCOPES], out["maxPitch"]):
    assert mp == codegen.keymap_max_pitch(s, kn) and keys == codegen.keymap_keys(s, kn), (s, kn, mp, keys)
assert len(codegen.keymap_keys("board", False)) == len(codegen.KEYS) - 2
assert len(codegen.keymap_keys("left")) + len(codegen.keymap_keys("right")) == len(codegen.KEYS)
for (pitch, gap, scope, kn), js in zip(KEYMAPS, out["keymaps"]):
    rects, w, h = codegen.keymap_geometry(pitch, gap, scope, kn)
    assert [tuple(r) for r in js["rects"]] == rects and (js["w"], js["h"]) == (w, h), (pitch, gap, scope)
    assert js["keys"] == codegen.keymap_keys(scope, kn)
    assert pitch > codegen.keymap_max_pitch(scope, kn) or w <= 135, (pitch, scope, w)
    assert all(r[2] >= 1 and r[3] >= 1 for r in rects)
for (a, b, lv), js in zip(MIXES, out["mixes"]):
    assert js == codegen.mix(a, b, lv), (a, b, lv, js, codegen.mix(a, b, lv))
# geometry (ring/analog clock/marquee/slideshow): JS must equal the python reference exactly
for (d, t, shape), js in zip(RINGS, out["rings"]):
    ref = codegen.ring_pixels(d, t, *codegen.SHAPES[shape])
    assert [tuple(px) for px in js] == ref, (d, t, shape, len(js), len(ref))
    assert len(set(ref)) == len(ref) and all(0 <= x < d and 0 <= y < d for x, y in ref)
for args, js in zip(POLAR, out["polar"]):
    assert tuple(js) == codegen.polar(*args), (args, js, codegen.polar(*args))
for args, js in zip(LINES, out["lines"]):
    assert [tuple(px) for px in js] == codegen.line_pixels(*args), args
for (x, y, d), js in zip(ACLOCKS, out["aclocks"]):
    ref = codegen.aclock_geometry(x, y, d)
    assert js["cx"] == ref["cx"] and js["cy"] == ref["cy"] and [tuple(px) for px in js["face"]] == ref["face"], (x, y, d)
    assert [tuple(t) for t in js["ticks"]] == [tuple(t) for t in ref["ticks"]]
    assert (js["hour"], js["min"], js["sec"]) == (ref["hour"], ref["min"], ref["sec"])
for (text, w, st), js in zip(MARQ, out["marquee"]):
    assert js == codegen.marquee_window(f18, qff.sanitize(f18, text), w, st), (text, w, st, js)
for (period, _), js in zip(SLIDES, out["slides"]):
    assert js == ((period * 2654435761) & 0xFFFFFFFF) >> 12, (period, js)

# ...and the generated C itself, compiled natively, prints the same
csrc = ["#include <stdio.h>", "#include <stdint.h>",
        "static struct { uint16_t year; uint8_t month, day, wday, hour, min, sec; } st;",
        "static const char *const months[] = {" + ", ".join(codegen.c_str(m) for m in codegen.MONTHS) + "};",
        "static const char *const wdays[] = {" + ", ".join(codegen.c_str(d) for d in codegen.WDAYS) + "};",
        "int main(void) { char b[96];"]
for t in ((2026, 1, 5, 0, 9, 7, 3), (2026, 12, 27, 6, 23, 59, 59)):
    csrc.append("st.year = %d; st.month = %d; st.day = %d; st.wday = %d; st.hour = %d; st.min = %d; st.sec = %d;" % t)
    for f in clocks:
        fmt, args, _ = codegen.clock_parts(f, f18)
        csrc.append(f"snprintf(b, sizeof(b), {codegen.c_str(fmt)}{''.join(', ' + a for a in args)}); puts(b);")
csrc.append("return 0; }")
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "clock.c").write_text("\n".join(csrc))
    subprocess.run(["gcc", "-Wall", "-Werror", "-Wno-format-truncation", "-o", f"{td}/clock", f"{td}/clock.c"], check=True)
    c_out = subprocess.run([f"{td}/clock"], capture_output=True).stdout.decode().splitlines()
expected = [ref_clock(f, t) for t in ((2026, 1, 5, 0, 9, 7, 3), (2026, 12, 27, 6, 23, 59, 59)) for f in clocks]
assert c_out == expected, [(a, b) for a, b in zip(c_out, expected) if a != b]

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
    for k in ("x", "y", "w", "h", "count", "step", "cellW", "lines", "gap", "scope", "pitch", "legends", "legendSize", "knobs"):
        if k in py2:
            assert js.get(k) == py2[k], (raw["type"], k, js.get(k), py2[k], raw)
    checked += 1
print(f"OK  preview matches firmware: {len(hsv_rows)} colors vs color.c, {len(colors)} hex->hsv, {len(texts)} text widths, {checked} fuzzed elements, "
      f"{len(clocks)} clock formats (JS + compiled C), {len(RINGS)} rings, {len(ACLOCKS)} analog clocks, {len(MARQ)} marquee windows, "
      f"{len(POLAR)} polar points, {len(LINES)} lines, {len(KEYMAPS)} key map sizes, {len(MIXES)} colour mixes (JS == python)")
