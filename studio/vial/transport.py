"""The one callable the vendored Vial protocol layer needs: a 32-byte raw HID exchange.

`HidLink.send` has `util_base.hid_send`'s signature, so a connection is
`util_base.set_transport(link.send)` and every protocol call in `upstream/` works unchanged
over `dev`, an opaque handle this module owns (as in upstream, one device per link).

Nothing here enumerates hardware from scratch: the hidraw node, the macOS IOKit device and
the filtering of unrelated HID traffic are `companion/lily58_lcd_companion.py`'s
`find_device`/`_open_mac_hid`/`exchange`, i.e. exactly what `studio/server.py::_open_vial`
does for the Vial backup/restore flow. What this module adds is the part the protocol layer
needs and the flash flow does not: padding to a full report, a total deadline instead of one
timeout per attempt, and a failure the UI can act on instead of `b""`. A caller must be able
to tell "Vial.app (or the companion) has the keyboard open" from "it was unplugged", so a
dead or unreachable device raises `TransportError` and `send` never returns an empty reply.

The raw HID interface is the only way to VIA/Vial on this board: the CDC serial port reaches
the studio's own framed handler, not `raw_hid_receive`, so `open_serial` is deliberately not
used here (see the comment on `server.py::_open_vial`).

SPDX-License-Identifier: GPL-2.0-or-later
"""

import errno
import os
import sys
import time

MSG_LEN = 32

# One hidraw read is 0.5-1 s on a healthy device; the protocol layer retries up to 20 times,
# which would be half a minute of a browser request when the keyboard is held by Vial.app.
DEFAULT_TIMEOUT = 1.0
DEFAULT_DEADLINE = 3.0

_BUSY = "busy"
_GONE = "gone"

# A failed hidraw open means one of these; anything else is a device that is not answering.
_BUSY_ERRNOS = (errno.EBUSY, errno.EACCES, errno.EPERM, errno.EAGAIN)


class TransportError(OSError):
    """`"busy"` when Vial.app or the companion holds the device; `"gone"` when it unplugged.

    Both are `OSError` so existing `except OSError` paths (the flash flow, the studio's
    probes) keep working, but `reason` is the stable part to branch on.
    """

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail

    def __str__(self):
        return f"{self.reason}: {self.detail}" if self.detail else self.reason


def present() -> bool:
    """Is a keyboard on USB at all, whoever currently holds its raw HID interface?"""

    # Imported late: this module has to stay importable without pulling the web server in.
    from ..server import _kb_on_usb

    return bool(_kb_on_usb())


def _open_raw(vid, pid, timeout):
    """(xfer, close, path) for the raw HID interface, or (None, None, None).

    Same code path as `studio/server.py::_open_vial`, with the USB ids parameterised.
    """

    from companion import lily58_lcd_companion as comp

    if sys.platform == "darwin":
        dev = comp._open_mac_hid(vid, pid, any_reply=True)
        if dev is None:
            return None, None, None
        return (lambda packet: dev.exchange(packet, timeout)), dev.close, dev.label

    path = comp.find_device(vid, pid)
    if not path:
        return None, None, None
    fd = os.open(path, os.O_RDWR)
    return (lambda packet: comp.exchange(fd, packet, timeout, any_reply=True)), lambda: os.close(fd), path


class HidLink:
    """A live raw HID connection; `send` is what `util_base.set_transport` wants."""

    def __init__(self, xfer, close, path, timeout=DEFAULT_TIMEOUT, deadline=DEFAULT_DEADLINE,
                 clock=time.monotonic, reachable=None):
        self._xfer = xfer
        self._close = close
        self._path = path
        self._timeout = timeout
        self._deadline = deadline
        self._clock = clock
        # Whether the device is still on the bus, asked only after an exchange failed.
        self._reachable_fn = reachable

    @property
    def path(self) -> str:
        return self._path

    @property
    def timeout(self) -> float:
        return self._timeout

    def send(self, dev, packet: bytes, retries: int = 1) -> bytes:
        if len(packet) > MSG_LEN:
            raise RuntimeError("message must be less than 32 bytes")

        frame = bytes(packet).ljust(MSG_LEN, b"\x00")
        give_up = self._clock() + self._deadline
        for _ in range(max(1, int(retries))):
            try:
                reply = self._xfer(frame)
            except OSError as exc:
                # The read/write itself failed: a vanished node reports ENODEV/EIO, a held
                # one EBUSY, so ask the bus rather than guess from the errno alone.
                raise self._error(str(exc)) from exc
            if reply:
                if len(reply) < MSG_LEN:
                    raise TransportError(_BUSY, f"short report ({len(reply)} of {MSG_LEN} bytes)")
                return bytes(reply[:MSG_LEN])
            if self._clock() >= give_up:
                break
        raise self._error("no reply")

    def close(self) -> None:
        close, self._close = self._close, None
        if close is not None:
            close()

    def _reachable(self) -> bool:
        if self._reachable_fn is not None:
            return bool(self._reachable_fn())
        if self._path and self._path.startswith("/dev/"):
            return os.path.exists(self._path)
        return present()

    def _error(self, detail) -> TransportError:
        return TransportError(_BUSY if self._reachable() else _GONE, detail)


def open_link(vid: int | None = None, pid: int | None = None) -> HidLink:
    """Open the keyboard's raw HID interface, or raise `TransportError`.

    "busy" means the interface exists but we could not (or could not keep) it open -- Vial.app,
    the companion service or a missing udev rule. "gone" means there is no such device.
    """

    from companion import lily58_lcd_companion as comp

    vid = comp.VID if vid is None else vid
    pid = comp.PID if pid is None else pid

    try:
        xfer, close, path = _open_raw(vid, pid, DEFAULT_TIMEOUT)
    except OSError as exc:
        if exc.errno in _BUSY_ERRNOS:
            raise TransportError(_BUSY, str(exc)) from exc
        raise (TransportError(_BUSY, str(exc)) if present() else TransportError(_GONE, str(exc))) from exc

    if xfer is None:
        if present():
            raise TransportError(_BUSY, f"raw HID interface of {vid:04x}:{pid:04x} is not available")
        raise TransportError(_GONE, f"no keyboard {vid:04x}:{pid:04x} on USB")

    return HidLink(xfer, close, path, DEFAULT_TIMEOUT, DEFAULT_DEADLINE)
