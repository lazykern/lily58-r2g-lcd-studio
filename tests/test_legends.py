"""Key legends: legends.label()/last_key() (Python), the generated C (firmware) and web/legends.js (preview) must agree.

Labels are compared for every keycode on every OS; last_key() over keycode/mod combos; legend_draw() pixel for pixel.
Needs cc and node.
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from studio import codegen
from studio import legends

ROOT = Path(__file__).resolve().parent.parent / "studio"
FAILS = []


def check(name, ok, detail=""):
    print(("OK   " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


random.seed(7)
LAST_CASES = [(kc, m) for kc in [*range(0x00, 0x100), 0x106, 0x21E, 0x5221, 0x7E40] for m in (0, 0x01, 0x02, 0x04, 0x08, 0x0A, 0x20, 0x80, 0xFF)]
DRAW_CASES = [(kc, os_, w, h, sz) for sz in range(4) for kc in [0x04, 0x28, 0x2A, 0xE3, 0xE2, 0x50, 0x106, 0x5221, 0x7700, 0x7E00, 0x2C, 0xA8, 0x3A, 0x45]
              for os_ in range(3) for (w, h) in ((7, 7), (8, 8), (10, 10), (15, 15), (17, 17), (24, 17), (30, 20))]


def py_label_rows():
    out = []
    for oi, o in enumerate(legends.OSES):
        for kc in range(0x10000):
            f, t = legends.label(kc, o)
            out.append(f"{oi} {kc} {','.join(map(str, f))} {t[0] if t else 0}")
    return out


def py_last_rows():
    return [f"{oi} {kc} {m} {','.join(map(str, legends.last_key(kc, m, o)))}" for oi, o in enumerate(legends.OSES) for kc, m in LAST_CASES]


def c_outputs(tmp: Path):
    src = tmp / "leg.c"
    src.write_text("\n".join([
        "#include <stdint.h>", "#include <stdio.h>", "#include <string.h>", "#include <stdbool.h>",
        "static void fill(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t a, uint8_t b, uint8_t c) { printf(\"P %d %d %d %d\\n\", x, y, w, h); }",
        legends.c_tables(), codegen.LEGEND_DRAW_C,
        "int main(int argc, char **argv) {",
        "  if (argv[1][0] == 'l') { for (int o = 0; o < 3; o++) for (int kc = 0; kc < 0x10000; kc++) { uint8_t f[4], t; uint8_t n = legend_label(kc, o, f, &t);",
        "    printf(\"%d %d \", o, kc); for (int i = 0; i < n; i++) printf(i ? \",%d\" : \"%d\", f[i]); printf(\" %d\\n\", t); } return 0; }",
        "  unsigned kc, m, o, w, h;",
        "  if (argv[1][0] == 's') { for (int kc = 0; kc < 0x10000; kc++) for (int st = 0; st < 4; st++) printf(\"%d %d %d\\n\", kc, st, legend_state_kc(kc, st & 1, st >> 1)); return 0; }",
        "  if (argv[1][0] == 'k') { while (scanf(\"%u %u %u\", &o, &kc, &m) == 3) { uint8_t out[8]; uint8_t n = legend_last(kc, m, o, out);",
        "    printf(\"%u %u %u \", o, kc, m); for (int i = 0; i < n; i++) printf(i ? \",%d\" : \"%d\", out[i]); printf(\"\\n\"); } return 0; }",
        "  unsigned sz; while (scanf(\"%u %u %u %u %u\", &kc, &o, &w, &h, &sz) == 5) { printf(\"D %u %u %u %u %u\\n\", kc, o, w, h, sz); legend_draw(0, 0, w, h, kc, o, sz, 0, 0, 0); }",
        "  return 0; }",
    ]))
    exe = tmp / "leg"
    subprocess.run(["cc", "-O1", "-w", "-o", str(exe), str(src)], check=True)
    run = lambda mode, inp="": subprocess.run([str(exe), mode], input=inp, capture_output=True, text=True, check=True).stdout.splitlines()
    return (run("l"), run("s"), run("k", "".join(f"{oi} {kc} {m}\n" for oi in range(3) for kc, m in LAST_CASES)),
            run("d", "".join(f"{kc} {o} {w} {h} {sz}\n" for kc, o, w, h, sz in DRAW_CASES)))


def js_outputs(tmp: Path):
    (tmp / "meta.json").write_text(json.dumps(legends.meta()))
    (tmp / "cases.json").write_text(json.dumps({"last": LAST_CASES, "draw": DRAW_CASES, "oses": list(legends.OSES)}))
    js = tmp / "run.js"
    js.write_text(f"""
const fs = require("fs");
globalThis.S = {{ meta: {{ legends: JSON.parse(fs.readFileSync({json.dumps(str(tmp / 'meta.json'))}, "utf8")) }} }};
globalThis.sanitize = (font, s) => s;
eval(fs.readFileSync({json.dumps(str(ROOT / 'web' / 'legends.js'))}, "utf8") + "; globalThis.LJ = {{ legendLabel, legendLast, legendDraw, legendStateKc }};");
const C = JSON.parse(fs.readFileSync({json.dumps(str(tmp / 'cases.json'))}, "utf8")), out = [];
const mode = process.argv[2];
if (mode === "l") C.oses.forEach((o, oi) => {{ for (let kc = 0; kc < 0x10000; kc++) {{ const [f, t] = LJ.legendLabel(kc, o); out.push(`${{oi}} ${{kc}} ${{f.join(",")}} ${{t[0] || 0}}`); }} }});
if (mode === "s") for (let kc = 0; kc < 0x10000; kc++) for (let st = 0; st < 4; st++) out.push(`${{kc}} ${{st}} ${{LJ.legendStateKc(kc, st & 1, st >> 1)}}`);
if (mode === "k") C.oses.forEach((o, oi) => C.last.forEach(([kc, m]) => out.push(`${{oi}} ${{kc}} ${{m}} ${{LJ.legendLast(kc, m, o).join(",")}}`)));
if (mode === "d") C.draw.forEach(([kc, oi, w, h, sz]) => {{ out.push(`D ${{kc}} ${{oi}} ${{w}} ${{h}} ${{sz}}`);
  LJ.legendDraw({{ fill: (x, y, ww, hh) => out.push(`P ${{x}} ${{y}} ${{ww}} ${{hh}}`) }}, 0, 0, w, h, kc, C.oses[oi], [0, 0, 0], sz); }});
process.stdout.write(out.join("\\n") + "\\n");
""")
    run = lambda mode: subprocess.run(["node", str(js), mode], capture_output=True, text=True, check=True).stdout.splitlines()
    return run("l"), run("s"), run("k"), run("d")


def first_diff(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return f"line {i}: {x!r} vs {y!r}"
    return f"lengths {len(a)} vs {len(b)}"


def main():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        py_l, py_k = py_label_rows(), py_last_rows()
        py_s = [f"{kc} {st} {legends.state_kc(kc, bool(st & 1), bool(st >> 1))}" for kc in range(0x10000) for st in range(4)]
        c_l, c_s, c_k, c_d = c_outputs(tmp)
        js_l, js_s, js_k, js_d = js_outputs(tmp)
    check("C labels == Python, every keycode x OS", c_l == py_l, first_diff(c_l, py_l))
    check("JS labels == Python, every keycode x OS", js_l == py_l, first_diff(js_l, py_l))
    check("C last key == Python", c_k == py_k, first_diff(c_k, py_k))
    check("JS last key == Python", js_k == py_k, first_diff(js_k, py_k))
    check("JS legend_draw pixels == C", js_d == c_d, first_diff(js_d, c_d))
    check("C state_kc == Python, every keycode x shift x num lock", c_s == py_s, first_diff(c_s, py_s))
    check("JS state_kc == Python, every keycode x shift x num lock", js_s == py_s, first_diff(js_s, py_s))
    check("Shift shows 1 as ! (A stays A), Num Lock off turns KP1 into End", legends.label(legends.state_kc(0x1E, True, True), "mac")[0] == legends.codes("!")
          and legends.state_kc(0x59, False, False) == 0x4D and legends.state_kc(0x04, True, True) == 0x04)
    check("legend_draw draws something for common keys", sum(1 for x in c_d if x.startswith("P")) > 500)
    blocks, cur = {}, None
    for line in c_d:
        if line.startswith("D"):
            cur = tuple(map(int, line.split()[1:])); blocks[cur] = []
        else:
            blocks[cur].append(tuple(map(int, line.split()[1:])))
    inside = all(0 <= x and 0 <= y and x + pw <= w and y + ph <= h for (kc, o, w, h, sz), px in blocks.items() for x, y, pw, ph in px)
    check("legends stay inside the key at every size", inside)
    sc = lambda k: blocks[k][0][2] if blocks[k] else 0
    check("size picks the pixel scale: A on a 15px key at 1x/2x/3x", [sc((0x04, 0, 15, 15, s)) for s in (1, 2, 3)] == [1, 2, 3])
    check("too big steps down: F12 on 15px at 3x falls to 1x full label", sc((0x45, 0, 15, 15, 3)) == 1 and len(blocks[(0x45, 0, 15, 15, 3)]) > 20)

    L = lambda kc, o: legends.label(kc, o)[0]
    I = legends.I
    check("mac GUI is ⌘, Windows ⊞, Linux ◆", L(0xE3, "mac") == [I["CMD"]] and L(0xE3, "win") == [I["WIN"]] and L(0xE3, "linux") == [I["SUPER"]])
    check("mac Alt is ⌥", L(0xE2, "mac") == [I["OPT"]])
    check("Enter / Bksp / Tab / arrows are glyphs", [L(k, "win") for k in (0x28, 0x2A, 0x2B, 0x50)] == [[I["ENTER"]], [I["BKSP"]], [I["TAB"]], [I["LEFT"]]])
    check("KC_A -> A, KC_1 -> 1", L(0x04, "mac") == legends.codes("A") and L(0x1E, "mac") == legends.codes("1"))
    check("S(KC_1) -> !", L(0x21E, "mac") == legends.codes("!"))
    check("MO(1) -> MO1, tiny layer glyph", legends.label(0x5221, "mac") == (legends.codes("MO1"), [I["LAYER"]]))
    check("last key Cmd+C on mac is ⌘C", legends.last_key(0x06, 0x08, "mac") == [I["CMD"], ord("C")])
    check("last key right Ctrl+Alt+C on Windows", legends.last_key(0x06, 0x50, "win") == [I["CTRLW"], I["ALTW"], ord("C")])
    check("qp_text uses the glyph when the font has it, else the word",
          legends.qp_text([I["CMD"], ord("C")], {"⌘"}) == "⌘C" and legends.qp_text([I["CMD"], ord("C")], set()) == "Cmd+C")
    check("every glyph is 5 rows of equal width", all(len(g) == 5 and len({len(r) for r in g}) == 1 for g in legends.meta()["glyphs"].values()))

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall legend tests passed")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
