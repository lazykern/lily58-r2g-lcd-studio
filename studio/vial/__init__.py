"""Vial keymap support: protocol layer, device session, definitions, `.vil` files.

`upstream/` holds Vial's own protocol and keycode code (GPL-2.0-or-later, see
`upstream/PROVENANCE.md`). Everything else in this package is ours.
"""
# Vial's keycode table builds itself at import time and calls back into `any_keycode`,
# which imports the table again, so the table has to be imported first or the cycle
# resolves the wrong way round (upstream relies on the same ordering everywhere it
# imports one of the two). Doing it here means no caller has to care.
from .upstream.keycodes import keycodes as _keycodes  # noqa: F401  (import order matters)
