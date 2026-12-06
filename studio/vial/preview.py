"""The keyboard's own definition, without the keyboard.

Before anything is plugged in the pane still has to draw something, and drawing an invented
skeleton is worse than drawing nothing: it looks like a keyboard you do not own, with the wrong
number of keys and the wrong keycode catalogue behind it. `vial.json` sits in the keymap folder
and is exactly the file the firmware serves over LZMA, so this module feeds that file to the same
parser the device path uses -- a `FakeKeyboard` with a real definition -- and returns the state
and catalogue it produces. What the preview shows is therefore correct by construction: it is the
same code path as a connected keyboard, minus the hardware.

The keymap itself is empty (KC_NO everywhere), because the compiled defaults live in `keymap.c`
and the editor already reads those for LCD legends; inventing keycodes here would be a lie the
moment you plug the board in.
"""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path

LAYERS = 4  # what the firmware is compiled with (DYNAMIC_KEYMAP_LAYER_COUNT)


def _hash(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(repr(part).encode())
    return h.hexdigest()[:12]


def build(vial_json: Path, *, layers: int = LAYERS) -> dict:
    """`{"state", "catalog", "source"}` for the pane, built from one `vial.json`."""
    from . import catalog, definition
    from .fake import FakeKeyboard
    from .upstream.protocol.keyboard_comm import Keyboard

    text = Path(vial_json).read_bytes()
    doc = json.loads(text)
    rows, cols = int(doc["matrix"]["rows"]), int(doc["matrix"]["cols"])
    fake = FakeKeyboard(rows=rows, cols=cols, encoders=_encoder_count(doc), layers=layers, definition=text)
    kb = Keyboard(fake, usb_send=fake.send)
    kb.reload()
    encoders = kb.encoder_count  # what the definition parser says, not what the labels looked like

    geometry = definition.geometry(kb)
    settings = catalog.settings(kb)
    keycodes = catalog.keycodes(kb)
    lighting = geometry.get("lighting") or doc.get("lighting") or "none"
    empty = [[[0] * cols for _ in range(rows)] for _ in range(kb.layers)]
    encoders_zero = [[[0, 0] for _ in range(encoders)] for _ in range(kb.layers)]

    state = {
        "connected": False,
        "preview": True,
        "half": "-",  # the pane's validator wants a non-empty string; no board is on USB to report one
        "locked": False,
        "protocol": {"via": 9, "vial": 6},
        "uid": "",
        "capabilities": {
            # "would this firmware answer if it were plugged in": the definition says what was compiled
            "keymap": True,
            "macros": True,
            "dynamic": True,
            "settings": bool(settings.get("supported")),
            "lighting": lighting,
            "matrix": True,
            "bootloader": bool(doc.get("vial", {}).get("vibl")),
            "definition": True,
        },
        "layers": kb.layers,
        "rows": rows,
        "cols": cols,
        "encoders": encoders,
        "geometry": geometry,
        "keymap": empty,
        "encoder_map": encoders_zero,
        "layout_options": 0,
        "dirty": [],
        "rejected": [],
        "catalogRev": _hash(text, kb.layers, kb.vial_protocol),
    }
    payload = {**keycodes, "rev": state["catalogRev"], "settings": settings}
    return {"state": state, "catalog": payload, "source": str(vial_json)}


def _encoder_count(doc: dict) -> int:
    """How many knobs the layout declares.

    `vial.json` marks a knob with an "e" in the last label slot and puts "index,direction" in the first,
    so the knob count is the number of distinct indexes -- counting entries instead gives one per
    direction per layout-option variant, which is four times too many.
    """
    indexes = set()
    for row in doc.get("layouts", {}).get("keymap") or []:
        for item in row:
            if not isinstance(item, str):
                continue
            slots = item.split("\n")
            if slots[-1].strip() == "e":
                indexes.add(slots[0].split(",")[0].strip())
    return len(indexes)


def cached(vial_json: Path, *, layers: int = LAYERS) -> dict:
    """`build()` behind an mtime check: the preview is built once per edit of `vial.json`, not per request."""
    path = Path(vial_json)
    stamp = path.stat().st_mtime if path.exists() else 0
    key = (str(path), stamp, layers)
    hit = _CACHE.get("key")
    if hit == key:
        return _CACHE["value"]
    value = build(path, layers=layers)
    _CACHE.update(key=key, value=value)
    return value


_CACHE: dict = {}
