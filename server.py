#!/usr/bin/env python3
"""Lily58 Pro R2G LCD Studio: local visual editor + firmware builder for the Mechboards 135x240 LCDs.

Run:  python3 server.py   (re-launches itself with qmk's Python, which has Pillow)
Open: http://127.0.0.1:8765
"""
import base64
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
from contextlib import contextmanager
import fcntl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Run inside the qmk CLI's environment: it has Pillow plus milc, which qmk.painter_qff (font rendering) needs.
QMK_PY = Path.home() / ".local/share/uv/tools/qmk/bin/python"
if QMK_PY.exists() and Path(sys.executable).absolute() != QMK_PY.absolute():
    os.execv(str(QMK_PY), [str(QMK_PY), *sys.argv])
from PIL import Image, ImageSequence  # noqa: E402

import codegen
import qff

STUDIO_DIR = Path(__file__).resolve().parent
DATA_DIR = STUDIO_DIR / "data"
FONTS_DIR = DATA_DIR / "fonts"
IMAGES_DIR = DATA_DIR / "images"
LAYOUT_FILE = DATA_DIR / "layout.json"

QMK_HOME = Path(os.environ.get("QMK_HOME_DIR", Path.home() / "vial-qmk"))
KEYBOARD, KEYMAP = "mechboards/lily58/r2g", "vial"
KEYMAP_DIR = QMK_HOME / "keyboards" / KEYBOARD / "keymaps" / KEYMAP
ASSETS_DIR = KEYMAP_DIR / "assets"
UF2_PATH = QMK_HOME / "mechboards_lily58_r2g_vial.uf2"
BUILTIN_FONT_DIR = QMK_HOME / "keyboards/mechboards/common/qp_font"
PORT = 8765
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

MANAGED = ("rules.mk", "config.h")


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


def compile_firmware() -> subprocess.CompletedProcess:
    """Callers must hold qmk_lock()."""
    return subprocess.run(["qmk", "compile", "-kb", KEYBOARD, "-km", KEYMAP], cwd=QMK_HOME, capture_output=True, text=True)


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
    res = subprocess.run(["fc-list", "--format", "%{family[0]}\t%{style[0]}\t%{file}\n"], capture_output=True, text=True)
    out = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].lower().endswith((".ttf", ".otf")):
            out.append({"family": parts[0], "style": parts[1], "file": parts[2]})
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


def load_images() -> dict:
    out = {}
    if IMAGES_DIR.exists():
        for m in IMAGES_DIR.glob("*.json"):
            if ID_IMAGE.match(m.stem) and (IMAGES_DIR / f"{m.stem}.bin").exists():
                out[m.stem] = json.loads(m.read_text())
    return out


ROTATE_CW = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


def flatten_image(key: tuple, out_stem: Path) -> Path:
    """Render an image element exactly as placed: flip, rotate clockwise, scale (nearest-neighbour keeps pixel art
    crisp; 'smooth' for photos), composite onto the screen background (QMK's converter drops alpha), then crop to
    the part that is on screen. Saved as PNG/APNG with per-frame durations."""
    iid, w, h, x, y, rot, flip_h, flip_v, smooth, bg = key
    crop = (max(0, -x), max(0, -y), min(w, codegen.LCD_W - x), min(h, codegen.LCD_H - y))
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
        if rgba.size != (w, h):
            rgba = rgba.resize((w, h), Image.LANCZOS if smooth else Image.NEAREST)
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


# ---------------------------------------------------------------------------------------------------------------------
# build

def build(layout: dict, wait: bool = True) -> dict:
    with qmk_lock(wait):
        return _build(layout)


def _build(layout: dict) -> dict:
    fonts = load_fonts()
    images = load_images()
    norm = codegen.normalize(layout, fonts, images)

    shutil.rmtree(ASSETS_DIR, ignore_errors=True)
    ASSETS_DIR.mkdir(parents=True)
    srcs = ["custom_display.c"]
    sizes = []

    res = codegen.resource_counts(norm)
    for fid in sorted(res["fonts"]):
        for ext in (".qff.c", ".qff.h"):
            shutil.copy2(fonts[fid]["dir"] / f"{fid}{ext}", ASSETS_DIR / f"{fid}{ext}")
        fonts[fid]["header"] = f"assets/{fid}.qff.h"
        srcs.append(f"assets/{fid}.qff.c")
        sizes.append({"name": fonts[fid]["name"], "bytes": _c_array_len(ASSETS_DIR / f"{fid}.qff.c")})

    image_syms = {}
    for i, key in enumerate(sorted(res["images"])):
        iid, w, h = key[:3]
        stem = f"img{i}_{iid[:8]}"
        src = flatten_image(key, ASSETS_DIR / stem)
        r = subprocess.run(["qmk", "painter-convert-graphics", "-f", norm["format"], "-i", str(src), "-o", str(ASSETS_DIR)],
                           cwd=QMK_HOME, capture_output=True, text=True)
        cfile = ASSETS_DIR / f"{stem}.qgf.c"
        if r.returncode != 0 or not cfile.exists():
            raise RuntimeError(f"painter-convert-graphics failed for image {iid[:8]}:\n{r.stdout}\n{r.stderr}")
        image_syms[key] = {"symbol": f"gfx_{stem}", "header": f"assets/{stem}.qgf.h", "index": i}
        srcs.append(f"assets/{stem}.qgf.c")
        with Image.open(src) as vis:
            sizes.append({"name": f"image {iid[:8]} {w}x{h} (visible {vis.width}x{vis.height})", "bytes": _c_array_len(cfile)})

    c_src, cfg_block = codegen.generate(norm, fonts, image_syms)
    ensure_backups()
    (KEYMAP_DIR / "custom_display.c").write_text(c_src)
    (KEYMAP_DIR / "config.h").write_text((KEYMAP_DIR / "config.h.orig").read_text().rstrip() + "\n\n" + cfg_block)
    (KEYMAP_DIR / "rules.mk").write_text(
        (KEYMAP_DIR / "rules.mk.orig").read_text().rstrip() + "\n" + "".join(f"SRC += {s}\n" for s in srcs))

    proc = compile_firmware()
    out = (proc.stdout + "\n" + proc.stderr).strip()
    size_line = next((ln.strip() for ln in out.splitlines() if "firmware size" in ln.lower()), "")
    return {
        "ok": proc.returncode == 0,
        "log": out if proc.returncode else out[-3000:],
        "assets": sizes,
        "sizeLine": re.sub(r"\x1b\[[0-9;]*m", "", size_line),
        "uf2Bytes": UF2_PATH.stat().st_size if proc.returncode == 0 and UF2_PATH.exists() else 0,
    }


def _c_array_len(path: Path) -> int:
    m = re.search(r"_length\s*=\s*(\d+)", path.read_text())
    return int(m.group(1)) if m else 0


# ---------------------------------------------------------------------------------------------------------------------
# flashing

def find_rp2_drive(timeout: float = 60) -> Path | None:
    """Wait for the RP2040 bootloader drive; mount it with udisksctl if it appears unmounted."""
    user = os.environ.get("USER", "")
    label_dev = Path("/dev/disk/by-label/RPI-RP2")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for base in (Path("/run/media") / user, Path("/media") / user, Path("/media"), Path("/mnt")):
            drive = base / "RPI-RP2"
            if (drive / "INFO_UF2.TXT").exists():
                return drive
        if label_dev.exists():
            subprocess.run(["udisksctl", "mount", "-b", str(label_dev)], capture_output=True)
        time.sleep(0.5)
    return None


def flash_uf2() -> tuple[bool, str]:
    if not UF2_PATH.exists():
        return False, "No .uf2 built yet."
    drive = find_rp2_drive()
    if not drive:
        return False, "RPI-RP2 drive not found. Hold BOOT (or double-tap reset) on one half, then try again."
    try:
        shutil.copyfile(UF2_PATH, drive / UF2_PATH.name)
    except OSError:
        if drive.exists():  # the RP2040 reboots as soon as it has the file, which can yank the mount mid-close
            raise
    return True, f"Flashed to {drive}. Now do the other half."


# ---------------------------------------------------------------------------------------------------------------------
# export / import (layout + images + font sources in one JSON file)

def export_bundle() -> dict:
    layout = json.loads(LAYOUT_FILE.read_text()) if LAYOUT_FILE.exists() else {}
    used_imgs, used_fonts = set(), set()
    for scr in (layout.get("screens") or {}).values():
        for el in scr.get("elements") or []:
            if el.get("asset"):
                used_imgs.add(el["asset"])
            if el.get("font"):
                used_fonts.add(el["font"])
    imgs = {i: base64.b64encode((IMAGES_DIR / f"{i}.bin").read_bytes()).decode()
            for i in used_imgs if ID_IMAGE.match(i) and (IMAGES_DIR / f"{i}.bin").exists()}
    fonts = {}
    for fid in used_fonts:
        d = FONTS_DIR / fid
        if ID_FONT.match(fid) and (d / "meta.json").exists():
            meta = json.loads((d / "meta.json").read_text())
            src = next(d.glob("source.*"), None)
            if src:
                fonts[fid] = {"meta": meta, "data": base64.b64encode(src.read_bytes()).decode()}
    return {"studio": "lily58-lcd-studio", "version": 1, "layout": layout, "images": imgs, "fonts": fonts}


def import_bundle(bundle: dict) -> dict:
    if bundle.get("studio") != "lily58-lcd-studio":
        raise ValueError("not a studio export file")
    remap = {}
    for old_id, data in (bundle.get("images") or {}).items():
        remap[old_id] = store_image("data:;base64," + data)["id"]
    for old_id, f in (bundle.get("fonts") or {}).items():
        m = f["meta"]
        remap[old_id] = create_font({"data": f["data"], "filename": "imported" + m.get("ext", ".ttf"), "size": m["size"],
                                     "aa": m["aa"], "glyphs": m.get("glyphs", ""), "label": m.get("label") or m.get("family", "")})
    layout = bundle.get("layout") or {}
    for scr in (layout.get("screens") or {}).values():
        for el in scr.get("elements") or []:
            for k in ("asset", "font"):
                if el.get(k) in remap:
                    el[k] = remap[el[k]]
    return layout


# ---------------------------------------------------------------------------------------------------------------------
# HTTP

def rgb_mode_names() -> list:
    names = set()
    for f in (QMK_HOME / "quantum/rgb_matrix/animations").glob("*.h"):
        names.update(re.findall(r"RGB_MATRIX_EFFECT\(([A-Z0-9_]+)\)", f.read_text()))
    return sorted(names)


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

    def do_GET(self) -> None:
        p = self.path.split("?", 1)[0]
        try:
            if p in ("/", "/index.html"):
                return self._bytes((STUDIO_DIR / "index.html").read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if p == "/api/meta":
                return self._json(200, {
                    "rgbModes": rgb_mode_names(), "backlightLevels": BACKLIGHT_LEVELS,
                    "uf2Exists": UF2_PATH.exists(), "customActive": (KEYMAP_DIR / "custom_display.c").exists(),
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
            m = re.fullmatch(r"/api/images/([0-9a-f]{40})", p)
            if m and (IMAGES_DIR / f"{m[1]}.bin").exists():
                return self._bytes((IMAGES_DIR / f"{m[1]}.bin").read_bytes(), "application/octet-stream",
                                   {"Cache-Control": "max-age=31536000, immutable"})
            if p == "/api/export":
                return self._bytes(json.dumps(export_bundle()).encode(), "application/json",
                                   {"Content-Disposition": 'attachment; filename="lily58-lcd-layout.json"'})
            if p == "/api/download":
                if not UF2_PATH.exists():
                    return self._json(404, {"error": "not built"})
                return self._bytes(UF2_PATH.read_bytes(), "application/octet-stream",
                                   {"Content-Disposition": f'attachment; filename="{UF2_PATH.name}"'})
            self._json(404, {"error": "not found"})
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
            if method == "PUT" and p == "/api/layout":
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                tmp = LAYOUT_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(body))
                tmp.replace(LAYOUT_FILE)
                return self._json(200, {"ok": True})
            if method == "POST" and p == "/api/images":
                return self._json(200, store_image(body["dataUrl"]))
            if method == "POST" and p == "/api/fonts":
                fid = create_font(body)
                return self._json(200, next(f for f in font_payload(load_fonts()) if f["id"] == fid))
            m = re.fullmatch(r"/api/fonts/(f[0-9a-f]{12})", p)
            if method == "DELETE" and m:
                shutil.rmtree(FONTS_DIR / m[1], ignore_errors=True)
                _font_cache.pop(m[1], None)
                return self._json(200, {"ok": True})
            if method == "POST" and p == "/api/build":
                result = build(body, wait=False)
                return self._json(200 if result["ok"] else 500, result)
            if method == "POST" and p == "/api/reset":
                proc = restore_stock(wait=False)
                ok = proc.returncode == 0
                return self._json(200 if ok else 500, {"ok": ok, "message": "Stock Mechboards display restored and rebuilt."
                                                       if ok else "Restore failed", "log": proc.stdout[-2000:] + proc.stderr[-2000:]})
            if method == "POST" and p == "/api/flash":
                ok, msg = flash_uf2()
                return self._json(200 if ok else 500, {"ok": ok, "message": msg})
            if method == "POST" and p == "/api/import":
                return self._json(200, import_bundle(body))
            self._json(404, {"error": "not found"})
        except BuildBusy as exc:
            self._json(409, {"ok": False, "log": str(exc), "error": str(exc)})
        except codegen.LayoutError as exc:
            self._json(400, {"ok": False, "log": str(exc), "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 -- report to the UI
            self._json(500, {"ok": False, "log": f"{type(exc).__name__}: {exc}", "error": str(exc)})


if __name__ == "__main__":
    ensure_backups()
    load_fonts()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Lily58 LCD Studio running at http://127.0.0.1:{PORT}")
    server.serve_forever()
