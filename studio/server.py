#!/usr/bin/env python3
"""Lily58 Pro R2G LCD Studio: local visual editor + firmware builder for the Mechboards 135x240 LCDs.

Run:  python3 server.py   (re-launches itself with qmk's Python, which has Pillow)
Open: http://127.0.0.1:8765
"""
import base64
import copy
import errno
import gzip
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
import fcntl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl

# Ensure Pillow + milc (needed by qmk.painter_qff) are available; prefer local .venv, then qmk's Python.
def _has_deps() -> bool:
    try:
        import PIL  # noqa: F401
        import milc  # noqa: F401
        return True
    except ImportError:
        return False


def _find_qmk_python() -> Path | None:
    venv_py = Path(__file__).resolve().parent.parent / ".venv/bin/python"
    if venv_py.exists():
        return venv_py
    uv_py = Path.home() / ".local/share/uv/tools/qmk/bin/python"
    if uv_py.exists():
        return uv_py
    qmk_bin = shutil.which("qmk")
    if qmk_bin:
        bin_dir = Path(qmk_bin).resolve().parent
        for name in ("python", "python3"):
            cand = bin_dir / name
            if cand.exists():
                return cand
    return None


if not _has_deps():
    QMK_PY = _find_qmk_python()
    if QMK_PY and Path(sys.executable).absolute() != QMK_PY.absolute():
        os.execv(str(QMK_PY), [str(QMK_PY), *sys.orig_argv[1:]])  # keeps -c / -m / flags intact
from PIL import Image, ImageSequence  # noqa: E402

if not __package__:  # run as `python studio/server.py`: make the project root importable
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from companion import imgproc  # noqa: E402
from studio import codegen, legends, qff, vialkeep  # noqa: E402

STUDIO_DIR = Path(__file__).resolve().parent  # the studio package: web/, assets/, presets.json, qmk_shim.py
ROOT_DIR = STUDIO_DIR.parent
# a checkout keeps your data next to the code (data/, git-ignored); an installed package uses ~/.local/share
DATA_DIR = ROOT_DIR / "data" if (ROOT_DIR / "pyproject.toml").exists() else Path.home() / ".local/share/lily58-lcd-studio"
FONTS_DIR = DATA_DIR / "fonts"
IMAGES_DIR = DATA_DIR / "images"
LAYOUT_FILE = DATA_DIR / "layout.json"
LAYOUTS_DIR = DATA_DIR / "layouts"  # saved, named layouts with thumbnails
BUILDS_DIR = DATA_DIR / "builds"    # every successful build: .uf2 + the layout it came from
MAX_BUILDS = 30

QMK_HOME = Path(os.environ.get("QMK_HOME_DIR", Path.home() / "vial-qmk"))
KEYBOARD, KEYMAP = "mechboards/lily58/r2g", "vial"
KEYMAP_DIR = QMK_HOME / "keyboards" / KEYBOARD / "keymaps" / KEYMAP
ASSETS_DIR = KEYMAP_DIR / "assets"
UF2_PATH = QMK_HOME / "mechboards_lily58_r2g_vial.uf2"
BUILTIN_FONT_DIR = QMK_HOME / "keyboards/mechboards/common/qp_font"
try:  # physical key positions for the key-map element (bit i of the key mask = KEYS[i])
    codegen.load_keys(QMK_HOME / "keyboards" / KEYBOARD / "keyboard.json")
except (OSError, KeyError, ValueError) as exc:
    print(f"warning: key layout not loaded ({exc}); the key map element is unavailable", file=sys.stderr)
PORT = int(os.environ.get("LILY58_PORT", 8765))
MAX_BODY = 64 * 1024 * 1024
MAX_FRAMES = 200
BACKLIGHT_LEVELS = 10  # keyboards/mechboards/lily58/r2g/keyboard.json

LOCK_FILE = Path(tempfile.gettempdir()) / "lcdstudio-qmk-build.lock"


class BuildBusy(RuntimeError):
    pass


@contextmanager
def qmk_lock(wait: bool = True):
    """Exclusive across processes (server, tests, a second server): two `qmk compile` runs sharing
    ~/vial-qmk/.build delete each other's objects and fail at link time."""
    with open(LOCK_FILE, "w") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise BuildBusy("Another build is already running; try again when it finishes.") from None
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
log = logging.getLogger("studio")

ID_IMAGE = re.compile(r"^[0-9a-f]{40}$")
ID_FONT = re.compile(r"^f[0-9a-f]{12}$")


# ---------------------------------------------------------------------------------------------------------------------
# managed files in the keymap (always restorable to stock)

MANAGED = ("rules.mk", "config.h", "vial.json")
VIAL_KEYCODES = [
    {"name": "LCD On/Off", "title": "Toggle LCD panel and backlight", "shortName": "LCD\nOff"},
    {"name": "LCD Dim", "title": "Toggle dimmed LCD backlight", "shortName": "LCD\nDim"},
]


def ensure_backups() -> None:
    for name in MANAGED:
        src, bak = KEYMAP_DIR / name, KEYMAP_DIR / f"{name}.orig"
        if src.exists() and not bak.exists():
            shutil.copy2(src, bak)


def reset_to_stock() -> None:
    ensure_backups()
    for name in MANAGED:
        shutil.copy2(KEYMAP_DIR / f"{name}.orig", KEYMAP_DIR / name)
    (KEYMAP_DIR / "custom_display.c").unlink(missing_ok=True)
    shutil.rmtree(ASSETS_DIR, ignore_errors=True)


def qmk_painter_cmd() -> list[str]:
    """`qmk` run through qmk_shim.py (Pillow fixes for QMK's painter converters) with the launcher's own Python."""
    qmk = shutil.which("qmk")
    first = Path(qmk).read_text(errors="replace").split("\n", 1)[0] if qmk else ""
    py = first[2:].strip().split()[0] if first.startswith("#!") else ""
    return [py, str(STUDIO_DIR / "qmk_shim.py")] if py and Path(py).exists() else ["qmk"]


def compile_firmware() -> subprocess.CompletedProcess:
    """Callers must hold qmk_lock()."""
    jobs = str(max(1, os.cpu_count() or 4))
    return subprocess.run(["qmk", "compile", "-j", jobs, "-kb", KEYBOARD, "-km", KEYMAP], cwd=QMK_HOME, capture_output=True, text=True)


FLASH_MAX, RAM_MAX = 2048 * 1024, 256 * 1024  # RP2040_FLASH_TIMECRIT.ld: flash1 (XIP) and ram0


def firmware_usage() -> dict | None:
    """Flash/RAM used by the last compile, from the ELF section sizes (QMK prints no size line for RP2040)."""
    elf = QMK_HOME / ".build" / UF2_PATH.with_suffix(".elf").name
    try:
        out = subprocess.run(["arm-none-eabi-size", "-A", str(elf)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    sec = {m[1]: int(m[2]) for m in re.finditer(r"^(\.\S+)\s+(\d+)\s+\d+", out, re.M)}
    if ".text" not in sec:
        return None
    flash = sum(sec.get(k, 0) for k in (".boot2", ".vectors", ".text", ".rodata", ".data"))
    ram = sum(sec.get(k, 0) for k in (".data", ".bss", ".ram0"))
    return {"flash": flash, "flashMax": FLASH_MAX, "ram": ram, "ramMax": RAM_MAX}


def overflow_hint(log: str) -> str:
    m = re.search(r"region [`'](flash\d|ram\d)' overflowed by (\d+) bytes", log)
    if not m:
        return ""
    what = "flash (images, GIF frames, fonts)" if m[1].startswith("flash") else "RAM (cover art, animation buffers, graphs)"
    return f"Firmware doesn't fit: {what} is over by {int(m[2]) / 1024:.1f} KB. Shrink or remove the biggest items."


def restore_stock(wait: bool = True) -> subprocess.CompletedProcess:
    with qmk_lock(wait):
        reset_to_stock()
        return compile_firmware()


# ---------------------------------------------------------------------------------------------------------------------
# fonts

BUILTIN_FONTS = {
    "px18": {"name": "Pixellari 18 (stock)", "file": "pixellari18.qff.c", "handle": "pixellari_18"},
    "px24": {"name": "Pixellari 24 (stock)", "file": "pixellari24.qff.c", "handle": "pixellari_24"},
}
_font_cache: dict = {}


def load_fonts() -> dict:
    """id -> {"name", "data" (decoded), "handle" | ("symbol", "dir"), "meta"}."""
    fonts = {}
    for fid, info in BUILTIN_FONTS.items():
        path = BUILTIN_FONT_DIR / info["file"]
        if fid not in _font_cache:
            _font_cache[fid] = qff.load_qff_c(path)
        fonts[fid] = {"name": info["name"], "data": _font_cache[fid], "handle": info["handle"], "builtin": True}
    if FONTS_DIR.exists():
        for d in sorted(FONTS_DIR.iterdir()):
            meta_file = d / "meta.json"
            if not (ID_FONT.match(d.name) and meta_file.exists() and (d / f"{d.name}.qff.c").exists()):
                continue
            if d.name not in _font_cache:
                _font_cache[d.name] = qff.load_qff_c(d / f"{d.name}.qff.c")
            meta = json.loads(meta_file.read_text())
            fonts[d.name] = {
                "name": meta.get("label") or f"{meta['family']} {meta['size']}",
                "data": _font_cache[d.name], "symbol": f"font_{d.name}", "dir": d, "meta": meta, "builtin": False,
            }
    return fonts


def system_fonts() -> list:
    out = []
    seen = set()
    if shutil.which("fc-list"):
        res = subprocess.run(["fc-list", "--format", "%{family[0]}\t%{style[0]}\t%{file}\n"], capture_output=True, text=True)
        for line in res.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[2].lower().endswith((".ttf", ".otf")):
                seen.add(parts[2])
                out.append({"family": parts[0], "style": parts[1], "file": parts[2]})
    from PIL import ImageFont
    font_dirs = [STUDIO_DIR / "assets"]
    if not shutil.which("fc-list"):
        font_dirs.extend([
            Path("/System/Library/Fonts"),
            Path("/System/Library/Fonts/Supplemental"),
            Path("/Library/Fonts"),
            Path.home() / "Library/Fonts",
        ])
    for root in font_dirs:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.suffix.lower() not in (".ttf", ".otf") or str(p) in seen:
                continue
            seen.add(str(p))
            try:
                fam, sty = ImageFont.truetype(str(p), 12).getname()
            except OSError:
                fam, sty = p.stem, "Regular"
            out.append({"family": fam or p.stem, "style": sty or "Regular", "file": str(p)})
    out.sort(key=lambda f: (f["family"].lower(), f["style"].lower()))
    return out


def create_font(req: dict) -> str:
    """Render a TTF/OTF to a QFF font (qmk painter-make-font-image + painter-convert-font-image)."""
    size = int(req.get("size", 16))
    if not 6 <= size <= 72:
        raise ValueError("font size must be 6..72")
    aa = bool(req.get("aa", True))
    extra = "".join(sorted({c for c in str(req.get("glyphs", "")) if ord(c) > 0x7E}))[:200]

    if req.get("data"):
        raw = base64.b64decode(req["data"].split(",", 1)[-1])
        ext = ".otf" if str(req.get("filename", "")).lower().endswith(".otf") else ".ttf"
        family = Path(str(req.get("filename", "uploaded"))).stem
    else:
        path = str(req.get("file", ""))
        known = {f["file"]: f for f in system_fonts()}
        if path not in known:
            raise ValueError("unknown system font")
        raw = Path(path).read_bytes()
        ext = Path(path).suffix.lower()
        family = f"{known[path]['family']} {known[path]['style']}"

    fid = "f" + hashlib.sha1(raw + f"{size}{aa}{extra}".encode()).hexdigest()[:12]
    d = FONTS_DIR / fid
    if (d / f"{fid}.qff.c").exists():
        return fid
    tmp = FONTS_DIR / (fid + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        src = tmp / f"source{ext}"
        src.write_bytes(raw)

        sys.path.insert(0, str(QMK_HOME / "lib/python"))
        from qmk.painter_qff import QFFFont  # noqa: E402 -- needs the qmk lib on sys.path
        font = QFFFont(log)
        font.generate_image(src, size, include_ascii_glyphs=True, unicode_glyphs=extra, use_aa=aa)
        widest = max((g.w for g in font.glyph_data.values()), default=0)
        if widest > 63:
            raise ValueError(f"glyphs up to {widest}px wide; Quantum Painter fonts allow at most 63px. Use a smaller size.")
        if font.glyph_height > 120:
            raise ValueError("font too tall")
        font.save_to_image(tmp / f"{fid}.png")
        res = subprocess.run(
            # -u must repeat the glyph list: the converter needs it to split the glyph strip correctly
            ["qmk", "painter-convert-font-image", "-i", str(tmp / f"{fid}.png"), "-f", "mono4" if aa else "mono2",
             "-u", extra, "-o", str(tmp)],
            cwd=QMK_HOME, capture_output=True, text=True,
        )
        if res.returncode != 0 or not (tmp / f"{fid}.qff.c").exists():
            raise RuntimeError(f"painter-convert-font-image failed:\n{res.stdout}\n{res.stderr}")
        qff.load_qff_c(tmp / f"{fid}.qff.c")  # validate it decodes
        meta = {"family": family, "size": size, "aa": aa, "glyphs": extra, "ext": ext, "label": str(req.get("label", ""))[:40]}
        (tmp / "meta.json").write_text(json.dumps(meta))
        tmp.rename(d)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return fid


def font_payload(fonts: dict) -> list:
    out = []
    for fid, f in fonts.items():
        out.append({"id": fid, "name": f["name"], "builtin": f["builtin"], "meta": f.get("meta"), **f["data"]})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# images

MAX_SOURCE_PIXELS = 40_000_000  # per frame; guards against decompression bombs, not a practical limit


def store_image(data_url: str) -> dict:
    """Store an uploaded image. Anything larger than the biggest placeable size (4x the screen, 540x960) is
    downscaled here -- extra pixels could never reach the LCD -- keeping aspect, every frame and its timing."""
    raw = base64.b64decode(data_url.split(",", 1)[-1])
    iid = hashlib.sha1(raw).hexdigest()  # of the original upload, so re-uploading the same file dedupes
    im = Image.open(io.BytesIO(raw))
    if im.width * im.height > MAX_SOURCE_PIXELS:
        raise ValueError(f"{im.width}x{im.height} is over {MAX_SOURCE_PIXELS // 1_000_000} megapixels")
    frames = getattr(im, "n_frames", 1)
    if frames > MAX_FRAMES:
        raise ValueError(f"{frames} frames; max {MAX_FRAMES}")
    im.load()
    meta = {"frames": frames, "format": im.format}
    s = min(1.0, codegen.MAX_IMG_W / im.width, codegen.MAX_IMG_H / im.height)
    if s < 1:
        size = (max(1, round(im.width * s)), max(1, round(im.height * s)))
        out, durations = [], []
        for fr in ImageSequence.Iterator(im):
            out.append(fr.convert("RGBA").resize(size, Image.LANCZOS))
            durations.append(int(fr.info.get("duration") or 100))
        buf = io.BytesIO()
        if len(out) > 1:
            out[0].save(buf, format="PNG", save_all=True, append_images=out[1:], duration=durations, loop=0)
        else:
            out[0].save(buf, format="PNG")
        meta["original"] = [im.width, im.height]
        raw, (w, h) = buf.getvalue(), size
    else:
        w, h = im.width, im.height
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    (IMAGES_DIR / f"{iid}.bin").write_bytes(raw)
    meta.update(w=w, h=h)
    (IMAGES_DIR / f"{iid}.json").write_text(json.dumps(meta))
    return {"id": iid, **meta}


def _png_data_url(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def compose_image(req: dict) -> dict:
    """Pixel editor -> image asset: PNG frames (data URLs) + per-frame delays -> one PNG / animated PNG, stored like an upload.
    Every frame is full-size and replaces the previous one (APNG blend SOURCE), so transparency survives."""
    frames_in, delays = req.get("frames"), req.get("delays")
    if not isinstance(frames_in, list) or not 1 <= len(frames_in) <= MAX_FRAMES:
        raise ValueError(f"1 to {MAX_FRAMES} frames expected")
    frames = []
    for url in frames_in:
        if not isinstance(url, str) or not url.startswith("data:image/png;base64,"):
            raise ValueError("frames must be PNG data URLs")
        im = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGBA")
        if frames and im.size != frames[0].size:
            raise ValueError("all frames must have the same size")
        frames.append(im)
    w, h = frames[0].size
    if not (1 <= w <= codegen.MAX_IMG_W and 1 <= h <= codegen.MAX_IMG_H):
        raise ValueError(f"image must be at most {codegen.MAX_IMG_W}x{codegen.MAX_IMG_H}")
    ms = [max(20, min(60000, int(d))) for d in delays] if isinstance(delays, list) and len(delays) == len(frames) else [100] * len(frames)
    buf = io.BytesIO()
    if len(frames) > 1:
        frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:], duration=ms, loop=0, disposal=0, blend=0)
    else:
        frames[0].save(buf, format="PNG")
    return store_image("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())


def image_frames(iid: str) -> dict:
    """Decode a stored image into editable frames for the pixel editor."""
    if not ID_IMAGE.match(iid) or not (IMAGES_DIR / f"{iid}.bin").exists():
        raise ValueError("unknown image")
    im = Image.open(IMAGES_DIR / f"{iid}.bin")
    if im.width * im.height * getattr(im, "n_frames", 1) > 40_000_000:
        raise ValueError("image is too large to edit")
    frames, delays = [], []
    for fr in ImageSequence.Iterator(im):
        frames.append(_png_data_url(fr.convert("RGBA")))
        delays.append(int(fr.info.get("duration") or 100))
    return {"w": im.width, "h": im.height, "frames": frames, "delays": delays}


def load_images() -> dict:
    out = {}
    if IMAGES_DIR.exists():
        for m in IMAGES_DIR.glob("*.json"):
            if ID_IMAGE.match(m.stem) and (IMAGES_DIR / f"{m.stem}.bin").exists():
                out[m.stem] = json.loads(m.read_text())
    return out


ROTATE_CW = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


def flatten_image(key: tuple, out_stem: Path, crop_to_screen: bool = True) -> Path:
    """Render an image element exactly as placed: flip, rotate clockwise, scale (nearest-neighbour keeps pixel art
    crisp; 'smooth' for photos), composite onto the screen background (QMK's converter drops alpha), then crop to
    the part that is on screen. Saved as PNG/APNG with per-frame durations."""
    iid, w, h, x, y, rot, flip_h, flip_v, smooth, bg = key[:10]
    ps, sharpen, linear = (tuple(key[10:13]) + (1, 0, False)[len(key[10:13]):])
    crop = (max(0, -x), max(0, -y), min(w, codegen.LCD_W - x), min(h, codegen.LCD_H - y)) if crop_to_screen else (0, 0, w, h)
    im = Image.open(IMAGES_DIR / f"{iid}.bin")
    bg_rgb = tuple(int(bg[i:i + 2], 16) for i in (1, 3, 5))
    frames, durations = [], []
    for fr in ImageSequence.Iterator(im):
        rgba = fr.convert("RGBA")
        if flip_h:
            rgba = rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip_v:
            rgba = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if rot:
            rgba = rgba.transpose(ROTATE_CW[rot])
        if ps > 1:
            pw, ph = max(1, w // ps), max(1, h // ps)
            rgba = imgproc.process(rgba, (pw, ph), smooth, linear, sharpen).resize((w, h), Image.NEAREST)
        else:
            rgba = imgproc.process(rgba, (w, h), smooth, linear, sharpen)
        base = Image.new("RGBA", (w, h), bg_rgb + (255,))
        base.alpha_composite(rgba)
        frames.append(base.convert("RGB").crop(crop))
        d = fr.info.get("duration") or 100
        durations.append(100 if d < 20 else int(d))  # browsers treat <20ms GIF delays as 100ms; do the same
    path = out_stem.with_suffix(".png")
    if len(frames) > 1:
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0)
    else:
        frames[0].save(path)
    return path


PALETTE_COLORS = {"pal256": 256, "pal16": 16}


def prepare_image(key: tuple, out_stem: Path, fmt: str, crop_to_screen: bool = True) -> Path:
    """flatten_image(), then for palette formats pick the palette ourselves (RGB565 colours, one palette for all
    frames, optional dithering). QMK's converter keeps an image that already fits its palette exactly."""
    path = flatten_image(key, out_stem, crop_to_screen)
    if fmt not in PALETTE_COLORS:
        return path
    dither = bool(key[13]) if len(key) > 13 else False
    with Image.open(path) as im:
        frames = [f.convert("RGB") for f in ImageSequence.Iterator(im)]
        durations = [f.info.get("duration", 100) for f in ImageSequence.Iterator(im)]
    frames = imgproc.quantize(frames, PALETTE_COLORS[fmt], dither)
    if len(frames) > 1:
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations, loop=0)
    else:
        frames[0].save(path)
    return path


_PREVIEW_CACHE: dict = {}


def image_preview(q: dict) -> bytes | None:
    """The whole image element as the firmware will show it (PNG/APNG), for the editor preview."""
    iid = q.get("asset", "")
    if not re.fullmatch(r"[0-9a-f]{40}", iid) or not (IMAGES_DIR / f"{iid}.bin").exists():
        return None
    num = lambda k, lo, hi, d: max(lo, min(hi, int(q[k]))) if str(q.get(k, "")).lstrip("-").isdigit() else d
    flag = lambda k: q.get(k) in ("1", "true")
    bg = q.get("bg", "#000000") if re.fullmatch(r"#[0-9a-fA-F]{6}", q.get("bg", "")) else "#000000"
    rot = num("rot", 0, 270, 0)
    key = (iid, num("w", 1, codegen.MAX_IMG_W, 1), num("h", 1, codegen.MAX_IMG_H, 1), 0, 0, rot if rot in (0, 90, 180, 270) else 0,
           flag("flipH"), flag("flipV"), flag("smooth"), bg.lower(), num("ps", 1, 4, 1), num("sharpen", 0, 200, 0) if flag("smooth") else 0,
           flag("linear") and flag("smooth"), flag("dither"))
    fmt = q.get("fmt") if q.get("fmt") in ("pal256", "pal16", "rgb565") else "pal256"
    ck = (key, fmt)
    if ck not in _PREVIEW_CACHE:
        with tempfile.TemporaryDirectory(prefix="lcdstudio-preview-") as tmp:
            _PREVIEW_CACHE[ck] = prepare_image(key, Path(tmp) / "p", fmt, crop_to_screen=False).read_bytes()
        while len(_PREVIEW_CACHE) > 32:
            _PREVIEW_CACHE.pop(next(iter(_PREVIEW_CACHE)))
    return _PREVIEW_CACHE[ck]


def cover_preview(q: dict) -> bytes | None:
    """The current album art exactly as the companion sends it (same size, processing and palette)."""
    raw = _NP_CACHE.get("raw_img")
    if not raw:
        return None
    from companion import lily58_lcd_companion as comp
    num = lambda k, lo, hi, d: max(lo, min(hi, int(q[k]))) if str(q.get(k, "")).isdigit() else d
    img = comp.cover_image(raw, num("w", 1, 135, 45), num("h", 1, 135, 45), num("sharpen", 0, 200, 0),
                           q.get("linear") in ("1", "true"), q.get("dither") in ("1", "true"))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------------------------------
# build

def _layout_cache_key(layout: dict) -> str:
    cg = (STUDIO_DIR / "codegen.py").read_bytes()
    h = hashlib.sha1()
    h.update(json.dumps(layout, sort_keys=True, separators=(",", ":")).encode())
    h.update(cg)
    h.update(json.dumps(VIAL_KEYCODES, sort_keys=True).encode())
    return h.hexdigest()


def _find_cached_build(cache_key: str) -> dict | None:
    if not BUILDS_DIR.exists():
        return None
    for f in sorted(BUILDS_DIR.glob("b*.json"), reverse=True):
        try:
            meta = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        bid = meta.get("id", "")
        uf2 = BUILDS_DIR / f"{bid}.uf2"
        if meta.get("cacheKey") == cache_key and ID_BUILD.match(bid) and uf2.exists():
            return {"meta": meta, "uf2": uf2}
    return None


def build(layout: dict, wait: bool = True, force: bool = False) -> dict:
    # Firmware also depends on the QMK tree, toolchain and keymap, not just the layout.
    # Always invoke QMK until those inputs can be fingerprinted reliably.
    with qmk_lock(wait):
        return _build(layout, cache_key=_layout_cache_key(layout))


# vial-qmk sources that decide how Vial's EEPROM data is laid out and what its keycodes mean; with the git HEAD they key
# the fingerprint that lets a new studio build keep the Vial keymap (codegen.VIA_KEEP_C)
QMK_EEPROM_SOURCES = ("quantum/nvm/eeprom/nvm_dynamic_keymap.c", "quantum/nvm/eeprom/nvm_eeprom_eeconfig_internal.h",
                      "quantum/nvm/eeprom/nvm_eeprom_via_internal.h", "quantum/via.h", "quantum/via.c", "quantum/vial.h",
                      "quantum/vial.c", "quantum/qmk_settings.h", "quantum/qmk_settings.c", "quantum/keycodes.h",
                      "quantum/dynamic_keymap.c", "quantum/dynamic_keymap.h")


def qmk_eeprom_fingerprint(home: Path | None = None) -> int:
    home = home or QMK_HOME
    h = hashlib.sha1()
    head = subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"], capture_output=True, text=True)
    h.update(head.stdout.strip().encode())
    h.update(json.dumps(VIAL_KEYCODES, sort_keys=True).encode())  # their order is what the stored keycodes point at
    for rel in QMK_EEPROM_SOURCES:
        p = home / rel
        h.update(rel.encode() + b"\0" + (p.read_bytes() if p.exists() else b"-") + b"\0")
    return int.from_bytes(h.digest()[:4], "little")


def _open_kb_hid():
    from companion import lily58_lcd_companion as comp
    ser = comp.open_serial(comp.VID, comp.PID)
    if ser:
        return ser.exchange, ser.close
    if sys.platform == "darwin":
        dev = comp._open_mac_hid(comp.VID, comp.PID)
        return (dev.exchange, dev.close) if dev else (None, None)
    path = comp.find_device(comp.VID, comp.PID)
    if not path:
        return None, None
    fd = os.open(path, os.O_RDWR)
    return (lambda pkt: comp.exchange(fd, pkt)), lambda: os.close(fd)


def companion_check(action: str = "check") -> dict:
    from companion import lily58_lcd_companion as comp
    if action == "install":
        if comp.install_service() != 0:
            return {"ok": False, "error": "Service install failed (see the studio's terminal output)."}
    running = False
    if sys.platform == "darwin":
        r = subprocess.run(["launchctl", "list", "com.lily58.lcd-companion"], capture_output=True, text=True)
        running = r.returncode == 0
    elif shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", comp.UNIT], capture_output=True)
        running = r.returncode == 0
    if not running:
        r = subprocess.run(["pgrep", "-f", "lily58_lcd_companion"], capture_output=True)
        running = r.returncode == 0
    xfer, close = _open_kb_hid()
    if xfer is None:
        usb_present = False
        if sys.platform == "darwin":
            r = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w", "0"], capture_output=True, text=True)
            usb_present = "29041" in r.stdout and "Lily58" in r.stdout
            log = Path.home() / "Library/Logs/lily58-lcd-companion.log"
            tail = log.read_text(errors="replace").splitlines()[-8:] if log.exists() else []
            if usb_present and running:
                stock_msg = any("doesn't use the companion yet" in ln for ln in tail)
                conn_msg = any("connected: IOHID" in ln for ln in tail)
                return {
                    "ok": True, "running": True, "connected": True, "firmware": not stock_msg and conn_msg,
                    "message": "Stock firmware (Build & Flash to enable companion)." if stock_msg else "Connected (HID held by companion service).",
                }
        return {"ok": True, "running": running, "connected": usb_present, "firmware": False,
                "message": "Keyboard HID busy (close Vial.app or stop companion to probe)." if usb_present else "Keyboard not connected."}
    try:
        s = comp.Stats.__new__(comp.Stats)
        for k in ("cpu", "ram", "temp", "vol", "media", "media_pos", "net_down", "net_up"):
            setattr(s, k, 0)
        s.mic_muted = False
        pkt = comp.stats_packet(time.localtime(), s)
        rep = xfer(pkt)
        fw_ok = bool(rep) and len(rep) >= 2 and rep[0] == comp.HID_ID and rep[1] == 0xAC
        live_rep = xfer(b"\xFD\x01" + b"\x00" * 30)
        live_ok = bool(live_rep) and len(live_rep) >= 8 and live_rep[0] == 0xFD and live_rep[1] == 0xAC
        return {"ok": True, "running": running, "connected": True, "firmware": fw_ok, "live": live_ok}
    except OSError as exc:
        return {"ok": True, "running": running, "connected": True, "firmware": False, "message": f"Probe timed out ({exc})."}
    finally:
        close()


def layout_hashes(layout) -> dict:
    try:
        fonts = load_fonts()
        norm = codegen.normalize(layout, fonts, load_images())
        return {"hash": f"{codegen.layout_hash(norm):08x}", "content": f"{codegen.content_hash(norm, fonts):08x}"}
    except Exception:
        return {"hash": None, "content": None}


def live_hid(body: dict) -> dict:
    from companion import lily58_lcd_companion as comp
    action = (body or {}).get("action", "ping")
    xfer, close = _open_kb_hid()
    if xfer is None:
        return {"ok": False, "error": "Keyboard not connected (or HID busy)."}
    try:
        ping = xfer(b"\xFD\x01" + b"\x00" * 30)
        if not ping or len(ping) < 8 or ping[0] != 0xFD or ping[1] != 0xAC:
            return {"ok": False, "error": "Flashed firmware doesn't support live updates yet — Build & Flash once first."}
        fw_hash = int.from_bytes(ping[2:6], "little")
        fw_content = int.from_bytes(ping[8:12], "little") if len(ping) >= 12 else 0
        if action == "ping":
            bundle_len = int.from_bytes(ping[13:17], "little") if len(ping) >= 17 else 0
            return {"ok": True, "hash": f"{fw_hash:08x}", "content": f"{fw_content:08x}" if fw_content else None,
                    "els": ping[6], "fonts": ping[7], "hasBundle": bundle_len > 0, "bundleBytes": bundle_len}
        if action == "pull":
            bundle_len = int.from_bytes(ping[13:17], "little") if len(ping) >= 17 else 0
            if bundle_len == 0:
                return {"ok": False, "noBundle": True, "error": "This firmware has no embedded layout — Build & Flash once with the updated Studio first."}
            if bundle_len > 2 * 1024 * 1024:
                return {"ok": False, "error": "Invalid layout size reported by keyboard."}
            buf = bytearray()
            off = 0
            while off < bundle_len:
                rep = xfer(b"\xFD\x06" + off.to_bytes(4, "little") + b"\x00" * 26)
                if not rep or len(rep) < 3 or rep[0] != 0xFD or rep[1] != 0xAC:
                    return {"ok": False, "error": "Failed reading layout from keyboard."}
                n = rep[2]
                if n == 0 or n > 29:
                    return {"ok": False, "error": "Incomplete layout data on keyboard."}
                buf.extend(rep[3:3 + n])
                off += n
            bundle = json.loads(gzip.decompress(bytes(buf[:bundle_len])).decode())
            scr_rep = xfer(b"\xFD\x07\x00\x00" + b"\x00" * 28)
            live_modified = bool(scr_rep and len(scr_rep) >= 15 and scr_rep[0] == 0xFD and scr_rep[1] == 0xAC and scr_rep[14] == 1)
            el_pkts = []
            if live_modified:
                n_els = scr_rep[13]
                for idx in range(n_els):
                    er = xfer(bytes([0xFD, 0x07, 0x01, idx]) + b"\x00" * 28)
                    if not er or len(er) < 20 or er[0] != 0xFD or er[1] != 0xAC:
                        live_modified = False
                        break
                    el_pkts.append(er[3:20])
            layout = import_bundle(bundle)
            if live_modified:
                layout = codegen.apply_live_cfg(layout, load_fonts(), load_images(), scr_rep, el_pkts)
            if body.get("save", True):
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                tmp = LAYOUT_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(layout))
                tmp.replace(LAYOUT_FILE)
            return {"ok": True, "layout": layout, "liveModified": live_modified, **layout_hashes(layout)}
        if action == "reset":
            rep = xfer(b"\xFD\x05" + b"\x00" * 30)
            return {"ok": bool(rep) and len(rep) >= 2 and rep[1] == 0xAC}
        if action in ("push", "save"):
            layout = body.get("layout")
            if not isinstance(layout, dict):
                raise ValueError("missing layout")
            fonts = load_fonts()
            norm = codegen.normalize(layout, fonts, load_images())
            lhash = codegen.layout_hash(norm)
            if lhash != fw_hash:
                return {"ok": False, "mismatch": True, "error": "Layout structure changed (added/removed/reordered elements) — Build & Flash to update."}
            font_ids = codegen.live_font_list(norm, fonts)
            xfer((b"\xFD\x02" + codegen.pack_live_screen(norm)).ljust(32, b"\x00"))
            idx = 0
            for side in codegen.SIDES:
                for el in norm["screens"][side]["elements"]:
                    xfer((bytes([0xFD, 0x03, idx]) + codegen.pack_live_element(el, font_ids)).ljust(32, b"\x00"))
                    idx += 1
            if action == "save":
                xfer(b"\xFD\x04" + b"\x00" * 30)
            partial = bool(fw_content) and codegen.content_hash(norm, fonts) != fw_content
            return {"ok": True, "saved": action == "save", "count": idx, "partial": partial,
                    "persisted": min(idx, codegen.LIVE_EE_MAX_ELS)}
        raise ValueError(f"unknown live action {action!r}")
    finally:
        close()


def _copy_if_changed(src: Path, dst: Path) -> None:
    if not dst.exists() or src.read_bytes() != dst.read_bytes():
        shutil.copy2(src, dst)


def _image_converter_fingerprint() -> str:
    h = hashlib.sha256()
    import PIL
    h.update(PIL.__version__.encode())
    h.update((ROOT_DIR / "companion" / "imgproc.py").read_bytes())
    h.update(sys.version.encode())
    h.update(os.environ.get("PYTHONPATH", "").encode())
    for executable in qmk_painter_cmd():
        path = Path(shutil.which(executable) or executable)
        if path.is_file():
            stat = path.stat()
            h.update(f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    for path in [STUDIO_DIR / "server.py", STUDIO_DIR / "qmk_shim.py", *sorted((QMK_HOME / "lib/python/qmk").rglob("*.py"))]:
        if path.is_file():
            h.update(str(path).encode())
            h.update(path.read_bytes())
    return h.hexdigest()


def _build(layout: dict, cache_key: str | None = None) -> dict:
    fonts = load_fonts()
    images = load_images()
    norm = codegen.normalize(layout, fonts, images)

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = ASSETS_DIR / ".studio-assets.json"
    try:
        manifest = json.loads(manifest_path.read_text())
        if not isinstance(manifest, dict):
            manifest = {}
    except (OSError, ValueError):
        manifest = {}
    new_manifest = {}
    keep = {manifest_path.name}
    srcs = ["custom_display.c"]
    sizes = []

    res = codegen.resource_counts(norm)
    for fid in sorted(res["fonts"]):
        for ext in (".qff.c", ".qff.h"):
            _copy_if_changed(fonts[fid]["dir"] / f"{fid}{ext}", ASSETS_DIR / f"{fid}{ext}")
            keep.add(f"{fid}{ext}")
        fonts[fid]["header"] = f"assets/{fid}.qff.h"
        srcs.append(f"assets/{fid}.qff.c")
        sizes.append({"name": fonts[fid]["name"], "bytes": _c_array_len(ASSETS_DIR / f"{fid}.qff.c")})

    image_syms = {}
    converter = _image_converter_fingerprint() if res["images"] else ""
    for i, key in enumerate(sorted(res["images"])):
        iid, w, h = key[:3]
        stem = f"img{i}_{iid[:8]}"
        names = [f"{stem}.png", f"{stem}.qgf.c", f"{stem}.qgf.h"]
        keep.update(names)
        digest = hashlib.sha256(json.dumps([key, norm["format"], converter], sort_keys=True).encode() + (IMAGES_DIR / f"{iid}.bin").read_bytes()).hexdigest()
        cfile = ASSETS_DIR / names[1]
        entry = manifest.get(stem)
        valid = isinstance(entry, dict) and entry.get("key") == digest and isinstance(entry.get("files"), dict)
        if valid:
            valid = all((ASSETS_DIR / name).is_file() and hashlib.sha256((ASSETS_DIR / name).read_bytes()).hexdigest() == entry["files"].get(name) for name in names)
        if not valid:
            with tempfile.TemporaryDirectory(prefix="lcdstudio-image-") as tmp:
                tmpdir = Path(tmp)
                src = prepare_image(key, tmpdir / stem, norm["format"])
                r = subprocess.run([*qmk_painter_cmd(), "painter-convert-graphics", "-f", norm["format"], "-i", str(src), "-o", str(tmpdir)],
                                   cwd=QMK_HOME, capture_output=True, text=True)
                if r.returncode != 0 or not all((tmpdir / name).is_file() for name in names):
                    raise RuntimeError(f"painter-convert-graphics failed for image {iid[:8]}:\n{r.stdout}\n{r.stderr}")
                for name in names:
                    _copy_if_changed(tmpdir / name, ASSETS_DIR / name)
        new_manifest[stem] = {"key": digest, "files": {name: hashlib.sha256((ASSETS_DIR / name).read_bytes()).hexdigest() for name in names}}
        image_syms[key] = {"symbol": f"gfx_{stem}", "header": f"assets/{stem}.qgf.h", "index": i}
        srcs.append(f"assets/{stem}.qgf.c")
        with Image.open(ASSETS_DIR / names[0]) as vis:
            sizes.append({"name": f"image {iid[:8]} {w}x{h} (visible {vis.width}x{vis.height})", "bytes": _c_array_len(cfile)})
    for path in ASSETS_DIR.iterdir():
        if path.is_file() and path.name not in keep:
            path.unlink()
    manifest_path.write_text(json.dumps(new_manifest, sort_keys=True))

    bundle_gz = compressed_bundle(layout)
    if len(bundle_gz) > 1536 * 1024:
        bundle_gz = b""
    c_src, cfg_block = codegen.generate(norm, fonts, image_syms, bundle_gz=bundle_gz)
    cfg_block += f"\n#define STUDIO_QMK_FP 0x{qmk_eeprom_fingerprint():08X}UL\n"
    ensure_backups()

    def _write_if_changed(p: Path, txt: str) -> None:
        if not p.exists() or p.read_text() != txt:
            p.write_text(txt)

    _write_if_changed(KEYMAP_DIR / "custom_display.c", c_src)
    _write_if_changed(KEYMAP_DIR / "config.h", (KEYMAP_DIR / "config.h.orig").read_text().rstrip() + "\n\n" + cfg_block)
    _write_if_changed(KEYMAP_DIR / "rules.mk",
                      (KEYMAP_DIR / "rules.mk.orig").read_text().rstrip() + "\nVIRTSER_ENABLE = yes\n" + "".join(f"SRC += {s}\n" for s in srcs))
    vial_src = KEYMAP_DIR / "vial.json.orig"
    if vial_src.exists():
        vj = json.loads(vial_src.read_text())
        vj["customKeycodes"] = VIAL_KEYCODES
        _write_if_changed(KEYMAP_DIR / "vial.json", json.dumps(vj, indent=4) + "\n")

    proc = compile_firmware()
    out = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode != 0 and bundle_gz and re.search(r"region [`']flash\d' overflowed", out):
        c_src, cfg_block = codegen.generate(norm, fonts, image_syms, bundle_gz=b"")
        cfg_block += f"\n#define STUDIO_QMK_FP 0x{qmk_eeprom_fingerprint():08X}UL\n"
        _write_if_changed(KEYMAP_DIR / "custom_display.c", c_src)
        _write_if_changed(KEYMAP_DIR / "config.h", (KEYMAP_DIR / "config.h.orig").read_text().rstrip() + "\n\n" + cfg_block)
        proc = compile_firmware()
        out = (proc.stdout + "\n" + proc.stderr).strip()
    size_line = next((ln.strip() for ln in out.splitlines() if "firmware size" in ln.lower()), "")
    result = {
        "ok": proc.returncode == 0,
        "log": out if proc.returncode else out[-3000:],
        "assets": sizes,
        "sizeLine": re.sub(r"\x1b\[[0-9;]*m", "", size_line),
        "uf2Bytes": UF2_PATH.stat().st_size if proc.returncode == 0 and UF2_PATH.exists() else 0,
        "usage": firmware_usage() if proc.returncode == 0 else None,
    }
    if not result["ok"] and overflow_hint(out):
        result["error"] = overflow_hint(out)
    if result["ok"]:
        result["buildId"] = record_build(layout, result, cache_key=cache_key)
    return result


# ---------------------------------------------------------------------------------------------------------------------
# build history + saved layouts (small JSON files under data/)

ID_BUILD = re.compile(r"^b\d{17}-[0-9a-f]{8}$")
ID_LAYOUT = re.compile(r"^l[0-9a-f]{10}$")


def record_build(layout: dict, result: dict, cache_key: str | None = None) -> str:
    """Keep every successful .uf2 with the layout it was built from so any build can be flashed or restored later."""
    data = UF2_PATH.read_bytes()
    now = time.time()
    bid = "b" + time.strftime("%Y%m%d%H%M%S", time.localtime(now)) + f"{int(now * 1000) % 1000:03d}" + "-" + hashlib.sha1(data).hexdigest()[:8]
    BUILDS_DIR.mkdir(parents=True, exist_ok=True)
    (BUILDS_DIR / f"{bid}.uf2").write_bytes(data)
    (BUILDS_DIR / f"{bid}.json").write_text(json.dumps({
        "id": bid, "time": time.time(), "bytes": len(data), "assets": result["assets"], "sizeLine": result["sizeLine"],
        "usage": result.get("usage"), "cacheKey": cache_key or _layout_cache_key(layout), "layout": layout}))
    for old in sorted(BUILDS_DIR.glob("b*.json"))[:-MAX_BUILDS]:
        old.unlink(missing_ok=True)
        old.with_suffix(".uf2").unlink(missing_ok=True)
    return bid


def list_builds() -> list:
    out = []
    for f in sorted(BUILDS_DIR.glob("b*.json"), reverse=True) if BUILDS_DIR.exists() else []:
        try:
            meta = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if ID_BUILD.match(meta.get("id", "")) and (BUILDS_DIR / f"{meta['id']}.uf2").exists():
            meta.pop("layout", None)
            out.append(meta)
    return out


def delete_build(bid: str) -> None:
    if ID_BUILD.match(bid):
        (BUILDS_DIR / f"{bid}.json").unlink(missing_ok=True)
        (BUILDS_DIR / f"{bid}.uf2").unlink(missing_ok=True)


def list_layouts() -> list:
    out = []
    for f in LAYOUTS_DIR.glob("l*.json") if LAYOUTS_DIR.exists() else []:
        try:
            meta = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if ID_LAYOUT.match(meta.get("id", "")):
            out.append({k: meta.get(k) for k in ("id", "name", "updated", "thumb")})
    return sorted(out, key=lambda m: -(m["updated"] or 0))  # most recently saved first


def save_layout(req: dict) -> dict:
    name = " ".join(str(req.get("name", "")).split())[:60]
    if not name:
        raise ValueError("give the layout a name")
    layout, thumb = req.get("layout"), str(req.get("thumb") or "")
    if not isinstance(layout, dict) or not isinstance(layout.get("screens"), dict):
        raise ValueError("not a layout")
    if thumb and not (thumb.startswith("data:image/png;base64,") and len(thumb) < 400_000):
        thumb = ""
    lid = next((m["id"] for m in list_layouts() if m["name"].lower() == name.lower()), None)  # same name = overwrite
    lid = lid or "l" + hashlib.sha1(f"{name}{time.time()}".encode()).hexdigest()[:10]
    LAYOUTS_DIR.mkdir(parents=True, exist_ok=True)
    meta = {"id": lid, "name": name, "updated": time.time(), "thumb": thumb, "layout": layout}
    (LAYOUTS_DIR / f"{lid}.json").write_text(json.dumps(meta))
    return {k: meta[k] for k in ("id", "name", "updated", "thumb")}


def _c_array_len(path: Path) -> int:
    m = re.search(r"_length\s*=\s*(\d+)", path.read_text())
    return int(m.group(1)) if m else 0


# ---------------------------------------------------------------------------------------------------------------------
# flashing

def _mount_point(dev: Path) -> Path | None:
    """Where `dev` is mounted according to /proc/mounts, wherever the desktop put it."""
    try:
        real = os.path.realpath(dev)
        for line in Path("/proc/mounts").read_text().splitlines():
            src, mnt, *_ = line.split()
            if src == real:
                return Path(mnt.replace("\\040", " "))
    except OSError:
        pass
    return None


def find_rp2_drive(timeout: float = 60) -> Path | None:
    """Wait for the RP2040 bootloader drive. On Linux: any place it is mounted, else mount it with udisksctl
    (without udisks2 you have to mount it yourself)."""
    user = os.environ.get("USER", "")
    label_dev = Path("/dev/disk/by-label/RPI-RP2")
    deadline = time.monotonic() + timeout
    next_mount = 0.0
    while time.monotonic() < deadline and not flash_cancel.is_set():
        if sys.platform == "darwin":
            volumes = Path("/Volumes")
            if volumes.exists():
                for drive in sorted(volumes.glob("RPI-RP2*")):
                    if (drive / "INFO_UF2.TXT").exists():
                        return drive
        else:
            for base in (Path("/run/media") / user, Path("/media") / user, Path("/media"), Path("/mnt")):
                drive = base / "RPI-RP2"
                if (drive / "INFO_UF2.TXT").exists():
                    return drive
            if label_dev.exists():
                mnt = _mount_point(label_dev)
                if mnt and (mnt / "INFO_UF2.TXT").exists():
                    return mnt
                if not mnt and time.monotonic() >= next_mount:
                    next_mount = time.monotonic() + 3
                    try:
                        subprocess.run(["udisksctl", "mount", "-b", str(label_dev)], capture_output=True, timeout=15)
                    except (OSError, subprocess.SubprocessError):
                        pass  # no udisks2: the user mounts it
        flash_cancel.wait(0.5)
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Vial keymap backup (raw HID only: the virtual serial port reaches the studio handler, not VIA/Vial)

def _open_vial():
    from companion import lily58_lcd_companion as comp
    if sys.platform == "darwin":
        dev = comp._open_mac_hid(comp.VID, comp.PID, any_reply=True)
        return (lambda pkt: dev.exchange(pkt, 1.0), dev.close) if dev else (None, None)
    path = comp.find_device(comp.VID, comp.PID)
    if not path:
        return None, None
    fd = os.open(path, os.O_RDWR)
    return (lambda pkt: comp.exchange(fd, pkt, 1.0, any_reply=True)), lambda: os.close(fd)


def _kb_on_usb() -> bool:
    from companion import lily58_lcd_companion as comp
    if sys.platform == "darwin":
        out = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w", "0"], capture_output=True, text=True).stdout
        return f'"idVendor" = {comp.VID}' in out and f'"idProduct" = {comp.PID}' in out
    for d in Path("/sys/bus/usb/devices").glob("*"):
        try:
            if int((d / "idVendor").read_text(), 16) == comp.VID and int((d / "idProduct").read_text(), 16) == comp.PID:
                return True
        except (OSError, ValueError):
            continue
    return False


VIAL_BUSY = "Another app (usually Vial.app) has the keyboard open, so the Vial keymap can't be read. Quit Vial and retry"


def vial_store() -> vialkeep.Store:
    return vialkeep.Store(DATA_DIR / "vial-backups")


def vial_read() -> dict | None:
    """Current Vial data of the connected half, or None when no keyboard is reachable."""
    xfer, close = _open_vial()
    if xfer is None:
        if _kb_on_usb():
            raise vialkeep.VialError(VIAL_BUSY)
        return None
    try:
        return vialkeep.read_all(vialkeep.Vial(xfer), *vialkeep.geometry(QMK_HOME / "keyboards" / KEYBOARD / "keyboard.json"))
    finally:
        close()


_KC_CACHE: dict = {}
_KC_FUNCS = {"MO": 0x5220, "TG": 0x5260, "TO": 0x5200, "TT": 0x52C0, "OSL": 0x5280, "DF": 0x5240}
_KC_MODS = {"LCTL": 0x01, "C": 0x01, "LSFT": 0x02, "S": 0x02, "LALT": 0x04, "A": 0x04, "LOPT": 0x04, "LGUI": 0x08, "G": 0x08,
            "LCMD": 0x08, "RCTL": 0x11, "RSFT": 0x12, "RALT": 0x14, "ROPT": 0x14, "RGUI": 0x18, "RCMD": 0x18}


def qmk_keycode_names() -> dict[str, int]:
    """Keycode names from QMK's generated keycodes.h (enum values and their aliases)."""
    if "names" not in _KC_CACHE:
        raw, names = {}, {"_______": 1, "XXXXXXX": 0}
        for f in ("quantum/keycodes.h", "quantum/keymap_extras/keymap_us.h"):
            path = QMK_HOME / f
            if path.exists():
                for m in re.finditer(r"^\s*(\w+)\s*=\s*(\w+)\s*,", path.read_text(errors="replace"), re.M):
                    raw[m.group(1)] = m.group(2)
        def val(n, depth=0):
            v = raw.get(n)
            if v is None or depth > 8:
                return None
            return int(v, 0) if v[0].isdigit() else val(v, depth + 1)
        for n in raw:
            v = val(n)
            if v is not None:
                names[n] = v
        _KC_CACHE["names"] = names
        us = QMK_HOME / "quantum/keymap_extras/keymap_us.h"
        if us.exists():
            for m in re.finditer(r"^#define\s+(KC_\w+)\s+([^/\n]+)", us.read_text(errors="replace"), re.M):
                names[m.group(1)] = parse_keycode(m.group(2))
    return _KC_CACHE["names"]


def parse_keycode(expr: str) -> int:
    expr = expr.strip()
    names = qmk_keycode_names()
    if expr in names:
        return names[expr]
    if re.fullmatch(r"0x[0-9a-fA-F]+|\d+", expr):
        return int(expr, 0)
    m = re.fullmatch(r"(\w+)\((.*)\)", expr, re.S)
    if not m:
        return 0
    fn, args = m.group(1), [a.strip() for a in m.group(2).split(",")]
    num = lambda a: int(a, 0) if re.fullmatch(r"0x[0-9a-fA-F]+|\d+", a) else 0
    if fn in _KC_FUNCS:
        return _KC_FUNCS[fn] | (num(args[0]) & 0x1F)
    if fn == "LT" and len(args) == 2:
        return 0x4000 | (num(args[0]) & 0x0F) << 8 | (parse_keycode(args[1]) & 0xFF)
    if fn in _KC_MODS and len(args) == 1:
        return (_KC_MODS[fn] << 8) | parse_keycode(args[0])
    if fn.endswith("_T") and fn[:-2] in _KC_MODS and len(args) == 1:
        return 0x2000 | (_KC_MODS[fn[:-2]] << 8) | (parse_keycode(args[0]) & 0xFF)
    return 0


def _split_args(body: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in body:
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += (ch == "(") - (ch == ")")
        cur += ch
    if cur.strip():
        out.append(cur)
    return [a.strip() for a in out]


def keymap_c_layers(path: Path) -> list[list[int]]:
    """Each LAYOUT(...) of a keymap.c as keycodes in keyboard.json layout order (comments stripped)."""
    src = re.sub(r"//[^\n]*|/\*.*?\*/", "", path.read_text(errors="replace"), flags=re.S)
    m = re.search(r"keymaps\s*\[\s*\]\s*\[[^]]*\]\s*\[[^]]*\]\s*=\s*\{", src)
    if not m:
        return []
    layers, i = [], m.end()
    while True:
        lm = re.compile(r"LAYOUT\w*\s*\(").search(src, i)
        if not lm:
            break
        depth, j = 1, lm.end()
        while j < len(src) and depth:
            depth += (src[j] == "(") - (src[j] == ")")
            j += 1
        layers.append([parse_keycode(a) for a in _split_args(src[lm.end():j - 1])])
        i = j
    return layers


def keymap_layers() -> dict:
    """The keycodes the preview labels keys with: the latest Vial backup if there is one, else the keymap.c defaults."""
    n = len(codegen.KEYS)
    got = vial_store().load()
    if got:
        path, b = got
        try:
            km, rows, cols = bytes.fromhex(b["keymap"]), b["rows"], b["cols"]
            layers = [[int.from_bytes(km[((layer * rows + r) * cols + c) * 2:][:2], "big") if r < rows and c < cols else 0
                       for r, c, *_ in codegen.KEYS] for layer in range(b["layers"])]
            return {"source": "vial", "time": b.get("time"), "layers": layers}
        except (KeyError, ValueError, TypeError):
            pass
    km = KEYMAP_DIR / "keymap.c"
    if km.exists():
        key = km.stat().st_mtime
        if _KC_CACHE.get("kmc", (None,))[0] != key:
            _KC_CACHE["kmc"] = (key, [(l + [0] * n)[:n] for l in keymap_c_layers(km)])
        return {"source": "keymap.c", "layers": _KC_CACHE["kmc"][1]}
    return {"source": None, "layers": []}


def vial_backup_now() -> dict:
    b = vial_read()
    if b is None:
        raise vialkeep.VialError("Keyboard not reachable over raw HID (plugged in? running a Vial firmware?)")
    p = vial_store().save(b)
    return {"ok": True, "name": p.name, "time": b["time"]}


def vial_replaced_store() -> vialkeep.Store:
    """What a sync overwrote on the other half, kept apart so Restore still picks the newest real backup."""
    return vialkeep.Store(DATA_DIR / "vial-backups" / "replaced")


def vial_restore(name: str | None = None, unlock: bool = False, on_wait=None) -> dict:
    found = vial_store().load(name)
    if not found:
        raise ValueError("No Vial backup saved yet.")
    path, want = found
    xfer, close = _open_vial()
    if xfer is None:
        raise vialkeep.VialError(VIAL_BUSY + "." if _kb_on_usb() else "Keyboard not reachable over raw HID.")
    try:
        v = vialkeep.Vial(xfer)
        cur = vialkeep.read_all(v, want["rows"], want["cols"], want["encoders"])
        if cur.get("half") != want.get("half") and vialkeep.diff(cur, want)["changed"]:
            vial_replaced_store().save(cur)
        res = vialkeep.restore(v, cur, want, allow_unlock=unlock, on_wait=on_wait)
        if res["writes"]:
            after = vialkeep.read_all(v, want["rows"], want["cols"], want["encoders"])
            res["remaining"] = vialkeep.diff(after, want)["changed"]
        else:
            res["remaining"] = list(res["skipped"])
        return {"ok": True, "name": path.name, "half": cur.get("half"), "backupHalf": want.get("half"), **res}
    finally:
        close()


def vial_status() -> dict:
    files = vial_store().list()
    return {"backups": [p.name for p in files[:10]], "last": files[0].name if files else None}


def _vial_put(backup: dict, name: str, cur: dict, prefix: str) -> str:
    """Bring the half on USB in line with `backup`: the half it came from gets back what a flash reset, the other
    half gets a copy."""
    own = cur.get("half") == backup.get("half")
    try:
        d = vialkeep.diff(cur, backup)
    except vialkeep.VialError as exc:
        return f" {prefix}Vial keymap not compared ({exc}); your backup is {name}."
    if not d["changed"]:
        return f" {prefix}Vial keymap {'kept' if own else 'already matches'}."
    src = vialkeep.HALF_NAME[backup["half"]]
    _fs(state="restoring", message=f"{prefix}Firmware reset the Vial data ({', '.join(d['changed'])}); restoring the backup..."
        if own else f"{prefix}copying the {src} half's Vial keymap ({', '.join(d['changed'])})...")
    try:
        res = vial_restore(name)
    except Exception as exc:  # noqa: BLE001 -- the flash itself worked
        return f" {prefix}Restoring the Vial backup failed ({exc}); use Vial keymap → Restore to retry."
    done = "Vial keymap restored" if own else f"Vial keymap copied from the {src} half"
    msg = f" {prefix}{done} from the backup." if own else f" {prefix}{done} (what it had is in vial-backups/replaced)."
    if res["skipped"]:
        flash_state["vialUnlock"] = True
        msg = (f" {prefix}{done}, except {', '.join(res['skipped'])}: those need Vial unlocked. With that half on USB, "
               f"click Restore with unlock and {vialkeep.UNLOCK_HINT}.")
    if res["dropped"]:
        msg += f" Not restorable: {', '.join(res['dropped'])}."
    return msg


def _vial_after_flash(backup: dict, name: str, halves: list[str] | None = None) -> str:
    """Bring each half in `halves` (default: the one the backup came from) in line with the backup, in whatever order
    they show up on USB. Both halves report the same Vial UID, so the half comes from the studio ping; a backup taken
    from firmware that can't report it is never restored automatically (it could land on the other half)."""
    src = backup.get("half")
    if src is None:
        return (" The firmware that was on the keyboard couldn't say which half it was, so the Vial keymap wasn't "
                "restored automatically: plug the cable into the half you normally use, then Firmware → Vial keymap → "
                "Restore (it only writes what differs).")
    pending = list(halves or [src])
    multi = len(pending) > 1
    notes, busy = [], False

    def waiting() -> str:
        if len(pending) > 1:
            return "Waiting for the keyboard on USB to check the Vial keymap..."
        h = pending[0]
        if h == src:
            return f"Plug the USB cable into the {vialkeep.HALF_NAME[h]} half to check its Vial keymap (the backup came from it)..."
        return f"Plug the USB cable into the {vialkeep.HALF_NAME[h]} half to copy the {vialkeep.HALF_NAME[src]} half's Vial keymap to it..."

    _fs(state="verifying", message=f"Waiting for the {vialkeep.HALF_NAME[src]} half on USB to check the Vial keymap..."
        if pending == [src] else waiting())
    deadline = time.monotonic() + VIAL_RECONNECT
    while pending and time.monotonic() < deadline and not flash_cancel.is_set():
        try:
            cur = vial_read()
        except OSError as exc:
            cur, busy = None, VIAL_BUSY in str(exc)
        h = cur.get("half") if cur is not None else None
        if h in pending:
            busy = False
            notes.append(_vial_put(backup, name, cur, f"{vialkeep.HALF_NAME[h].capitalize()} half: " if multi else ""))
            pending.remove(h)
            deadline = time.monotonic() + VIAL_RECONNECT
            if pending:
                _fs(state="verifying", message=waiting())
            continue
        if cur is not None:
            _fs(state="verifying", message=waiting())
        time.sleep(1.0)
    out = "".join(notes)
    if not pending:
        return out
    left = " and ".join(vialkeep.HALF_NAME[h] for h in pending)
    if flash_cancel.is_set():
        return out + f" Stopped before the {left} half's Vial keymap was checked."
    if busy:
        return out + (" Vial.app grabbed the keyboard after it rebooted, so the Vial keymap wasn't checked: quit Vial and use "
                      "Vial keymap → Restore (it only writes what differs).")
    if pending == [src]:
        return out + (f" The {left} half didn't come back on USB, so its Vial keymap wasn't checked. Plug it in and use "
                      "Vial keymap → Restore if anything changed.")
    return out + (f" The {left} half didn't come on USB, so it wasn't synced: plug it in and use Vial keymap → Restore "
                  "(it only writes what differs).")


VIAL_RECONNECT = float(os.environ.get("LCDSTUDIO_VIAL_RECONNECT", "120"))
FLASH_TIMEOUT = float(os.environ.get("LCDSTUDIO_FLASH_TIMEOUT", "120"))
flash_state = {"state": "idle", "step": 0, "steps": 0, "message": ""}
flash_lock = threading.Lock()
flash_cancel = threading.Event()


def _fs(**kw) -> None:
    flash_state.update(kw)


def cancel_flash() -> dict:
    flash_cancel.set()
    return {"ok": True}


def _flash_job(uf2: Path, halves: int, vial_backup: bool = True, vial_sync: bool = False) -> None:
    """Copy `uf2` to each half in turn. After a copy the RP2040 reboots and its drive vanishes; only then do we wait
    for the next half, so the first half's still-mounted drive can't be mistaken for the second."""
    try:
        backup, name, note = None, "", ""
        if vial_backup:
            _fs(state="backup", message="Backing up the Vial keymap...")
            try:
                backup = vial_read()
            except OSError as exc:
                raise RuntimeError(f"Nothing was flashed: {exc}. Or untick the backup option to flash anyway "
                                   "(Vial's File → Save current layout is the manual backup).") from exc
            if backup is None:
                note = " (No Vial backup: keyboard wasn't reachable before flashing.)"
            else:
                name = vial_store().save(backup).name
        for i in range(1, halves + 1):
            if flash_cancel.is_set():
                _fs(state="cancelled", message="Flash cancelled.")
                return
            _fs(state="waiting", step=i, steps=halves,
                message=f"Half {i} of {halves}: hold BOOT (or double-tap reset) on {'the first half' if i == 1 and halves > 1 else 'the other half' if i > 1 else 'a half'}...")
            drive = find_rp2_drive(FLASH_TIMEOUT)
            if flash_cancel.is_set():
                _fs(state="cancelled", message="Flash cancelled.")
                return
            if not drive:
                raise RuntimeError(f"RPI-RP2 drive not found after {int(FLASH_TIMEOUT)} s. Hold BOOT (or double-tap reset) and try again. On Linux the drive must be mounted: install udisks2 or mount RPI-RP2 yourself.")
            _fs(state="copying", message=f"Half {i} of {halves}: copying {uf2.name}...")
            try:
                shutil.copyfile(uf2, drive / "lily58-lcd-studio.uf2")
            except OSError as exc:
                if exc.errno == errno.EROFS and shutil.which("picotool"):
                    _fs(state="copying", message=f"Half {i} of {halves}: flashing via picotool...")
                    proc = subprocess.run(["picotool", "load", "-v", "-x", str(uf2)], capture_output=True, text=True)
                    if proc.returncode != 0:
                        raise RuntimeError((proc.stderr or proc.stdout).strip() or "picotool flash failed")
                elif drive.exists():  # the RP2040 reboots as soon as it has the whole file, yanking the mount mid-close
                    raise
            deadline = time.monotonic() + 30
            while drive.exists() and time.monotonic() < deadline:
                time.sleep(0.3)
        if backup is not None:
            note = _vial_after_flash(backup, name, ["L", "R"] if vial_sync else None)
        _fs(state="done", message=f"Flashed {halves} {'halves' if halves > 1 else 'half'}.{note}")
    except Exception as exc:  # noqa: BLE001 -- shown in the UI
        _fs(state="error", message=str(exc))
    finally:
        flash_lock.release()


def start_flash(build_id: str | None = None, halves: int = 2, vial_backup: bool = True, vial_sync: bool = False) -> None:
    uf2 = UF2_PATH
    if build_id:
        if not ID_BUILD.match(build_id) or not (BUILDS_DIR / f"{build_id}.uf2").exists():
            raise ValueError("unknown build")
        uf2 = BUILDS_DIR / f"{build_id}.uf2"
    if not uf2.exists():
        raise ValueError("No .uf2 built yet.")
    if not flash_lock.acquire(blocking=False):
        raise BuildBusy("A flash is already in progress.")
    flash_cancel.clear()
    flash_state.pop("vialUnlock", None)
    _fs(state="waiting", step=1, steps=halves, message="Starting...")
    threading.Thread(target=_flash_job, args=(uf2, 2 if halves == 2 else 1, vial_backup, vial_sync), daemon=True).start()


def _sync_job() -> None:
    try:
        b = vial_read()
        if b is None:
            raise RuntimeError("Keyboard not reachable over raw HID (plugged in? running a Vial firmware?)")
        if b.get("half") not in vialkeep.HALF_NAME:
            raise RuntimeError("This firmware can't say which half is on USB. Build & Flash both halves once, or use "
                               "Back up, move the cable, then Restore.")
        name = vial_store().save(b).name
        src, dst = b["half"], "R" if b["half"] == "L" else "L"
        note = _vial_after_flash(b, name, [dst])
        _fs(state="done", message=f"Backed up the {vialkeep.HALF_NAME[src]} half.{note}")
    except Exception as exc:  # noqa: BLE001 -- shown in the UI
        _fs(state="error", message=str(exc))
    finally:
        flash_lock.release()


def start_vial_sync() -> None:
    """Back up the half on USB, then wait for the cable to move and copy that backup onto the other half."""
    if not flash_lock.acquire(blocking=False):
        raise BuildBusy("A flash is already in progress.")
    flash_cancel.clear()
    flash_state.pop("vialUnlock", None)
    _fs(state="backup", step=0, steps=0, message="Backing up the Vial keymap of the half on USB...")
    threading.Thread(target=_sync_job, daemon=True).start()


# ---------------------------------------------------------------------------------------------------------------------
# export / import (layout + images + font sources in one JSON file)

def export_bundle(layout: dict | None = None) -> dict:
    if layout is None:
        layout = json.loads(LAYOUT_FILE.read_text()) if LAYOUT_FILE.exists() else {}
    used_imgs, used_fonts = set(), set()
    for scr in (layout.get("screens") or {}).values():
        if not isinstance(scr, dict):
            continue
        for el in scr.get("elements") or []:
            if not isinstance(el, dict):
                continue
            if el.get("asset"):
                used_imgs.add(el["asset"])
            for sid in el.get("slides") or []:
                if sid:
                    used_imgs.add(sid)
            if el.get("font"):
                used_fonts.add(el["font"])
    boot = layout.get("boot") or {}
    if isinstance(boot, dict):
        if boot.get("asset"):
            used_imgs.add(boot["asset"])
        if boot.get("font"):
            used_fonts.add(boot["font"])
    imgs = {i: base64.b64encode((IMAGES_DIR / f"{i}.bin").read_bytes()).decode()
            for i in sorted(used_imgs) if ID_IMAGE.match(i) and (IMAGES_DIR / f"{i}.bin").exists()}
    fonts = {}
    seen_font_src: dict[str, str] = {}
    for fid in sorted(used_fonts):
        d = FONTS_DIR / fid
        if ID_FONT.match(fid) and (d / "meta.json").exists():
            meta = json.loads((d / "meta.json").read_text())
            src = next(d.glob("source.*"), None)
            if src:
                raw = src.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if digest in seen_font_src:
                    fonts[fid] = {"meta": meta, "sameAs": seen_font_src[digest]}
                else:
                    seen_font_src[digest] = fid
                    fonts[fid] = {"meta": meta, "data": base64.b64encode(raw).decode()}
    return {"studio": "lily58-lcd-studio", "version": 1, "layout": layout, "images": imgs, "fonts": fonts}


def compressed_bundle(layout: dict | None = None) -> bytes:
    bundle = export_bundle(layout)
    return gzip.compress(json.dumps(bundle, separators=(",", ":"), sort_keys=True).encode(), compresslevel=9, mtime=0)


def import_bundle(bundle: dict) -> dict:
    if bundle.get("studio") != "lily58-lcd-studio":
        raise ValueError("not a studio export file")
    remap = {}
    for old_id, data in (bundle.get("images") or {}).items():
        remap[old_id] = store_image("data:;base64," + data)["id"]
    raw_fonts = bundle.get("fonts") or {}
    for old_id, f in raw_fonts.items():
        m = f["meta"]
        data = f.get("data")
        if data is None and f.get("sameAs") in raw_fonts:
            data = raw_fonts[f["sameAs"]].get("data")
        if not data:
            continue
        remap[old_id] = create_font({"data": data, "filename": "imported" + m.get("ext", ".ttf"), "size": m["size"],
                                     "aa": m["aa"], "glyphs": m.get("glyphs", ""), "label": m.get("label") or m.get("family", "")})
    layout = copy.deepcopy(bundle.get("layout") or {})
    for scr in (layout.get("screens") or {}).values():
        for el in scr.get("elements") or []:
            for k in ("asset", "font"):
                if el.get(k) in remap:
                    el[k] = remap[el[k]]
            if isinstance(el.get("slides"), list):
                el["slides"] = [remap.get(sid, sid) for sid in el["slides"]]
    boot = layout.get("boot")
    if isinstance(boot, dict):
        for k in ("asset", "font"):
            if boot.get(k) in remap:
                boot[k] = remap[boot[k]]
    return layout


# ---------------------------------------------------------------------------------------------------------------------
# Keymap API: one Vial session, and the routes that drive it (studio/vial/session.py owns the policy)

KB_SESSION = None                  # the one live studio.vial.session.Session
KB_SESSION_LOCK = threading.Lock()  # connect/disconnect; writes are serialised by the session's own lock
_KB_MODULES: dict = {}


def kb_modules() -> dict:
    """The Vial device layer, imported on first use: the LCD editor never needs it."""
    if not _KB_MODULES:
        from studio.vial import session as session_py
        from studio.vial import vil as vil_py
        _KB_MODULES.update(session=session_py, vil=vil_py)
    return _KB_MODULES


def kb_session():
    return KB_SESSION


def kb_preview() -> dict:
    """State + catalogue from `keymaps/vial/vial.json`, for the pane before anything is plugged in.

    The same parser the device path uses, fed the file the firmware would serve, so the preview cannot
    disagree with the real keyboard. The keymap is the keymap the board would boot with: the compiled
    defaults from `keymap.c`'s `LAYOUT()` list, or your latest Vial backup when the studio has one,
    converted from `keyboard.json` order to the doc's `[layer][row][col]`. Both reads are cached on mtime.
    """
    from studio.vial import preview as preview_py

    vial_json = KEYMAP_DIR / "vial.json"
    if not vial_json.is_file():
        raise ValueError(f"no keyboard definition to preview at {vial_json}")
    got = keymap_layers()
    defaults = {
        "layers": got.get("layers") or [],
        "positions": [(int(k[0]), int(k[1])) for k in codegen.KEYS],
        "source": got.get("source"),
    }
    return preview_py.cached(vial_json, defaults=defaults)


def kb_require():
    sess = KB_SESSION
    if sess is None or not sess.connected:
        raise kb_modules()["session"].NotConnected("no keyboard session: POST /api/kb/connect first")
    return sess


MATRIX_HZ_DEFAULT = 30

# A matrix stream holds a request thread for as long as it lasts, so the count is capped: a browser
# that reconnects in a loop (or a page that opens EventSources it never reads) must not eat the
# threads this server answers everything else with.
KB_STREAM_LIMIT = 4
KB_STREAMS = 0


def kb_stream_open() -> bool:
    global KB_STREAMS
    with KB_SESSION_LOCK:
        if KB_STREAMS >= KB_STREAM_LIMIT:
            return False
        KB_STREAMS += 1
        return True


def kb_stream_close() -> None:
    global KB_STREAMS
    with KB_SESSION_LOCK:
        KB_STREAMS = max(0, KB_STREAMS - 1)


def matrix_hz(query: str) -> int:
    """The stream's poll rate: `?hz=`, clamped to what the plan allows rather than refused.

    The band is about the browser (25 Hz is smooth, 40 Hz is plenty), so an out-of-range request is a
    preference to correct, not a bad request to reject.
    """

    low, high = kb_modules()["session"].MATRIX_HZ_RANGE
    try:
        hz = int(dict(parse_qsl(query)).get("hz", MATRIX_HZ_DEFAULT))
    except (TypeError, ValueError):
        hz = MATRIX_HZ_DEFAULT
    return max(low, min(high, hz))


def kb_connect() -> dict:
    """Open the session, or hand back the one that is already open."""
    global KB_SESSION
    mods = kb_modules()
    with KB_SESSION_LOCK:
        sess = KB_SESSION
        if sess is not None:
            try:
                return {"ok": True, "reused": True, "state": sess.state()}
            except mods["session"].SessionError:  # it died since the last request: replace it
                sess.close()
                KB_SESSION = None
        sess = mods["session"].Session()
        sess.open()
        KB_SESSION = sess
        return {"ok": True, "reused": False, "state": sess.state()}


def kb_disconnect() -> dict:
    global KB_SESSION
    with KB_SESSION_LOCK:
        sess, KB_SESSION = KB_SESSION, None
        if sess is not None:
            sess.close()
    return {"ok": True, "connected": False}


def kb_error(exc) -> tuple[int, dict]:
    """A `SessionError` as (status, payload), with the machine-readable part kept machine-readable.

    `detail` is where a locked answer carries the keys to hold: the message says it in a sentence for
    a human, and a hold-keys dialog needs `[[row, col], ...]` without parsing prose.
    """

    status = int(getattr(exc, "status", 400) or 400)
    payload = {"ok": False, "error": str(exc)}
    detail = getattr(exc, "detail", "")
    if detail:
        try:
            payload["detail"] = json.loads(detail)
        except (TypeError, ValueError):
            payload["detail"] = detail
    return status, payload


def kb_route(method: str, path: str, body) -> tuple[int, dict]:
    """`/api/kb/*` -> (status, payload). The one place a device problem becomes an HTTP status.

    A missing, busy, unplugged or locked keyboard is a 409 with a message the browser can show; a
    bad payload is a 400. Neither is a 500, and nothing here writes to a keyboard twice because a
    request was retried: the session's idempotent skip handles that.
    """
    mods = kb_modules()
    body = body if isinstance(body, dict) else {}
    try:
        if method == "GET":
            if path == "/api/kb/preview":  # no session needed: this is the on-disk definition
                return 200, kb_preview()
            if path == "/api/kb/state":
                return 200, kb_require().state()
            if path == "/api/kb/capabilities":
                return 200, kb_require().capabilities()
            if path == "/api/kb/catalog":
                sess = kb_require()
                return 200, {**sess.catalog, "rev": sess.catalog_rev, "settings": sess.settings_catalog}
            if path == "/api/kb/geometry":
                return 200, kb_require().geometry
            if path == "/api/kb/macros":
                return 200, kb_require().read_macros()
            if path == "/api/kb/lighting":
                return 200, kb_require().read_lighting()
            if path == "/api/kb/matrix/state":
                return 200, kb_require().matrix_state()
            return 404, {"ok": False, "error": "not found"}

        if path == "/api/kb/connect":
            return 200, kb_connect()
        if path == "/api/kb/disconnect":
            return 200, kb_disconnect()
        if path == "/api/kb/keymap":
            return 200, kb_require().apply_keymap(body.get("changes"))
        if path == "/api/kb/undo":
            return 200, kb_require().undo(body.get("layer"), body.get("row"), body.get("col"))
        if path == "/api/kb/encoder":
            return 200, kb_require().set_encoder(body.get("layer"), body.get("index"),
                                                 body.get("direction"), body.get("keycode"))
        if path == "/api/kb/options":
            return 200, kb_require().set_options(value=body.get("value"), choices=body.get("options"))
        if path == "/api/kb/unlock":
            return 200, kb_require().unlock(timeout=body.get("timeout"))
        if path == "/api/kb/lock":
            return 200, kb_require().lock()
        if path == "/api/kb/settings":
            return 200, kb_require().set_settings(body.get("changes"))
        if path == "/api/kb/settings/reset":
            # The firmware's own compiled defaults, written by the firmware (0xFE 0x0C) and read
            # back: the answer carries the set-settings shape plus the values that came back, so a
            # panel can redraw from one response.
            return 200, kb_require().reset_settings()
        if path == "/api/kb/dynamic":
            return 200, kb_require().set_dynamic(body.get("kind"), body.get("index"), body.get("entry"))
        if path == "/api/kb/macros":
            # `entries` is the documented name; `slots` is what the Macros panel holds its draft in.
            slots = body.get("entries", body.get("slots"))
            return 200, kb_require().write_macros(slots)
        if path == "/api/kb/lighting":
            return 200, kb_require().write_lighting(body)
        if path == "/api/kb/layers/duplicate":
            return 200, kb_require().duplicate_layer(body.get("src"), body.get("dst"))
        if path == "/api/kb/layers/clear":
            return 200, kb_require().clear_layer(body.get("layer"))
        if path == "/api/kb/layers/swap":
            return 200, kb_require().swap_layers(body.get("a"), body.get("b"))
        if path == "/api/kb/layers/move":
            return 200, kb_require().move_layer(body.get("from"), body.get("to"))
        if path == "/api/kb/vil/save":
            sess = kb_require()
            text = mods["vil"].save(sess)
            return 200, {"ok": True, "vil": text, "uid": sess.uid.hex(),
                         "name": f"lily58-{sess.uid.hex()[:8]}.vil"}
        if path == "/api/kb/vil/load":
            return 200, mods["vil"].load(kb_require(), body.get("vil"),
                                         allow_uid_mismatch=bool(body.get("allowUidMismatch")))
        return 404, {"ok": False, "error": "not found"}
    except mods["session"].SessionError as exc:
        return kb_error(exc)
    except OSError as exc:  # a transport failure that happened outside the session's own translation
        return 409, {"ok": False, "error": f"the keyboard is not reachable: {exc}"}
    except (KeyError, TypeError, ValueError) as exc:  # a malformed body, not a device problem
        return 400, {"ok": False, "error": f"bad request: {exc}"}


# ---------------------------------------------------------------------------------------------------------------------
# HTTP

def rgb_mode_names() -> list:
    names = set()
    for f in (QMK_HOME / "quantum/rgb_matrix/animations").glob("*.h"):
        names.update(re.findall(r"RGB_MATRIX_EFFECT\(([A-Z0-9_]+)\)", f.read_text()))
    return sorted(names)


_NP_CACHE: dict = {"ts": 0.0, "raw": "", "cover": None, "accent": "#ffc600", "res": None}


def now_playing_info() -> dict:
    now = time.monotonic()
    if _NP_CACHE["res"] is not None and now - _NP_CACHE["ts"] < 2.0:
        return _NP_CACHE["res"]
    from companion import lily58_lcd_companion as comp
    title, state, pos = comp.media_info()
    if state and title and title != _NP_CACHE["raw"]:
        _NP_CACHE["raw"] = title
        raw_img = comp.fetch_cover_bytes()
        _NP_CACHE["raw_img"] = raw_img
        _NP_CACHE["cover"] = None
        _NP_CACHE["accent"] = "#ffc600"
        if raw_img:
            try:
                import io
                from PIL import Image
                im = Image.open(io.BytesIO(raw_img)).convert("RGB")
                im.thumbnail((135, 135), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                _NP_CACHE["cover"] = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
                q = im.resize((45, 45), Image.Resampling.LANCZOS).quantize(colors=64, method=Image.Quantize.MEDIANCUT)
                pal = q.getpalette() or []
                used = {idx for idx in q.getdata() if idx * 3 + 2 < len(pal)}
                best = (0.0, (255, 198, 0))
                for idx in used:
                    r, g, b = pal[idx * 3], pal[idx * 3 + 1], pal[idx * 3 + 2]
                    mx, mn = max(r, g, b), min(r, g, b)
                    if mx < 45:
                        continue
                    sat = (mx - mn) / mx
                    score = sat * (0.4 + 0.6 * (mx / 255.0))
                    if score > best[0]:
                        best = (score, (r, g, b))
                r, g, b = best[1]
                _NP_CACHE["accent"] = f"#{r:02x}{g:02x}{b:02x}"
            except Exception:
                pass
    elif not state:
        _NP_CACHE["raw"] = ""
        _NP_CACHE["cover"] = None
    res = {
        "title": comp.ascii_text(title).decode() if title else "",
        "rawTitle": title,
        "state": state,
        "pos": pos,
        "cover": _NP_CACHE["cover"] if state else None,
        "accent": _NP_CACHE["accent"] if state else "#ffc600",
    }
    _NP_CACHE["ts"] = now
    _NP_CACHE["res"] = res
    return res


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _json(self, code: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    # ---- the matrix stream (Server-Sent Events) -------------------------------------------------

    def _sse(self, event: str, data: dict) -> None:
        """One SSE frame. `wfile` is unbuffered, so a write is also a probe: it fails on a dead peer."""

        self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def _kb_matrix_stream(self, query: str) -> None:
        """`GET /api/kb/matrix/stream`: press/release edges until the client goes away.

        The loop runs in this request's own thread and the session yields the frames, so a browser
        that closes the tab ends it by breaking the generator: nothing keeps polling, no thread is
        left behind, and the rest of the server (one thread per connection) keeps answering. A
        locked keyboard is a JSON 409 with the keys to hold, sent before the stream headers exist.
        """

        mods = kb_modules()
        try:
            hz = matrix_hz(query)
            sess = kb_require()
            head = sess.matrix_state()  # locked or unreadable: a 409, never an empty-looking stream
        except mods["session"].SessionError as exc:
            return self._json(*kb_error(exc))
        if not kb_stream_open():
            return self._json(429, {"ok": False, "error": f"{KB_STREAM_LIMIT} matrix streams are "
                                                         f"already open; close one and retry"})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        edges = sess.matrix_edges(interval=1.0 / hz)
        try:
            self._sse("hello", {"rows": head["rows"], "cols": head["cols"], "hz": hz,
                                "pressed": head["pressed"], "interval": round(1.0 / hz, 4)})
            for frame in edges:
                self._sse(frame["event"], frame)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client hung up: the one ending this loop is supposed to have
        except OSError:
            pass  # a socket that died some other way is still a client that left
        except mods["session"].SessionError as exc:
            status, payload = kb_error(exc)
            try:
                self._sse("error", {**payload, "status": status})
            except OSError:
                pass
        except Exception:  # noqa: BLE001 -- the headers are out; a JSON 500 would corrupt the stream
            pass
        finally:
            edges.close()
            kb_stream_close()

    def do_GET(self) -> None:
        p, _, query = self.path.partition("?")
        try:
            if p in ("/", "/index.html"):
                return self._bytes((STUDIO_DIR / "web" / "index.html").read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if p == "/DepartureMono-Regular.otf":
                return self._bytes((STUDIO_DIR / "assets/DepartureMono-Regular.otf").read_bytes(), "font/otf",
                                   {"Cache-Control": "max-age=31536000, immutable"})
            m = re.fullmatch(r"/web/([a-z0-9/_-]+)\.(js|css)", p)
            if m and ".." not in m[1] and (STUDIO_DIR / "web" / f"{m[1]}.{m[2]}").is_file():
                ctype = "text/javascript; charset=utf-8" if m[2] == "js" else "text/css; charset=utf-8"
                return self._bytes((STUDIO_DIR / "web" / f"{m[1]}.{m[2]}").read_bytes(), ctype, {"Cache-Control": "no-store"})
            if p == "/api/meta":
                return self._json(200, {
                    "rgbModes": rgb_mode_names(), "backlightLevels": BACKLIGHT_LEVELS, "keys": [list(k) for k in codegen.KEYS],
                    "uf2Exists": UF2_PATH.exists(), "customActive": (KEYMAP_DIR / "custom_display.c").exists(),
                    "legends": legends.meta(), "keymapLayers": keymap_layers(), "knobMatrix": codegen.KNOB_MATRIX,
                })
            if p == "/api/fonts":
                return self._json(200, font_payload(load_fonts()))
            if p == "/api/presets":
                return self._bytes((STUDIO_DIR / "presets.json").read_bytes(), "application/json")
            if p == "/api/system-fonts":
                return self._json(200, system_fonts())
            if p == "/api/layout":
                return self._json(200, json.loads(LAYOUT_FILE.read_text()) if LAYOUT_FILE.exists() else None)
            if p == "/api/images":
                return self._json(200, load_images())
            if p in ("/api/image-preview", "/api/cover-preview"):
                from urllib.parse import parse_qsl
                data = (image_preview if p == "/api/image-preview" else cover_preview)(dict(parse_qsl(query)))
                return self._bytes(data, "image/png") if data else self._json(404, {"error": "nothing to preview"})
            m = re.fullmatch(r"/api/images/([0-9a-f]{40})/frames", p)
            if m:
                return self._json(200, image_frames(m[1]))
            m = re.fullmatch(r"/api/images/([0-9a-f]{40})", p)
            if m and (IMAGES_DIR / f"{m[1]}.bin").exists():
                return self._bytes((IMAGES_DIR / f"{m[1]}.bin").read_bytes(), "application/octet-stream",
                                   {"Cache-Control": "max-age=31536000, immutable"})
            if p == "/api/export":
                return self._bytes(json.dumps(export_bundle()).encode(), "application/json",
                                   {"Content-Disposition": 'attachment; filename="lily58-lcd-layout.json"'})
            if p == "/api/builds":
                return self._json(200, list_builds())
            m = re.fullmatch(r"/api/builds/(b\d{17}-[0-9a-f]{8})/(download|layout)", p)
            if m and (BUILDS_DIR / f"{m[1]}.uf2").exists():
                if m[2] == "layout":
                    return self._json(200, json.loads((BUILDS_DIR / f"{m[1]}.json").read_text()).get("layout"))
                return self._bytes((BUILDS_DIR / f"{m[1]}.uf2").read_bytes(), "application/octet-stream",
                                   {"Content-Disposition": f'attachment; filename="lily58-lcd-{m[1]}.uf2"'})
            if p == "/api/layouts":
                return self._json(200, list_layouts())
            m = re.fullmatch(r"/api/layouts/(l[0-9a-f]{10})", p)
            if m and (LAYOUTS_DIR / f"{m[1]}.json").exists():
                return self._json(200, json.loads((LAYOUTS_DIR / f"{m[1]}.json").read_text()))
            if p == "/api/vial":
                return self._json(200, vial_status())
            if p == "/api/flash/status":
                return self._json(200, flash_state)
            if p == "/api/companion":
                return self._json(200, companion_check("check"))
            if p == "/api/nowplaying":
                return self._json(200, now_playing_info())
            if p == "/api/kb/matrix/stream":
                return self._kb_matrix_stream(query or "")
            if p.startswith("/api/kb/"):
                return self._json(*kb_route("GET", p, None))
            if p == "/api/download":
                if not UF2_PATH.exists():
                    return self._json(404, {"error": "not built"})
                return self._bytes(UF2_PATH.read_bytes(), "application/octet-stream",
                                   {"Content-Disposition": f'attachment; filename="{UF2_PATH.name}"'})
            self._json(404, {"error": "not found"})
        except ValueError as exc:  # unknown image id etc.
            self._json(404, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 -- report to the UI
            self._json(500, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:
        self._mutate("POST")

    def do_PUT(self) -> None:
        self._mutate("PUT")

    def do_DELETE(self) -> None:
        self._mutate("DELETE")

    def _mutate(self, method: str) -> None:
        # Custom header => browsers must preflight cross-origin requests, which we never approve: blocks other
        # websites from triggering builds/flashes on this local server.
        if self.headers.get("X-Studio") != "1":
            return self._json(403, {"error": "missing X-Studio header"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._json(413, {"error": "request too large"})
        raw = self.rfile.read(length) if length else b"null"
        p = self.path.split("?", 1)[0]
        try:
            body = json.loads(raw or b"null")
            if p.startswith("/api/kb/"):
                return self._json(*kb_route(method, p, body))
            if method == "PUT" and p == "/api/layout":
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                tmp = LAYOUT_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(body))
                tmp.replace(LAYOUT_FILE)
                return self._json(200, {"ok": True, **layout_hashes(body)})
            if method == "POST" and p == "/api/images":
                return self._json(200, store_image(body["dataUrl"]))
            if method == "POST" and p == "/api/images/compose":
                return self._json(200, compose_image(body))
            if method == "POST" and p == "/api/fonts":
                fid = create_font(body)
                return self._json(200, next(f for f in font_payload(load_fonts()) if f["id"] == fid))
            m = re.fullmatch(r"/api/fonts/(f[0-9a-f]{12})", p)
            if method == "DELETE" and m:
                shutil.rmtree(FONTS_DIR / m[1], ignore_errors=True)
                _font_cache.pop(m[1], None)
                return self._json(200, {"ok": True})
            if method == "POST" and p == "/api/build":
                result = build(body, wait=False, force=bool(isinstance(body, dict) and body.pop("_force", False)))
                return self._json(200 if result["ok"] else 500, result)
            if method == "POST" and p == "/api/live":
                res = live_hid(body or {})
                return self._json(200 if res.get("ok") else 400, res)
            if method == "POST" and p == "/api/companion":
                res = companion_check((body or {}).get("action", "check"))
                return self._json(200 if res.get("ok") else 400, res)
            if method == "POST" and p == "/api/reset":
                proc = restore_stock(wait=False)
                ok = proc.returncode == 0
                return self._json(200 if ok else 500, {"ok": ok, "message": "Stock Mechboards display restored and rebuilt."
                                                       if ok else "Restore failed", "log": proc.stdout[-2000:] + proc.stderr[-2000:]})
            if method == "POST" and p == "/api/flash":
                b = body or {}
                bid = b.get("build")
                halves = 1 if b.get("halves") == 1 else 2
                if not bid and isinstance(b.get("layout"), dict):
                    res = build(b["layout"], wait=False)
                    if not res["ok"]:
                        return self._json(500, res)
                    bid = res.get("buildId")
                start_flash(bid, halves, vial_backup=b.get("vialBackup") is not False, vial_sync=b.get("vialSync") is True)
                return self._json(200, {"ok": True, "buildId": bid})
            if method == "POST" and p == "/api/vial/sync":
                start_vial_sync()
                return self._json(200, {"ok": True})
            if method == "POST" and p == "/api/vial/backup":
                return self._json(200, vial_backup_now())
            if method == "POST" and p == "/api/vial/restore":
                b = body or {}
                return self._json(200, vial_restore(b.get("name") or None, unlock=bool(b.get("unlock"))))
            if method == "POST" and p == "/api/flash/cancel":
                return self._json(200, cancel_flash())
            if method == "POST" and p == "/api/layouts":
                return self._json(200, save_layout(body))
            m = re.fullmatch(r"/api/layouts/(l[0-9a-f]{10})", p)
            if method == "DELETE" and m:
                (LAYOUTS_DIR / f"{m[1]}.json").unlink(missing_ok=True)
                return self._json(200, {"ok": True})
            m = re.fullmatch(r"/api/builds/(b\d{17}-[0-9a-f]{8})", p)
            if method == "DELETE" and m:
                delete_build(m[1])
                return self._json(200, {"ok": True})
            if method == "POST" and p == "/api/import":
                return self._json(200, import_bundle(body))
            self._json(404, {"error": "not found"})
        except BuildBusy as exc:
            self._json(409, {"ok": False, "log": str(exc), "error": str(exc)})
        except (codegen.LayoutError, ValueError) as exc:  # bad request data: oversize image, unnamed layout, unknown build...
            self._json(400, {"ok": False, "log": str(exc), "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 -- report to the UI
            self._json(500, {"ok": False, "log": f"{type(exc).__name__}: {exc}", "error": str(exc)})


def _watch_py(files: list[Path]) -> None:
    mtimes = {f: f.stat().st_mtime for f in files if f.exists()}
    while True:
        time.sleep(0.5)
        for f, prev in mtimes.items():
            try:
                cur = f.stat().st_mtime
            except OSError:
                continue
            if cur != prev:
                print(f"reloading ({f.name} changed)...", flush=True)
                os.execv(sys.executable, [sys.executable, *sys.argv])


def main() -> None:
    import argparse
    import webbrowser
    ap = argparse.ArgumentParser(description="Lily58 Pro R2G LCD Studio")
    ap.add_argument("--open", action="store_true", help="open the studio in your browser")
    ap.add_argument("--reload", action="store_true", help="restart when Python files change")
    args = ap.parse_args()

    ensure_backups()
    load_fonts()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"Lily58 LCD Studio running at {url}", flush=True)
    if args.open:
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    if args.reload:
        threading.Thread(target=_watch_py, args=([STUDIO_DIR / n for n in ("server.py", "codegen.py", "qff.py", "legends.py", "vialkeep.py")],), daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
