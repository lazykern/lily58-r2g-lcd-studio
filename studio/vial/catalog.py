"""What the keyboard can be bound to, and what can be configured on it, as JSON.

Two catalogues, both read-only views of data that is either vendored from Vial or reported by
the firmware, so the browser never needs its own idea of the keycode space:

* `keycodes()` - Vial's picker tabs (basic, ISO, layers, quantum, backlight, app/media/mouse,
  MIDI, tap dance, user, macro), each entry carrying the id Vial uses in `.vil` files, the
  numeric code to write to the keymap, a label for the cap, and `hidden`.
* `settings()` - the QMK Settings schema from `upstream/qmk_settings.json` crossed with what this
  firmware reports, so a field the keyboard does not implement is still sent (with
  `supported: false`) instead of vanishing without an explanation.

`hidden` is the UI's "grey this out": Vial computes it from the per-keyboard counts (layers, tap
dances, macros) and from optional firmware features (`caps_word`, `layer_lock`, `repeat_key`,
`persistent_default_layer`), and a keyboard that has no MIDI or no custom keycodes gets an empty
or placeholder-only tab. We keep those entries present but hidden so the tab can say why.

Vial's `Keycode.__init__` replaces non-ASCII labels with the QMK id under Emscripten, because the
web build cannot embed a CJK font. We run in CPython and ship our own fonts, so that branch never
fires here and no label rewriting is done.
"""
import json
import re
from pathlib import Path

from .upstream.keycodes import keycodes as table
from .upstream.keycodes.keycodes import Keycode, recreate_keyboard_keycodes

SCHEMA_PATH = Path(__file__).resolve().parent / "upstream" / "qmk_settings.json"

# Vial's tabs, in Vial's order. The layout-specific alternatives of the Basic/Quantum tabs
# (ANSI-100 vs ANSI-80 key count) only choose which picture sits above the buttons, so we always
# declare the full union - the UI can group by `masked` if it wants to.
GROUPS = (
    ("basic", "Basic",
     lambda: table.KEYCODES_SPECIAL + table.KEYCODES_BASIC + table.KEYCODES_SHIFTED),
    ("iso", "ISO/JIS", lambda: list(table.KEYCODES_ISO)),
    ("layers", "Layers", lambda: list(table.KEYCODES_LAYERS)),
    ("quantum", "Quantum",
     lambda: table.KEYCODES_BOOT + table.KEYCODES_MODIFIERS + table.KEYCODES_QUANTUM),
    ("backlight", "Backlight", lambda: list(table.KEYCODES_BACKLIGHT)),
    ("app-media-mouse", "App, Media and Mouse", lambda: list(table.KEYCODES_MEDIA)),
    ("midi", "MIDI", lambda: list(table.KEYCODES_MIDI)),
    ("tap-dance", "Tap Dance", lambda: list(table.KEYCODES_TAP_DANCE)),
    ("user", "User", lambda: list(table.KEYCODES_USER)),
    ("macro", "Macro", lambda: list(table.KEYCODES_MACRO)),
)

# Field types `qmk_settings.json` uses, mapped to what the UI draws.
FIELD_TYPES = {"boolean": "bool", "integer": "int"}

_schema = None


def _settings_schema():
    global _schema
    if _schema is None:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as handle:
            _schema = json.load(handle)
    return _schema


def _title(keycode):
    """`KC_A - a`, the same "id - what it does" form the UI shows on hover."""
    detail = keycode.tooltip or keycode.printable
    return f"{keycode.qmk_id} - {detail}" if detail else keycode.qmk_id


def _code(keycode):
    try:
        return int(Keycode.deserialize(keycode.qmk_id))
    except (RuntimeError, KeyError, TypeError, ValueError):
        # A keycode the table cannot resolve to a number; the UI only needs the id then.
        return 0


def _entry(keycode, hidden=False):
    return {
        "id": keycode.qmk_id,
        "label": keycode.label or "",
        "title": _title(keycode),
        "code": _code(keycode),
        "masked": bool(keycode.masked),
        "hidden": bool(hidden or keycode.hidden),
    }


def _prepare(kb):
    """Fill in what `Keyboard.reload()` sets and the catalogue depends on, if the caller skipped it."""
    for attribute, default in (("layers", 0), ("vial_protocol", 0), ("midi", None),
                               ("custom_keycodes", None), ("macro_count", 0),
                               ("tap_dance_count", 0), ("supported_features", set())):
        if not hasattr(kb, attribute):
            setattr(kb, attribute, default)


def keycodes(kb):
    """The keycode catalogue for this keyboard: groups, entries and the alias map."""
    _prepare(kb)
    # Rebuilds KEYCODES_LAYERS/MACRO/TAP_DANCE/USER/MIDI from this keyboard's counts and sets
    # `.hidden` from its optional features, exactly as Vial does before showing the picker.
    recreate_keyboard_keycodes(kb)

    has_midi = bool(table.KEYCODES_MIDI)
    has_user = bool(getattr(kb, "custom_keycodes", None))
    groups = []
    for group_id, title, source in GROUPS:
        candidates = source()
        if group_id == "midi" and not has_midi:
            # No MIDI in the firmware: show the catalogue greyed out rather than an empty tab.
            candidates = list(table.KEYCODES_MIDI_BASIC + table.KEYCODES_MIDI_ADVANCED)
        greyed = (group_id == "midi" and not has_midi) or (group_id == "user" and not has_user)

        entries = []
        seen = set()
        for keycode in candidates:
            if keycode.qmk_id in seen:
                continue
            seen.add(keycode.qmk_id)
            entries.append(_entry(keycode, hidden=greyed))
        groups.append({
            "id": group_id,
            "title": title,
            "hidden": all(entry["hidden"] for entry in entries),
            "entries": entries,
        })

    aliases = {}
    for keycode in table.KEYCODES:
        for alias in keycode.alias[1:]:
            aliases.setdefault(alias, keycode.qmk_id)

    return {
        "protocol": int(getattr(kb, "vial_protocol", 0) or 0),
        "groups": groups,
        "aliases": aliases,
    }


def _slug(name):
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", name.lower())).strip("-")


def settings(kb):
    """The QMK Settings schema for this keyboard, with the values the firmware reported."""
    supported = set(getattr(kb, "supported_settings", None) or ())
    values = dict(getattr(kb, "settings", None) or {})

    tabs = []
    for tab in _settings_schema()["tabs"]:
        fields = []
        for field in tab["fields"]:
            kind = FIELD_TYPES.get(field["type"])
            if kind is None:
                # A type this UI cannot draw; skipping beats guessing a widget.
                continue
            qsid = int(field["qsid"])
            raw = int(values.get(qsid, 0) or 0)
            if kind == "bool":
                bit = int(field.get("bit", 0))
                value = bool(raw & (1 << bit))
                low = high = None
            else:
                bit = None
                value = raw
                low, high = int(field["min"]), int(field["max"])
            fields.append({
                "qsid": qsid,
                "title": field["title"],
                "type": kind,
                "min": low,
                "max": high,
                "bit": bit,
                "width": int(field.get("width", 1)),
                "value": value,
                "supported": qsid in supported,
            })
        if not fields:
            continue
        tabs.append({
            "id": _slug(tab["name"]),
            "title": tab["name"],
            "hidden": not any(field["supported"] for field in fields),
            "fields": fields,
        })

    return {
        "supported": any(not tab["hidden"] for tab in tabs),
        "tabs": tabs,
    }
