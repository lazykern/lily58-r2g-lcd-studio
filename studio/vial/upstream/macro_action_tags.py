"""The `tag_to_action` map from Vial's `macro/macro_action_ui.py`, without the PyQt5 import.

`.vil` files store macro actions as tagged objects (`{"text": ...}`, `{"tap": keycode}`,
`{"delay": ms}`), so restoring a layout needs this map and none of the widgets.
SPDX-License-Identifier: GPL-2.0-or-later
"""
from .macro.macro_action import ActionDelay, ActionDown, ActionTap, ActionText, ActionUp

tag_to_action = {
    "down": ActionDown,
    "up": ActionUp,
    "tap": ActionTap,
    "text": ActionText,
    "delay": ActionDelay,
}
