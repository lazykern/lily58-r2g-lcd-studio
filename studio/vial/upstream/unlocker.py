"""Qt-free stand-in for Vial's `Unlocker`, which is a `QDialog`.

Vial's firmware refuses a few writes (macros, the matrix state, the bootloader jump) until
the user holds the keys it reports. Upstream calls `Unlocker.unlock(keyboard)` from inside
those write paths; we keep the call sites untouched and route the call to a handler the
server sets, so the prompt lives in the browser and the polling loop lives in one place.

SPDX-License-Identifier: GPL-2.0-or-later
"""


class Unlocker:
    handler = None

    @classmethod
    def set_handler(cls, handler) -> None:
        cls.handler = handler

    @classmethod
    def unlock(cls, keyboard, *args, **kwargs) -> bool:
        if cls.handler is None:
            raise RuntimeError("the keyboard is locked and no unlock handler is registered")
        return cls.handler(keyboard)
