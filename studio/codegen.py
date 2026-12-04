"""Validate a studio layout and generate the Quantum Painter C code for it.

Every number coming from the browser is clamped here: the QP surface driver does no bounds
checking, so an element drawn past 135x240 would write past the framebuffer.
The browser preview (index.html) mirrors the same rules so what you see is what gets flashed.
"""
import colorsys
import hashlib
import json
import math
import re

from studio import legends, qff

LCD_W, LCD_H = 135, 240
SIDES = ("left", "right")
MAX_LAYERS = 16
MAX_TEXT = 40
MAX_IMG_W, MAX_IMG_H = LCD_W * 4, LCD_H * 4  # placed size; only the on-screen crop reaches the firmware

# name -> (C expression, max value). Max is used by bars/graphs/percent.
SOURCES = {
    "wpm": ("get_current_wpm()", None),  # max configurable, default 150
    "hue": ("rgb_matrix_get_hue()", "255"),
    "sat": ("rgb_matrix_get_sat()", "255"),
    "val": ("rgb_matrix_get_val()", "RGB_MATRIX_MAXIMUM_BRIGHTNESS"),
    "speed": ("rgb_matrix_get_speed()", "255"),
    "backlight": ("get_backlight_level()", "BACKLIGHT_LEVELS"),
    "layer": ("(cur_layer + 1)", str(MAX_LAYERS)),
    # `st` is the studio state synced master -> slave; cpu/ram come from the PC companion program
    "cpu": ("st.cpu", "100"),
    "ram": ("st.ram", "100"),
    "keys": ("st.keys", None),
    "peakwpm": ("peak_wpm", None),
    "temp": ("st.temp", "100"),
    "vol": ("st.vol", "100"),
    "mediapos": ("st.media_pos", "100"),
    "netdown": ("st.net_down", None),  # KB/s
    "netup": ("st.net_up", None),
    "uptime": ("(timer_read32() / 60000UL)", None),  # minutes since power-on
}
MAXED = ("wpm", "peakwpm", "keys", "netdown", "netup", "uptime")  # sources with a configurable 100% point
N_SLOTS = 4  # companion text slots
# indicator kinds -> C condition
LOCKS = {
    "caps": "host_keyboard_led_state().caps_lock",
    "num": "host_keyboard_led_state().num_lock",
    "scroll": "host_keyboard_led_state().scroll_lock",
    "capsword": "st.caps_word",
    "shift": "(st.mods & MOD_MASK_SHIFT)",
    "ctrl": "(st.mods & MOD_MASK_CTRL)",
    "alt": "(st.mods & MOD_MASK_ALT)",
    "gui": "(st.mods & MOD_MASK_GUI)",
    "micmute": "st.mic_mute",
    "playing": "(st.media == 1)",
    "paused": "(st.media == 2)",
    "music": "(st.host_ok ? st.media : 0)",
}
LOCK_LABEL = {"caps": "CAP", "num": "NUM", "scroll": "SCR", "capsword": "WORD", "shift": "SFT", "ctrl": "CTL", "alt": "ALT", "gui": "GUI",
              "micmute": "MUTE", "playing": "PLAY", "paused": "PAUSE", "music": "PLAYING"}
MUSIC_LABELS = {"label": "PLAYING", "labelPaused": "PAUSED", "labelOff": "STOPPED"}
MUSIC_WHEN = {"playing": "(st.host_ok && st.media == 1)", "paused": "(st.host_ok && st.media == 2)",
              "active": "(st.host_ok && st.media)", "stopped": "(!st.host_ok || !st.media)"}
MOD_MASKS = {"shift": "MOD_MASK_SHIFT", "ctrl": "MOD_MASK_CTRL", "alt": "MOD_MASK_ALT", "gui": "MOD_MASK_GUI"}
OS_KEYS = ("macos", "ios", "windows", "linux", "unsure")
OS_DEFAULT = {"macos": "MacOS", "ios": "Apple", "windows": "Windows", "linux": "Linux", "unsure": "Unsure"}
ALIGN = {"left": 0, "center": 1, "right": 2}
TYPES = ("text", "value", "layer", "layername", "lock", "os", "rgbmode", "bar", "graph", "rect", "image", "clock", "ptext", "ring", "aclock", "encoder", "keymap", "cover")
TEXTLIKE = ("text", "value", "layername", "lock", "os", "rgbmode", "clock", "ptext", "encoder")

# clock format tokens (longest first, same regex in index.html); [literal] escapes letters
CLOCK_TOKEN = re.compile(r"YYYY|YY|MMM|MM|M|DD|D|ddd|HH|H|hh|h|mm|ss|A|\[[^\]]*\]")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
WDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # python tm_wday order
CLOCK_C = {  # token -> (printf, C arg, placeholder)
    "YYYY": ("%04u", "st.year", "----"), "YY": ("%02u", "st.year % 100", "--"),
    "MMM": ("%s", "months[st.month < 1 || st.month > 12 ? 0 : st.month - 1]", "---"),
    "MM": ("%02u", "st.month", "--"), "M": ("%u", "st.month", "-"),
    "DD": ("%02u", "st.day", "--"), "D": ("%u", "st.day", "-"),
    "ddd": ("%s", "wdays[st.wday % 7]", "---"),
    "HH": ("%02u", "st.hour", "--"), "H": ("%u", "st.hour", "-"),
    "hh": ("%02u", "(st.hour % 12 ? st.hour % 12 : 12)", "--"), "h": ("%u", "(st.hour % 12 ? st.hour % 12 : 12)", "-"),
    "mm": ("%02u", "st.min", "--"), "ss": ("%02u", "st.sec", "--"),
    "A": ("%s", "(st.hour < 12 ? \"AM\" : \"PM\")", "--"),
}


class LayoutError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------------------------
# helpers

def _int(v, lo, hi, default):
    try:
        v = math.floor(float(v) + 0.5)  # JS Math.round semantics (python round() is banker's rounding)
    except (TypeError, ValueError, OverflowError):
        v = default
    return max(lo, min(hi, v))


def _num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        v = default
    if math.isnan(v):
        v = default
    return max(lo, min(hi, v))


def _choice(v, options, default):
    return v if v in options else default


def _color(v, default="accent"):
    if v == "accent":
        return v
    if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return v.lower()
    return default


def hex_to_hsv(color: str) -> tuple[int, int, int]:
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return (int(h * 255), int(s * 255), int(v * 255))


def qmk_hsv(color: str) -> str:
    """'accent' or '#rrggbb' -> C 'h, s, v' using QMK's HSV888 dialect (same as painter_qff.py)."""
    if color == "accent":
        return "acc_h, acc_s, 255"
    h, s, v = hex_to_hsv(color)
    return f"{h}, {s}, {v}"


def c_str(s: str) -> str:
    """C string literal; non-ASCII as octal escapes (safe even when followed by digits)."""
    out = []
    for b in s.encode("utf-8"):
        c = chr(b)
        if c in '"\\':
            out.append("\\" + c)
        elif 0x20 <= b < 0x7F and c != "?":  # avoid trigraph surprises
            out.append(c)
        else:
            out.append(f"\\{b:03o}")
    return '"' + "".join(out) + '"'


def _conditions(el: dict) -> str:
    """'Show when' -> one C boolean expression ('' = always). Mirrors visible() in index.html."""
    c = []
    mask = _layers_mask(el.get("layers"))
    if mask != 0xFFFF:
        c.append(f"((0x{mask:04X} >> cur_layer) & 1)")
    w = el.get("when") if isinstance(el.get("when"), dict) else {}
    act = _choice(w.get("activity"), ("any", "active", "idle"), "any")
    if act != "any":
        ms = _int(w.get("activitySecs"), 1, 3600, 5) * 1000
        c.append(f"(last_input_activity_elapsed() {'<' if act == 'active' else '>='} {ms}UL)")
    lo, hi = _int(w.get("wpmMin"), 0, 255, 0), _int(w.get("wpmMax"), 0, 255, 255)
    if lo > 0:
        c.append(f"(get_current_wpm() >= {lo})")
    if hi < 255:
        c.append(f"(get_current_wpm() <= {hi})")
    for key, expr in (("caps", "host_keyboard_led_state().caps_lock"), ("capsWord", "st.caps_word"), ("host", "st.host_ok")):
        v = _choice(w.get(key), ("any", "on", "off"), "any")
        if v != "any":
            c.append(f"({'' if v == 'on' else '!'}{expr})")
    if w.get("blink"):
        ms = _int(w.get("blinkMs"), 100, 10000, 500)
        c.append(f"(((timer_read32() / {ms}UL) & 1) == 0)")
    if w.get("cycleN") and _int(w.get("cycleN"), 0, 8, 0) >= 2:
        n = _int(w.get("cycleN"), 2, 8, 2)
        c.append(f"((timer_read32() / ({_int(w.get('cycleSecs'), 1, 3600, 10)}000UL) % {n}) == {_int(w.get('cycleIdx'), 0, n - 1, 0)})")
    music = _choice(w.get("music"), ("any", *MUSIC_WHEN), "any")
    if music != "any":
        c.append(MUSIC_WHEN[music])
    mods = [m for m in MOD_MASKS if isinstance(w.get("mods"), list) and m in w["mods"]]
    if mods:
        c.append(f"(st.mods & ({' | '.join(MOD_MASKS[m] for m in mods)}))")
    return " && ".join(c)


def clock_parts(fmt: str, font: dict) -> tuple[str, list, str]:
    """Clock format -> (printf format, C args, placeholder shown while the PC companion isn't connected)."""
    out, args, ph, pos = [], [], [], 0
    for m in CLOCK_TOKEN.finditer(fmt):
        lit = qff.sanitize(font, fmt[pos:m.start()])
        out.append(lit.replace("%", "%%")); ph.append(lit)
        tok = m.group(0)
        if tok.startswith("["):
            lit = qff.sanitize(font, tok[1:-1])
            out.append(lit.replace("%", "%%")); ph.append(lit)
        else:
            f, a, p = CLOCK_C[tok]
            out.append(f); args.append(a); ph.append(p)
        pos = m.end()
    lit = qff.sanitize(font, fmt[pos:])
    out.append(lit.replace("%", "%%")); ph.append(lit)
    return "".join(out), args, "".join(ph)


# ---------------------------------------------------------------------------------------------------------------------
# geometry shared with the preview (index.html mirrors every function here; tests compare them)

def ring_pixels(d: int, t: int, start: float, sweep: float) -> list[tuple[int, int]]:
    """Pixels of an annulus (outer diameter d, thickness t) ordered by clockwise angle from 12 o'clock, restricted
    to [start, start+sweep) degrees. All decisions use integers (angles quantised to micro-degrees) so Python, JS and
    the firmware agree exactly."""
    inner2 = (d - 2 * t) ** 2 if 2 * t < d else -1
    start_u = math.floor(start * 1e6 + 0.5)
    sweep_u = math.floor(sweep * 1e6 + 0.5)
    out = []
    for y in range(d):
        for x in range(d):
            cx, cy = 2 * x + 1 - d, 2 * y + 1 - d  # doubled coordinates: centre at 0
            d2 = cx * cx + cy * cy
            if d2 > d * d or d2 < inner2:
                continue
            ang = math.floor(math.degrees(math.atan2(cx, -cy)) * 1e6 + 0.5)
            rel = (ang - start_u) % 360_000_000
            if rel < sweep_u or sweep_u >= 360_000_000:
                out.append((rel, d2, y, x))
    out.sort()
    return [(x, y) for _, _, y, x in out]


SHAPES = {"full": (0, 360), "gauge": (-135, 270), "half": (-90, 180)}

# physical keys (row, col, x, y, w, h in key units), filled from keyboard.json by server.py; bit i of the key mask = KEYS[i]
KEYS: list[tuple] = []


def load_keys(keyboard_json) -> list[tuple]:
    import json
    layout = json.load(open(keyboard_json))["layouts"]["LAYOUT"]["layout"]
    KEYS[:] = [(k["matrix"][0], k["matrix"][1], k["x"], k["y"], k.get("w", 1), k.get("h", 1)) for k in layout]
    return KEYS


KEYMAP_SCOPES = ("board", "left", "right")
KNOB_MATRIX = ((4, 5), (9, 0))  # the Lily58 R2G's encoder push buttons (Vial's "Left/Right Encoder" layout options)


def keymap_keys(scope: str = "board", knobs: bool = True) -> list[int]:
    """Indices into KEYS shown by a key map: all of them, or one half (split boards: the first half of the matrix rows
    is the left half), optionally without the knob buttons."""
    half = (max(k[0] for k in KEYS) + 1) // 2
    return [i for i, k in enumerate(KEYS) if (scope == "board" or (k[0] < half) == (scope == "left"))
            and (knobs or tuple(k[:2]) not in KNOB_MATRIX)]


def keymap_max_pitch(scope: str = "board", knobs: bool = True) -> int:
    idx = keymap_keys(scope, knobs)
    x0 = min(KEYS[i][2] for i in idx)
    units = max(KEYS[i][2] + KEYS[i][4] for i in idx) - x0
    return max(4, min(24, int(LCD_W / units)))


def keymap_geometry(pitch: int, gap: int, scope: str = "board", knobs: bool = True) -> tuple[list[tuple], int, int]:
    """Key rectangles (x, y, w, h) relative to the element, plus its total width/height. Preview mirrors this."""
    idx = keymap_keys(scope, knobs)
    x0, y0 = min(KEYS[i][2] for i in idx), min(KEYS[i][3] for i in idx)
    rects = []
    for i in idx:
        _, _, kx, ky, kw, kh = KEYS[i]
        rx, ry = math.floor((kx - x0) * pitch + 0.5), math.floor((ky - y0) * pitch + 0.5)
        rects.append((rx, ry, max(1, math.floor(kw * pitch + 0.5) - gap), max(1, math.floor(kh * pitch + 0.5) - gap)))
    return rects, max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)


def mix(a: int, b: int, level: int) -> int:
    """a + (b - a) * level / 255 with C integer division (truncates toward zero): key colour between idle and hot."""
    d = (b - a) * level
    return a + (d // 255 if d >= 0 else -((-d) // 255))


def _div_round(num: int, den: int) -> int:  # round half away from zero (same helper in C and JS)
    return (num + den // 2) // den if num >= 0 else -((-num + den // 2) // den)


SIN_TABLE = [math.floor(1000 * math.sin(math.radians(a)) + 0.5) for a in range(360)]  # sin(a deg) * 1000


def polar(cx: int, cy: int, length: int, deg: int) -> tuple[int, int]:
    """Point `length` px from (cx, cy) at `deg` degrees clockwise from 12 o'clock (integer table maths)."""
    deg %= 360
    return (cx + _div_round(length * SIN_TABLE[deg], 1000), cy - _div_round(length * SIN_TABLE[(deg + 90) % 360], 1000))


def line_pixels(x0: int, y0: int, x1: int, y1: int) -> list[tuple[int, int]]:
    """Integer Bresenham: identical to line_px() in the generated C and in the preview."""
    dx, sx = abs(x1 - x0), 1 if x0 < x1 else -1
    dy, sy = -abs(y1 - y0), 1 if y0 < y1 else -1
    err, out = dx + dy, []
    while True:
        out.append((x0, y0))
        if x0 == x1 and y0 == y1:
            return out
        e2 = 2 * err
        if e2 >= dy:
            err += dy; x0 += sx
        if e2 <= dx:
            err += dx; y0 += sy


def aclock_geometry(x: int, y: int, d: int) -> dict:
    """Face pixels, tick segments and hand lengths of an analog clock (d is odd, centre = middle pixel)."""
    r = (d - 1) // 2
    cx, cy = x + r, y + r
    ticks = []
    for k in range(12):
        ln = max(1, 4 if k % 3 == 0 else 2)
        a, b = polar(cx, cy, r - 1, k * 30), polar(cx, cy, max(0, r - 1 - ln), k * 30)
        ticks.append((*a, *b))
    return {"cx": cx, "cy": cy, "face": [(x + px, y + py) for px, py in ring_pixels(d, 1, 0, 360)], "ticks": ticks,
            "hour": max(1, r * 5 // 10), "min": max(1, r * 75 // 100), "sec": max(1, r * 85 // 100)}


# window of `s` (scrolled by `step` characters, looping with a 3-space gap) that fits `maxw` pixels -- C twin of
# marquee() in index.html
MARQUEE_C = r"""
static void marquee_window(char *out, size_t outsz, const char *s, int16_t maxw, painter_font_handle_t f, uint32_t step) {
    size_t n = strlen(s);
    if (n == 0 || qp_textwidth(f, s) <= maxw) {
        snprintf(out, outsz, "%s", s);
        return;
    }
    size_t cyc = n + 3, off = step % cyc, k = 0;
    out[0] = 0;
    while (k + 1 < outsz) {
        size_t i = (off + k) % cyc;
        out[k]     = i < n ? s[i] : ' ';
        out[k + 1] = 0;
        if (qp_textwidth(f, out) > maxw) {
            out[k] = 0;
            break;
        }
        k++;
    }
}
""".strip().splitlines()


def marquee_window(font: dict, s: str, maxw: int, step: int) -> str:
    """Python reference of marquee_window() (the test compiles the C and compares)."""
    if not s or qff.text_width(font, s) <= maxw:
        return s
    cyc = len(s) + 3
    out = ""
    for k in range(47):  # the C buffer holds 47 chars
        i = (step % cyc + k) % cyc
        nxt = out + (s[i] if i < len(s) else " ")
        if qff.text_width(font, nxt) > maxw:
            break
        out = nxt
    return out


def _layers_mask(v) -> int:
    if not isinstance(v, list) or not v:
        return 0xFFFF
    mask = 0
    for n in v:
        if isinstance(n, int) and 0 <= n < MAX_LAYERS:
            mask |= 1 << n
    return mask or 0xFFFF


# ---------------------------------------------------------------------------------------------------------------------
# normalization

def _accent(v) -> dict:
    """Where the 'accent' colour comes from: the RGB lighting (default), one fixed colour, or a colour per layer."""
    v = v if isinstance(v, dict) else {}
    mode = _choice(v.get("mode"), ("rgb", "fixed", "layer", "cover"), "rgb")
    fixed = _color(v.get("fixed"), "#38bdf8")
    fixed = fixed if fixed != "accent" else "#38bdf8"
    layers = v.get("layers") if isinstance(v.get("layers"), dict) else {}
    table = []
    for i in range(MAX_LAYERS):
        c = _color(layers.get(str(i)), fixed)
        table.append(qmk_hsv(fixed if c == "accent" else c).split(", ")[:2])
    return {"mode": mode, "fixed": qmk_hsv(fixed).split(", ")[:2], "table": table, "syncRgb": bool(v.get("syncRgb")) and mode != "rgb"}


def normalize(layout: dict, fonts: dict, images: dict) -> dict:
    """Return a clean copy of the layout with every value clamped/validated.

    fonts:  id -> {"data": decoded qff dict, ...}
    images: asset id -> {"w": int, "h": int, "frames": int}
    """
    if not isinstance(layout, dict):
        raise LayoutError("layout must be an object")
    boot_raw = layout.get("boot") if isinstance(layout.get("boot"), dict) else {}
    default_mode = "stock" if bool(layout.get("splash", True)) else "none"
    bmode = _choice(boot_raw.get("mode"), ("stock", "none", "text", "image"), default_mode)
    bfont = _font(boot_raw, fonts)
    bbg = _color(boot_raw.get("bg"), "#000000")
    boot = {
        "mode": bmode,
        "secs": _int(boot_raw.get("secs"), 1, 30, 3),
        "text": qff.sanitize(fonts[bfont]["data"], str(boot_raw.get("text", "LILY58"))[:MAX_TEXT]),
        "font": bfont,
        "color": _color(boot_raw.get("color"), "#ffffff"),
        "bg": bbg,
        "asset": str(boot_raw.get("asset", "")),
        "el": None,
    }
    if bmode == "image":
        basset = boot["asset"]
        if basset in images:
            im = images[basset]
            sc = min(1.0, LCD_W / im["w"], LCD_H / im["h"])
            bw, bh = max(1, round(im["w"] * sc)), max(1, round(im["h"] * sc))
            bx, by = (LCD_W - bw) // 2, (LCD_H - bh) // 2
            boot["el"] = {
                "type": "image", "w": bw, "h": bh, "x": bx, "y": by,
                "crop": (bx, by, bw, bh), "bg": bbg, "smooth": True,
                "flipH": False, "flipV": False, "rot": 0,
                "slides": [basset], "anim": im["frames"] > 1,
            }
        else:
            boot["mode"] = "none"
    out = {
        "format": _choice(layout.get("format"), ("pal256", "pal16", "rgb565"), "pal256"),
        "splash": boot["mode"] == "stock",
        "boot": boot,
        "accent": _accent(layout.get("accent")),
        "sleepMins": _int((layout.get("sleep") or {}).get("mins") if isinstance(layout.get("sleep"), dict) else 0, 0, 600, 0),
        "dimSecs": _int((layout.get("dim") or {}).get("secs") if isinstance(layout.get("dim"), dict) else 0, 0, 3600, 0),
        "dimLevel": _int((layout.get("dim") or {}).get("level") if isinstance(layout.get("dim"), dict) else 1, 1, 15, 1),
        "screens": {},
    }
    screens = layout.get("screens") or {}
    for side in SIDES:
        scr = screens.get(side) or {}
        bg = _color(scr.get("bg"), "#000000")
        els = []
        for i, el in enumerate(scr.get("elements") or []):
            if not isinstance(el, dict) or el.get("hidden"):
                continue
            n = _normalize_element(el, fonts, images)
            if n:
                n["cid"] = f"{side[0]}{i}"
                n["bg"] = bg  # images are flattened onto the screen background
                els.append(n)
        out["screens"][side] = {"bg": bg, "elements": els}
    return out


def _font(el, fonts):
    fid = el.get("font")
    return fid if fid in fonts else "px18"


def _normalize_element(el: dict, fonts: dict, images: dict) -> dict | None:
    t = el.get("type")
    if t not in TYPES:
        return None
    n = {"type": t, "cond": _conditions(el)}

    if t in TEXTLIKE or t == "layer":
        n["font"] = _font(el, fonts)
        font = fonts[n["font"]]["data"]
        lh = font["lineHeight"]

    if t in TEXTLIKE:
        n["align"] = _choice(el.get("align"), ALIGN, "center")
        n["x"] = _int(el.get("x"), 0, LCD_W, 67)  # anchor: left edge / center / right edge
        n["color"] = _color(el.get("color"), "#ffffff")

    if t in ("text", "ptext"):
        # marquee: scroll strings wider than `width` px inside a left-aligned window instead of dropping them
        n["marquee"] = bool(el.get("marquee"))
        if n["marquee"]:
            n["x"] = min(n["x"], LCD_W - 8)
            n["width"] = min(_int(el.get("width"), 8, LCD_W, LCD_W), LCD_W - n["x"])
            n["speed"] = _int(el.get("speed"), 1, 20, 4)

    if t == "text":
        n["text"] = qff.sanitize(font, str(el.get("text", ""))[:MAX_TEXT])
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "ptext":
        n["slot"] = _int(el.get("slot"), 0, N_SLOTS - 1, 0)
        n["placeholder"] = qff.sanitize(font, str(el.get("placeholder", "--"))[:MAX_TEXT])
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "encoder":
        n["cw"] = qff.sanitize(font, str(el.get("cw", "+"))[:MAX_TEXT])
        n["ccw"] = qff.sanitize(font, str(el.get("ccw", "-"))[:MAX_TEXT])
        n["idle"] = qff.sanitize(font, str(el.get("idle", ""))[:MAX_TEXT])
        n["idleColor"] = _color(el.get("idleColor"), "#505050")
        n["hold"] = _int(el.get("hold"), 100, 10000, 800)
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "value":
        n["source"] = _choice(el.get("source"), (*SOURCES, "lastkey"), "wpm")
        if n["source"] == "lastkey":  # icons this font can draw, else their words (Cmd+C)
            g = font["glyphs"]
            n["iconText"] = [(uni if uni and uni in g else qff.sanitize(font, word)) for uni, word, _ in legends.ICONS.values()]
        tpl = str(el.get("template", "{}"))[:MAX_TEXT]
        pre, sep, post = tpl.partition("{}")
        if not sep:
            pre, post = tpl, ""
        n["pre"], n["post"] = qff.sanitize(font, pre), qff.sanitize(font, post)
        n["percent"] = bool(el.get("percent"))
        n["max"] = _int(el.get("max"), 1, 100000, 150)
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "clock":
        n["format"] = str(el.get("format", "HH:mm"))[:MAX_TEXT]
        n["clockSrc"] = _choice(el.get("clockSrc"), ("time", "uptime"), "time")  # uptime: HH/mm/ss/D since power-on
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "layername":
        names = el.get("names") if isinstance(el.get("names"), list) else []
        n["names"] = [qff.sanitize(font, str(s)[:MAX_TEXT]) for s in names[:MAX_LAYERS]]
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "lock":
        n["lock"] = _choice(el.get("lock"), LOCKS, "caps")
        n["label"] = qff.sanitize(font, str(el.get("label", LOCK_LABEL[n["lock"]]))[:MAX_TEXT])
        off = el.get("labelOff")
        n["labelOff"] = qff.sanitize(font, str(off)[:MAX_TEXT]) if off not in (None, "") else n["label"]
        n["offColor"] = _color(el.get("offColor"), "#505050")
        if n["lock"] == "music":
            for k, d in MUSIC_LABELS.items():
                v = el.get(k)
                n[k] = qff.sanitize(font, str(d if v in (None, "") else v)[:MAX_TEXT])
            n["pausedColor"] = _color(el.get("pausedColor"), "#f59e0b")
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "os":
        names = el.get("names") if isinstance(el.get("names"), dict) else {}
        n["names"] = {k: qff.sanitize(font, str(names.get(k, OS_DEFAULT[k]))[:MAX_TEXT]) for k in OS_KEYS}
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "rgbmode":
        n["lines"] = _int(el.get("lines"), 1, 3, 1)
        n["gap"] = _int(el.get("gap"), lh // 2, 80, lh + 2)
        n["y"] = _int(el.get("y"), 0, LCD_H - lh - (n["lines"] - 1) * n["gap"], 0)
    elif t == "layer":
        n["count"] = _int(el.get("count"), 1, 9, 4)
        n["style"] = _choice(el.get("style"), ("glyph", "box", "underline", "color"), "box")
        n["color"] = _color(el.get("color"), "accent")
        n["textColor"] = _color(el.get("textColor"), "#ffffff")
        n["activeTextColor"] = _color(el.get("activeTextColor"), "#ffffff")
        # "current": a single cell that shows the active layer's label; "all": one cell per layer
        n["mode"] = _choice(el.get("mode"), ("all", "current"), "all")
        labels = el.get("labels") if isinstance(el.get("labels"), list) else []
        n_labels = MAX_LAYERS if n["mode"] == "current" else n["count"]
        n["labels"] = [qff.sanitize(font, str(labels[i]) if i < len(labels) and str(labels[i]) else str(i + 1))[:8] for i in range(n_labels)]
        n["cellW"] = _int(el.get("cellW"), 4, LCD_W, 32)
        n["step"] = _int(el.get("step"), n["cellW"], LCD_W, n["cellW"] + 1)
        total_w = n["cellW"] if n["mode"] == "current" else (n["count"] - 1) * n["step"] + n["cellW"]
        if total_w > LCD_W:
            n["step"] = max(n["cellW"], (LCD_W - n["cellW"]) // max(1, n["count"] - 1))
            total_w = (n["count"] - 1) * n["step"] + n["cellW"]
            if total_w > LCD_W:
                n["count"] = max(1, (LCD_W - n["cellW"]) // n["step"] + 1)
                n["labels"] = n["labels"][:n["count"]]
                total_w = (n["count"] - 1) * n["step"] + n["cellW"]
        h = lh + (2 if n["style"] == "underline" else 0)
        n["x"] = _int(el.get("x"), 0, LCD_W - total_w, 0)
        n["y"] = _int(el.get("y"), 0, LCD_H - h, 0)
    elif t == "keymap":
        if not KEYS:
            raise LayoutError("key layout unknown (keyboard.json not loaded)")
        n["scope"] = _choice(el.get("scope"), KEYMAP_SCOPES, "board")
        n["knobs"] = bool(el.get("knobs", True))
        cap = keymap_max_pitch(n["scope"], n["knobs"])
        n["pitch"] = _int(el.get("pitch"), 4, cap, min(8, cap) if n["scope"] == "board" else cap)
        n["gap"] = _int(el.get("gap"), 0, max(0, n["pitch"] // 2), 1)
        n["keys"] = keymap_keys(n["scope"], n["knobs"])
        n["legends"] = bool(el.get("legends"))
        n["legendColor"] = _color(el.get("legendColor"), "#ffffff")
        n["legendSize"] = _int(el.get("legendSize"), 0, 3, 0)  # 0 auto, else max pixel scale of the 3x5 font
        rects, kw, kh = keymap_geometry(n["pitch"], n["gap"], n["scope"], n["knobs"])
        n["w"], n["h"] = kw, kh
        n["x"] = _int(el.get("x"), 0, LCD_W - kw, (LCD_W - kw) // 2)
        n["y"] = _int(el.get("y"), 0, LCD_H - kh, 0)
        n["mode"] = _choice(el.get("mode"), ("press", "heat"), "heat")
        n["decay"] = _int(el.get("decay"), 1, 255, 16)  # heat lost per 100 ms
        n["idle"] = _color(el.get("idle"), "#2a3040")
        n["hot"] = _color(el.get("hot"), "accent")
        n["rects"] = [(n["x"] + rx, n["y"] + ry, rw, rh) for rx, ry, rw, rh in rects]
    elif t in ("ring", "aclock"):
        n["w"] = _int(el.get("w"), 8, LCD_W, 60)
        n["h"] = _int(el.get("h"), 8, LCD_W, n["w"])
        d = min(n["w"], n["h"])
        if t == "aclock":
            d = min(LCD_W, max(15, d | 1))  # odd: the centre is a real pixel
        n["w"] = n["h"] = n["d"] = d
        n["x"] = _int(el.get("x"), 0, LCD_W - d, 0)
        n["y"] = _int(el.get("y"), 0, LCD_H - d, 0)
        n["color"] = _color(el.get("color"), "accent")
        if t == "ring":
            n["source"] = _choice(el.get("source"), SOURCES, "wpm")
            n["max"] = _int(el.get("max"), 1, 100000, 150)
            n["thickness"] = _int(el.get("thickness"), 1, max(1, d // 2), min(6, max(1, d // 2)))
            n["shape"] = _choice(el.get("shape"), SHAPES, "gauge")
            n["track"] = _color(el.get("track"), "#232a38")
            start, sweep = SHAPES[n["shape"]]
            n["pixels"] = [(n["x"] + px, n["y"] + py) for px, py in ring_pixels(d, n["thickness"], start, sweep)]
            if len(n["pixels"]) > 6000:
                raise LayoutError("ring is too big (more than 6000 pixels); lower its size or thickness")
        else:
            n["secColor"] = _color(el.get("secColor"), "#ff4040")
            n["tickColor"] = _color(el.get("tickColor"), "#6b7280")
            n["seconds"] = bool(el.get("seconds", True))
            n["geo"] = aclock_geometry(n["x"], n["y"], d)
    elif t in ("bar", "graph", "rect"):
        n["w"] = _int(el.get("w"), 1, LCD_W, 60)
        n["h"] = _int(el.get("h"), 1, LCD_H, 12)
        n["x"] = _int(el.get("x"), 0, LCD_W - n["w"], 0)
        n["y"] = _int(el.get("y"), 0, LCD_H - n["h"], 0)
        n["color"] = _color(el.get("color"), "accent")
        if t == "bar":
            n["source"] = _choice(el.get("source"), SOURCES, "wpm")
            n["max"] = _int(el.get("max"), 1, 100000, 150)
            n["outline"] = bool(el.get("outline", True))
            n["direction"] = _choice(el.get("direction"), ("right", "up"), "right")
        elif t == "graph":
            n["source"] = _choice(el.get("source"), SOURCES, "wpm")
            n["max"] = _int(el.get("max"), 1, 100000, 150)
            n["every"] = _int(el.get("every"), 1, 50, 1)
        else:
            n["filled"] = bool(el.get("filled", True))
    elif t == "cover":
        n["w"] = _int(el.get("w"), 16, LCD_W, 90)
        n["h"] = _int(el.get("h"), 16, LCD_W, n["w"])
        n["scale"] = _int(el.get("scale"), 1, 4, 2)
        n["x"] = _int(el.get("x"), 0, LCD_W - n["w"], 0)
        n["y"] = _int(el.get("y"), 0, LCD_H - n["h"], 0)
        n["border"] = _color(el.get("border"), "#232a38")
        _image_quality(n, el, smooth=True)
    elif t == "image":
        asset = el.get("asset")
        if asset not in images:
            return None
        info = images[asset]
        n["asset"] = asset
        # transform: flip (in source orientation), then rotate clockwise -- same order as the preview's CSS/canvas
        n["rot"] = _choice(el.get("rot"), (0, 90, 180, 270), 0)
        n["flipH"], n["flipV"], n["smooth"] = bool(el.get("flipH")), bool(el.get("flipV")), bool(el.get("smooth"))
        n["pixelScale"] = _int(el.get("pixelScale"), 1, 4, 1)
        _image_quality(n, el)
        sw, sh = (info["h"], info["w"]) if n["rot"] in (90, 270) else (info["w"], info["h"])
        if el.get("w") is None or el.get("h") is None:  # older layouts: a scale factor
            s = _num(el.get("scale"), 0.05, 16, 1)
            w0, h0 = max(1, math.floor(sw * s)), max(1, math.floor(sh * s))
        else:
            w0, h0 = el.get("w"), el.get("h")
        n["w"] = _int(w0, 1, MAX_IMG_W, sw)
        n["h"] = _int(h0, 1, MAX_IMG_H, sh)
        # may hang off the screen (at least 1px stays visible); only the visible part is converted and drawn,
        # so the firmware never touches pixels outside the framebuffer
        n["x"] = _int(el.get("x"), 1 - n["w"], LCD_W - 1, 0)
        n["y"] = _int(el.get("y"), 1 - n["h"], LCD_H - 1, 0)
        n["crop"] = (max(0, n["x"]), max(0, n["y"]), min(LCD_W, n["x"] + n["w"]), min(LCD_H, n["y"] + n["h"]))
        n["frames"] = info["frames"]
        # slideshow: further images shown in the same box (stretched to its size), switching every slideSecs
        extra = [a for a in (el.get("slides") if isinstance(el.get("slides"), list) else []) if a in images and a != asset]
        n["slides"] = [asset] + list(dict.fromkeys(extra))[:7]
        n["slideSecs"] = _int(el.get("slideSecs"), 1, 3600, 10)
        n["shuffle"] = bool(el.get("shuffle"))
        n["slide_frames"] = [images[a]["frames"] for a in n["slides"]]
        n["anim"] = any(f > 1 for f in n["slide_frames"])
    return n


def _image_quality(n: dict, el: dict, smooth: bool | None = None) -> None:
    """Sharpen (unsharp mask %, only when smooth-scaled), gamma-correct scaling, dithering (see companion/imgproc.py)."""
    smooth = n["smooth"] if smooth is None else smooth
    n["sharpen"] = _int(el.get("sharpen"), 0, 200, 0) if smooth else 0
    n["linear"] = bool(el.get("linear")) and smooth
    n["dither"] = bool(el.get("dither"))


def image_key(el: dict, asset: str | None = None) -> tuple:
    """Everything that changes the converted pixels of an image element (`asset` picks a slide)."""
    return (asset or el["asset"], el["w"], el["h"], el["x"], el["y"], el["rot"], el["flipH"], el["flipV"], el["smooth"], el["bg"],
            el.get("pixelScale", 1), el.get("sharpen", 0), el.get("linear", False), el.get("dither", False))


def resource_counts(norm: dict) -> dict:
    """Images/animations/fonts the firmware needs, for config.h."""
    images, anims_per_side, fonts = set(), [], set()
    for side in SIDES:
        a = 0
        for el in norm["screens"][side]["elements"]:
            if el["type"] == "image":
                images.update(image_key(el, asset) for asset in el["slides"])
                a += el["anim"]
            if "font" in el and not el["font"].startswith("px"):
                fonts.add(el["font"])
        anims_per_side.append(a)
    boot = norm.get("boot") or {}
    if boot.get("mode") == "text" and not boot["font"].startswith("px"):
        fonts.add(boot["font"])
    if boot.get("mode") == "image" and boot.get("el"):
        bel = boot["el"]
        images.add(image_key(bel, bel["slides"][0]))
        if bel["anim"]:
            anims_per_side.append(max(anims_per_side or [0]) + 1)
    return {"images": images, "anims": max(anims_per_side or [0]), "fonts": fonts}


# ---------------------------------------------------------------------------------------------------------------------
# C generation

LINE_PX_C = r"""
// integer Bresenham with a bounds check (the surface itself doesn't clip)
__attribute__((unused)) static void line_px(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t h, uint8_t s, uint8_t v) {
    int16_t dx = x1 > x0 ? x1 - x0 : x0 - x1, sx = x0 < x1 ? 1 : -1;
    int16_t dy = y1 > y0 ? y0 - y1 : y1 - y0, sy = y0 < y1 ? 1 : -1;
    int16_t err = dx + dy;
    for (;;) {
        if ((uint16_t)x0 < LCD_W && (uint16_t)y0 < LCD_H) qp_setpixel(surface, x0, y0, h, s, v);
        if (x0 == x1 && y0 == y1) break;
        int16_t e2 = 2 * err;
        if (e2 >= dy) { err += dy; x0 += sx; }
        if (e2 <= dx) { err += dx; y0 += sy; }
    }
}
""".strip().splitlines()

POLAR_C = r"""
static int16_t div_round(int32_t n, int32_t d) { return n >= 0 ? (n + d / 2) / d : -((-n + d / 2) / d); }
__attribute__((unused)) static void polar(int16_t cx, int16_t cy, int16_t len, int16_t deg, int16_t *x, int16_t *y) {
    deg = ((deg % 360) + 360) % 360;
    *x  = cx + div_round((int32_t)len * sin1000[deg], 1000);
    *y  = cy - div_round((int32_t)len * sin1000[(deg + 90) % 360], 1000);
}
""".strip().splitlines()

MIX_U8_C = "static uint8_t mix_u8(int a, int b, uint8_t lv) { return a + (b - a) * lv / 255; }  // a..b by lv/255, truncating like python mix()"

HID_ID = 0x5C  # raw HID command id for companion packets (VIA uses 0x01-0x13, Vial 0xFE)

# Keyboard state the screens need but only the USB (master) half knows -- modifiers, Caps Word, key count and the
# PC companion's clock/CPU/RAM -- kept in `st` on the master and copied to the other half over a split RPC.
# Vial marks its EEPROM data invalid whenever the random BUILD_ID changes, i.e. after every compile, and resets the
# keymap, macros, tap dance, combos, key overrides and QMK settings. A studio build instead keeps them when the previous
# firmware was a studio build with the same EEPROM layout (fingerprint below, stored at the end of the user datablock).
VIA_KEEP_C = """
#include "via.h"
#include "eeprom.h"
#include "dynamic_keymap.h"
#include "nvm_eeprom_eeconfig_internal.h"
#include "nvm_eeprom_via_internal.h"
#ifdef QMK_SETTINGS
#    include "qmk_settings.h"
#endif
#ifndef STUDIO_QMK_FP
#    define STUDIO_QMK_FP 0
#endif
#define STUDIO_VIA_FP_OFF (EECONFIG_USER_DATA_SIZE - 4)
static uint32_t studio_via_fp(void) {
    const uint32_t v[] = {
        STUDIO_QMK_FP, EECONFIG_SIZE, VIA_EEPROM_MAGIC_ADDR, VIA_EEPROM_CONFIG_END,
        DYNAMIC_KEYMAP_LAYER_COUNT, MATRIX_ROWS, MATRIX_COLS,
        dynamic_keymap_macro_get_count(), dynamic_keymap_macro_get_buffer_size(),
#ifdef TOTAL_EEPROM_BYTE_COUNT
        TOTAL_EEPROM_BYTE_COUNT,
#endif
#ifdef NUM_ENCODERS
        NUM_ENCODERS,
#endif
#ifdef QMK_SETTINGS
        0x51000000UL | sizeof(qmk_settings_t),
#endif
#ifdef VIAL_TAP_DANCE_ENABLE
        0x54000000UL | (VIAL_TAP_DANCE_ENTRIES * sizeof(vial_tap_dance_entry_t)),
#endif
#ifdef VIAL_COMBO_ENABLE
        0x43000000UL | (VIAL_COMBO_ENTRIES * sizeof(vial_combo_entry_t)),
#endif
#ifdef VIAL_KEY_OVERRIDE_ENABLE
        0x4B000000UL | (VIAL_KEY_OVERRIDE_ENTRIES * sizeof(vial_key_override_entry_t)),
#endif
#ifdef VIAL_ALT_REPEAT_KEY_ENABLE
        0x52000000UL | (VIAL_ALT_REPEAT_KEY_ENTRIES * sizeof(vial_alt_repeat_key_entry_t)),
#endif
    };
    uint32_t h = 2166136261UL;
    for (size_t i = 0; i < sizeof(v) / sizeof(v[0]); i++) {
        for (uint8_t b = 0; b < 32; b += 8) {
            h ^= (v[i] >> b) & 0xFF;
            h *= 16777619UL;
        }
    }
    return h ? h : 1;
}
void via_init_kb(void) {  // runs inside via_init(), just before its validity check
    uint32_t fp = 0;
    eeconfig_read_user_datablock(&fp, STUDIO_VIA_FP_OFF, 4);
    if (fp != studio_via_fp() || via_eeprom_is_valid()) return;
    uint8_t m[3];
    eeprom_read_block(m, (void *)VIA_EEPROM_MAGIC_ADDR, 3);
    if (m[0] == 0xFF && m[1] == 0xFF && m[2] == 0xFF) return;  // the previous reset was interrupted: let Vial redo it
    via_eeprom_set_valid(true);
}
static void studio_via_fp_save(void) {  // after via_init(): the data now matches this build's layout
    uint32_t fp = studio_via_fp();
    eeconfig_update_user_datablock(&fp, STUDIO_VIA_FP_OFF, 4);
}
""".splitlines()

LEGEND_DRAW_C = r"""
// one key's legend centred in its box. sz 0 (auto): the full label if it fits, else the 1-glyph form, doubled when
// there's room. sz 1-3: the full label at the largest scale <= sz that fits, else the 1-glyph form the same way.
__attribute__((unused)) static void legend_draw(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t kc, uint8_t os, uint8_t sz, uint8_t lh, uint8_t ls, uint8_t lv) {
    uint8_t full[4], tiny;
    uint8_t n = legend_label(kc, os, full, &tiny);
    const uint8_t *cs = full;
    if (!n) return;
    int16_t lw = legend_width(full, n);
    uint8_t sc;
    if (!sz) {
        if (lw > w - 2) {
            if (!tiny) return;
            cs = &tiny;
            n  = 1;
            lw = legend_width(cs, 1);
            if (lw > w) return;
        }
        sc = (lw * 2 <= w - 2 && h >= 12) ? 2 : 1;
    } else {
        for (sc = sz; sc && (lw * sc > w - 2 || 5 * sc > h); sc--) {}
        if (!sc) {
            if (!tiny) return;
            cs = &tiny;
            n  = 1;
            lw = legend_width(cs, 1);
            for (sc = sz; sc && (lw * sc > w || 5 * sc > h); sc--) {}
            if (!sc) return;
        }
    }
    int16_t gx = x + (w - lw * sc) / 2, gy = y + (h - 5 * sc) / 2;
    for (uint8_t i = 0; i < n; i++) {
        const legend_glyph_t *g = legend_glyph(cs[i]);
        for (uint8_t r = 0; r < 5; r++)
            for (uint8_t c = 0; c < g->w; c++)
                if (g->rows[r] & (1 << c)) fill(gx + c * sc, gy + r * sc, sc, sc, lh, ls, lv);
        gx += (g->w + 1) * sc;
    }
}
// what the "last key" value shows: held mods + the key (codes), mirrors legends.last_key()
__attribute__((unused)) static uint8_t legend_last(uint16_t kc, uint8_t mods8, uint8_t os, uint8_t out[8]) {
    uint8_t f[4], t;
    if (kc >= 0xE0 && kc <= 0xE7) return legend_label(kc, os, out, &t);
    uint8_t m4 = (mods8 | (mods8 >> 4)) & 0x0F;
    if (m4 == 0x02 && kc < 0x100 && legend_shifted[kc]) { out[0] = legend_shifted[kc]; return 1; }
    uint8_t n  = legend_prefix_codes(out, m4, os);
    uint8_t fn = legend_label(kc, os, f, &t);
    for (uint8_t i = 0; i < fn; i++) out[n++] = f[i];
    return n;
}
"""

STATE_C = f"""
#include "transactions.h"
#include "via.h"

typedef struct __attribute__((packed)) {{
    uint32_t keys;
    uint16_t year, net_down, net_up;
    uint8_t  mods, caps_word, host_ok, cpu, ram, month, day, wday, hour, min, sec;
    uint8_t  temp, vol, mic_mute, media, media_pos, enc_seq, enc_dir, lcd_off, lcd_dim;
    uint16_t last_kc;    // last key pressed (keycode as resolved through the layers) and the mods held with it
    uint8_t  last_mods;
}} studio_state_t;
typedef struct __attribute__((packed)) {{
    uint8_t slot, len;
    char    text[28];
}} studio_text_t;
static studio_state_t st;
static char           slot_text[{N_SLOTS}][29];  // companion text slots (ASCII), NUL-terminated
static uint8_t        slot_dirty;                 // master: slots not yet copied to the other half
static uint32_t       host_rx, host_sod;          // master: when the last companion packet arrived, its seconds-of-day
static bool           host_seen;
#ifdef STUDIO_KEYMAP
static uint8_t        keymask[8];  // bit i = key i of the layout is held (the master sees both halves' matrices)
#endif
#ifdef STUDIO_LEGENDS
static uint16_t       studio_kc[STUDIO_NKEYS];  // keycode each key sends now (master computes, copied to the other half)
typedef struct __attribute__((packed)) {{
    uint8_t  off, n;
    uint16_t kc[14];
}} studio_kc_chunk_t;
#endif
#ifdef STUDIO_LIVE_ENABLE
static void live_init(void);
static bool live_hid_rx(uint8_t *data, uint8_t length);
static void studio_live_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out);
static void studio_live_send(void);
#endif
#ifdef STUDIO_COVER_ENABLE
#ifdef STUDIO_COVER_SLAVE_PIX
#    define STUDIO_COVER_CHUNK 120
#else
#    define STUDIO_COVER_CHUNK 24
#endif
typedef struct {{
    uint8_t  kind;
    uint16_t off;
    uint8_t  len;
    uint8_t  data[STUDIO_COVER_CHUNK];
}} studio_cover_t;
#ifdef STUDIO_COVER_DRAW
static uint16_t cover_pal[256];
#ifndef STUDIO_COVER_SHARPEN
#    define STUDIO_COVER_SHARPEN 0
#    define STUDIO_COVER_FLAGS 0
#endif
static uint8_t  cover_pix[STUDIO_COVER_W * STUDIO_COVER_H];
#endif
static uint8_t  cover_w, cover_h, cover_gen, cover_h_acc, cover_s_acc;
static bool     cover_ready, cover_acc_ok;
static bool     cover_dirty_slave;
static uint16_t cover_slave_off;
static uint8_t  cover_slave_phase;

static bool cover_hid_rx(uint8_t *data, uint8_t length) {{
    if (length < 2) return false;
    if (data[1] == 0) {{
        data[2] = STUDIO_COVER_W;
        data[3] = STUDIO_COVER_H;
        data[4] = cover_gen;
        data[5] = STUDIO_COVER_SHARPEN;  // how the companion should prepare the art (older firmware: 0 = as before)
        data[6] = STUDIO_COVER_FLAGS;    // bit 0 gamma-correct scaling, bit 1 dither
        return true;
    }}
    if (data[1] == 1 && length >= 9) {{
        cover_w = data[2] <= STUDIO_COVER_W ? data[2] : STUDIO_COVER_W;
        cover_h = data[3] <= STUDIO_COVER_H ? data[3] : STUDIO_COVER_H;
        return true;
    }}
#ifdef STUDIO_COVER_DRAW
    if (data[1] == 2 && length >= 5) {{
        uint16_t off = data[2] | ((uint16_t)data[3] << 8);
        uint8_t  len = data[4];
        if (len <= 27 && off + len <= sizeof(cover_pal)) memcpy(((uint8_t *)cover_pal) + off, data + 5, len);
        return true;
    }}
    if (data[1] == 3 && length >= 5) {{
        uint16_t off = data[2] | ((uint16_t)data[3] << 8);
        uint8_t  len = data[4];
        if (len <= 27 && off + len <= sizeof(cover_pix)) memcpy(cover_pix + off, data + 5, len);
        return true;
    }}
#else
    if (data[1] == 2 || data[1] == 3) return true;
#endif
    if (data[1] == 4 && length >= 3) {{
        cover_gen = data[2];
        if (length >= 6 && data[5]) {{
            cover_h_acc = data[3];
            cover_s_acc = data[4];
            cover_acc_ok = true;
        }}
        cover_ready = (cover_w > 0 && cover_h > 0);
#if defined(STUDIO_COVER_SLAVE_PIX) || defined(STUDIO_COVER_ACCENT)
        cover_dirty_slave = true;
        cover_slave_phase = 0;
        cover_slave_off = 0;
#endif
        return true;
    }}
    return false;
}}

static void studio_cover_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    if (in_len != sizeof(studio_cover_t)) return;
    const studio_cover_t *p = in;
    if (p->kind == 0) {{
        cover_w = p->data[0];
        cover_h = p->data[1];
#ifdef STUDIO_COVER_SLAVE_PIX
    }} else if (p->kind == 1 && p->len <= STUDIO_COVER_CHUNK && p->off + p->len <= sizeof(cover_pal)) {{
        memcpy(((uint8_t *)cover_pal) + p->off, p->data, p->len);
    }} else if (p->kind == 2 && p->len <= STUDIO_COVER_CHUNK && p->off + p->len <= sizeof(cover_pix)) {{
        memcpy(cover_pix + p->off, p->data, p->len);
#endif
    }} else if (p->kind == 3) {{
        cover_gen = p->data[0];
        if (p->data[3]) {{
            cover_h_acc = p->data[1];
            cover_s_acc = p->data[2];
            cover_acc_ok = true;
        }}
        cover_ready = (cover_w > 0 && cover_h > 0);
    }}
}}

static bool studio_cover_send(void) {{
    if (!cover_dirty_slave) return false;
    for (uint8_t burst = 0; burst < 4 && cover_dirty_slave; burst++) {{
        studio_cover_t pkt = {{0}};
#ifdef STUDIO_COVER_SLAVE_PIX
        if (cover_slave_phase == 0) {{
            pkt.kind = 0;
            pkt.data[0] = cover_w; pkt.data[1] = cover_h; pkt.data[2] = cover_gen;
            if (!transaction_rpc_send(STUDIO_COVER, sizeof(pkt), &pkt)) break;
            cover_slave_phase = 1; cover_slave_off = 0;
        }} else if (cover_slave_phase == 1) {{
            uint16_t rem = sizeof(cover_pal) - cover_slave_off;
            uint8_t  n = rem > STUDIO_COVER_CHUNK ? STUDIO_COVER_CHUNK : (uint8_t)rem;
            pkt.kind = 1; pkt.off = cover_slave_off; pkt.len = n;
            memcpy(pkt.data, ((const uint8_t *)cover_pal) + cover_slave_off, n);
            if (!transaction_rpc_send(STUDIO_COVER, sizeof(pkt), &pkt)) break;
            cover_slave_off += n;
            if (cover_slave_off >= sizeof(cover_pal)) {{ cover_slave_phase = 2; cover_slave_off = 0; }}
        }} else if (cover_slave_phase == 2) {{
            uint16_t total = (uint16_t)cover_w * cover_h;
            uint16_t rem = total > cover_slave_off ? total - cover_slave_off : 0;
            uint8_t  n = rem > STUDIO_COVER_CHUNK ? STUDIO_COVER_CHUNK : (uint8_t)rem;
            pkt.kind = 2; pkt.off = cover_slave_off; pkt.len = n;
            if (n) memcpy(pkt.data, cover_pix + cover_slave_off, n);
            if (!transaction_rpc_send(STUDIO_COVER, sizeof(pkt), &pkt)) break;
            cover_slave_off += n;
            if (cover_slave_off >= total) cover_slave_phase = 3;
        }} else
#endif
        {{
            pkt.kind = 3; pkt.data[0] = cover_gen;
            pkt.data[1] = cover_h_acc; pkt.data[2] = cover_s_acc; pkt.data[3] = cover_acc_ok ? 1 : 0;
            if (!transaction_rpc_send(STUDIO_COVER, sizeof(pkt), &pkt)) break;
            cover_dirty_slave = false;
        }}
    }}
    return true;
}}
#endif

// companion packets (32 bytes), data[0] = 0x{HID_ID:02X}:
//   type 1: [id, 1, flags, year lo, year hi, month, day, wday, hour, min, sec, cpu%, ram%, temp C, vol%, mic muted,
//            media (0 none, 1 playing, 2 paused), media pos %, net down KB/s lo, hi, net up KB/s lo, hi]
//   type 2: [id, 2, slot, len, up to 28 ASCII bytes]
void raw_hid_receive_kb(uint8_t *data, uint8_t length) {{
#ifdef STUDIO_LIVE_ENABLE
    if (length >= 2 && data[0] == 0xFD) {{
        if (live_hid_rx(data, length)) {{
            data[1] = 0xAC;
            return;
        }}
        data[0] = id_unhandled;
        return;
    }}
#endif
#ifdef STUDIO_COVER_ENABLE
    if (length >= 2 && data[0] == 0xFC) {{
        if (cover_hid_rx(data, length)) {{
            data[1] = 0xAC;
            return;
        }}
        data[0] = id_unhandled;
        return;
    }}
#endif
    if (length < 22 || data[0] != 0x{HID_ID:02X}) {{
        data[0] = id_unhandled;
        return;
    }}
    if (data[1] == 1) {{
        st.year     = data[3] | (data[4] << 8);
        st.month    = data[5];
        st.day      = data[6];
        st.wday     = data[7];
        host_sod    = data[8] * 3600UL + data[9] * 60UL + data[10];
        st.cpu      = data[11];
        st.ram      = data[12];
        st.temp     = data[13];
        st.vol      = data[14];
        st.mic_mute = data[15] != 0;
        st.media    = data[16];
        st.media_pos = data[17];
        st.net_down = data[18] | (data[19] << 8);
        st.net_up   = data[20] | (data[21] << 8);
        host_rx     = timer_read32();
        host_seen   = true;
    }} else if (data[1] == 2 && data[2] < {N_SLOTS} && data[3] <= 28) {{
        for (uint8_t i = 0; i < data[3]; i++) {{  // printable ASCII only: a missing glyph would abort the whole string
            char c = data[4 + i];
            slot_text[data[2]][i] = (c >= 0x20 && c < 0x7F) ? c : '?';
        }}
        slot_text[data[2]][data[3]] = 0;
        slot_dirty |= 1 << data[2];
    }} else {{
        data[0] = id_unhandled;
        return;
    }}
    data[1] = 0xAC;  // ack: this firmware understands the companion
}}

static void studio_sync_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    if (in_len == sizeof(st)) memcpy(&st, in, sizeof(st));
}}

static void studio_text_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    const studio_text_t *t = in;
    if (in_len == sizeof(*t) && t->slot < {N_SLOTS} && t->len <= 28) {{
        memcpy(slot_text[t->slot], t->text, t->len);
        slot_text[t->slot][t->len] = 0;
    }}
}}

#ifdef STUDIO_KEYMAP
static void studio_keys_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    if (in_len == sizeof(keymask)) memcpy(keymask, in, sizeof(keymask));
}}
#endif
#ifdef STUDIO_LEGENDS
static void studio_kc_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    const studio_kc_chunk_t *c = in;
    if (in_len == sizeof(*c) && c->n <= 14 && c->off + c->n <= STUDIO_NKEYS) memcpy(studio_kc + c->off, c->kc, c->n * 2);
}}
#endif
#ifdef VIRTSER_ENABLE
void virtser_recv(const uint8_t ch) {{
    static uint8_t  vpos, vbuf[32];
    static uint32_t vt;
    if (vpos > 0 && timer_elapsed32(vt) > 100) vpos = 0;
    vt = timer_read32();
    if (vpos == 0) {{
        if (ch == 0xA5) vpos = 1;
        return;
    }}
    if (vpos == 1) {{
        vpos = (ch == 0x5A) ? 2 : (ch == 0xA5 ? 1 : 0);
        return;
    }}
    vbuf[vpos - 2] = ch;
    if (++vpos == 34) {{
        vpos = 0;
        raw_hid_receive_kb(vbuf, 32);
        for (uint8_t i = 0; i < 32; i++) virtser_send(vbuf[i]);
    }}
}}
#endif

void keyboard_post_init_user(void) {{
    studio_via_fp_save();
    transaction_register_rpc(STUDIO_SYNC, studio_sync_slave);
    transaction_register_rpc(STUDIO_TEXT, studio_text_slave);
#ifdef STUDIO_KEYMAP
    transaction_register_rpc(STUDIO_KEYS, studio_keys_slave);
#endif
#ifdef STUDIO_LEGENDS
    transaction_register_rpc(STUDIO_KC, studio_kc_slave);
#endif
#ifdef STUDIO_LIVE_ENABLE
    live_init();
    transaction_register_rpc(STUDIO_LIVE, studio_live_slave);
#endif
#ifdef STUDIO_COVER_ENABLE
    transaction_register_rpc(STUDIO_COVER, studio_cover_slave);
#endif
}}

bool process_record_user(uint16_t keycode, keyrecord_t *record) {{
    if (record->event.pressed) {{
#ifdef STUDIO_LIVE_ENABLE
        if (keycode == QK_KB_0) {{
            st.lcd_off = !st.lcd_off;
            return false;
        }}
        if (keycode == QK_KB_1) {{
            st.lcd_dim = !st.lcd_dim;
            return false;
        }}
#endif
        if (IS_ENCODEREVENT(record->event)) {{
            st.enc_seq++;
            st.enc_dir = record->event.type == ENCODER_CW_EVENT ? 1 : 2;
        }} else {{
            st.keys++;
            st.last_kc   = keycode;
            st.last_mods = get_mods()
#ifndef NO_ACTION_ONESHOT
                           | get_oneshot_mods()
#endif
                ;
        }}
    }}
    return true;
}}

void housekeeping_task_user(void) {{
    if (!is_keyboard_master()) return;
    uint8_t mods = get_mods();
#ifndef NO_ACTION_ONESHOT
    mods |= get_oneshot_mods();
#endif
    st.mods = mods;
#ifdef CAPS_WORD_ENABLE
    st.caps_word = is_caps_word_on();
#endif
    uint32_t age = timer_elapsed32(host_rx);
    st.host_ok   = host_seen && age < 5000;
    if (st.host_ok) {{  // keep the clock ticking between packets
        uint32_t sod = (host_sod + age / 1000) % 86400UL;
        st.hour      = sod / 3600;
        st.min       = sod / 60 % 60;
        st.sec       = sod % 60;
    }}
#ifdef STUDIO_KEYMAP
    static uint8_t  keys_sent[8];
    static uint32_t keys_ok;
    uint8_t         m[8] = {{0}};
    for (uint8_t i = 0; i < STUDIO_NKEYS; i++) {{
        if (matrix_get_row(key_rc[i][0]) & ((matrix_row_t)1 << key_rc[i][1])) m[i >> 3] |= 1 << (i & 7);
    }}
    memcpy(keymask, m, sizeof(m));
#endif
#ifdef STUDIO_LEGENDS
    static uint16_t kc_sent[STUDIO_NKEYS];
    static uint32_t kc_at, kc_refresh;
    if (timer_elapsed32(kc_at) >= 100) {{  // what each key sends on the current layers (follows Vial edits)
        kc_at = timer_read32();
        for (uint8_t i = 0; i < STUDIO_NKEYS; i++) {{
            keypos_t kp  = {{.row = key_rc[i][0], .col = key_rc[i][1]}};
            studio_kc[i] = keymap_key_to_keycode(layer_switch_get_layer(kp), kp);
        }}
    }}
    if (timer_elapsed32(kc_refresh) >= 2000) {{  // resend everything now and then, in case the other half restarted
        kc_refresh = timer_read32();
        memset(kc_sent, 0xFF, sizeof(kc_sent));
    }}
#endif
    static studio_state_t sent;
    static uint32_t       last_try, last_ok;
    static uint8_t        rpc_turn;
#ifdef STUDIO_COVER_ENABLE
    if (cover_dirty_slave && timer_elapsed32(last_try) >= 10) {{
        last_try = timer_read32();
        studio_cover_send();
        return;
    }}
#endif
    if (timer_elapsed32(last_try) < 30) return;  // at most one RPC per 30 ms, round-robin so typing never starves text/live
    last_try = timer_read32();
    for (uint8_t step = 0; step < 6; step++) {{
        uint8_t turn = (rpc_turn + step) % 6;
        if (turn == 0) {{
#ifdef STUDIO_KEYMAP
            if (memcmp(keys_sent, keymask, sizeof(keymask)) != 0 || timer_elapsed32(keys_ok) >= 1000) {{
                if (transaction_rpc_send(STUDIO_KEYS, sizeof(keymask), keymask)) {{
                    memcpy(keys_sent, keymask, sizeof(keymask));
                    keys_ok = last_try;
                }}
                rpc_turn = (turn + 1) % 6;
                return;
            }}
#endif
        }} else if (turn == 1) {{
            if (memcmp(&sent, &st, sizeof(st)) != 0 || timer_elapsed32(last_ok) >= 1000) {{
                if (transaction_rpc_send(STUDIO_SYNC, sizeof(st), &st)) {{
                    sent    = st;
                    last_ok = last_try;
                }}
                rpc_turn = (turn + 1) % 6;
                return;
            }}
        }} else if (turn == 2) {{
            if (slot_dirty) {{
                for (uint8_t i = 0; i < {N_SLOTS}; i++) {{
                    if (!(slot_dirty & (1 << i))) continue;
                    studio_text_t t = {{.slot = i, .len = strlen(slot_text[i])}};
                    memcpy(t.text, slot_text[i], t.len);
                    if (transaction_rpc_send(STUDIO_TEXT, sizeof(t), &t)) slot_dirty &= ~(1 << i);
                    break;
                }}
                rpc_turn = (turn + 1) % 6;
                return;
            }}
        }} else if (turn == 3) {{
#ifdef STUDIO_LIVE_ENABLE
            studio_live_send();
#endif
        }} else if (turn == 5) {{
#ifdef STUDIO_LEGENDS
            for (uint8_t off = 0; off < STUDIO_NKEYS; off += 14) {{
                uint8_t n = STUDIO_NKEYS - off < 14 ? STUDIO_NKEYS - off : 14;
                if (!memcmp(kc_sent + off, studio_kc + off, n * 2)) continue;
                studio_kc_chunk_t c = {{.off = off, .n = n}};
                memcpy(c.kc, studio_kc + off, n * 2);
                if (transaction_rpc_send(STUDIO_KC, sizeof(c), &c)) memcpy(kc_sent + off, c.kc, n * 2);
                rpc_turn = (turn + 1) % 6;
                return;
            }}
#endif
        }} else {{
#ifdef STUDIO_COVER_ENABLE
            if (studio_cover_send()) {{
                rpc_turn = (turn + 1) % 6;
                return;
            }}
#endif
        }}
    }}
}}
""".splitlines()


def layout_hash(norm: dict) -> int:
    """32-bit signature of the compiled element slots (used to validate EEPROM live overrides)."""
    sig = [(s, el["type"], el.get("cid", "")) for s in SIDES for el in norm["screens"][s]["elements"]]
    digest = hashlib.sha1(repr(sig).encode()).digest()
    return int.from_bytes(digest[:4], "little")


LIVE_EE_MAX_ELS = (512 - 4 - 19) // 17  # EECONFIG_USER_DATA_SIZE minus the Vial fingerprint: further elements stay RAM-only


def full_hash(norm: dict) -> int:
    """32-bit signature of the whole compiled layout; saved EEPROM overrides only apply to the exact build they came from."""
    return int.from_bytes(hashlib.sha1(json.dumps(norm, sort_keys=True, default=str).encode()).digest()[:4], "little")


LIVE_EL_KEYS = frozenset({"x", "y", "w", "h", "color", "offColor", "idleColor", "font", "align", "hidden"})
LIVE_TOP_KEYS = frozenset({"screens", "sleepMins", "dimSecs", "dimLevel"})
BAKED_KEYS = {"layer": {"x", "y", "color"}, "ring": {"color"}, "aclock": {"color"}, "cover": {"w", "h"}}  # compiled in despite live_el_t


def content_hash(norm: dict, fonts: dict) -> int:
    """32-bit signature of everything Push live can't change; if it differs from the flashed one, only a reflash applies the edit."""
    sig = {k: v for k, v in norm.items() if k not in LIVE_TOP_KEYS}
    sig["els"] = [{k: v for k, v in el.items() if k not in LIVE_EL_KEYS or k in BAKED_KEYS.get(el["type"], ())}
                  for s in SIDES for el in norm["screens"][s]["elements"]]
    sig["fonts"] = live_font_list(norm, fonts)
    digest = hashlib.sha1(json.dumps(sig, sort_keys=True, default=str).encode()).digest()
    return int.from_bytes(digest[:4], "little") or 1


def _pack_hsv4(c) -> tuple[int, int, int, int]:
    if c == "accent":
        return (0, 0, 255, 1)
    h, s, v = hex_to_hsv(c)
    return (h, s, v, 0)


def live_font_list(norm: dict, fonts: dict) -> list[str]:
    """Ordered list of font IDs compiled into this build (built-ins used or custom fonts)."""
    used = []
    for s in SIDES:
        for el in norm["screens"][s]["elements"]:
            fid = el.get("font")
            if fid and fid in fonts and fid not in used:
                used.append(fid)
    if not used:
        used.append("px18")
    return used


def pack_live_screen(norm: dict) -> bytes:
    """Pack screen-level live settings (sleep_mins, dim_secs, dim_level, bg_l[3], bg_r[3])."""
    bl = hex_to_hsv(norm["screens"]["left"]["bg"])
    br = hex_to_hsv(norm["screens"]["right"]["bg"])
    return int(norm["sleepMins"]).to_bytes(2, "little") + int(norm["dimSecs"]).to_bytes(2, "little") + bytes([
        max(1, min(15, int(norm["dimLevel"]))), *bl, *br,
    ])


def pack_live_element(el: dict, font_ids: list[str]) -> bytes:
    """Pack one normalized element into 17 bytes matching live_el_t."""
    x = max(-32768, min(32767, int(el.get("x", 0))))
    y = max(-32768, min(32767, int(el.get("y", 0))))
    w = max(0, min(255, int(el.get("w", 0))))
    h = max(0, min(255, int(el.get("h", 0))))
    col = _pack_hsv4(el.get("color", "#ffffff"))
    off = _pack_hsv4(el.get("offColor", el.get("idleColor", "#505050")))
    fid = el.get("font", "")
    fidx = font_ids.index(fid) if fid in font_ids else 0
    al = ALIGN.get(el.get("align", "center"), 1)
    hid = 1 if el.get("hidden") else 0
    return x.to_bytes(2, "little", signed=True) + y.to_bytes(2, "little", signed=True) + bytes([w, h, *col, *off, fidx, al, hid])


def hsv_to_hex(h: int, s: int, v: int, orig: str | None = None) -> str:
    """Convert QMK HSV888 (0..255) to '#rrggbb', preserving `orig` when it maps to the same HSV."""
    if isinstance(orig, str) and len(orig) == 7 and orig.startswith("#"):
        try:
            if hex_to_hsv(orig) == (h, s, v):
                return orig
        except ValueError:
            pass
    r, g, b = colorsys.hsv_to_rgb(h / 255.0, s / 255.0, v / 255.0)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def _unpack_hsv4(buf: bytes, orig: str | None = None) -> str:
    if buf[3]:
        return "accent"
    return hsv_to_hex(buf[0], buf[1], buf[2], orig if orig != "accent" else None)


def apply_live_cfg(layout: dict, fonts: dict, images: dict, screen_pkt: bytes, el_pkts: list[bytes]) -> dict:
    """Overlay live_cfg packets read from the keyboard onto a recovered layout dict."""
    norm = normalize(layout, fonts, images)
    font_ids = live_font_list(norm, fonts)
    layout["sleepMins"] = int.from_bytes(screen_pkt[2:4], "little")
    layout["dimSecs"] = int.from_bytes(screen_pkt[4:6], "little")
    layout["dimLevel"] = screen_pkt[6] or 1
    screens = layout.setdefault("screens", {})
    for side, off in (("left", 7), ("right", 10)):
        scr = screens.setdefault(side, {"bg": "#000000", "elements": []})
        scr["bg"] = hsv_to_hex(screen_pkt[off], screen_pkt[off + 1], screen_pkt[off + 2], scr.get("bg"))
    align_rev = {v: k for k, v in ALIGN.items()}
    idx = 0
    for side in SIDES:
        for el in (screens.get(side) or {}).get("elements") or []:
            if idx >= len(el_pkts):
                break
            p = el_pkts[idx]
            el["x"] = int.from_bytes(p[0:2], "little", signed=True)
            el["y"] = int.from_bytes(p[2:4], "little", signed=True)
            if "w" in el:
                el["w"] = p[4]
            if "h" in el:
                el["h"] = p[5]
            col = _unpack_hsv4(p[6:10], el.get("color", "#ffffff"))
            if "color" in el or col != "#ffffff":
                el["color"] = col
            if "offColor" in el or el.get("type") in ("lock", "layer"):
                el["offColor"] = _unpack_hsv4(p[10:14], el.get("offColor", "#505050"))
            elif "idleColor" in el or el.get("type") == "keymap":
                el["idleColor"] = _unpack_hsv4(p[10:14], el.get("idleColor", "#505050"))
            fidx = p[14]
            if fidx < len(font_ids) and ("font" in el or el.get("type") in ("text", "ptext", "clock", "value", "layer", "rgbmode")):
                el["font"] = font_ids[fidx]
            al = align_rev.get(p[15], "center")
            if "align" in el or al != "center":
                el["align"] = al
            if p[16]:
                el["hidden"] = True
            else:
                el.pop("hidden", None)
            idx += 1
    return layout


def generate(norm: dict, fonts: dict, image_syms: dict, bundle_gz: bytes = b"") -> tuple[str, str]:
    """Return (custom_display.c source, config.h block).

    fonts:      id -> {"handle": C handle expr or None, "symbol": gfx symbol for custom, "header": rel include}
    image_syms: (asset, w, h) -> {"symbol": C array symbol, "header": rel include, "index": int}
    """
    res = resource_counts(norm)
    custom_fonts = sorted(res["fonts"])
    font_index = {fid: i for i, fid in enumerate(custom_fonts)}

    def F(fid):
        if fid in fonts and fonts[fid].get("handle"):
            return fonts[fid]["handle"]
        return f"fonts[{font_index[fid]}]"

    def LH(fid):
        return fonts[fid]["data"]["lineHeight"]

    uses_mode = any(el["type"] == "rgbmode" for s in SIDES for el in norm["screens"][s]["elements"])
    n_images = len(image_syms)
    n_anim_slots = sum(1 for s in SIDES for el in norm["screens"][s]["elements"] if el["type"] == "image" and el["anim"])

    L = [
        "// Auto-generated by Lily58 LCD Studio. Rebuild from the studio -- edits here get overwritten.",
        "#include \"quantum.h\"",
        "#include <stdio.h>",
        "#include <string.h>",
        "#include \"qp.h\"",
        "#include \"common/display_lcd.h\"",
        "#include \"rgb_matrix.h\"",
        "#include \"backlight/backlight.h\"",
        "#include \"eeconfig.h\"",
        "#ifdef VIRTSER_ENABLE",
        "#    include \"virtser.h\"",
        "#endif",
    ]
    for fid in custom_fonts:
        L.append(f'#include "{fonts[fid]["header"]}"')
    for info in sorted(image_syms.values(), key=lambda i: i["index"]):
        L.append(f'#include "{info["header"]}"')
    L += [
        "",
        "#define LCD_W 135",
        "#define LCD_H 240",
        "",
        "typedef struct {",
        "    int16_t x, w;",
        "} span_t;",
        "",
        "static uint8_t acc_h, acc_s;  // accent = current RGB matrix hue/sat at full value",
        "static uint8_t cur_layer;",
    ]
    if custom_fonts:
        L.append(f"static painter_font_handle_t fonts[{len(custom_fonts)}];")
    if n_images:
        L.append(f"static painter_image_handle_t images[{n_images}];")
    if n_anim_slots:
        L += [
            f"static deferred_token anims[{n_anim_slots}];",
            "",
            "static void stop_anims(void) {",
            f"    for (uint8_t i = 0; i < {n_anim_slots}; i++) {{",
            "        if (anims[i] != INVALID_DEFERRED_TOKEN) qp_stop_animation(anims[i]);",
            "        anims[i] = INVALID_DEFERRED_TOKEN;",
            "    }",
            "}",
        ]
    L += [
        "",
        "__attribute__((unused)) static void fill(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t hh, uint8_t ss, uint8_t vv) {",
        "    if (w <= 0 || h <= 0) return;",
        "    qp_rect(surface, x, y, x + w - 1, y + h - 1, hh, ss, vv, true);",
        "}",
        "",
        "// Draw text anchored at ax (align 0=left edge, 1=center, 2=right edge), first erasing what this",
        "// slot drew last time. Always clamped inside the screen: the surface has no bounds checking.",
        "__attribute__((unused)) static void text_at(span_t *sp, int16_t ax, int16_t y, uint8_t align, painter_font_handle_t f, const char *s,",
        "                    uint8_t fh, uint8_t fs, uint8_t fv, uint8_t bh, uint8_t bs, uint8_t bv) {",
        "    if (!f) return;",
        "    if (sp && sp->w > 0) fill(sp->x, y, sp->w, f->line_height, bh, bs, bv);",
        "    if (sp) sp->w = 0;",
        "    int16_t w = (s && *s) ? qp_textwidth(f, s) : 0;",
        "    if (w <= 0 || w > LCD_W) return;",
        "    int16_t x = align == 0 ? ax : align == 1 ? ax - w / 2 : ax - w;",
        "    if (x + w > LCD_W) x = LCD_W - w;",
        "    if (x < 0) x = 0;",
        "    qp_drawtext_recolor(surface, x, y, f, s, fh, fs, fv, bh, bs, bv);",
        "    if (sp) {",
        "        sp->x = x;",
        "        sp->w = w;",
        "    }",
        "}",
    ]
    if uses_mode:
        L += [
            "",
            "const char *rgb_matrix_get_mode_name(uint8_t mode);",
            "",
            "// \"CYCLE_LEFT_RIGHT\" -> \"Cycle\" / \"Left\" / \"Right\" like display_lcd.c: the first (lines-1)",
            "// underscores break lines, the rest become spaces.",
            "static uint8_t mode_lines(char *buf, size_t n, uint8_t lines, const char *out[3]) {",
            "    strncpy(buf, rgb_matrix_get_mode_name(rgb_matrix_get_mode()), n - 1);",
            "    buf[n - 1] = '\\0';",
            "    uint8_t count = 1;",
            "    bool    cap   = true;",
            "    out[0]        = buf;",
            "    for (char *p = buf; *p; p++) {",
            "        if (*p == '_') {",
            "            if (count < lines) {",
            "                *p           = '\\0';",
            "                out[count++] = p + 1;",
            "            } else {",
            "                *p = ' ';",
            "            }",
            "            cap = true;",
            "        } else {",
            "            if (cap && *p >= 'a' && *p <= 'z') *p -= 'a' - 'A';",
            "            if (!cap && *p >= 'A' && *p <= 'Z') *p += 'a' - 'A';",
            "            cap = false;",
            "        }",
            "    }",
            "    return count;",
            "}",
        ]

    acc = norm["accent"]
    acc_h, acc_s = {
        "rgb": ("rgb_matrix_get_hue()", "rgb_matrix_get_sat()"),
        "fixed": (acc["fixed"][0], acc["fixed"][1]),
        "layer": ("acc_tbl[cur_layer][0]", "acc_tbl[cur_layer][1]"),
        "cover": (f"((cover_acc_ok && st.host_ok && st.media) ? cover_h_acc : {acc['fixed'][0]})",
                  f"((cover_acc_ok && st.host_ok && st.media) ? cover_s_acc : {acc['fixed'][1]})"),
    }[acc["mode"]]
    if acc["mode"] == "layer":
        L.append("static const uint8_t acc_tbl[16][2] = {" + ",".join("{%s,%s}" % tuple(r) for r in acc["table"]) + "};  // accent hue/sat per layer")

    font_ids = live_font_list(norm, fonts)
    all_els = [(s, el) for s in SIDES for el in norm["screens"][s]["elements"]]
    n_els = len(all_els)
    lhash = layout_hash(norm)
    live_cfg_size = 512
    ee_els = min(max(1, n_els), LIVE_EE_MAX_ELS)

    # element drawing first: whether keymap hooks are needed depends on what the elements use
    anim_slot, D, conds = 0, [], {}
    el_idx = 0
    for side in SIDES:
        scr = norm["screens"][side]
        bg = "live_bg_h(true), live_bg_s(true), live_bg_v(true)" if side == "left" else "live_bg_h(false), live_bg_s(false), live_bg_v(false)"
        conds[side] = [el["cond"] or "true" for el in scr["elements"]]
        D += ["", f"static void draw_{side}(bool force, const bool *vis) {{", f"    if (force) fill(0, 0, LCD_W, LCD_H, {bg});"]
        for i, el in enumerate(scr["elements"]):
            body, anim_slot = _element_c(el, fonts, F, LH, image_syms, anim_slot, bg)
            guard = bool(el["cond"])
            D.append(f"    // {el['type']} ({el['cid']})")
            D.append(f"    if (!live_cfg.els[{el_idx}].hidden{f' && vis[{i}]' if guard else ''}) {{")
            if any("E->" in ln for ln in body):
                D.append(f"        const live_el_t *E = &live_cfg.els[{el_idx}];")
            D += ["        " + line if line else "" for line in body]
            D.append("    }")
            el_idx += 1
        D.append("}")
    code = "\n".join(D) + "\n".join(c for s in SIDES for c in conds[s])
    uses_peak = "peak_wpm" in code
    if "months[" in code:
        L.append("static const char *const months[] = {" + ", ".join(c_str(m) for m in MONTHS) + "};")
    if "wdays[" in code:
        L.append("static const char *const wdays[] = {" + ", ".join(c_str(d) for d in WDAYS) + "};")
    if "marquee_window(" in code:
        L += MARQUEE_C
    if "line_px(" in code:
        L += LINE_PX_C
    if "polar(" in code:
        L += ["static const int16_t sin1000[360] = {" + ",".join(map(str, SIN_TABLE)) + "};"] + POLAR_C
    if "mix_u8(" in code:
        L.append(MIX_U8_C)
    if uses_peak:
        L.append("static uint8_t peak_wpm;")
    uses_keymap = "keymask[" in code
    uses_legends = "legend_draw(" in code
    if uses_keymap:
        L += ["#define STUDIO_KEYMAP 1", f"#define STUDIO_NKEYS {len(KEYS)}",
              f"static const uint8_t key_rc[STUDIO_NKEYS][2] = {{{','.join('{%d,%d}' % (k[0], k[1]) for k in KEYS)}}};  // matrix row, col of key i"]
    if uses_legends:
        L.append("#define STUDIO_LEGENDS 1")
    if uses_legends or "legend_last(" in code:
        L += [legends.c_tables(), LEGEND_DRAW_C]

    bl = hex_to_hsv(norm["screens"]["left"]["bg"])
    br = hex_to_hsv(norm["screens"]["right"]["bg"])
    el_inits = []
    for _, el in all_els:
        c4 = _pack_hsv4(el.get("color", "#ffffff"))
        oc4 = _pack_hsv4(el.get("offColor", el.get("idleColor", "#505050")))
        fidx = font_ids.index(el["font"]) if el.get("font") in font_ids else 0
        al = ALIGN.get(el.get("align", "center"), 1)
        el_inits.append(
            f"{{{el.get('x', 0)}, {el.get('y', 0)}, {min(255, int(el.get('w', 0)))}, {min(255, int(el.get('h', 0)))}, "
            f"{{{c4[0]},{c4[1]},{c4[2]},{c4[3]}}}, {{{oc4[0]},{oc4[1]},{oc4[2]},{oc4[3]}}}, {fidx}, {al}, 0}}"
        )
    if not el_inits:
        el_inits.append("{0}")

    cover_els = [el for s in SIDES for el in norm["screens"][s]["elements"] if el["type"] == "cover"]
    right_cover = any(el["type"] == "cover" for el in norm["screens"]["right"]["elements"])
    has_cover = bool(cover_els) or norm["accent"]["mode"] == "cover"
    if has_cover:
        ce = cover_els[0] if cover_els else {"w": 16, "h": 16, "scale": 1}
        c_sc = ce["scale"]
        L += [
            "#define STUDIO_COVER_ENABLE 1",
            f"#define STUDIO_COVER_W {max(1, ce['w'] // c_sc)}",
            f"#define STUDIO_COVER_H {max(1, ce['h'] // c_sc)}",
            f"#define STUDIO_COVER_SCALE {c_sc}",
            f"#define STUDIO_COVER_SHARPEN {ce.get('sharpen', 0)}",
            f"#define STUDIO_COVER_FLAGS {int(bool(ce.get('linear'))) | int(bool(ce.get('dither'))) << 1}",
        ]
        if cover_els:
            L.append("#define STUDIO_COVER_DRAW 1")
        if right_cover:
            L.append("#define STUDIO_COVER_SLAVE_PIX 1")
        if norm["accent"]["mode"] == "cover":
            L.append("#define STUDIO_COVER_ACCENT 1")
    L += [
        "#define STUDIO_LIVE_ENABLE 1",
        f"#define STUDIO_HASH 0x{lhash:08X}UL",
        f"#define STUDIO_CONTENT_HASH 0x{content_hash(norm, fonts):08X}UL",
        f"#define STUDIO_N_ELS {n_els}",
        f"#define STUDIO_N_FONTS {len(font_ids)}",
        f"#define STUDIO_EE_HASH 0x{full_hash(norm):08X}UL",
        f"#define STUDIO_LIVE_EE_SIZE {19 + 17 * ee_els}",
        "typedef struct __attribute__((packed)) {",
        "    int16_t x, y;",
        "    uint8_t w, h;",
        "    uint8_t color[4];",
        "    uint8_t off_color[4];",
        "    uint8_t font_idx, align, hidden;",
        "} live_el_t;",
        "typedef struct __attribute__((packed)) {",
        "    uint32_t  magic, hash;",
        "    uint16_t  sleep_mins, dim_secs;",
        "    uint8_t   dim_level;",
        "    uint8_t   bg_l[3], bg_r[3];",
        f"    live_el_t els[{max(1, n_els)}];",
        "} live_cfg_t;",
        "typedef struct __attribute__((packed)) {",
        "    uint16_t off;",
        "    uint8_t  len;",
        "    uint8_t  data[24];",
        "} studio_live_chunk_t;",
        "static const live_cfg_t live_defaults = {",
        "    .magic = 0x4C353831UL, .hash = STUDIO_EE_HASH,",
        f"    .sleep_mins = {norm['sleepMins']}, .dim_secs = {norm['dimSecs']}, .dim_level = {norm['dimLevel']},",
        f"    .bg_l = {{{bl[0]}, {bl[1]}, {bl[2]}}}, .bg_r = {{{br[0]}, {br[1]}, {br[2]}}},",
        "    .els = {" + ", ".join(el_inits) + "}",
        "};",
        "static live_cfg_t live_cfg;",
        "static bool live_force, live_dirty;",
        "#define LIVE_H(c) ((c)[3] ? acc_h : (c)[0])",
        "#define LIVE_S(c) ((c)[3] ? acc_s : (c)[1])",
        "#define LIVE_V(c) ((c)[3] ? 255   : (c)[2])",
        "static inline uint8_t live_bg_h(bool left) { return left ? live_cfg.bg_l[0] : live_cfg.bg_r[0]; }",
        "static inline uint8_t live_bg_s(bool left) { return left ? live_cfg.bg_l[1] : live_cfg.bg_r[1]; }",
        "static inline uint8_t live_bg_v(bool left) { return left ? live_cfg.bg_l[2] : live_cfg.bg_r[2]; }",
        "static painter_font_handle_t studio_fonts[STUDIO_N_FONTS];",
        "static inline painter_font_handle_t live_font(uint8_t idx) { return studio_fonts[idx < STUDIO_N_FONTS ? idx : 0]; }",
        f"#define STUDIO_BUNDLE_LEN {len(bundle_gz)}UL",
    ]
    if bundle_gz:
        L.append("static const uint8_t studio_bundle[STUDIO_BUNDLE_LEN] = {")
        for i in range(0, len(bundle_gz), 24):
            L.append("    " + ",".join(f"0x{b:02x}" for b in bundle_gz[i:i + 24]) + ",")
        L.append("};")
    L += VIA_KEEP_C
    L += STATE_C
    L += [
        "static void live_init(void) {",
        "    live_cfg = live_defaults;",
        "    eeconfig_read_user_datablock(&live_cfg, 0, STUDIO_LIVE_EE_SIZE);",
        "    if (live_cfg.magic != 0x4C353831UL || live_cfg.hash != STUDIO_EE_HASH) {",
        "        live_cfg = live_defaults;",
        "    }",
        "}",
        "static bool live_hid_rx(uint8_t *data, uint8_t len) {",
        "    uint8_t cmd = data[1];",
        "    if (cmd == 0x01) {",
        "        uint32_t h = STUDIO_HASH;",
        "        memcpy(data + 2, &h, 4);",
        "        data[6] = STUDIO_N_ELS;",
        "        data[7] = STUDIO_N_FONTS;",
        "        uint32_t c = STUDIO_CONTENT_HASH;",
        "        memcpy(data + 8, &c, 4);",
        "        data[12] = is_keyboard_left() ? 'L' : 'R';",
        "        uint32_t blen = STUDIO_BUNDLE_LEN;",
        "        memcpy(data + 13, &blen, 4);",
        "        return true;",
        "    }",
        "    if (cmd == 0x02 && len >= 13) {",
        "        live_cfg.sleep_mins = data[2] | (data[3] << 8);",
        "        live_cfg.dim_secs   = data[4] | (data[5] << 8);",
        "        live_cfg.dim_level  = data[6] ? data[6] : 1;",
        "        memcpy(live_cfg.bg_l, data + 7, 3);",
        "        memcpy(live_cfg.bg_r, data + 10, 3);",
        "        live_force = true; live_dirty = true;",
        "        return true;",
        "    }",
        "    if (cmd == 0x03 && len >= 20 && data[2] < STUDIO_N_ELS) {",
        "        live_el_t *el = &live_cfg.els[data[2]];",
        "        memcpy(el, data + 3, sizeof(live_el_t));",
        "        if (el->font_idx >= STUDIO_N_FONTS) el->font_idx = 0;",
        "        if (el->align > 2) el->align = 1;",
        "        live_force = true; live_dirty = true;",
        "        return true;",
        "    }",
        "    if (cmd == 0x04) {",
        "        eeconfig_update_user_datablock(&live_cfg, 0, STUDIO_LIVE_EE_SIZE);",
        "        return true;",
        "    }",
        "    if (cmd == 0x05) {",
        "        live_cfg = live_defaults;",
        "        eeconfig_update_user_datablock(&live_cfg, 0, STUDIO_LIVE_EE_SIZE);",
        "        live_force = true; live_dirty = true;",
        "        return true;",
        "    }",
        "    if (cmd == 0x06 && len >= 6) {",
        "#if STUDIO_BUNDLE_LEN > 0",
        "        uint32_t off;",
        "        memcpy(&off, data + 2, 4);",
        "        uint8_t n = 0;",
        "        if (off < STUDIO_BUNDLE_LEN) {",
        "            uint32_t rem = STUDIO_BUNDLE_LEN - off;",
        "            n = rem > 29 ? 29 : (uint8_t)rem;",
        "            memcpy(data + 3, studio_bundle + off, n);",
        "        }",
        "        data[2] = n;",
        "#else",
        "        data[2] = 0;",
        "#endif",
        "        return true;",
        "    }",
        "    if (cmd == 0x07 && len >= 4) {",
        "        if (data[2] == 0) {",
        "            memcpy(data + 2, &live_cfg.sleep_mins, 2);",
        "            memcpy(data + 4, &live_cfg.dim_secs, 2);",
        "            data[6] = live_cfg.dim_level;",
        "            memcpy(data + 7, live_cfg.bg_l, 3);",
        "            memcpy(data + 10, live_cfg.bg_r, 3);",
        "            data[13] = STUDIO_N_ELS;",
        "            data[14] = memcmp(&live_cfg, &live_defaults, sizeof(live_cfg)) != 0 ? 1 : 0;",
        "            return true;",
        "        }",
        "        if (data[2] == 1 && data[3] < STUDIO_N_ELS) {",
        "            uint8_t idx = data[3];",
        "            data[2] = idx;",
        "            memcpy(data + 3, &live_cfg.els[idx], sizeof(live_el_t));",
        "            return true;",
        "        }",
        "        return false;",
        "    }",
        "    return false;",
        "}",
        "static void studio_live_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {",
        "    const studio_live_chunk_t *c = in;",
        "    if (in_len == sizeof(*c) && c->off + c->len <= sizeof(live_cfg)) {",
        "        memcpy((uint8_t *)&live_cfg + c->off, c->data, c->len);",
        "        if (c->off + c->len >= sizeof(live_cfg)) live_force = true;",
        "    }",
        "}",
        "static void studio_live_send(void) {",
        "    static uint16_t off;",
        "    static uint32_t last_sync;",
        "    if (!live_dirty && timer_elapsed32(last_sync) < 5000) return;",
        "    studio_live_chunk_t c = {.off = off};",
        "    uint16_t rem = sizeof(live_cfg) - off;",
        "    c.len = rem > 24 ? 24 : rem;",
        "    memcpy(c.data, (const uint8_t *)&live_cfg + off, c.len);",
        "    if (transaction_rpc_send(STUDIO_LIVE, sizeof(c), &c)) {",
        "        off += c.len;",
        "        if (off >= sizeof(live_cfg)) { off = 0; live_dirty = false; last_sync = timer_read32(); }",
        "    }",
        "}",
    ]
    L += D

    loads = []
    for fid in custom_fonts:
        loads.append(f"    if (!fonts[{font_index[fid]}]) fonts[{font_index[fid]}] = qp_load_font_mem({fonts[fid]['symbol']});")
    for idx, fid in enumerate(font_ids):
        loads.append(f"    studio_fonts[{idx}] = {F(fid)};")

    boot = norm["boot"]
    if boot["mode"] != "stock":
        L += [
            "",
            "static uint32_t studio_display_cb(uint32_t trigger_time, void *cb_arg) {",
            "    display_task_kb();",
            "    return 100;",
            "}",
            "",
            "bool display_init_user(void) {",
        ]
        L += ["    " + ln for ln in loads]
        bbg = qmk_hsv(boot["bg"])
        L.append(f"    fill(0, 0, LCD_W, LCD_H, {bbg});")
        if boot["mode"] == "text":
            bf = F(boot["font"])
            bh = LH(boot["font"])
            by = max(0, (LCD_H - bh) // 2)
            bfg = qmk_hsv(boot["color"])
            L.append(f"    text_at(NULL, 67, {by}, 1, {bf}, {c_str(boot['text'])}, {bfg}, {bbg});")
        elif boot["mode"] == "image" and boot["el"]:
            bel = boot["el"]
            binfo = image_syms[image_key(bel, bel["slides"][0])]
            k = binfo["index"]
            bx, by = bel["x"], bel["y"]
            L += [
                f"    if (!images[{k}]) images[{k}] = qp_load_image_mem({binfo['symbol']});",
                f"    if (images[{k}]) " + (f"qp_animate(surface, {bx}, {by}, images[{k}]);" if bel["anim"] else f"qp_drawimage(surface, {bx}, {by}, images[{k}]);"),
            ]
        L += [
            "    qp_surface_draw(surface, lcd, 52, 40, false);",
            "    defer_exec(100, studio_display_cb, NULL);",
            "    return false;",
            "}",
        ]

    L += [
        "",
        "bool display_task_user(void) {",
        "    static bool ready = false;",
    ]
    if boot["mode"] == "stock":
        L.append("    // keep the stock splash (drawn by display_init_kb on the USB half) up for its 7s")
        L.append("    if (!ready && is_keyboard_master() && timer_read32() < 7000) return false;")
    elif boot["mode"] in ("text", "image"):
        L.append(f"    if (!ready && timer_read32() < {boot['secs'] * 1000}UL) return false;")
    L += [
        "    // auto-sleep / auto-dim + Vial LCD_TOG / LCD_DIM",
        "    static bool    asleep, dimmed;",
        "    static uint8_t saved_bl;",
        "    uint32_t       idle_ms = last_input_activity_elapsed();",
        "    bool           want_sleep = st.lcd_off || (live_cfg.sleep_mins && ready && idle_ms > (uint32_t)live_cfg.sleep_mins * 60000UL);",
        "    bool           want_dim   = !want_sleep && (st.lcd_dim || (live_cfg.dim_secs && ready && idle_ms > (uint32_t)live_cfg.dim_secs * 1000UL));",
        "    if (want_sleep != asleep) {",
        "        asleep = want_sleep;",
        "        if (asleep) {",
        "            if (!dimmed) saved_bl = get_backlight_level();",
        "            dimmed = false;",
        "            backlight_level_noeeprom(0);",
        "            qp_power(lcd, false);",
        "        } else {",
        "            qp_power(lcd, true);",
        "            backlight_level_noeeprom(saved_bl);",
        "        }",
        "    }",
        "    if (asleep) return false;",
        "    if (want_dim != dimmed) {",
        "        dimmed = want_dim;",
        "        if (dimmed) {",
        "            saved_bl = get_backlight_level();",
        "            uint8_t dl = live_cfg.dim_level < saved_bl ? live_cfg.dim_level : (saved_bl > 1 ? 1 : saved_bl);",
        "            backlight_level_noeeprom(dl);",
        "        } else {",
        "            backlight_level_noeeprom(saved_bl);",
        "        }",
        "    }",
    ]
    L += [
        "    uint8_t layer = get_highest_layer(layer_state);",
        "    if (layer >= 16) layer = 15;",
        "    cur_layer = layer;",
    ]
    if uses_peak:
        L.append("    if (get_current_wpm() > peak_wpm) peak_wpm = get_current_wpm();")
    L += [
        "    bool left = is_keyboard_left();",
        "    // 'Show when' visibility; any change redraws the whole screen",
        f"    bool vis[{max(len(conds['left']), len(conds['right'])) + 1}] = {{0}};",
        f"    static bool vis_prev[{max(len(conds['left']), len(conds['right'])) + 1}];",
        "    if (left) {",
        *[f"        vis[{i}] = {c};" for i, c in enumerate(conds["left"]) if c != "true"],
        "    } else {",
        *[f"        vis[{i}] = {c};" for i, c in enumerate(conds["right"]) if c != "true"],
        "    }",
        f"    uint8_t new_h = {acc_h}, new_s = {acc_s};",
        "    bool force = !ready || live_force || acc_h != new_h || acc_s != new_s || memcmp(vis, vis_prev, sizeof(vis));",
        "    live_force = false;",
        "    memcpy(vis_prev, vis, sizeof(vis));",
        "    if (force) {",
        "        ready = true;",
        *(["        if (ready && (acc_h != new_h || acc_s != new_s)) rgb_matrix_sethsv_noeeprom(new_h, new_s, rgb_matrix_get_val());  // key lighting follows the accent"]
          if norm["accent"]["syncRgb"] else []),
        "        acc_h = new_h;",
        "        acc_s = new_s;",
    ]
    if n_anim_slots:
        L.append("        stop_anims();")
    L += ["    " + ln for ln in loads]
    L += [
        "    }",
        "    if (left) {",
        "        draw_left(force, vis);",
        "    } else {",
        "        draw_right(force, vis);",
        "    }",
        "    qp_surface_draw(surface, lcd, 52, 40, false);",
        "    return false;  // replaces the stock Mechboards UI",
        "}",
    ]
    L.append("")

    cfg = [
        "// --- Lily58 LCD Studio (generated, do not edit) ---",
        f"#define QUANTUM_PAINTER_NUM_FONTS {2 + len(custom_fonts)}",
        f"#define QUANTUM_PAINTER_NUM_IMAGES {max(8, n_images)}",
        f"#define QUANTUM_PAINTER_CONCURRENT_ANIMATIONS {max(4, res['anims'])}",
        f"#define EECONFIG_USER_DATA_SIZE {live_cfg_size}",
        "#define SPLIT_TRANSACTION_IDS_USER STUDIO_SYNC, STUDIO_TEXT, STUDIO_LIVE"
        + (", STUDIO_KEYS" if uses_keymap else "")
        + (", STUDIO_KC" if uses_legends else "")
        + (", STUDIO_COVER" if has_cover else ""),
    ]
    cfg.append(f"#define RPC_M2S_BUFFER_SIZE {128 if right_cover else 48}")  # studio_state_t is 33 bytes
    return "\n".join(L), "\n".join(cfg) + "\n"


def _element_c(el, fonts, F, LH, image_syms, anim_slot, bg):
    t = el["type"]
    B = []
    if t in TEXTLIKE:
        ax, y, al, font = "E->x", "E->y", "E->align", "live_font(E->font_idx)"
        fg = "LIVE_H(E->color), LIVE_S(E->color), LIVE_V(E->color)"

    def marquee_text(src_expr):  # shared by text and ptext
        if el["marquee"]:
            return [
                "{",
                "    static span_t sp;",
                "    static char   last[48];",
                "    char          b[48];",
                f"    const char   *s = {src_expr};",
                f"    uint8_t       cur_al = {al};",
                f"    bool          fits = (cur_al != 0) && (qp_textwidth({font}, s) <= {el['width']});",
                f"    marquee_window(b, sizeof(b), s, {el['width']}, {font}, timer_read32() / {1000 // el['speed']}UL);",
                "    if (force) sp.w = 0;",
                "    if (force || strcmp(b, last)) {",
                "        snprintf(last, sizeof(last), \"%s\", b);",
                f"        int16_t mx = fits ? (cur_al == 1 ? ({ax}) + {el['width'] // 2} : ({ax}) + {el['width']}) : ({ax});",
                f"        text_at(&sp, mx, {y}, fits ? cur_al : 0, {font}, b, {fg}, {bg});",
                "    }",
                "}",
            ]
        return None

    if t == "text":
        B += marquee_text(c_str(el["text"])) if el["marquee"] else [
            f"if (force) text_at(NULL, {ax}, {y}, {al}, {font}, {c_str(el['text'])}, {fg}, {bg});"]
    elif t == "ptext":
        src = f"(st.host_ok && slot_text[{el['slot']}][0] ? slot_text[{el['slot']}] : {c_str(el['placeholder'])})"
        B += marquee_text(src) if el["marquee"] else [
            "{",
            "    static span_t sp;",
            "    static char   last[48];",
            "    char          b[48];",
            f"    snprintf(b, sizeof(b), \"%s\", {src});",
            "    if (force) sp.w = 0;",
            "    if (force || strcmp(b, last)) {",
            "        snprintf(last, sizeof(last), \"%s\", b);",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, b, {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "encoder":
        off = "LIVE_H(E->off_color), LIVE_S(E->off_color), LIVE_V(E->off_color)"
        B += [
            "{",
            "    static span_t   sp;",
            "    static uint8_t  last_seq, shown = 255;",
            "    static uint32_t t;",
            "    static bool     init, seen;",
            "    if (!init) {",
            "        init     = true;",
            "        last_seq = st.enc_seq;",
            "    }",
            "    if (st.enc_seq != last_seq) {",
            "        last_seq = st.enc_seq;",
            "        t        = timer_read32();",
            "        seen     = true;",
            "    }",
            f"    uint8_t want = (seen && timer_elapsed32(t) < {el['hold']}UL) ? st.enc_dir : 0;",
            "    if (force) {",
            "        sp.w  = 0;",
            "        shown = 255;",
            "    }",
            "    if (want != shown) {",
            "        shown = want;",
            f"        const char *label = want == 1 ? {c_str(el['cw'])} : want == 2 ? {c_str(el['ccw'])} : {c_str(el['idle'])};",
            f"        if (want) text_at(&sp, {ax}, {y}, {al}, {font}, label, {fg}, {bg});",
            f"        else text_at(&sp, {ax}, {y}, {al}, {font}, label, {off}, {bg});",
            "    }",
            "}",
        ]
    elif t == "keymap":
        rects = ",".join("{" + ",".join(map(str, r)) + "}" for r in el["rects"])
        idle, hot = qmk_hsv(el["idle"]), qmk_hsv(el["hot"])
        hot_c = hot.split(", ")
        n = len(el["rects"])
        leg = el["legends"]
        B += [
            "{",
            f"    static const uint8_t k[{n}][4] = {{{rects}}};",
            f"    static const uint8_t ki[{n}] = {{{','.join(map(str, el['keys']))}}};  // index into the layout's keys",
            f"    static uint8_t level[{n}];",
            "    static bool    init;",
            "    if (force) init = false;",
            *([f"    static uint16_t shown[{n}];", "    static uint8_t  shown_os;", "    uint8_t         os = legend_os_index();",
               "    bool            os_new = os != shown_os;", "    shown_os = os;",
               f"    bool            sh = {LOCKS['shift']}, nl = {LOCKS['num']};"] if leg else []),
            f"    uint8_t is, iv, hh = {hot_c[0]}, hs = {hot_c[1]}, hv = {hot_c[2]};",
            f"    {{ uint8_t t[3] = {{{idle}}}; is = t[1]; iv = t[2]; }}  // idle hue is unused: the key keeps the pressed colour's hue",
            f"    for (uint8_t i = 0; i < {n}; i++) {{",
            "        bool    down = keymask[ki[i] >> 3] & (1 << (ki[i] & 7));",
            f"        uint8_t lv   = down ? 255 : {'(level[i] > ' + str(el['decay']) + ' ? level[i] - ' + str(el['decay']) + ' : 0)' if el['mode'] == 'heat' else '0'};",
            *([f"        uint16_t kc = legend_state_kc(studio_kc[ki[i]], sh, nl);",
               "        if (!init || lv != level[i] || kc != shown[i] || os_new) {",
               "            shown[i] = kc;"] if leg else ["        if (!init || lv != level[i]) {"]),
            "            level[i] = lv;",
            "            fill(k[i][0], k[i][1], k[i][2], k[i][3], hh, mix_u8(is, hs, lv), mix_u8(iv, hv, lv));",
            *([f"            legend_draw(k[i][0], k[i][1], k[i][2], k[i][3], kc, os, {el['legendSize']}, {qmk_hsv(el['legendColor'])});"] if leg else []),
            "        }",
            "    }",
            "    init = true;",
            "}",
        ]
    elif t == "ring":
        expr, mx = SOURCES[el["source"]]
        mx = mx or str(el["max"])
        col, track = qmk_hsv(el["color"]), qmk_hsv(el["track"])
        px = ",".join(f"{{{x},{y}}}" for x, y in el["pixels"])
        n = len(el["pixels"])
        B += [
            "{",
            f"    static const uint8_t px[{n}][2] = {{{px}}};  // ring pixels ordered by angle",
            "    static uint16_t drawn;",
            f"    int32_t v = (int32_t){expr};",
            f"    if (v > ({mx})) v = ({mx});",
            "    if (v < 0) v = 0;",
            f"    uint16_t want = (uint32_t){n} * (uint32_t)v / (uint32_t)({mx});",
            "    if (force) {",
            f"        for (uint16_t i = 0; i < {n}; i++) qp_setpixel(surface, px[i][0], px[i][1], {track});",
            "        drawn = 0;",
            "    }",
            f"    while (drawn < want) {{ qp_setpixel(surface, px[drawn][0], px[drawn][1], {col}); drawn++; }}",
            f"    while (drawn > want) {{ drawn--; qp_setpixel(surface, px[drawn][0], px[drawn][1], {track}); }}",
            "}",
        ]
    elif t == "cover":
        bdr = qmk_hsv(el["border"])
        B += [
            "{",
            "    static bool    drawn_show;",
            "    static uint8_t drawn_gen;",
            "    bool show = cover_ready && st.host_ok && st.media != 0;",
            "    if (force || drawn_show != show || (show && drawn_gen != cover_gen)) {",
            "        drawn_show = show;",
            "        drawn_gen  = cover_gen;",
            "        if (show && cover_w > 0 && cover_h > 0) {",
            "            uint16_t dw = (uint16_t)cover_w * STUDIO_COVER_SCALE;",
            "            uint16_t dh = (uint16_t)cover_h * STUDIO_COVER_SCALE;",
            "            if (dw > E->w) dw = E->w;",
            "            if (dh > E->h) dh = E->h;",
            f"            if (dw < E->w || dh < E->h) fill(E->x, E->y, E->w, E->h, {bg});",
            "            qp_viewport(surface, E->x, E->y, E->x + dw - 1, E->y + dh - 1);",
            "            for (uint16_t row = 0; row < dh; row++) {",
            "                uint16_t srow = row / STUDIO_COVER_SCALE;",
            "                uint16_t line[135];",
            "                for (uint16_t col = 0; col < dw; col++) line[col] = cover_pal[cover_pix[srow * cover_w + (col / STUDIO_COVER_SCALE)]];",
            "                qp_pixdata(surface, line, dw);",
            "            }",
            "        } else {",
            f"            fill(E->x, E->y, E->w, E->h, {bg});",
            "        }",
            f"        qp_rect(surface, E->x, E->y, E->x + E->w - 1, E->y + E->h - 1, {bdr}, false);",
            "    }",
            "}",
        ]
    elif t == "aclock":
        g = el["geo"]
        face = ",".join(f"{{{x},{y}}}" for x, y in g["face"])
        ticks = ",".join("{" + ",".join(map(str, tk)) + "}" for tk in g["ticks"])
        col, sec, tick = qmk_hsv(el["color"]), qmk_hsv(el["secColor"]), qmk_hsv(el["tickColor"])
        B += [
            "{",
            f"    static const uint8_t face[{len(g['face'])}][2] = {{{face}}};",
            f"    static const uint8_t ticks[12][4] = {{{ticks}}};",
            "    static int16_t hand[3][2];  // where each hand was drawn last time",
            "    static bool    drawn;",
            "    static uint8_t last_h = 255, last_m, last_s;",
            f"    uint8_t h = st.host_ok ? st.hour : 255, m = st.min, s = {'st.sec' if el['seconds'] else '0'};",
            "    if (force) {",
            f"        fill({el['x']}, {el['y']}, {el['d']}, {el['d']}, {bg});",
            f"        for (uint16_t i = 0; i < {len(g['face'])}; i++) qp_setpixel(surface, face[i][0], face[i][1], {tick});",
            "        drawn  = false;",
            "        last_h = 254;",
            "    }",
            "    if (h != last_h || m != last_m || s != last_s) {",
            "        last_h = h; last_m = m; last_s = s;",
            "        if (drawn) for (uint8_t i = 0; i < 3; i++) line_px(" + f"{g['cx']}, {g['cy']}, hand[i][0], hand[i][1], {bg});",
            f"        for (uint8_t i = 0; i < 12; i++) line_px(ticks[i][0], ticks[i][1], ticks[i][2], ticks[i][3], {tick});",
            "        drawn = st.host_ok;",
            "        if (drawn) {",
            "            int16_t ah = (h % 12) * 30 + m / 2, am = m * 6 + s / 10, as = s * 6;",
            f"            polar({g['cx']}, {g['cy']}, {g['hour']}, ah, &hand[0][0], &hand[0][1]);",
            f"            polar({g['cx']}, {g['cy']}, {g['min']}, am, &hand[1][0], &hand[1][1]);",
            f"            polar({g['cx']}, {g['cy']}, {g['sec']}, as, &hand[2][0], &hand[2][1]);",
            f"            line_px({g['cx']}, {g['cy']}, hand[0][0], hand[0][1], {col});",
            f"            line_px({g['cx']}, {g['cy']}, hand[1][0], hand[1][1], {col});",
            *([f"            line_px({g['cx']}, {g['cy']}, hand[2][0], hand[2][1], {sec});"] if el["seconds"] else
              [f"            hand[2][0] = {g['cx']}; hand[2][1] = {g['cy']};"]),
            "        }",
            "    }",
            "}",
        ]
    elif t == "clock":
        fmt, args, placeholder = clock_parts(el["format"], fonts[el["font"]]["data"])
        uptime = el["clockSrc"] == "uptime"
        if uptime:
            args = [a.replace("st.", "u.") for a in args]
        B += [
            "{",
            "    static span_t sp;",
            "    static char   last[96];",
            "    char          b[96];",
            *(["    studio_state_t u = st;",
               "    uint32_t       up = timer_read32() / 1000;",
               "    u.hour = up / 3600 % 100; u.min = up / 60 % 60; u.sec = up % 60; u.day = up / 86400 % 100;"] if uptime else []),
            "    if (" + ("true" if uptime else "st.host_ok") + ") {",
            f"        snprintf(b, sizeof(b), {c_str(fmt)}{''.join(', ' + a for a in args)});",
            "    } else {",
            f"        snprintf(b, sizeof(b), \"%s\", {c_str(placeholder)});  // PC companion not connected",
            "    }",
            "    if (force) sp.w = 0;",
            "    if (force || strcmp(b, last)) {",
            "        strcpy(last, b);",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, b, {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "value" and el["source"] == "lastkey":
        icons = ", ".join(c_str(x) for x in el["iconText"])
        uni = [u for u, _, _ in legends.ICONS.values()]
        words = "".join("1" if c in legends.MOD_ICONS and el["iconText"][c - 0x80] != uni[c - 0x80] else "0"
                        for c in range(0x80, 0x80 + len(uni)))
        size = len(el["pre"].encode()) + len(el["post"].encode()) + 8 * 8 + 1
        B += [
            "{",
            f"    static const char *const icon_txt[] = {{{icons}}};",
            f"    static const char icon_plus[] = {c_str(words)};  // '1': a modifier drawn as a word, joined with '+'",
            "    static span_t   sp;",
            "    static uint16_t last_kc = 0xFFFF;",
            "    static uint8_t  last_mods, last_os;",
            "    uint8_t         os = legend_os_index();",
            "    if (force) sp.w = 0;",
            "    if (force || st.last_kc != last_kc || st.last_mods != last_mods || os != last_os) {",
            "        last_kc = st.last_kc; last_mods = st.last_mods; last_os = os;",
            f"        char    b[{size}];",
            f"        size_t  n = strlcpy(b, {c_str(el['pre'])}, sizeof(b));",
            "        uint8_t cs[8];",
            "        uint8_t cn = st.last_kc ? legend_last(st.last_kc, st.last_mods, os, cs) : 0;",
            "        for (uint8_t i = 0; i < cn && n + 1 < sizeof(b); i++) {",
            "            if (cs[i] < 0x80) { b[n++] = cs[i]; b[n] = 0; continue; }",
            "            n = strlcat(b, icon_txt[cs[i] - 0x80], sizeof(b));",
            "            if (icon_plus[cs[i] - 0x80] == '1' && i + 1 < cn) n = strlcat(b, \"+\", sizeof(b));",
            "        }",
            f"        strlcat(b, {c_str(el['post'])}, sizeof(b));",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, b, {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "value":
        expr, mx = SOURCES[el["source"]]
        mx = mx or str(el["max"])
        pre = el["pre"].replace("%", "%%")
        post = el["post"].replace("%", "%%")
        val = f"(int32_t){expr} * 100 / ({mx})" if el["percent"] else f"(int32_t){expr}"
        size = len(el["pre"].encode()) + len(el["post"].encode()) + 16
        B += [
            "{",
            "    static span_t  sp;",
            "    static int32_t last;",
            f"    int32_t        v = {val};",
            "    if (force) sp.w = 0;",
            "    if (force || v != last) {",
            "        last = v;",
            f"        char b[{size}];",
            f"        snprintf(b, sizeof(b), {c_str(pre + '%ld' + post)}, (long)v);",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, b, {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "layername":
        names = ", ".join(c_str(s) for s in el["names"]) or '""'
        B += [
            "{",
            f"    static const char *const names[] = {{{names}}};",
            "    static span_t sp;",
            "    static uint8_t last;",
            "    if (force) sp.w = 0;",
            "    if (force || cur_layer != last) {",
            "        last = cur_layer;",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, cur_layer < {len(el['names'])} ? names[cur_layer] : \"\", {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "lock" and el["lock"] == "music":
        off = "LIVE_H(E->off_color), LIVE_S(E->off_color), LIVE_V(E->off_color)"
        B += [
            "{",
            "    static span_t  sp;",
            "    static uint8_t last;",
            f"    uint8_t        m = {LOCKS['music']};",
            "    if (force) sp.w = 0;",
            "    if (force || m != last) {",
            "        last = m;",
            "        if (m == 1) {",
            f"            text_at(&sp, {ax}, {y}, {al}, {font}, {c_str(el['label'])}, {fg}, {bg});",
            "        } else if (m == 2) {",
            f"            text_at(&sp, {ax}, {y}, {al}, {font}, {c_str(el['labelPaused'])}, {qmk_hsv(el['pausedColor'])}, {bg});",
            "        } else {",
            f"            text_at(&sp, {ax}, {y}, {al}, {font}, {c_str(el['labelOff'])}, {off}, {bg});",
            "        }",
            "    }",
            "}",
        ]
    elif t == "lock":
        off = "LIVE_H(E->off_color), LIVE_S(E->off_color), LIVE_V(E->off_color)"
        B += [
            "{",
            "    static span_t sp;",
            "    static bool   last;",
            f"    bool          on = !!({LOCKS[el['lock']]});",
            "    if (force) sp.w = 0;",
            "    if (force || on != last) {",
            "        last = on;",
            "        if (on) {",
            f"            text_at(&sp, {ax}, {y}, {al}, {font}, {c_str(el['label'])}, {fg}, {bg});",
            "        } else {",
            f"            text_at(&sp, {ax}, {y}, {al}, {font}, {c_str(el['labelOff'])}, {off}, {bg});",
            "        }",
            "    }",
            "}",
        ]
    elif t == "os":
        nm = el["names"]
        B += [
            "{",
            "    static span_t       sp;",
            "    static os_variant_t last;",
            "    os_variant_t        os = detected_host_os();",
            "    if (force) sp.w = 0;",
            "    if (force || os != last) {",
            "        last = os;",
            f"        const char *s = {c_str(nm['unsure'])};",
            "        switch (os) {",
            f"            case OS_MACOS: s = {c_str(nm['macos'])}; break;",
            f"            case OS_IOS: s = {c_str(nm['ios'])}; break;",
            f"            case OS_WINDOWS: s = {c_str(nm['windows'])}; break;",
            f"            case OS_LINUX: s = {c_str(nm['linux'])}; break;",
            "            default: break;",
            "        }",
            f"        text_at(&sp, {ax}, {y}, {al}, {font}, s, {fg}, {bg});",
            "    }",
            "}",
        ]
    elif t == "rgbmode":
        lines, gap = el["lines"], el["gap"]
        B += [
            "{",
            f"    static span_t  sp[{lines}];",
            "    static uint8_t last;",
            "    uint8_t        mode = rgb_matrix_get_mode();",
            f"    if (force) memset(sp, 0, sizeof(sp));",
            "    if (force || mode != last) {",
            "        last = mode;",
            "        char        buf[48];",
            "        const char *out[3] = {0};",
            f"        uint8_t     n = mode_lines(buf, sizeof(buf), {lines}, out);",
            f"        for (uint8_t i = 0; i < {lines}; i++) {{",
            f"            text_at(&sp[i], {ax}, {y} + i * {gap}, {al}, {font}, i < n ? out[i] : \"\", {fg}, {bg});",
            "        }",
            "    }",
            "}",
        ]
    elif t == "layer":
        lh = LH(el["font"])
        col, tc, atc = qmk_hsv(el["color"]), qmk_hsv(el["textColor"]), qmk_hsv(el["activeTextColor"])
        style = el["style"]
        if el["mode"] == "current":
            x, y, cw, fnt = el["x"], el["y"], el["cellW"], F(el["font"])
            mid = x + cw // 2
            B += [
                "{",
                f"    static const char *const labels[] = {{{', '.join(c_str(s) for s in el['labels'])}}};",
                "    static span_t  sp;",
                "    static uint8_t last;",
                "    if (force) sp.w = 0;",
                "    if (force || cur_layer != last) {",
                "        last = cur_layer;",
                f"        if (sp.w > 0) fill(sp.x, {y}, sp.w, {lh}, {bg});  // labels can be wider than the cell",
                "        sp.w = 0;",
            ]
            if style == "box":
                B += [f"        fill({x}, {y}, {cw}, {lh}, {col});",
                      f"        text_at(&sp, {mid}, {y}, 1, {fnt}, labels[cur_layer], {atc}, {col});"]
            elif style == "glyph":
                B.append(f"        text_at(&sp, {mid}, {y}, 1, {fnt}, labels[cur_layer], {atc}, {col});")
            elif style == "underline":
                B += [f"        text_at(&sp, {mid}, {y}, 1, {fnt}, labels[cur_layer], {col}, {bg});",
                      f"        fill({x}, {y + lh}, {cw}, 2, {col});"]
            else:  # color
                B.append(f"        text_at(&sp, {mid}, {y}, 1, {fnt}, labels[cur_layer], {col}, {bg});")
            B += ["    }", "}"]
            return B, anim_slot
        B += ["{", "    static uint8_t last;", "    if (force || cur_layer != last) {", "        last = cur_layer;"]
        for i, label in enumerate(el["labels"]):
            cx = el["x"] + i * el["step"]
            mid = cx + el["cellW"] // 2
            lbl = c_str(label)
            y = el["y"]
            B.append(f"        if (cur_layer == {i}) {{")
            if style == "box":
                B += [f"            fill({cx}, {y}, {el['cellW']}, {lh}, {col});",
                      f"            text_at(NULL, {mid}, {y}, 1, {F(el['font'])}, {lbl}, {atc}, {col});"]
            elif style == "glyph":
                B.append(f"            text_at(NULL, {mid}, {y}, 1, {F(el['font'])}, {lbl}, {atc}, {col});")
            elif style == "underline":
                B += [f"            text_at(NULL, {mid}, {y}, 1, {F(el['font'])}, {lbl}, {col}, {bg});",
                      f"            fill({cx}, {y + lh}, {el['cellW']}, 2, {col});"]
            else:  # color
                B.append(f"            text_at(NULL, {mid}, {y}, 1, {F(el['font'])}, {lbl}, {col}, {bg});")
            B.append("        } else {")
            if style == "box":
                B.append(f"            fill({cx}, {y}, {el['cellW']}, {lh}, {bg});")
            if style == "underline":
                B.append(f"            fill({cx}, {y + lh}, {el['cellW']}, 2, {bg});")
            B.append(f"            text_at(NULL, {mid}, {y}, 1, {F(el['font'])}, {lbl}, {tc}, {bg});")
            B.append("        }")
        B += ["    }", "}"]
    elif t == "bar":
        expr, mx = SOURCES[el["source"]]
        mx = mx or str(el["max"])
        col = "LIVE_H(E->color), LIVE_S(E->color), LIVE_V(E->color)"
        x, y, w, h = "E->x", "E->y", "E->w", "E->h"
        B += [
            "{",
            "    static int32_t last;",
            f"    int32_t        v = {expr};",
            f"    if (v > ({mx})) v = ({mx});",
            "    if (force || v != last) {",
            "        last = v;",
            f"        fill({x}, {y}, {w}, {h}, {bg});",
        ]
        if el["direction"] == "right":
            B.append(f"        fill({x}, {y}, (int32_t){w} * v / ({mx}), {h}, {col});")
        else:
            B += [f"        int16_t fh = (int32_t){h} * v / ({mx});",
                  f"        fill({x}, {y} + {h} - fh, {w}, fh, {col});"]
        if el["outline"]:
            B.append(f"        qp_rect(surface, {x}, {y}, {x} + {w} - 1, {y} + {h} - 1, {col}, false);")
        B += ["    }", "}"]
    elif t == "graph":
        expr, mx = SOURCES[el["source"]]
        mx = mx or str(el["max"])
        col = "LIVE_H(E->color), LIVE_S(E->color), LIVE_V(E->color)"
        x, y, w, h = "E->x", "E->y", "E->w", "E->h"
        B += [
            "{",
            "    static uint8_t col, tick;",
            "    if (force) {",
            "        col = tick = 0;",
            f"        fill({x}, {y}, {w}, {h}, {bg});",
            "    }",
            f"    if (++tick >= {el['every']}) {{",
            "        tick = 0;",
            f"        int32_t v = {expr};",
            f"        if (v > ({mx})) v = ({mx});",
            f"        int16_t bh = (int32_t){h} * v / ({mx});",
            f"        fill({x} + col, {y}, 1, {h} - bh, {bg});",
            f"        fill({x} + col, {y} + {h} - bh, 1, bh, {col});",
            f"        col = (col + 1) % ({w} ? {w} : 1);",
            "    }",
            "}",
        ]
    elif t == "rect":
        col = "LIVE_H(E->color), LIVE_S(E->color), LIVE_V(E->color)"
        x, y, w, h = "E->x", "E->y", "E->w", "E->h"
        if el["filled"]:
            B.append(f"if (force) fill({x}, {y}, {w}, {h}, {col});")
        else:
            B.append(f"if (force) qp_rect(surface, {x}, {y}, {x} + {w} - 1, {y} + {h} - 1, {col}, false);")
    elif t == "image":
        cx, cy = el["crop"][0], el["crop"][1]  # the asset holds only the visible part
        infos = [image_syms[image_key(el, a)] for a in el["slides"]]
        frames = el["slide_frames"]
        if len(infos) == 1:
            k = infos[0]["index"]
            B += ["if (force) {", f"    if (!images[{k}]) images[{k}] = qp_load_image_mem({infos[0]['symbol']});", f"    if (images[{k}]) {{"]
            if frames[0] > 1:
                B.append(f"        anims[{anim_slot}] = qp_animate(surface, {cx}, {cy}, images[{k}]);")
                anim_slot += 1
            else:
                B.append(f"        qp_drawimage(surface, {cx}, {cy}, images[{k}]);")
            B += ["    }", "}"]
        else:  # slideshow: every slideSecs show the next (or a pseudo-random) slide in the same box
            n = len(infos)
            period = f"(timer_read32() / {el['slideSecs'] * 1000}UL)"
            pick = f"((uint32_t)({period} * 2654435761UL) >> 12) % {n}" if el["shuffle"] else f"{period} % {n}"
            slot = anim_slot
            if el["anim"]:
                anim_slot += 1
            B += ["{", "    static uint8_t cur = 255;", f"    uint8_t want = {pick};", "    if (force) cur = 255;", "    if (want != cur) {", "        cur = want;"]
            if el["anim"]:
                B += [f"        if (anims[{slot}] != INVALID_DEFERRED_TOKEN) qp_stop_animation(anims[{slot}]);", f"        anims[{slot}] = INVALID_DEFERRED_TOKEN;"]
            B.append("        switch (want) {")
            for i, info in enumerate(infos):
                k = info["index"]
                B += [f"            case {i}:", f"                if (!images[{k}]) images[{k}] = qp_load_image_mem({info['symbol']});", f"                if (images[{k}]) {{"]
                B.append(f"                    anims[{slot}] = qp_animate(surface, {cx}, {cy}, images[{k}]);" if frames[i] > 1
                         else f"                    qp_drawimage(surface, {cx}, {cy}, images[{k}]);")
                B += ["                }", "                break;"]
            B += ["            default: break;", "        }", "    }", "}"]
    return B, anim_slot
