"""Image scaling and palette reduction shared by the studio (images, GIFs) and the companion (cover art).

    source --resize--> (linear light, optional) --sharpen--> --snap to RGB565--> --palette (+dither)--> panel
Palettes are picked from colours the panel can show (RGB565), and one palette is shared by every frame of an
animation so colours don't shimmer between frames. Images that already fit in the palette are left exact.
Plain Pillow (no numpy): the companion runs in the same small environment.
"""
from PIL import Image, ImageFilter, ImageMath

GAMMA = 2.2
SHARPEN_MAX = 200


def _rgb_alpha(im: Image.Image) -> tuple[Image.Image, Image.Image | None]:
    if im.mode == "RGBA":
        return im.convert("RGB"), im.getchannel("A")
    return im.convert("RGB"), None


def resize(im: Image.Image, size: tuple[int, int], smooth: bool = True, linear: bool = False) -> Image.Image:
    """RGB/RGBA scaled to `size`: nearest-neighbour (pixel art) unless smooth; smooth uses Lanczos, in linear light
    (alpha-premultiplied) when `linear`, which keeps thin lines and small details at their real brightness."""
    if im.size == tuple(size):
        return im.copy()
    if not smooth:
        return im.resize(size, Image.NEAREST)
    if not linear:
        return im.resize(size, Image.LANCZOS)
    rgb, alpha = _rgb_alpha(im)
    a = alpha.convert("F") if alpha else None
    out = []
    for ch in rgb.split():
        f = ImageMath.lambda_eval(lambda e: (e["x"] / 255.0) ** GAMMA, x=ch.convert("F"))
        if a is not None:
            f = ImageMath.lambda_eval(lambda e: e["f"] * e["a"], f=f, a=a)
        out.append(f.resize(size, Image.LANCZOS))
    ar = a.resize(size, Image.LANCZOS) if a is not None else None
    chans = []
    for f in out:
        if ar is not None:
            f = ImageMath.lambda_eval(lambda e: e["f"] / e["max"](e["a"], 0.5), f=f, a=ar)
        f = ImageMath.lambda_eval(lambda e: e["min"](e["max"](e["f"], 0.0), 1.0), f=f)
        chans.append(ImageMath.lambda_eval(lambda e: e["f"] ** (1 / GAMMA) * 255.0 + 0.5, f=f).convert("L"))
    res = Image.merge("RGB", chans)
    if ar is not None:
        res.putalpha(ImageMath.lambda_eval(lambda e: e["min"](e["max"](e["a"] + 0.5, 0.0), 255.0), a=ar).convert("L"))
    return res


def sharpen(im: Image.Image, percent: int) -> Image.Image:
    """Unsharp mask tuned for freshly downscaled images (radius 0.6 px); alpha is left alone."""
    if percent <= 0:
        return im
    rgb, alpha = _rgb_alpha(im)
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=0.6, percent=min(SHARPEN_MAX, int(percent)), threshold=1))
    if alpha:
        rgb.putalpha(alpha)
    return rgb


_R5 = [((v >> 3) << 3) | (v >> 5) for v in range(256)]
_G6 = [((v >> 2) << 2) | (v >> 6) for v in range(256)]


def to565(im: Image.Image) -> Image.Image:
    """RGB snapped to the colours an RGB565 panel shows (QMK expands 565 the same way)."""
    return im.convert("RGB").point(_R5 + _G6 + _R5)


def _palette_image(colors: list[tuple[int, int, int]]) -> Image.Image:
    p = Image.new("P", (1, 1))
    flat = [c for rgb in colors for c in rgb]
    p.putpalette(flat + flat[:3] * (256 - len(colors)))
    return p


def quantize(frames: list[Image.Image], colors: int = 256, dither: bool = False) -> list[Image.Image]:
    """RGB frames -> RGB frames using at most `colors` RGB565 colours in total, one palette for all frames.
    Frames that already fit are returned exactly (after the 565 snap)."""
    frames = [to565(f) for f in frames]
    used: set = set()
    for f in frames:
        got = f.getcolors(maxcolors=colors)
        if got is None:
            break
        used.update(c for _, c in got)
        if len(used) > colors:
            break
    else:
        return frames
    if len(frames) == 1:
        sample = frames[0]
    else:
        w = max(f.width for f in frames)
        sample = Image.new("RGB", (w, sum(f.height for f in frames)))
        y = 0
        for f in frames:
            sample.paste(f, (0, y))
            y += f.height
    q = sample.quantize(colors, method=Image.Quantize.MEDIANCUT, kmeans=2)
    pal = q.getpalette()[:colors * 3]
    pal565 = to565(Image.frombytes("RGB", (len(pal) // 3, 1), bytes(pal)))
    raw = pal565.tobytes()
    p = _palette_image(list(dict.fromkeys(tuple(raw[i:i + 3]) for i in range(0, len(raw), 3))))
    mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    return [f.quantize(palette=p, dither=mode).convert("RGB") for f in frames]


def process(im: Image.Image, size: tuple[int, int], smooth=True, linear=False, sharpen_pct=0) -> Image.Image:
    return sharpen(resize(im, size, smooth, linear), sharpen_pct if smooth else 0)
