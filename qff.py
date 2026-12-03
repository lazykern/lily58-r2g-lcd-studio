"""Decode QMK Quantum Painter fonts (.qff.c arrays) into per-glyph bitmaps.

Lets the studio preview draw text with exactly the pixels the firmware draws.
Format reference: lib/python/qmk/painter_qff.py (writer) and quantum/painter/qff.c (reader).
"""
import re
from pathlib import Path


def _blocks(data: bytes) -> dict:
    """Map type_id -> payload for each block: [type, ~type, len24] + payload."""
    out, pos = {}, 0
    while pos + 5 <= len(data):
        type_id, neg, length = data[pos], data[pos + 1], int.from_bytes(data[pos + 2:pos + 5], "little")
        if neg != (~type_id & 0xFF):
            raise ValueError(f"bad block header at byte {pos}")
        out[type_id] = data[pos + 5:pos + 5 + length]
        pos += 5 + length
    return out


def _unrle(data: bytes, start: int, count: int) -> bytes:
    """QMK RLE: c >= 128 -> copy (c-127) literal bytes; c < 128 -> repeat next byte c times."""
    out, pos = bytearray(), start
    while len(out) < count:
        c = data[pos]
        pos += 1
        if c >= 128:
            out += data[pos:pos + c - 127]
            pos += c - 127
        else:
            out += bytes([data[pos]]) * c
            pos += 1
    return bytes(out[:count])


def parse_c_array(path: Path) -> bytes:
    src = path.read_text()
    body = src[src.index("{", src.index("const uint8_t")) + 1:]
    return bytes(int(h, 16) for h in re.findall(r"0x([0-9A-Fa-f]{2})", body))


def decode_qff(data: bytes) -> dict:
    """Return {"lineHeight", "bpp", "glyphs": {char: {"w", "rows": ["0123..", ...]}}}.

    Row strings hold one digit per pixel: 0 = background ... (2^bpp - 1) = full foreground.
    """
    blocks = _blocks(data)
    desc = blocks[0x00]
    if desc[0:3] != b"QFF":
        raise ValueError("not a QFF font")
    # magic[3] version[1] size[4] ~size[4] line_height[1] has_ascii[1] unicode_count[2] format[1] flags[1] compression[1] transparency[1]
    line_height, has_ascii = desc[12], desc[13]
    unicode_count = int.from_bytes(desc[14:16], "little")
    fmt, compression = desc[16], desc[18]
    bpp = {0x00: 1, 0x01: 2}.get(fmt)
    if bpp is None:
        raise ValueError(f"unsupported font format {fmt:#x} (only mono2/mono4)")
    pixel_data = blocks[0x04]

    entries = []  # (char, packed width/offset)
    if has_ascii:
        table = blocks[0x01]
        entries += [(chr(0x20 + i), int.from_bytes(table[i * 3:i * 3 + 3], "little")) for i in range(95)]
    if unicode_count:
        table = blocks[0x02]
        for i in range(unicode_count):
            cp = int.from_bytes(table[i * 6:i * 6 + 3], "little")
            entries.append((chr(cp), int.from_bytes(table[i * 6 + 3:i * 6 + 6], "little")))

    maxval = (1 << bpp) - 1
    glyphs = {}
    for ch, v in entries:
        w, offset = v & 0x3F, v >> 6
        nbytes = (w * line_height * bpp + 7) // 8
        raw = _unrle(pixel_data, offset, nbytes) if compression == 1 else pixel_data[offset:offset + nbytes]
        px = [(raw[(n * bpp) // 8] >> ((n * bpp) % 8)) & maxval for n in range(w * line_height)]
        glyphs[ch] = {"w": w, "rows": ["".join(str(px[y * w + x]) for x in range(w)) for y in range(line_height)]}
    return {"lineHeight": line_height, "bpp": bpp, "glyphs": glyphs}


def load_qff_c(path: Path) -> dict:
    return decode_qff(parse_c_array(path))


def sanitize(font: dict, s: str) -> str:
    """Drop/replace characters the font cannot draw: qp_drawtext aborts the whole string on a missing glyph."""
    g = font["glyphs"]
    return "".join(c if c in g else ("?" if "?" in g else "") for c in s)


def text_width(font: dict, s: str) -> int:
    return sum(font["glyphs"][c]["w"] for c in sanitize(font, s))
