"""Image quality pipeline (companion/imgproc.py): scaling, sharpening, RGB565 palettes, and that QMK's own converter
keeps the palette we pick exactly. Also the cover art path: companion packets, firmware reply flags, editor preview."""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import io
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from studio import codegen
from studio import server
from companion import imgproc
from companion import lily58_lcd_companion as comp

sys.path.insert(0, str(server.QMK_HOME / "lib" / "python"))
from qmk.painter import convert_requested_format, valid_formats  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("OK   " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def photo(w=320, h=320, seed=1):
    """Gradients + thin lines + small detail: needs more than 256 colours and punishes blurry scaling."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (x * 255 // w, y * 255 // h, (x + y) * 255 // (w + h))
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x0, y0 = rnd.randrange(w), rnd.randrange(h)
        d.line((x0, y0, rnd.randrange(w), rnd.randrange(h)), fill=(rnd.randrange(256), 0, rnd.randrange(256)), width=2)
    return im


def rgb_bytes(im):
    return im.convert("RGB").tobytes()


def colors(im):
    return len(im.convert("RGB").getcolors(1 << 20))


src = photo()

# ---- 565 snap ----
s = imgproc.to565(Image.new("RGB", (1, 1), (255, 131, 7))).getpixel((0, 0))
check("to565 matches QMK's 565 expand", s == ((255 >> 3) << 3 | 255 >> 5, (131 >> 2) << 2 | 131 >> 6, (7 >> 3) << 3 | 7 >> 5), str(s))

# ---- palettes vs QMK's real converter ----
for fmt, n in (("pal256", 256), ("pal16", 16)):
    for dither in (False, True):
        q = imgproc.quantize([imgproc.process(src, (100, 100), True, True, 50)], n, dither)[0]
        back = convert_requested_format(q, valid_formats[fmt]).convert("RGB")
        check(f"{fmt} dither={dither}: <= {n} colours and QMK's converter keeps every pixel", colors(q) <= n and rgb_bytes(back) == rgb_bytes(q))
frames = [imgproc.process(src.rotate(20 * k), (80, 80), True, False, 40) for k in range(5)]
out = imgproc.quantize(frames, 256, False)
shared = set()
for f in out:
    shared |= {c for _, c in f.getcolors(1 << 16)}
check("animation: one palette of <= 256 colours across all frames", len(shared) <= 256, str(len(shared)))
check("animation: QMK keeps each frame exactly",
      all(rgb_bytes(convert_requested_format(f, valid_formats["pal256"]).convert("RGB")) == rgb_bytes(f) for f in out))
art = Image.new("RGB", (16, 16), (8, 4, 248))
ImageDraw.Draw(art).rectangle((4, 4, 11, 11), fill=(248, 252, 0))
check("pixel art that already fits stays exact", rgb_bytes(imgproc.quantize([art], 16, True)[0]) == rgb_bytes(imgproc.to565(art)))

# ---- dithering helps gradients ----
grad = Image.new("RGB", (128, 16))
for x in range(128):
    for y in range(16):
        grad.putpixel((x, y), (x * 2, x * 2, x * 2))
ref = imgproc.to565(grad)
banded = imgproc.quantize([grad], 4, False)[0]
dith = imgproc.quantize([grad], 4, True)[0]
avg = lambda im: [sum(im.getpixel((x, y))[0] for y in range(16)) / 16 for x in range(128)]
err = lambda im: sum(abs(a - b) for a, b in zip(avg(im), avg(ref))) / 128
check("dither keeps a gradient's average tone (column error drops)", err(dith) < err(banded) * 0.6, f"{err(dith):.1f} vs {err(banded):.1f}")

# ---- sharpen / gamma-correct scaling ----
check("sharpen 0 is a no-op", rgb_bytes(imgproc.sharpen(src, 0)) == rgb_bytes(src))
soft = imgproc.process(src, (80, 80), True, False, 0)
sharp = imgproc.process(src, (80, 80), True, False, 80)
edge = lambda im: sum(abs(im.getpixel((x, y))[0] - im.getpixel((x + 1, y))[0]) for y in range(80) for x in range(79))
check("sharpen raises edge contrast", edge(sharp) > edge(soft) * 1.1, f"{edge(sharp)} vs {edge(soft)}")
flat = Image.new("RGB", (60, 60), (120, 30, 200))
check("gamma-correct scaling leaves a flat colour unchanged",
      all(abs(a - b) <= 1 for a, b in zip(imgproc.resize(flat, (17, 17), True, True).getpixel((8, 8)), (120, 30, 200))))
stripes = Image.new("RGB", (64, 64))
for x in range(0, 64, 2):
    ImageDraw.Draw(stripes).line((x, 0, x, 63), fill=(255, 255, 255))
g_lin = imgproc.resize(stripes, (16, 16), True, True).getpixel((8, 8))[0]
g_srgb = imgproc.resize(stripes, (16, 16), True, False).getpixel((8, 8))[0]
check("gamma-correct: 50% white/black stripes average to perceptual mid-grey (~186), not 128", 175 <= g_lin <= 195 and g_srgb < 140, f"{g_lin} vs {g_srgb}")
rgba = Image.new("RGBA", (40, 40), (255, 0, 0, 0))
ImageDraw.Draw(rgba).rectangle((10, 10, 29, 29), fill=(255, 0, 0, 255))
edge_px = imgproc.resize(rgba, (10, 10), True, True).getpixel((2, 5))
check("gamma-correct scaling with alpha: no dark fringe on transparent edges", edge_px[0] >= 250 and edge_px[3] > 0, str(edge_px))
check("nearest-neighbour ignores sharpen/linear (pixel art)", rgb_bytes(imgproc.process(art, (32, 32), False, True, 100)) == rgb_bytes(art.resize((32, 32), Image.NEAREST)))

# ---- cover art: companion packets, firmware flags, preview ----
buf = io.BytesIO()
src.save(buf, format="PNG")
raw = buf.getvalue()
img = comp.cover_image(raw, 60, 60, 50, True, True)
pk = comp.encode_cover_packets(raw, 60, 60, 3, 50, 3)
pal = b"".join(p[5:5 + p[4]] for p in pk if p[1] == 0x02)
pix = b"".join(p[5:5 + p[4]] for p in pk if p[1] == 0x03)
dec = bytearray()
for i in pix[:60 * 60]:
    v = int.from_bytes(pal[i * 2:i * 2 + 2], "big")
    r, g, b = v >> 11, (v >> 5) & 63, v & 31
    dec += bytes(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))
check("cover packets decode to exactly cover_image() (what the preview shows)", bytes(dec) == rgb_bytes(img))
check("cover flags change the output", rgb_bytes(comp.cover_image(raw, 60, 60)) != rgb_bytes(img))
server._NP_CACHE["raw_img"] = raw
prev = Image.open(io.BytesIO(server.cover_preview({"w": "60", "h": "60", "sharpen": "50", "linear": "1", "dither": "1"})))
check("cover preview endpoint == companion output", rgb_bytes(prev) == rgb_bytes(img))
norm = codegen.normalize({"screens": {"left": {"elements": [{"type": "cover", "w": 90, "h": 90, "scale": 1, "sharpen": 70, "linear": True, "dither": True}]}}},
                         server.load_fonts(), server.load_images())
src_c, cfg = codegen.generate(norm, server.load_fonts(), {})
check("firmware reports cover sharpen/flags to the companion",
      "#define STUDIO_COVER_SHARPEN 70" in cfg + src_c and "#define STUDIO_COVER_FLAGS 3" in cfg + src_c and "data[5] = STUDIO_COVER_SHARPEN" in src_c)
old = codegen.normalize({"screens": {"left": {"elements": [{"type": "cover"}, {"type": "image", "asset": "x"}]}}}, server.load_fonts(), server.load_images())
c0 = old["screens"]["left"]["elements"][0]
check("old layouts get no sharpen, sRGB scaling and no dither by default", (c0["sharpen"], c0["linear"], c0["dither"]) == (0, False, False))

print(f"\n{len(FAILS)} failed" if FAILS else "\nall image quality tests passed")
sys.exit(1 if FAILS else 0)
