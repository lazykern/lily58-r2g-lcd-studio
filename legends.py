"""Key legends: QMK keycode -> short label, a 5 px tall pixel font with OS glyphs, and their C/JS forms.

A label is a list of codes: 0x20-0x7E are ASCII, 0x80+ are icons (ICONS order). `full` fits up to 4 codes for big
keys; `tiny` is one code for ~7 px keys. Modifier keys follow the host OS (macOS ⌘⌥⌃⇧, Windows ⊞, Linux ◆).
The firmware (generated C), the editor preview (JS, data from meta()) and label() here must agree; test_legends.py
compares all three over every keycode and OS.
"""

OSES = ("mac", "win", "linux")

# icon: (unicode used when a Quantum Painter font has the glyph, word used when it doesn't, 5-row bitmap)
ICONS = {
    "CMD": ("⌘", "Cmd", ["##.##", "#####", ".#.#.", "#####", "##.##"]),
    "OPT": ("⌥", "Opt", ["##.##", "..#..", "..#..", "...#.", "...##"]),
    "CTRL": ("⌃", "Ctrl", [".....", "..#..", ".#.#.", "#...#", "....."]),
    "SHIFT": ("⇧", "Shift", ["..#..", ".#.#.", "#...#", ".#.#.", ".###."]),
    "ENTER": ("⏎", "Enter", ["....#", "....#", ".#..#", "#####", ".#..."]),
    "BKSP": ("⌫", "Bksp", ["..###", ".####", "#####", ".####", "..###"]),
    "TAB": ("⇥", "Tab", ["....#", "..#.#", "#####", "..#.#", "....#"]),
    "ESC": ("⎋", "Esc", ["###..", "##...", "#.#..", "...#.", "....#"]),
    "LEFT": ("←", "Left", ["..#..", ".#...", "#####", ".#...", "..#.."]),
    "RIGHT": ("→", "Right", ["..#..", "...#.", "#####", "...#.", "..#.."]),
    "UP": ("↑", "Up", ["..#..", ".###.", "#.#.#", "..#..", "..#.."]),
    "DOWN": ("↓", "Down", ["..#..", "..#..", "#.#.#", ".###.", "..#.."]),
    "WIN": ("⊞", "Win", ["##.##", "##.##", ".....", "##.##", "##.##"]),
    "SUPER": ("◆", "Super", ["..#..", ".###.", "#####", ".###.", "..#.."]),
    "CAPS": ("⇪", "Caps", ["..#..", ".#.#.", "#...#", ".###.", "#####"]),
    "DEL": ("⌦", "Del", ["###..", "####.", "#####", "####.", "###.."]),
    "SPACE": ("␣", "Space", [".....", ".....", ".....", "#...#", "#####"]),
    "PLAY": ("▶", "Play", ["#....", "###..", "#####", "###..", "#...."]),
    "NEXT": ("⏭", "Next", ["#...#", "##..#", "###.#", "##..#", "#...#"]),
    "PREV": ("⏮", "Prev", ["#...#", "#..##", "#.###", "#..##", "#...#"]),
    "VOLUP": ("🔊", "Vol+", ["..#....", ".##..#.", "###.###", ".##..#.", "..#...."]),
    "VOLDN": ("🔉", "Vol-", ["..#....", ".##....", "###.###", ".##....", "..#...."]),
    "MUTE": ("🔇", "Mute", ["..#....", ".##.#.#", "###..#.", ".##.#.#", "..#...."]),
    "BRIUP": ("☀", "Bri+", ["#.#.#", ".###.", "#####", ".###.", "#.#.#"]),
    "BRIDN": ("☼", "Bri-", [".....", ".###.", ".#.#.", ".###.", "....."]),
    "LAYER": ("◫", "Layer", ["..#..", ".#.#.", "#.#.#", ".#.#.", "..#.."]),
    "HOME": ("⇱", "Home", ["####.", "#....", "#.#..", "#..#.", "#...#"]),
    "END": ("⇲", "End", ["#...#", ".#..#", "..#.#", "....#", ".####"]),
    "PGUP": ("⇞", "PgUp", ["#####", "..#..", ".###.", "#.#.#", "..#.."]),
    "PGDN": ("⇟", "PgDn", ["..#..", "#.#.#", ".###.", "..#..", "#####"]),
    "STOP": ("■", "Stop", ["....", "####", "####", "####", "####"]),
    "ALTW": ("", "Alt", [".#.", "###", "#.#", "...", "..."]),  # Windows/Linux Alt in a combo (raised A)
    "CTRLW": ("", "Ctrl", [".#.", "#.#", "...", "...", "..."]),  # Windows/Linux Ctrl in a combo (^)
}
ICON_NAMES = list(ICONS)
I = {name: 0x80 + i for i, name in enumerate(ICON_NAMES)}
MOD_ICONS = {I[n] for n in ("CMD", "OPT", "CTRL", "SHIFT", "WIN", "SUPER", "ALTW", "CTRLW")}

ASCII = {
    "A": [".#.", "#.#", "###", "#.#", "#.#"], "B": ["##.", "#.#", "##.", "#.#", "##."], "C": [".##", "#..", "#..", "#..", ".##"],
    "D": ["##.", "#.#", "#.#", "#.#", "##."], "E": ["###", "#..", "##.", "#..", "###"], "F": ["###", "#..", "##.", "#..", "#.."],
    "G": [".##", "#..", "#.#", "#.#", ".##"], "H": ["#.#", "#.#", "###", "#.#", "#.#"], "I": ["###", ".#.", ".#.", ".#.", "###"],
    "J": ["..#", "..#", "..#", "#.#", ".#."], "K": ["#.#", "#.#", "##.", "#.#", "#.#"], "L": ["#..", "#..", "#..", "#..", "###"],
    "M": ["#.#", "###", "###", "#.#", "#.#"], "N": ["##.", "#.#", "#.#", "#.#", "#.#"], "O": ["###", "#.#", "#.#", "#.#", "###"],
    "P": ["##.", "#.#", "##.", "#..", "#.."], "Q": [".#.", "#.#", "#.#", "##.", ".##"], "R": ["##.", "#.#", "##.", "#.#", "#.#"],
    "S": [".##", "#..", ".#.", "..#", "##."], "T": ["###", ".#.", ".#.", ".#.", ".#."], "U": ["#.#", "#.#", "#.#", "#.#", "###"],
    "V": ["#.#", "#.#", "#.#", "#.#", ".#."], "W": ["#.#", "#.#", "###", "###", "#.#"], "X": ["#.#", "#.#", ".#.", "#.#", "#.#"],
    "Y": ["#.#", "#.#", ".#.", ".#.", ".#."], "Z": ["###", "..#", ".#.", "#..", "###"],
    "0": [".#.", "#.#", "#.#", "#.#", ".#."], "1": [".#.", "##.", ".#.", ".#.", "###"], "2": ["##.", "..#", ".#.", "#..", "###"],
    "3": ["##.", "..#", ".#.", "..#", "##."], "4": ["#.#", "#.#", "###", "..#", "..#"], "5": ["###", "#..", "##.", "..#", "##."],
    "6": [".##", "#..", "###", "#.#", "###"], "7": ["###", "..#", ".#.", ".#.", ".#."], "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "##."],
    "-": ["...", "...", "###", "...", "..."], "=": ["...", "###", "...", "###", "..."], "[": ["##", "#.", "#.", "#.", "##"],
    "]": ["##", ".#", ".#", ".#", "##"], "\\": ["#..", "#..", ".#.", "..#", "..#"], ";": ["..", ".#", "..", ".#", "#."],
    "'": ["#", "#", ".", ".", "."], "`": ["#.", ".#", "..", "..", ".."], ",": ["..", "..", "..", ".#", "#."],
    ".": [".", ".", ".", ".", "#"], "/": ["..#", "..#", ".#.", "#..", "#.."], "!": ["#", "#", "#", ".", "#"],
    "@": [".#.", "#.#", "###", "#..", ".##"], "#": ["#.#", "###", "#.#", "###", "#.#"], "$": [".##", "##.", ".#.", ".##", "##."],
    "%": ["#.#", "..#", ".#.", "#..", "#.#"], "^": [".#.", "#.#", "...", "...", "..."], "&": [".#.", "#.#", ".#.", "#.#", ".##"],
    "*": ["...", "#.#", ".#.", "#.#", "..."], "(": [".#", "#.", "#.", "#.", ".#"], ")": ["#.", ".#", ".#", ".#", "#."],
    "_": ["...", "...", "...", "...", "###"], "+": ["...", ".#.", "###", ".#.", "..."], "{": [".##", ".#.", "##.", ".#.", ".##"],
    "}": ["##.", ".#.", ".##", ".#.", "##."], "|": ["#", "#", "#", "#", "#"], ":": [".", "#", ".", "#", "."],
    '"': ["#.#", "#.#", "...", "...", "..."], "<": ["..#", ".#.", "#..", ".#.", "..#"], ">": ["#..", ".#.", "..#", ".#.", "#.."],
    "?": ["##.", "..#", ".#.", "...", ".#."], "~": ["...", ".##", "##.", "...", "..."], " ": ["..", "..", "..", "..", ".."],
}


def glyph(code: int) -> list[str]:
    return ICONS[ICON_NAMES[code - 0x80]][2] if code >= 0x80 else ASCII.get(chr(code), ASCII["?"])


def codes(s: str) -> list[int]:
    """'F12' -> ASCII codes; '{NAME}' -> an icon."""
    out, i = [], 0
    while i < len(s):
        if s[i] == "{":
            j = s.index("}", i)
            out.append(I[s[i + 1:j]])
            i = j + 1
        else:
            out.append(ord(s[i]))
            i += 1
    return out


SHIFTED = dict(zip(range(0x1E, 0x28), "!@#$%^&*()"))
SHIFTED.update({0x2D: "_", 0x2E: "+", 0x2F: "{", 0x30: "}", 0x31: "|", 0x32: "~", 0x33: ":", 0x34: '"', 0x35: "~", 0x36: "<",
                0x37: ">", 0x38: "?", 0x64: "|"})


def _basic() -> dict[int, tuple[str, str]]:
    t = {}
    for i in range(26):
        c = chr(ord("A") + i)
        t[0x04 + i] = (c, c)
    for i, c in enumerate("1234567890"):
        t[0x1E + i] = (c, c)
    t.update({0x28: ("{ENTER}", "{ENTER}"), 0x29: ("ESC", "{ESC}"), 0x2A: ("{BKSP}", "{BKSP}"), 0x2B: ("{TAB}", "{TAB}"),
              0x2C: ("{SPACE}", "{SPACE}"), 0x2D: ("-", "-"), 0x2E: ("=", "="), 0x2F: ("[", "["), 0x30: ("]", "]"),
              0x31: ("\\", "\\"), 0x32: ("#", "#"), 0x33: (";", ";"), 0x34: ("'", "'"), 0x35: ("`", "`"), 0x36: (",", ","),
              0x37: (".", "."), 0x38: ("/", "/"), 0x39: ("{CAPS}", "{CAPS}")})
    for i in range(12):
        t[0x3A + i] = (f"F{i + 1}", "F")
    t.update({0x46: ("PRT", "P"), 0x47: ("SCR", "S"), 0x48: ("PAU", "P"), 0x49: ("INS", "I"), 0x4A: ("{HOME}", "{HOME}"),
              0x4B: ("{PGUP}", "{PGUP}"), 0x4C: ("{DEL}", "{DEL}"), 0x4D: ("{END}", "{END}"), 0x4E: ("{PGDN}", "{PGDN}"),
              0x4F: ("{RIGHT}", "{RIGHT}"), 0x50: ("{LEFT}", "{LEFT}"), 0x51: ("{DOWN}", "{DOWN}"), 0x52: ("{UP}", "{UP}"),
              0x53: ("NUM", "N"), 0x54: ("/", "/"), 0x55: ("*", "*"), 0x56: ("-", "-"), 0x57: ("+", "+"), 0x58: ("{ENTER}", "{ENTER}")})
    for i, c in enumerate("1234567890"):
        t[0x59 + i] = (c, c)
    t.update({0x63: (".", "."), 0x64: ("\\", "\\"), 0x65: ("MENU", "M"), 0x67: ("=", "=")})
    for i in range(12):
        t[0x68 + i] = (f"F{i + 13}", "F")
    t.update({0xA5: ("PWR", "P"), 0xA6: ("SLP", "S"), 0xA7: ("WAKE", "W"), 0xA8: ("{MUTE}", "{MUTE}"), 0xA9: ("{VOLUP}", "{VOLUP}"),
              0xAA: ("{VOLDN}", "{VOLDN}"), 0xAB: ("{NEXT}", "{NEXT}"), 0xAC: ("{PREV}", "{PREV}"), 0xAD: ("{STOP}", "{STOP}"),
              0xAE: ("{PLAY}", "{PLAY}"), 0xAF: ("SEL", "S"), 0xB0: ("EJ", "E"), 0xB1: ("MAIL", "M"), 0xB2: ("CALC", "C"),
              0xB3: ("PC", "P"), 0xB4: ("FIND", "F"), 0xB5: ("WWW", "W"), 0xB6: ("BACK", "{LEFT}"), 0xB7: ("FWD", "{RIGHT}"),
              0xB8: ("{STOP}", "{STOP}"), 0xB9: ("RLD", "R"), 0xBA: ("FAV", "F"), 0xBB: ("FF", "{NEXT}"), 0xBC: ("REW", "{PREV}"),
              0xBD: ("{BRIUP}", "{BRIUP}"), 0xBE: ("{BRIDN}", "{BRIDN}"), 0xBF: ("CTL", "C"), 0xC0: ("AST", "A"),
              0xC1: ("MC", "M"), 0xC2: ("LP", "L")})
    for kc in range(0xCD, 0xE0):
        t[kc] = ("MS", "M")
    return t


BASIC = {k: (codes(f), codes(ti)) for k, (f, ti) in _basic().items()}
# modifier keys 0xE0-0xE7 (LCtl LSft LAlt LGui RCtl RSft RAlt RGui) and Esc, per OS
MODKEYS = {
    "mac": {"ctrl": ("{CTRL}", "{CTRL}"), "shift": ("{SHIFT}", "{SHIFT}"), "alt": ("{OPT}", "{OPT}"), "gui": ("{CMD}", "{CMD}")},
    "win": {"ctrl": ("CTL", "{CTRLW}"), "shift": ("{SHIFT}", "{SHIFT}"), "alt": ("ALT", "{ALTW}"), "gui": ("{WIN}", "{WIN}")},
    "linux": {"ctrl": ("CTL", "{CTRLW}"), "shift": ("{SHIFT}", "{SHIFT}"), "alt": ("ALT", "{ALTW}"), "gui": ("{SUPER}", "{SUPER}")},
}
PREFIX = {  # modifier part of a combo, in macOS order ⌃⌥⇧⌘
    "mac": ("{CTRL}", "{OPT}", "{SHIFT}", "{CMD}"),
    "win": ("{CTRLW}", "{ALTW}", "{SHIFT}", "{WIN}"),
    "linux": ("{CTRLW}", "{ALTW}", "{SHIFT}", "{SUPER}"),
}
OS_TABLE = {}
for os_ in OSES:
    ov = {0x29: (codes("{ESC}" if os_ == "mac" else "ESC"), codes("{ESC}"))}
    for i, m in enumerate(("ctrl", "shift", "alt", "gui")):
        f, ti = MODKEYS[os_][m]
        ov[0xE0 + i] = ov[0xE4 + i] = (codes(f), codes(ti))
    OS_TABLE[os_] = ov
NAMED = {0x7C00: ("BOOT", "B"), 0x7C01: ("RBT", "R"), 0x7C03: ("CLR", "C"), 0x7C73: ("CW", "{CAPS}"), 0x7C79: ("REP", "R"),
         0x7C7A: ("AREP", "R"), 0x7C7B: ("LOCK", "{LAYER}"), 0x7E00: ("LCD", "L"), 0x7E01: ("DIM", "D")}
NAMED = {k: (codes(f), codes(ti)) for k, (f, ti) in NAMED.items()}
LAYER_KEYS = ((0x5200, "TO"), (0x5220, "MO"), (0x5240, "DF"), (0x5260, "TG"), (0x5280, "OS"), (0x52C0, "TT"))


def _num(prefix: str, n: int) -> list[int]:
    return codes((prefix + str(n))[:4])


def mod_prefix(mods4: int, os_: str) -> list[int]:
    """mods4: bit0 ctrl, bit1 shift, bit2 alt, bit3 gui (QMK's 5-bit mod encoding minus the right-hand bit)."""
    order = ((0, 0), (2, 1), (1, 2), (3, 3))  # (QMK bit, PREFIX index): ctrl, alt, shift, gui
    return [codes(PREFIX[os_][p])[0] for bit, p in order if mods4 & (1 << bit)]


def base(kc: int, os_: str) -> tuple[list[int], list[int]]:
    return OS_TABLE[os_].get(kc) or BASIC.get(kc) or ([], [])


def label(kc: int, os_: str) -> tuple[list[int], list[int]]:
    """(full, tiny) code lists for a keycode on a host OS ('mac', 'win', 'linux')."""
    if kc < 0x100:
        return base(kc, os_)
    if kc <= 0x1FFF:  # QK_MODS: mods(5) << 8 | key
        m, b = (kc >> 8) & 0x0F, kc & 0xFF
        if m == 0x02 and b in SHIFTED:
            c = [ord(SHIFTED[b])]
            return c, c
        f, ti = base(b, os_)
        return (mod_prefix(m, os_) + f)[:4], ti
    if kc <= 0x4FFF:  # QK_MOD_TAP / QK_LAYER_TAP: the tap key
        return base(kc & 0xFF, os_)
    if kc <= 0x51FF:  # QK_LAYER_MOD
        return _num("LM", (kc >> 5) & 0x0F), [I["LAYER"]]
    if 0x52A0 <= kc <= 0x52BF:  # QK_ONE_SHOT_MOD
        p = mod_prefix(kc & 0x0F, os_)
        return p[:4], p[:1]
    for start, name in LAYER_KEYS:
        if start <= kc <= start + 0x1F:
            return _num(name, kc & 0x1F), [I["LAYER"]]
    if 0x5700 <= kc <= 0x57FF:
        return _num("TD", kc & 0xFF), codes("T")
    if 0x7700 <= kc <= 0x777F:
        return _num("M", kc & 0x7F), codes("M")
    if 0x7800 <= kc <= 0x78FF:
        return codes("RGB"), codes("*")
    if kc in NAMED:
        return NAMED[kc]
    if 0x7E02 <= kc <= 0x7E3F:
        return _num("KB", kc - 0x7E00), codes("K")
    if 0x7E40 <= kc <= 0x7E7F:
        return _num("U", kc - 0x7E40), codes("U")
    return [], []


# keypad digits with Num Lock off: KP1 End, KP2 Down, KP3 PgDn, KP4 Left, KP5 (nothing), KP6 Right, KP7 Home, KP8 Up,
# KP9 PgUp, KP0 Ins, KP. Del
KP_NAV = (0x4D, 0x51, 0x4E, 0x50, 0x00, 0x4F, 0x4A, 0x52, 0x4B, 0x49, 0x4C)


def state_kc(kc: int, shift: bool, num: bool) -> int:
    """The keycode a key's legend shows given the keyboard state: Shift held turns 1 into !, Num Lock off turns the
    keypad into navigation. Caps Lock changes nothing (letters are already capitals)."""
    if not num and 0x59 <= kc <= 0x63:
        return KP_NAV[kc - 0x59]
    if shift and kc in SHIFTED:
        return 0x0200 | kc
    return kc


def os_of(variant: str) -> str:
    """Quantum Painter host OS name (detected_host_os / the simulator) -> legend OS."""
    return "mac" if variant in ("macos", "ios") else "win" if variant == "windows" else "linux"


def width(cs: list[int]) -> int:
    return sum(len(glyph(c)[0]) + 1 for c in cs) - 1 if cs else 0


def last_key(kc: int, mods8: int, os_: str) -> list[int]:
    """What the 'last key' value shows: held modifiers + the key, e.g. ⌘C, or ! for Shift+1."""
    if 0xE0 <= kc <= 0xE7:
        return label(kc, os_)[0]
    m4 = ((mods8 | (mods8 >> 4)) & 0x0F)
    if m4 == 0x02 and kc < 0x100 and kc in SHIFTED:
        return [ord(SHIFTED[kc])]
    return mod_prefix(m4, os_) + label(kc, os_)[0]


def qp_text(cs: list[int], font_glyphs) -> str:
    """Codes -> a string a Quantum Painter font can draw: the icon's own glyph if the font has it, else its word
    (modifier words joined with '+', e.g. Cmd+C)."""
    out = []
    for i, c in enumerate(cs):
        if c < 0x80:
            out.append(chr(c))
            continue
        uni, word, _ = ICONS[ICON_NAMES[c - 0x80]]
        if uni and uni in font_glyphs:
            out.append(uni)
        else:
            out.append(word + ("+" if c in MOD_ICONS and i + 1 < len(cs) else ""))
    return "".join(out)


# ---- data for the C and JS mirrors ------------------------------------------------------------------------------------

def _pad(cs: list[int], n: int) -> list[int]:
    return (cs + [0] * n)[:n]


def meta() -> dict:
    return {
        "glyphs": {c: glyph(c) for c in [*range(0x20, 0x7F), *range(0x80, 0x80 + len(ICONS))]},
        "icons": [[uni, word] for uni, word, _ in ICONS.values()],
        "modIcons": sorted(MOD_ICONS),
        "basic": {k: v for k, v in BASIC.items()},
        "os": {o: {k: v for k, v in OS_TABLE[o].items()} for o in OSES},
        "prefix": {o: [codes(p)[0] for p in PREFIX[o]] for o in OSES},
        "named": {k: v for k, v in NAMED.items()},
        "shifted": {k: ord(v) for k, v in SHIFTED.items()},
        "layerKeys": [[s, n] for s, n in LAYER_KEYS],
        "layer": I["LAYER"],
        "kpNav": list(KP_NAV),
    }


def _bits(rows: list[str]) -> list[int]:
    return [int(r.replace("#", "1").replace(".", "0")[::-1], 2) for r in rows]


def c_tables() -> str:
    """C data + legend_label(): mirrors label() above."""
    gl = []
    for c in range(0x20, 0x80 + len(ICONS)):
        rows = glyph(c) if (0x20 <= c < 0x7F or c >= 0x80) else ["."] * 5
        gl.append("{%d,{%s}}" % (len(rows[0]), ",".join(map(str, _bits(rows)))))
    full = [_pad(BASIC.get(k, ([], []))[0], 4) for k in range(256)]
    tiny = [(BASIC.get(k, ([], [0]))[1] or [0])[0] for k in range(256)]
    os_rows = []
    for oi, o in enumerate(OSES):
        for k, (f, ti) in sorted(OS_TABLE[o].items()):
            os_rows.append("{%d,%d,{%s},%d}" % (oi, k, ",".join(map(str, _pad(f, 4))), (ti or [0])[0]))
    named = ["{%d,{%s},%d}" % (k, ",".join(map(str, _pad(f, 4))), (ti or [0])[0]) for k, (f, ti) in sorted(NAMED.items())]
    shifted = [SHIFTED.get(k) for k in range(256)]
    return "\n".join([
        "typedef struct { uint8_t w; uint8_t rows[5]; } legend_glyph_t;",
        f"static const legend_glyph_t legend_font[{len(gl)}] = {{{','.join(gl)}}};  // codes 0x20.. (ASCII, then icons from 0x80)",
        f"static const uint8_t legend_full[256][4] = {{{','.join('{' + ','.join(map(str, f)) + '}' for f in full)}}};",
        f"static const uint8_t legend_tiny[256] = {{{','.join(map(str, tiny))}}};",
        "typedef struct { uint8_t os; uint16_t kc; uint8_t full[4]; uint8_t tiny; } legend_os_t;",
        f"static const legend_os_t legend_os[{len(os_rows)}] = {{{','.join(os_rows)}}};",
        "typedef struct { uint16_t kc; uint8_t full[4]; uint8_t tiny; } legend_named_t;",
        f"static const legend_named_t legend_named[{len(named)}] = {{{','.join(named)}}};",
        f"static const uint8_t legend_shifted[256] = {{{','.join(str(ord(c)) if c else '0' for c in shifted)}}};",
        f"static const uint8_t legend_prefix[3][4] = {{{','.join('{' + ','.join(str(codes(p)[0]) for p in PREFIX[o]) + '}' for o in OSES)}}};",
        f"#define LEGEND_LAYER {I['LAYER']}",
        f"static const uint8_t legend_kp_nav[{len(KP_NAV)}] = {{{','.join(map(str, KP_NAV))}}};",
        LEGEND_C,
    ])


LEGEND_C = r"""
static inline const legend_glyph_t *legend_glyph(uint8_t c) {
    uint16_t i = (uint16_t)c - 0x20;
    return &legend_font[(c >= 0x20 && c != 0x7F && i < sizeof(legend_font) / sizeof(legend_font[0])) ? i : '?' - 0x20];
}
static uint8_t legend_os_index(void) {
#ifdef OS_DETECTION_ENABLE
    switch (detected_host_os()) {
        case OS_MACOS:
        case OS_IOS: return 0;
        case OS_WINDOWS: return 1;
        default: return 2;
    }
#else
    return 2;
#endif
}
static uint8_t legend_set(uint8_t *out, const uint8_t *src, uint8_t n) {
    uint8_t k = 0;
    while (k < n && src[k]) { out[k] = src[k]; k++; }
    return k;
}
static uint8_t legend_num(uint8_t *out, char a, char b, uint8_t v) {
    char    buf[8];
    uint8_t n = 0;
    if (a) buf[n++] = a;
    if (b) buf[n++] = b;
    if (v >= 100) buf[n++] = '0' + v / 100;
    if (v >= 10) buf[n++] = '0' + v / 10 % 10;
    buf[n++] = '0' + v % 10;
    if (n > 4) n = 4;
    memcpy(out, buf, n);
    return n;
}
static uint8_t legend_prefix_codes(uint8_t *out, uint8_t m4, uint8_t os) {
    static const uint8_t order[4][2] = {{0, 0}, {2, 1}, {1, 2}, {3, 3}};
    uint8_t n = 0;
    for (uint8_t i = 0; i < 4; i++) if (m4 & (1 << order[i][0])) out[n++] = legend_prefix[os][order[i][1]];
    return n;
}
static uint8_t legend_base(uint8_t kc, uint8_t os, uint8_t *full, uint8_t *tiny) {
    for (uint8_t i = 0; i < sizeof(legend_os) / sizeof(legend_os[0]); i++) {
        if (legend_os[i].os == os && legend_os[i].kc == kc) {
            *tiny = legend_os[i].tiny;
            return legend_set(full, legend_os[i].full, 4);
        }
    }
    *tiny = legend_tiny[kc];
    return legend_set(full, legend_full[kc], 4);
}
// keycode -> up to 4 codes (full) + 1 code (tiny); returns the full length. Mirrors legends.label().
static uint8_t legend_label(uint16_t kc, uint8_t os, uint8_t full[4], uint8_t *tiny) {
    *tiny = 0;
    if (kc < 0x100) return legend_base(kc, os, full, tiny);
    if (kc <= 0x1FFF) {
        uint8_t m = (kc >> 8) & 0x0F, b = kc & 0xFF;
        if (m == 0x02 && legend_shifted[b]) { full[0] = *tiny = legend_shifted[b]; return 1; }
        uint8_t tmp[8], bf[4];
        uint8_t n = legend_prefix_codes(tmp, m, os);
        uint8_t bn = legend_base(b, os, bf, tiny);
        for (uint8_t i = 0; i < bn && n < 8; i++) tmp[n++] = bf[i];
        if (n > 4) n = 4;
        memcpy(full, tmp, n);
        return n;
    }
    if (kc <= 0x4FFF) return legend_base(kc & 0xFF, os, full, tiny);
    if (kc <= 0x51FF) { *tiny = LEGEND_LAYER; return legend_num(full, 'L', 'M', (kc >> 5) & 0x0F); }
    if (kc >= 0x52A0 && kc <= 0x52BF) {
        uint8_t n = legend_prefix_codes(full, kc & 0x0F, os);
        *tiny = n ? full[0] : 0;
        return n;
    }
    static const struct { uint16_t start; char a, b; } layer_keys[] = {{0x5200, 'T', 'O'}, {0x5220, 'M', 'O'}, {0x5240, 'D', 'F'}, {0x5260, 'T', 'G'}, {0x5280, 'O', 'S'}, {0x52C0, 'T', 'T'}};
    for (uint8_t i = 0; i < 6; i++) {
        if (kc >= layer_keys[i].start && kc <= layer_keys[i].start + 0x1F) { *tiny = LEGEND_LAYER; return legend_num(full, layer_keys[i].a, layer_keys[i].b, kc & 0x1F); }
    }
    if (kc >= 0x5700 && kc <= 0x57FF) { *tiny = 'T'; return legend_num(full, 'T', 'D', kc & 0xFF); }
    if (kc >= 0x7700 && kc <= 0x777F) { *tiny = 'M'; return legend_num(full, 'M', 0, kc & 0x7F); }
    if (kc >= 0x7800 && kc <= 0x78FF) { *tiny = '*'; full[0] = 'R'; full[1] = 'G'; full[2] = 'B'; return 3; }
    for (uint8_t i = 0; i < sizeof(legend_named) / sizeof(legend_named[0]); i++) {
        if (legend_named[i].kc == kc) { *tiny = legend_named[i].tiny; return legend_set(full, legend_named[i].full, 4); }
    }
    if (kc >= 0x7E02 && kc <= 0x7E3F) { *tiny = 'K'; return legend_num(full, 'K', 'B', kc - 0x7E00); }
    if (kc >= 0x7E40 && kc <= 0x7E7F) { *tiny = 'U'; return legend_num(full, 'U', 0, kc - 0x7E40); }
    return 0;
}
// mirrors legends.state_kc()
static uint16_t legend_state_kc(uint16_t kc, bool shift, bool num) {
    if (!num && kc >= 0x59 && kc <= 0x63) return legend_kp_nav[kc - 0x59];
    if (shift && kc < 0x100 && legend_shifted[kc]) return 0x0200 | kc;
    return kc;
}
static uint8_t legend_width(const uint8_t *cs, uint8_t n) {
    int16_t w = -1;
    for (uint8_t i = 0; i < n; i++) w += legend_glyph(cs[i])->w + 1;
    return w < 0 ? 0 : w;
}
"""
