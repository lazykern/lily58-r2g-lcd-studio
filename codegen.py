"""Validate a studio layout and generate the Quantum Painter C code for it.

Every number coming from the browser is clamped here: the QP surface driver does no bounds
checking, so an element drawn past 135x240 would write past the framebuffer.
The browser preview (index.html) mirrors the same rules so what you see is what gets flashed.
"""
import colorsys
import math
import re

import qff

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
}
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
}
LOCK_LABEL = {"caps": "CAP", "num": "NUM", "scroll": "SCR", "capsword": "WORD", "shift": "SFT", "ctrl": "CTL", "alt": "ALT", "gui": "GUI"}
MOD_MASKS = {"shift": "MOD_MASK_SHIFT", "ctrl": "MOD_MASK_CTRL", "alt": "MOD_MASK_ALT", "gui": "MOD_MASK_GUI"}
OS_KEYS = ("macos", "ios", "windows", "linux", "unsure")
OS_DEFAULT = {"macos": "MacOS", "ios": "Apple", "windows": "Windows", "linux": "Linux", "unsure": "Unsure"}
ALIGN = {"left": 0, "center": 1, "right": 2}
TYPES = ("text", "value", "layer", "layername", "lock", "os", "rgbmode", "bar", "graph", "rect", "image", "clock")
TEXTLIKE = ("text", "value", "layername", "lock", "os", "rgbmode", "clock")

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


def qmk_hsv(color: str) -> str:
    """'accent' or '#rrggbb' -> C 'h, s, v' using QMK's HSV888 dialect (same as painter_qff.py)."""
    if color == "accent":
        return "acc_h, acc_s, 255"
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return f"{int(h * 255)}, {int(s * 255)}, {int(v * 255)}"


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

def normalize(layout: dict, fonts: dict, images: dict) -> dict:
    """Return a clean copy of the layout with every value clamped/validated.

    fonts:  id -> {"data": decoded qff dict, ...}
    images: asset id -> {"w": int, "h": int, "frames": int}
    """
    if not isinstance(layout, dict):
        raise LayoutError("layout must be an object")
    out = {
        "format": _choice(layout.get("format"), ("pal256", "pal16", "rgb565"), "pal256"),
        "splash": bool(layout.get("splash", True)),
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

    if t == "text":
        n["text"] = qff.sanitize(font, str(el.get("text", ""))[:MAX_TEXT])
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "value":
        n["source"] = _choice(el.get("source"), SOURCES, "wpm")
        tpl = str(el.get("template", "{}"))[:MAX_TEXT]
        pre, sep, post = tpl.partition("{}")
        if not sep:
            pre, post = tpl, ""
        n["pre"], n["post"] = qff.sanitize(font, pre), qff.sanitize(font, post)
        n["percent"] = bool(el.get("percent"))
        n["max"] = _int(el.get("max"), 1, 1000, 150)
        n["y"] = _int(el.get("y"), 0, LCD_H - lh, 0)
    elif t == "clock":
        n["format"] = str(el.get("format", "HH:mm"))[:MAX_TEXT]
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
    elif t in ("bar", "graph", "rect"):
        n["w"] = _int(el.get("w"), 1, LCD_W, 60)
        n["h"] = _int(el.get("h"), 1, LCD_H, 12)
        n["x"] = _int(el.get("x"), 0, LCD_W - n["w"], 0)
        n["y"] = _int(el.get("y"), 0, LCD_H - n["h"], 0)
        n["color"] = _color(el.get("color"), "accent")
        if t == "bar":
            n["source"] = _choice(el.get("source"), SOURCES, "wpm")
            n["max"] = _int(el.get("max"), 1, 1000, 150)
            n["outline"] = bool(el.get("outline", True))
            n["direction"] = _choice(el.get("direction"), ("right", "up"), "right")
        elif t == "graph":
            n["source"] = _choice(el.get("source"), SOURCES, "wpm")
            n["max"] = _int(el.get("max"), 1, 1000, 150)
            n["every"] = _int(el.get("every"), 1, 50, 1)
        else:
            n["filled"] = bool(el.get("filled", True))
    elif t == "image":
        asset = el.get("asset")
        if asset not in images:
            return None
        info = images[asset]
        n["asset"] = asset
        # transform: flip (in source orientation), then rotate clockwise -- same order as the preview's CSS/canvas
        n["rot"] = _choice(el.get("rot"), (0, 90, 180, 270), 0)
        n["flipH"], n["flipV"], n["smooth"] = bool(el.get("flipH")), bool(el.get("flipV")), bool(el.get("smooth"))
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
    return n


def image_key(el: dict) -> tuple:
    """Everything that changes the converted pixels of an image element."""
    return (el["asset"], el["w"], el["h"], el["x"], el["y"], el["rot"], el["flipH"], el["flipV"], el["smooth"], el["bg"])


def resource_counts(norm: dict) -> dict:
    """Images/animations/fonts the firmware needs, for config.h."""
    images, anims_per_side, fonts = set(), [], set()
    for side in SIDES:
        a = 0
        for el in norm["screens"][side]["elements"]:
            if el["type"] == "image":
                images.add(image_key(el))
                a += el["frames"] > 1
            if "font" in el and not el["font"].startswith("px"):
                fonts.add(el["font"])
        anims_per_side.append(a)
    return {"images": images, "anims": max(anims_per_side), "fonts": fonts}


# ---------------------------------------------------------------------------------------------------------------------
# C generation

HID_ID = 0x5C  # raw HID command id for companion packets (VIA uses 0x01-0x13, Vial 0xFE)

# Keyboard state the screens need but only the USB (master) half knows -- modifiers, Caps Word, key count and the
# PC companion's clock/CPU/RAM -- kept in `st` on the master and copied to the other half over a split RPC.
STATE_C = f"""
#include "transactions.h"
#include "via.h"

typedef struct __attribute__((packed)) {{
    uint32_t keys;
    uint16_t year;
    uint8_t  mods, caps_word, host_ok, cpu, ram, month, day, wday, hour, min, sec;
}} studio_state_t;
static studio_state_t st;
static uint32_t       host_rx, host_sod;  // master: when the last companion packet arrived, its seconds-of-day
static bool           host_seen;

// companion packet: [0x{HID_ID:02X}, 1, flags, year lo, year hi, month, day, wday, hour, min, sec, cpu%, ram%]
void raw_hid_receive_kb(uint8_t *data, uint8_t length) {{
    if (length < 13 || data[0] != 0x{HID_ID:02X} || data[1] != 1) {{
        data[0] = id_unhandled;
        return;
    }}
    st.year  = data[3] | (data[4] << 8);
    st.month = data[5];
    st.day   = data[6];
    st.wday  = data[7];
    host_sod = data[8] * 3600UL + data[9] * 60UL + data[10];
    st.cpu   = data[11];
    st.ram   = data[12];
    host_rx  = timer_read32();
    host_seen = true;
    data[1]  = 0xAC;  // ack: this firmware understands the companion
}}

static void studio_sync_slave(uint8_t in_len, const void *in, uint8_t out_len, void *out) {{
    if (in_len == sizeof(st)) memcpy(&st, in, sizeof(st));
}}

void keyboard_post_init_user(void) {{
    transaction_register_rpc(STUDIO_SYNC, studio_sync_slave);
}}

bool process_record_user(uint16_t keycode, keyrecord_t *record) {{
    if (record->event.pressed) st.keys++;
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
    static studio_state_t sent;
    static uint32_t       last_try, last_ok;
    if (timer_elapsed32(last_try) < 30) return;
    if (memcmp(&sent, &st, sizeof(st)) == 0 && timer_elapsed32(last_ok) < 1000) return;
    last_try = timer_read32();
    if (transaction_rpc_send(STUDIO_SYNC, sizeof(st), &st)) {{
        sent    = st;
        last_ok = last_try;
    }}
}}
""".splitlines()


def generate(norm: dict, fonts: dict, image_syms: dict) -> tuple[str, str]:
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
    n_anim_slots = sum(1 for s in SIDES for el in norm["screens"][s]["elements"] if el["type"] == "image" and el["frames"] > 1)

    L = [
        "// Auto-generated by Lily58 LCD Studio. Rebuild from the studio -- edits here get overwritten.",
        "#include \"quantum.h\"",
        "#include <stdio.h>",
        "#include <string.h>",
        "#include \"qp.h\"",
        "#include \"common/display_lcd.h\"",
        "#include \"rgb_matrix.h\"",
        "#include \"backlight/backlight.h\"",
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

    # element drawing first: whether the synced state / hooks are needed depends on what the elements use
    anim_slot, D, conds = 0, [], {}
    for side in SIDES:
        scr = norm["screens"][side]
        bg = qmk_hsv(scr["bg"])
        conds[side] = [el["cond"] or "true" for el in scr["elements"]]
        D += ["", f"static void draw_{side}(bool force, const bool *vis) {{", f"    if (force) fill(0, 0, LCD_W, LCD_H, {bg});"]
        for i, el in enumerate(scr["elements"]):
            body, anim_slot = _element_c(el, fonts, F, LH, image_syms, anim_slot, bg)
            guard = bool(el["cond"])
            D.append(f"    // {el['type']} ({el['cid']})")
            if guard:
                D.append(f"    if (vis[{i}]) {{")
            D += [("    " if guard else "") + "    " + line if line else "" for line in body]
            if guard:
                D.append("    }")
        D.append("}")
    code = "\n".join(D) + "\n".join(c for s in SIDES for c in conds[s])
    uses_state = "st." in code
    uses_peak = "peak_wpm" in code
    if "months[" in code:
        L.append("static const char *const months[] = {" + ", ".join(c_str(m) for m in MONTHS) + "};")
    if "wdays[" in code:
        L.append("static const char *const wdays[] = {" + ", ".join(c_str(d) for d in WDAYS) + "};")
    if uses_peak:
        L.append("static uint8_t peak_wpm;")
    if uses_state:
        L += STATE_C
    L += D

    loads = []
    for fid in custom_fonts:
        loads.append(f"    if (!fonts[{font_index[fid]}]) fonts[{font_index[fid]}] = qp_load_font_mem({fonts[fid]['symbol']});")
    L += [
        "",
        "bool display_task_user(void) {",
        "    static bool ready = false;",
    ]
    if norm["splash"]:
        L.append("    // keep the stock splash (drawn by display_init_kb on the USB half) up for its 7s")
        L.append("    if (!ready && is_keyboard_master() && timer_read32() < 7000) return false;")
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
        "    bool force = !ready || acc_h != rgb_matrix_get_hue() || acc_s != rgb_matrix_get_sat() || memcmp(vis, vis_prev, sizeof(vis));",
        "    memcpy(vis_prev, vis, sizeof(vis));",
        "    if (force) {",
        "        ready = true;",
        "        acc_h = rgb_matrix_get_hue();",
        "        acc_s = rgb_matrix_get_sat();",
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
    ]
    if uses_state:
        cfg.append("#define SPLIT_TRANSACTION_IDS_USER STUDIO_SYNC")
    return "\n".join(L), "\n".join(cfg) + "\n"


def _element_c(el, fonts, F, LH, image_syms, anim_slot, bg):
    t = el["type"]
    B = []
    if t in TEXTLIKE:
        ax, y, al, font = el["x"], el["y"], ALIGN[el["align"]], F(el["font"])
        fg = qmk_hsv(el["color"])

    if t == "text":
        B.append(f"if (force) text_at(NULL, {ax}, {y}, {al}, {font}, {c_str(el['text'])}, {fg}, {bg});")
    elif t == "clock":
        fmt, args, placeholder = clock_parts(el["format"], fonts[el["font"]]["data"])
        B += [
            "{",
            "    static span_t sp;",
            "    static char   last[96];",
            "    char          b[96];",
            "    if (st.host_ok) {",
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
    elif t == "lock":
        off = qmk_hsv(el["offColor"])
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
        col = qmk_hsv(el["color"])
        x, y, w, h = el["x"], el["y"], el["w"], el["h"]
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
            B.append(f"        qp_rect(surface, {x}, {y}, {x + w - 1}, {y + h - 1}, {col}, false);")
        B += ["    }", "}"]
    elif t == "graph":
        expr, mx = SOURCES[el["source"]]
        mx = mx or str(el["max"])
        col = qmk_hsv(el["color"])
        x, y, w, h = el["x"], el["y"], el["w"], el["h"]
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
            f"        col = (col + 1) % {w};",
            "    }",
            "}",
        ]
    elif t == "rect":
        col = qmk_hsv(el["color"])
        x, y, w, h = el["x"], el["y"], el["w"], el["h"]
        if el["filled"]:
            B.append(f"if (force) fill({x}, {y}, {w}, {h}, {col});")
        else:
            B.append(f"if (force) qp_rect(surface, {x}, {y}, {x + w - 1}, {y + h - 1}, {col}, false);")
    elif t == "image":
        info = image_syms[image_key(el)]
        k = info["index"]
        cx, cy = el["crop"][0], el["crop"][1]  # the asset holds only the visible part
        B += ["if (force) {", f"    if (!images[{k}]) images[{k}] = qp_load_image_mem({info['symbol']});", f"    if (images[{k}]) {{"]
        if el["frames"] > 1:
            B.append(f"        anims[{anim_slot}] = qp_animate(surface, {cx}, {cy}, images[{k}]);")
            anim_slot += 1
        else:
            B.append(f"        qp_drawimage(surface, {cx}, {cy}, images[{k}]);")
        B += ["    }", "}"]
    return B, anim_slot
