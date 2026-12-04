"""The firmware's drawing helpers (line_px, polar, marquee_window) compiled natively and compared with the python
reference that the preview is tested against (test_preview.py: JS == python). Together: JS == python == C.

    python3 test_geometry.py        (needs gcc)
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import random
import subprocess
import tempfile
from pathlib import Path

from studio import codegen
from studio import qff
from studio import server

random.seed(11)
f18 = server.load_fonts()["px18"]["data"]
widths = ",".join(str(f18["glyphs"][chr(i)]["w"] if chr(i) in f18["glyphs"] else 0) for i in range(128))

C = "\n".join([
    "#include <stdio.h>", "#include <stdint.h>", "#include <stdbool.h>", "#include <string.h>", "#include <stdlib.h>",
    "#define LCD_W 135", "#define LCD_H 240",
    "typedef void *painter_device_t; typedef const void *painter_font_handle_t;",
    "static painter_device_t surface;",
    'static bool qp_setpixel(painter_device_t d, uint16_t x, uint16_t y, uint8_t h, uint8_t s, uint8_t v) { printf("%u,%u ", x, y); return true; }',
    f"static const uint8_t W[128] = {{{widths}}};",
    "static int16_t qp_textwidth(painter_font_handle_t f, const char *s) { int w = 0; for (; *s; s++) w += W[(unsigned char)*s]; return w; }",
    "static const int16_t sin1000[360] = {" + ",".join(map(str, codegen.SIN_TABLE)) + "};",
    *codegen.LINE_PX_C, *codegen.POLAR_C, *codegen.MARQUEE_C,
    codegen.MIX_U8_C,
    "int main(int argc, char **argv) {",
    "    if (!strcmp(argv[1], \"line\")) { line_px(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]), atoi(argv[5]), 0, 0, 0); return 0; }",
    "    if (!strcmp(argv[1], \"polar\")) { int16_t x, y; polar(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]), atoi(argv[5]), &x, &y); printf(\"%d %d\", x, y); return 0; }",
    "    if (!strcmp(argv[1], \"mix\")) { printf(\"%u\", mix_u8(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]))); return 0; }",
    "    char out[48]; marquee_window(out, sizeof(out), argv[2], atoi(argv[3]), NULL, strtoul(argv[4], NULL, 10)); printf(\"%s\", out); return 0;",
    "}"])

with tempfile.TemporaryDirectory() as td:
    Path(td, "g.c").write_text(C)
    subprocess.run(["gcc", "-Wall", "-Werror", "-Wno-unused-function", "-o", f"{td}/g", f"{td}/g.c"], check=True)
    run = lambda *a: subprocess.run([f"{td}/g", *map(str, a)], capture_output=True, text=True, check=True).stdout

    n_line = 0
    cases = [(random.randint(0, 134), random.randint(0, 239), random.randint(0, 134), random.randint(0, 239)) for _ in range(150)]
    cases += [(5, 5, 5, 5), (0, 0, 134, 0), (3, 9, 3, 2), (134, 239, 0, 0), (60, 60, 61, 200)]
    for c in cases:
        got = [tuple(map(int, t.split(","))) for t in run("line", *c).split()]
        assert got == codegen.line_pixels(*c), (c, got[:5])
        n_line += 1

    cases = [(random.randint(0, 134), random.randint(0, 239), random.randint(0, 67), random.randint(-400, 800)) for _ in range(400)]
    for c in cases:  # includes negative and >360 degrees
        assert tuple(map(int, run("polar", *c).split())) == codegen.polar(*c), c

    n_marq = 0
    for text in ("", "short", "Daft Punk - Harder, Better, Faster, Stronger", "x" * 28, "a b c d e f g h i j k l m n o p"):
        for maxw in (30, 70, 135):
            for step in (0, 1, 7, 19, 44, 120, 100000):
                assert run("marquee", text, maxw, step) == codegen.marquee_window(f18, text, maxw, step), (text, maxw, step)
                n_marq += 1

    for _ in range(500):  # idle -> hot colour blend: C integer division == python reference, both directions
        a, b, lv = random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)
        assert int(run("mix", a, b, lv)) == codegen.mix(a, b, lv), (a, b, lv)

    # a line drawn by the firmware never leaves the screen even if asked to (bounds guard in line_px)
    off = [tuple(map(int, t.split(","))) for t in run("line", -10, -10, 200, 300).split()]
    assert off and all(0 <= x < 135 and 0 <= y < 240 for x, y in off)

print(f"OK  geometry: {n_line} lines, 400 polar points, {n_marq} marquee windows identical in compiled C and python, plus 500 colour mixes (and JS, via test_preview)")
