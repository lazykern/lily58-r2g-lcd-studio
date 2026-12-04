"""End-to-end check: real fonts, real images, real `qmk compile`. Leaves the keymap stock afterwards.

    python3 test_build.py      (re-execs under qmk's python like server.py)
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import base64
import io
import json
import re
import shutil
import tempfile
from pathlib import Path

from studio import server  # noqa: E402 -- re-execs under qmk python if needed
from PIL import Image, ImageDraw

from studio import codegen
from studio import qff

tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-test-"))
server.DATA_DIR, server.FONTS_DIR, server.IMAGES_DIR = tmp, tmp / "fonts", tmp / "images"
server.LAYOUTS_DIR, server.BUILDS_DIR = tmp / "layouts", tmp / "builds"  # never touch the real history
server.LAYOUT_FILE = tmp / "layout.json"
PRESETS = json.loads((Path(__file__).resolve().parent.parent / "studio" / "presets.json").read_text())


def data_url(frames, fmt="GIF"):
    buf = io.BytesIO()
    if len(frames) > 1:
        frames[0].save(buf, format=fmt, save_all=True, append_images=frames[1:], duration=[120, 80, 200][:len(frames)], loop=0)
    else:
        frames[0].save(buf, format=fmt)
    return "data:image/x;base64," + base64.b64encode(buf.getvalue()).decode()


def sprite(i, size=24, alpha=False):
    im = Image.new("RGBA" if alpha else "RGB", (size, size), (0, 0, 0, 0) if alpha else (20, 20, 40))
    ImageDraw.Draw(im).ellipse([2 + i, 2, size - 3, size - 3 - i], fill=(255, 120 + 40 * i, 60, 255))
    return im


# ---- unit checks ----------------------------------------------------------------------------------------------------
assert codegen.c_str('a"b\\c?é') == '"a\\"b\\\\c\\077\\303\\251"'
f18 = server.load_fonts()["px18"]["data"]
assert qff.sanitize(f18, "Hi☃!") == "Hi?!"
assert qff.text_width(f18, "LAYER") == 52  # matches the rendered Pixellari 18 strip
assert codegen.qmk_hsv("#ff0000") == "0, 255, 255" and codegen.qmk_hsv("accent") == "acc_h, acc_s, 255"

# ---- assets ---------------------------------------------------------------------------------------------------------
anim = server.store_image(data_url([sprite(0), sprite(1), sprite(2)]))
still = server.store_image(data_url([sprite(0, 40, alpha=True)], "PNG"))
assert anim["frames"] == 3 and still["frames"] == 1
# huge uploads are downscaled to the largest placeable size (540x960), keeping aspect, frames and timing
big = server.store_image(data_url([Image.new("RGB", (2000, 1500), (9, 9, 9))], "PNG"))
assert (big["w"], big["h"], big["original"]) == (540, 405, [2000, 1500]), big
big_anim = server.store_image(data_url([sprite(i, 1200) for i in range(3)]))
assert (big_anim["w"], big_anim["h"], big_anim["frames"]) == (540, 540, 3), big_anim
with Image.open(server.IMAGES_DIR / f"{big_anim['id']}.bin") as im:
    assert [(im.seek(i), int(im.info["duration"]))[1] for i in range(im.n_frames)] == [120, 80, 200]

sys_fonts = [f["file"] for f in server.system_fonts()]
jb = next((f for f in sys_fonts if "JetBrainsMonoNerdFontMono-Bold.ttf" in f), None)
ICON = "\uf489" if jb else ""  # nerd-font terminal icon when that font is installed
font_id = server.create_font({"file": jb or next(f for f in sys_fonts if f.endswith(".ttf")), "size": 16, "aa": True, "glyphs": ICON})
font = server.load_fonts()[font_id]["data"]
assert font["bpp"] == 2 and (not ICON or ICON in font["glyphs"])

E = lambda **kw: kw  # noqa: E731
KITCHEN = {
    "format": "rgb565", "splash": False, "sleep": {"mins": 10},
    "accent": {"mode": "layer", "fixed": "#ff8800", "layers": {"1": "#00ff88", "3": "not a color", "99": "#123456"}, "syncRgb": True},
    "screens": {
        "left": {"bg": "#101820", "elements": [
            E(type="text", text="Hi  there", font=font_id, align="left", x=2, y=0, color="#ffcc00"),
            E(type="value", source="wpm", template="{} wpm 100%", font="px18", align="right", x=135, y=20, color="accent"),
            E(type="value", source="val", template="V {}", percent=True, font="px18", x=67, y=40),
            E(type="layer", font="px18", x=0, y=60, count=6, cellW=20, step=22, style="box", labels=["A", "B"]),
            E(type="layer", font="px18", x=0, y=82, count=4, cellW=30, step=33, style="underline"),
            E(type="layer", font="px18", x=0, y=106, count=4, style="color"),
            *[E(type="layer", mode="current", font="px18", x=100, y=60 + 22 * i, cellW=30, style=s, labels=["B", "NAVIGATE"])
              for i, s in enumerate(("box", "glyph", "underline", "color"))],
            E(type="layername", names=["BASE", "NAV", "SYM"], font=font_id, x=67, y=128, color="accent"),
            E(type="lock", lock="scroll", label="SCR", labelOff="scr", font="px18", x=20, y=150),
            E(type="image", asset=anim["id"], scale=2, x=80, y=150, layers=[0, 1]),
            E(type="image", asset=still["id"], scale=1, x=0, y=180, layers=[2]),
            E(type="rect", x=0, y=239, w=135, h=1, color="#ff00ff", filled=True),
            # clock with every token, a [literal], a % sign and a custom-font glyph; conditions of every kind
            E(type="clock", format="[T]YYYY-YY-MMM-MM-M-DD-D ddd HH:H:hh:h:mm:ss A 100%", font="px18", x=67, y=0,
              when={"activity": "active", "activitySecs": 10, "wpmMin": 5, "wpmMax": 200}),
            E(type="clock", format="H:mm ", font=font_id, x=67, y=20, when={"host": "on", "caps": "off", "capsWord": "on"}),
            *[E(type="lock", lock=k, font="px18", x=10 + 15 * i, y=200, when={"mods": ["shift", "gui"]} if i % 2 else {})
              for i, k in enumerate(codegen.LOCKS)],
            *[E(type="value", source=s, template="{}", font="px18", x=120, y=40 + 18 * i, when={"activity": "idle", "activitySecs": 60})
              for i, s in enumerate(("cpu", "ram", "keys", "peakwpm"))],
            E(type="bar", source="cpu", x=0, y=230, w=60, h=4),
            # companion text slots (marquee + plain), encoder, rings, analog clock, slideshow, uptime, blink and page cycling
            E(type="ptext", slot=0, font="px18", x=2, y=2, marquee=True, width=100, speed=6, placeholder="no music"),
            E(type="ptext", slot=3, font="px18", x=130, y=222, align="right"),
            E(type="text", text="a very long scrolling headline that never fits", font="px18", x=0, y=200, marquee=True, width=120),
            E(type="encoder", font="px24", x=67, y=100, cw="VOL+", ccw="VOL-", idle="", hold=500),
            E(type="clock", clockSrc="uptime", format="HH:mm:ss", font="px18", x=67, y=60, when={"blink": True, "blinkMs": 400}),
            E(type="image", asset=anim["id"], w=30, h=30, x=100, y=100, slides=[still["id"]], slideSecs=3,
              when={"cycleN": 2, "cycleSecs": 5, "cycleIdx": 1}),
            E(type="image", asset=still["id"], w=30, h=30, x=100, y=140, slides=[anim["id"], still["id"]], shuffle=True, slideSecs=2,
              smooth=True, sharpen=60, linear=True, dither=True),
            *[E(type="ring", shape=shape, source=src, x=2 + 45 * i, y=100, w=40, thickness=5, color="accent", track="#303030")
              for i, (shape, src) in enumerate((("gauge", "cpu"), ("full", "wpm"), ("half", "temp")))],
            E(type="aclock", x=40, y=150, w=51, seconds=True),
            *[E(type="value", source=src, template="{}", font="px18", x=20, y=20 + 10 * i) for i, src in enumerate(("temp", "vol", "mediapos", "netdown", "netup", "uptime"))],
            *[E(type="lock", lock=k, font="px18", x=10, y=170 + 10 * i) for i, k in enumerate(("micmute", "playing", "paused"))],
            E(type="lock", lock="music", labelPaused="||", pausedColor="#ff8800", font="px18", x=60, y=170, when={"music": "active"}),
            E(type="text", text="idle", font="px18", x=60, y=190, when={"music": "stopped"}),
            E(type="keymap", x=2, y=100, pitch=5, gap=1, mode="heat", decay=40, idle="#101820", hot="accent"),
            E(type="keymap", x=2, y=130, pitch=8, mode="press", hot="#ff8800", when={"layers": [1]}, legends=True),
            E(type="keymap", scope="left", x=0, y=140, pitch=16, legends=True, legendColor="#ffff00", legendSize=3, when={"layers": [2]}),
            E(type="value", source="lastkey", template="> {}", font=font_id, x=0, y=230),
        ]},
        "right": {"bg": "#000000", "elements": [
            E(type="os", font="px24", x=67, y=0, names={"linux": "Tux"}),
            E(type="keymap", scope="right", x=4, y=140, pitch=19, gap=2, legends=True, legendSize=2, knobs=False, mode="press"),
            E(type="rgbmode", font="px18", x=67, y=30, lines=3, gap=18),
            E(type="rgbmode", font=font_id, x=67, y=90, lines=1),
            E(type="bar", source="speed", x=0, y=120, w=135, h=10, direction="right", outline=False),
            E(type="bar", source="backlight", x=0, y=135, w=12, h=60, direction="up"),
            E(type="graph", source="layer", x=20, y=135, w=115, h=60, every=2),
            E(type="rect", x=20, y=200, w=50, h=30, color="#00ff00", filled=False),
            E(type="image", asset=anim["id"], scale=1, x=100, y=200),
            # "fill screen": larger than the screen, rotated + flipped + smooth, hanging off two edges
            E(type="image", asset=still["id"], w=300, h=300, x=-80, y=-30, rot=90, flipH=True, smooth=True, sharpen=40),
        ]},
    },
}
HOSTILE = {
    "format": "nope", "accent": "garbage", "sleep": [1], "screens": {"left": {"bg": "red", "elements": [
        E(type="keymap", pitch=999, gap=-4, x=-50, y=9999, decay=0, mode="nope"),
        E(type="keymap", scope="middle", pitch=-1, legends="yes", legendColor=7),
        E(type="value", source="lastkey", template=5),
        E(type="text", text="x" * 500, font="missing", x=-99, y=99999),
        E(type="bar", x="NaN", y=None, w=9999, h=-5),
        E(type="graph", w=0, h=0),
        E(type="layer", count=99, cellW=200, step=1000),
        E(type="rgbmode", lines=9, gap=-3, y=239),
        E(type="evil", x=1),
        "not an object",
        E(type="image", asset="../../etc/passwd"),
    ]}},
}

# ---- bounds check on every normalized element ----------------------------------------------------------------------
fonts = server.load_fonts()
for layout in [p["layout"] for p in PRESETS.values()] + [KITCHEN, HOSTILE]:
    norm = codegen.normalize(layout, fonts, server.load_images())
    for side in codegen.SIDES:
        for el in norm["screens"][side]["elements"]:
            if el["type"] == "image":  # may hang off-screen; the drawn crop must be inside and non-empty
                x0, y0, x1, y1 = el["crop"]
                assert 0 <= x0 < x1 <= 135 and 0 <= y0 < y1 <= 240, el
            elif "w" in el:
                assert 0 <= el["x"] and el["x"] + el["w"] <= 135 and 0 <= el["y"] and el["y"] + el["h"] <= 240, el
            if el["type"] == "layer":
                extent = el["cellW"] if el["mode"] == "current" else (el["count"] - 1) * el["step"] + el["cellW"]
                assert el["x"] + extent <= 135, el
            if "font" in el and el["type"] != "layer":
                lh = fonts[el["font"]]["data"]["lineHeight"]
                extra = (el["lines"] - 1) * el["gap"] if el["type"] == "rgbmode" else 0
                assert 0 <= el["y"] <= 240 - lh - extra, el
# an image bigger than the screen is built as exactly its visible crop, with the transform applied
cover = codegen.normalize({"screens": {"left": {"elements": [E(type="image", asset=still["id"], w=400, h=400, x=-100, y=-50, rot=90, flipH=True)]}}},
                          fonts, server.load_images())["screens"]["left"]["elements"][0]
assert cover["crop"] == (0, 0, 135, 240)
png = server.flatten_image(codegen.image_key(cover), tmp / "cover")
with Image.open(png) as im:
    assert im.size == (135, 240), im.size
    ref = Image.open(server.IMAGES_DIR / f"{still['id']}.bin").convert("RGBA").transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    ref = ref.transpose(Image.Transpose.ROTATE_270).resize((400, 400), Image.NEAREST)
    bgd = Image.new("RGBA", (400, 400), (0, 0, 0, 255)); bgd.alpha_composite(ref)
    assert im.convert("RGB").tobytes() == bgd.convert("RGB").crop((100, 50, 235, 290)).tobytes()
fmt, args, ph = codegen.clock_parts("[at] H:mm A 5%", f18)
assert (fmt, ph) == ("at %u:%02u %s 5%%", "at -:-- -- 5%") and args[0] == "st.hour", (fmt, args, ph)
assert codegen._conditions({"layers": [1], "when": {"activity": "idle", "activitySecs": 3, "mods": ["ctrl"], "host": "off"}}) == \
    "((0x0002 >> cur_layer) & 1) && (last_input_activity_elapsed() >= 3000UL) && (!st.host_ok) && (st.mods & (MOD_MASK_CTRL))"
assert codegen._conditions({}) == ""
hk = [e for e in codegen.normalize(HOSTILE, fonts, server.load_images())["screens"]["left"]["elements"] if e["type"] in ("keymap", "value")]
assert hk[1]["scope"] == "board" and hk[1]["legends"] is True and hk[1]["legendColor"] == "#ffffff" and hk[1]["legendSize"] == 0 and hk[1]["knobs"] is True, hk[1]
assert hk[2]["source"] == "lastkey", hk[2]
lk = [e for e in codegen.normalize(KITCHEN, fonts, server.load_images())["screens"]["left"]["elements"] if e["type"] == "keymap"]
assert [(e["scope"], e["pitch"], e["legends"]) for e in lk] == [("board", 5, False), ("board", 8, True), ("left", 16, True)], lk
assert codegen._conditions({"when": {"music": "paused"}}) == "(st.host_ok && st.media == 2)"

with server.qmk_lock():  # a second build must not run while one holds the lock (other processes too)
    try:
        server.build(PRESETS["blank"]["layout"], wait=False)
        raise AssertionError("concurrent build was allowed")
    except server.BuildBusy:
        pass
print("OK  unit + bounds checks + build lock")

# ---- export -> wipe -> import round trip keeps images and fonts working -----------------------------------------
server.LAYOUT_FILE.write_text(json.dumps(KITCHEN))
bundle = json.loads(json.dumps(server.export_bundle()))
assert set(bundle["images"]) == {anim["id"], still["id"]} and set(bundle["fonts"]) == {font_id}
shutil.rmtree(server.IMAGES_DIR)
shutil.rmtree(server.FONTS_DIR)
server._font_cache.clear()
imported = server.import_bundle(bundle)
assert json.dumps(imported, sort_keys=True) == json.dumps(KITCHEN, sort_keys=True)  # same ids: content-addressed
assert font_id in server.load_fonts() and anim["id"] in server.load_images()
print("OK  export/import round trip")

# ---- real compiles --------------------------------------------------------------------------------------------------
cases = {f"preset {k}": p["layout"] for k, p in PRESETS.items()}
cases.update({"kitchen sink (every element, custom AA font, anims, masks)": KITCHEN, "hostile input (clamped)": HOSTILE})
cases["pal256 + pal16-sized images (palette padding, APNG delays via qmk_shim)"] = {"format": "pal256", "screens": {
    "left": {"elements": [E(type="image", asset=anim["id"], w=48, h=48, x=10, y=10), E(type="image", asset=still["id"], w=40, h=30, x=10, y=80)]},
    "right": {"elements": [E(type="text", text="pal", x=67, y=10)]}}}
try:
    for name, layout in cases.items():
        r = server.build(layout)
        if not r["ok"]:
            Path(tempfile.gettempdir(), "lcdstudio-failed-build.log").write_text(r["log"])
            shutil.copy(server.KEYMAP_DIR / "custom_display.c", Path(tempfile.gettempdir(), "lcdstudio-failed-custom_display.c"))
        assert r["ok"], f"{name} failed (full log: {tempfile.gettempdir()}/lcdstudio-failed-build.log):\n{r['log'][-4000:]}"
        c_src = (server.KEYMAP_DIR / "custom_display.c").read_text()
        fw = {k: re.search(rf"#define STUDIO_{d} 0x([0-9A-F]{{8}})UL", c_src)[1].lower() for k, d in (("hash", "HASH"), ("content", "CONTENT_HASH"))}
        assert fw == server.layout_hashes(layout), f"{name}: firmware hashes {fw} != editor {server.layout_hashes(layout)}"
        assert r["usage"] and 0 < r["usage"]["flash"] < r["usage"]["flashMax"] and 0 < r["usage"]["ram"] < r["usage"]["ramMax"], r.get("usage")
        print(f"OK  {name}  uf2={r['uf2Bytes']}  assets={sum(a['bytes'] for a in r['assets'])}B  "
              f"flash={r['usage']['flash'] // 1024}K ram={r['usage']['ram'] // 1024}K")
finally:
    assert server.restore_stock().returncode == 0, "stock rebuild failed"
    shutil.rmtree(tmp, ignore_errors=True)
    print("OK  stock restored + rebuilt")
