"""The physical keyboard, as JSON the browser can draw, plus the layout-option bitfield.

Vial's `Keyboard` has already fetched and decompressed `vial.json` and run the vendored KLE
parser by the time we are called, so this module only re-shapes that data: it never talks to
the device and never re-parses the JSON. Geometry is in key units (1.0 = one 1u key), the same
units as the KLE layout, so a key at `x=3.5, y=1` is drawn at exactly that offset.

Label slot grammar (Vial's convention; slots are indexes into a parsed `Key.labels`, which
`kle_serial` has already reordered according to the row's alignment flag):

  labels[0]  "<row>,<col>" for a matrix key, "<index>,<direction>" for an encoder
  labels[8]  "<layout index>,<option>" - the key only exists in that layout variant
  labels[4]  "e" marks the key as an encoder
  any other non-empty slot is a display legend ("ESC", "!1", ...)

A layout variant is why the same matrix cell can appear several times in the KLE layout: the
keymap cell is shared, the rectangle (and whether it is drawn at all - decals are not) is not.
`alt` lists the variants a key takes besides the one its `x`/`y`/`w`/`h` describe, and `variants`
carries the geometry of all of them so the UI can re-place a key when an option changes.

Options are packed the way VIA reads them at `0x03`: each option takes `(choices - 1).bit_length()`
bits (1 for a boolean), the first option of `vial.json` ends up in the *highest* bits, and unpacking
therefore walks the option list backwards. VIA stores the choices that way; both directions use
the same rule.
"""
import math

# How many label slots a KLE key carries. kle_serial always produces 12.
SLOTS = 12
# Slot holding "<layout index>,<option>".
LAYOUT_SLOT = 8
# Slot holding "e" for encoders.
ENCODER_SLOT = 4
# Coordinates are rounded to this many decimals; KLE fractions are multiples of 0.05, and
# rotations introduce float noise that would otherwise leak into the JSON.
NDIGITS = 4
# Sort key for "no layout variant": sorts before every real (index, option) pair.
NO_LAYOUT = (-1, -1)


def _round(value):
    return round(float(value), NDIGITS)


def _pair(text):
    """`"3,5"` -> `(3, 5)`; anything else -> None."""
    if not text or "," not in text:
        return None
    try:
        left, right = text.split(",", 1)
        return int(left), int(right)
    except ValueError:
        return None


def _slots(key):
    """Split one KLE key's labels into position, layout variant, encoder marker and legends."""
    labels = list(getattr(key, "labels", None) or [])
    labels += [None] * (SLOTS - len(labels))

    encoder = labels[ENCODER_SLOT] == "e"
    ident = _pair(labels[0])
    layout = _pair(labels[LAYOUT_SLOT])

    legends = []
    for slot, text in enumerate(labels[:SLOTS]):
        if not text or text == "e":
            continue
        if slot == 0 and ident is not None:
            continue
        if slot == LAYOUT_SLOT and layout is not None:
            continue
        legends.append(text)
    return ident, layout, encoder, legends


def _rect(key):
    """Raw KLE rectangle: two boxes (the second one for ISO/stepped keys) and a rotation origin."""
    return {
        "x": _round(getattr(key, "x", 0.0)),
        "y": _round(getattr(key, "y", 0.0)),
        "w": _round(getattr(key, "width", 1.0)),
        "h": _round(getattr(key, "height", 1.0)),
        "x2": _round(getattr(key, "x2", 0.0)),
        "y2": _round(getattr(key, "y2", 0.0)),
        "w2": _round(getattr(key, "width2", getattr(key, "width", 1.0))),
        "h2": _round(getattr(key, "height2", getattr(key, "height", 1.0))),
        "rot": _round(getattr(key, "rotation_angle", 0.0)),
        "rx": _round(getattr(key, "rotation_x", 0.0)),
        "ry": _round(getattr(key, "rotation_y", 0.0)),
    }


def _appearance(key):
    """One KLE key as a dict, or None when it has no matrix cell and is not an encoder."""
    ident, layout, encoder, legends = _slots(key)
    if encoder:
        index, direction = ident if ident is not None else (None, None)
        row = col = None
    else:
        row, col = ident if ident is not None else (None, None)
        index = direction = None
        if row is None:
            # A decal or a graphic with no matrix cell: nothing to edit, nothing to draw.
            return None
    return {
        "row": row,
        "col": col,
        "encoder": index,
        "direction": direction,
        "layout": layout,
        "decal": bool(getattr(key, "decal", False)),
        "legends": legends,
        "rect": _rect(key),
    }


def _corners(rect):
    """The corners of both boxes of one key, rotated the way Vial's widget draws them."""
    points = []
    for x, y, w, h in ((rect["x"], rect["y"], rect["w"], rect["h"]),
                       (rect["x"] + rect["x2"], rect["y"] + rect["y2"], rect["w2"], rect["h2"])):
        box = [(x, y), (x + w, y), (x, y + h), (x + w, y + h)]
        angle = rect["rot"]
        if angle:
            rad = math.radians(angle)
            cos, sin = math.cos(rad), math.sin(rad)
            ox, oy = rect["rx"], rect["ry"]
            box = [(ox + (px - ox) * cos - (py - oy) * sin, oy + (px - ox) * sin + (py - oy) * cos)
                   for px, py in box]
        points.extend(box)
    return points


def _bounds(appearances, decals=False):
    """(left, top, right, bottom) of a group of keys, ignoring decals unless asked for."""
    points = [p for a in appearances if decals or not a["decal"] for p in _corners(a["rect"])]
    if not points:
        return 0.0, 0.0, 0.0, 0.0
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _option_bits(label):
    """Bits one option occupies in the `0x03` bitfield: 1 for a boolean, log2(choices) rounded up."""
    if not isinstance(label, (list, tuple)):
        return 1
    if len(label) < 2:
        return 0
    return (len(label) - 2).bit_length()


def _option_defs(labels):
    """`vial.json` layout labels -> option descriptors, in packing order."""
    options = []
    for index, label in enumerate(labels or []):
        bits = _option_bits(label)
        if isinstance(label, (list, tuple)):
            options.append({
                "index": index, "type": "select", "title": str(label[0]),
                "choices": [str(choice) for choice in label[1:]], "bits": bits,
            })
        else:
            options.append({
                "index": index, "type": "bool", "title": str(label),
                "choices": None, "bits": bits,
            })
        choices = 2 if options[-1]["choices"] is None else len(options[-1]["choices"])
        options[-1]["shifts"] = [[0.0, 0.0] for _ in range(choices)]
    return options


def _shifts(appearances, options):
    """Per option and choice, the offset that moves its variant onto the position of choice 0.

    Vial draws every layout option in the space of its choice 0 and moves the whole group, so the
    keyboard does not jump when a case option changes: the top-left of the visible group is the
    anchor. Reproduced here, so the UI needs one addition per variant instead of a bbox scan.
    """
    for option in options:
        index = option["index"]
        groups = {}
        for appearance in appearances:
            layout = appearance["layout"]
            if layout is not None and layout[0] == index:
                groups.setdefault(layout[1], []).append(appearance)
        if 0 not in groups:
            continue
        anchor = _bounds(groups[0], decals=True)
        for choice, group in groups.items():
            if choice == 0 or choice >= len(option["shifts"]):
                continue
            here = _bounds(group, decals=True)
            option["shifts"][choice] = [_round(anchor[0] - here[0]), _round(anchor[1] - here[1])]


def _sort_key(entry):
    if entry["encoder"] is None:
        return (0, entry["row"], entry["col"], 0, 0)
    return (1, 0, 0, entry["encoder"], entry["direction"] if entry["direction"] is not None else 0)


def _primary(variants, encoder):
    """Which variant supplies the entry's own x/y/w/h.

    Matrix keys: the variant shown by default (common, or choice 0), so a consumer that ignores
    `variants` still draws the keyboard as it looks out of the box. Encoders: the real knob rather
    than the decal placeholder, because a knob only exists while its layout option is on.
    """
    if encoder:
        return min(variants, key=lambda a: (a["decal"], a["layout"] or NO_LAYOUT))
    return min(variants, key=lambda a: (a["layout"] is not None and a["layout"][1] != 0,
                                        a["layout"] is not None, a["decal"],
                                        a["layout"] or NO_LAYOUT))


def _entry(primary, variants):
    ordered = sorted(variants, key=lambda a: (a["layout"] is not None,
                                             a["layout"] or NO_LAYOUT, a["decal"]))
    entry = {
        "row": primary["row"],
        "col": primary["col"],
        "encoder": primary["encoder"],
        "direction": primary["direction"],
        "layout": list(primary["layout"]) if primary["layout"] else None,
        "decal": primary["decal"],
        "labels": primary["legends"],
        "alt": [list(a["layout"]) for a in ordered
                if a["layout"] != primary["layout"] and a["layout"] is not None],
        "variants": [dict(a["rect"],
                          layout=list(a["layout"]) if a["layout"] else None,
                          decal=a["decal"]) for a in ordered],
    }
    if primary["encoder"] is not None:
        entry["index"] = primary["encoder"]
    entry.update(primary["rect"])
    return entry


def geometry(kb):
    """The whole physical keyboard as plain JSON: keys, knobs, extents and layout options."""
    definition = getattr(kb, "definition", None) or {}
    vial = definition.get("vial") or {}

    appearances = []
    seen = set()
    for key in list(getattr(kb, "keys", None) or []) + list(getattr(kb, "encoders", None) or []):
        if id(key) in seen:
            continue
        seen.add(id(key))
        parsed = _appearance(key)
        if parsed is not None:
            appearances.append(parsed)

    options = _option_defs(getattr(kb, "layout_labels", None))
    _shifts(appearances, options)

    groups = {}
    order = []
    for appearance in appearances:
        if appearance["encoder"] is not None:
            group = ("e", appearance["encoder"], appearance["direction"])
        else:
            group = ("m", appearance["row"], appearance["col"])
        if group not in groups:
            groups[group] = []
            order.append(group)
        groups[group].append(appearance)

    keys = []
    encoders = []
    for group in order:
        entry = _entry(_primary(groups[group], encoder=group[0] == "e"), groups[group])
        keys.append(entry)
        if group[0] == "e":
            encoders.append(entry)
    # Matrix cells by row/col, then the knobs by index and direction: one order for the UI to
    # render, independent of the order the layout happens to list them in.
    keys.sort(key=_sort_key)
    encoders.sort(key=_sort_key)

    # What is on screen with every layout option at its default choice.
    drawn = [a for a in appearances if a["layout"] is None or a["layout"][1] == 0]
    left, top, right, bottom = _bounds(drawn)

    return {
        "name": definition.get("name") or None,
        "rows": int(getattr(kb, "rows", 0) or 0),
        "cols": int(getattr(kb, "cols", 0) or 0),
        "lighting": definition.get("lighting") or None,
        "vibl": bool(vial.get("vibl", getattr(kb, "vibl", False))),
        "midi": vial.get("midi", getattr(kb, "midi", None)),
        "encoder_count": len({entry["encoder"] for entry in encoders}),
        # Span of the default selection, measured from the KLE origin so it can be used as a
        # viewBox directly; the keys themselves keep their raw KLE coordinates.
        "width": _round(right - min(0.0, left)),
        "height": _round(bottom - min(0.0, top)),
        "keys": keys,
        "encoders": encoders,
        "options": options,
    }


def pack_options(values, labels):
    """Layout option choices -> the u32 VIA expects at `0x03`.

    The first option in `vial.json` occupies the highest bits, each option
    `(choices - 1).bit_length()` bits wide.
    """
    values = list(values)
    labels = list(labels or [])
    if len(values) != len(labels):
        raise ValueError(f"{len(values)} values for {len(labels)} layout options")
    packed = 0
    for value, label in zip(values, labels):
        bits = _option_bits(label)
        if isinstance(value, bool):
            value = int(value)
        if not isinstance(value, int):
            raise ValueError(f"layout option choice {value!r} is not an integer")
        if value < 0 or value >= (1 << bits):
            raise ValueError(f"layout option choice {value} does not fit in {bits} bits")
        packed = (packed << bits) | value
    return packed


def unpack_options(value, labels):
    """The u32 read from `0x03` -> one choice per layout option.

    Unpacked right to left: choices are stored with the last option in the lowest bits.
    """
    if int(value) < 0:
        raise ValueError(f"layout options {value} is negative")
    labels = list(labels or [])
    choices = [0] * len(labels)
    rest = int(value)
    for position in range(len(labels) - 1, -1, -1):
        bits = _option_bits(labels[position])
        choices[position] = rest & ((1 << bits) - 1)
        rest >>= bits
    return choices
