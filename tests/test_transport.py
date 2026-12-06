"""WS1: the HID transport's own behaviour -- padding, deadline, and busy vs. gone.

    .venv/bin/python tests/test_transport.py

No keyboard is attached and nothing here waits in real time: the device-facing calls are the
companion helpers `studio/server.py::_open_vial` uses, replaced with stand-ins, and `HidLink`
takes its clock as a parameter. What is being proven is that `send` always hands the protocol
layer a full 32-byte reply or raises a `TransportError` the UI can explain, and that a held
device ("busy") is never reported as an unplugged one ("gone").
"""
import errno
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from companion import lily58_lcd_companion as comp
from studio import server
from studio.vial import transport
from studio.vial.transport import HidLink, TransportError, open_link
from studio.vial.upstream import util_base
from studio.vial.upstream.protocol.keyboard_comm import Keyboard


class Patch:
    """Replace an attribute for the duration of a block."""

    def __init__(self, target, name, value):
        self.target, self.name, self.value = target, name, value

    def __enter__(self):
        self.saved = getattr(self.target, self.name)
        setattr(self.target, self.name, self.value)
        return self.value

    def __exit__(self, *exc):
        setattr(self.target, self.name, self.saved)
        return False


class Ticking:
    """A monotonic clock that moves on every read, so a deadline is measured, not slept."""

    def __init__(self, step=0.5):
        self.now = 100.0
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


class Recorder:
    """A stand-in for `comp.exchange`: records frames, answers from a list."""

    def __init__(self, *replies, arg=0):
        self.replies = list(replies)
        self.arg = arg          # `exchange(fd, packet, ...)` puts the packet second
        self.frames = []

    def __call__(self, *args, **kwargs):
        self.frames.append(args[self.arg] if len(args) > self.arg else kwargs.get("data"))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply


REPLY = bytes([0xFE, 0x00]) + b"\x06" * 30
tmp = tempfile.NamedTemporaryFile(delete=False)
tmp.close()

# ------------------------------------------------------------------ padding
recorder = Recorder(REPLY, REPLY)
link = HidLink(recorder, lambda: None, tmp.name)
assert link.send("dev", b"") == REPLY
assert recorder.frames[0] == bytes(32), "an empty packet still leaves as 32 bytes"
assert link.send("dev", b"\xfe\x00") == REPLY
assert recorder.frames[1] == b"\xfe\x00" + bytes(30), "short packets are zero-padded, not rejected"
assert link.send("dev", bytes(range(32))) == REPLY
assert recorder.frames[2] == bytes(range(32)), "a full report is passed through untouched"

try:
    link.send("dev", bytes(33))
    raise AssertionError("an over-long packet must be refused")
except RuntimeError as exc:
    assert str(exc) == "message must be less than 32 bytes", "same complaint as util_base.hid_send"

# it is the callable `util_base.set_transport` and `Keyboard(usb_send=...)` expect
recorder = Recorder(bytes([0x00, 0x09]) + bytes(30))
util_base.set_transport(HidLink(recorder, lambda: None, tmp.name).send)
assert Keyboard("dev").usb_send("dev", b"\x01") == bytes([0x00, 0x09]) + bytes(30)
assert recorder.frames[0] == b"\x01" + bytes(31), "hid_send pads, the link pads nothing twice"

# ------------------------------------------------------------------ retries
recorder = Recorder(None, REPLY)
link = HidLink(recorder, lambda: None, tmp.name, clock=Ticking(), reachable=lambda: True)
assert link.send("dev", b"\xfe\x00", retries=3) == REPLY
assert len(recorder.frames) == 2, "a silent device is retried, not given up on"

recorder = Recorder(None)
link = HidLink(recorder, lambda: None, tmp.name, clock=Ticking(), reachable=lambda: True)
try:
    link.send("dev", b"\xfe\x00", retries=1)
    raise AssertionError("no reply must never be returned as b\"\"")
except TransportError as exc:
    assert exc.reason == "busy" and str(exc).startswith("busy"), (exc.reason, str(exc))
    assert isinstance(exc, OSError), "OSError so existing except-OSError paths still catch it"
    assert len(recorder.frames) == 1

# ------------------------------------------------------------------ deadline
recorder = Recorder(None)
link = HidLink(recorder, lambda: None, tmp.name, deadline=3.0, clock=Ticking(step=1.0),
               reachable=lambda: True)
try:
    link.send("dev", b"\xfe\x00", retries=20)
    raise AssertionError("a dead device must not be polled 20 times")
except TransportError as exc:
    assert exc.reason == "busy"
assert len(recorder.frames) == 3, f"stopped at the deadline after {len(recorder.frames)} attempts"

# ------------------------------------------------------------------ a short or failed read
recorder = Recorder(b"\xfe\x00")
link = HidLink(recorder, lambda: None, tmp.name, reachable=lambda: True)
try:
    link.send("dev", b"\xfe\x00")
    raise AssertionError("a short report is not a reply")
except TransportError as exc:
    assert exc.reason == "busy" and "short report" in str(exc)

# the interface vanished under us: the node is gone, so this is not "busy"
vanished = os.path.join(tempfile.gettempdir(), "lily58-no-such-hidraw")
recorder = Recorder(OSError(errno.ENODEV, "No such device"))
link = HidLink(recorder, lambda: None, vanished, reachable=lambda: False)
try:
    link.send("dev", b"\xfe\x00")
    raise AssertionError("a vanished device must raise")
except TransportError as exc:
    assert exc.reason == "gone", exc.reason

# nobody answers, but the node is still there: Vial.app or the companion holds it
recorder = Recorder(None)
link = HidLink(recorder, lambda: None, tmp.name, clock=Ticking(), reachable=lambda: True)
try:
    link.send("dev", b"\xfe\x00", retries=2)
    raise AssertionError("a held device must raise")
except TransportError as exc:
    assert exc.reason == "busy"

# ------------------------------------------------------------------ open_link over hidraw
opened = []
real_open = os.open  # `transport.os` is this module, so keep the real one to patch around


def fake_open(path, flags):
    opened.append((path, flags))
    return real_open(path, flags)


recorder = Recorder(REPLY, arg=1)
with Patch(transport.sys, "platform", "linux"), \
        Patch(comp, "find_device", lambda vid, pid: tmp.name), \
        Patch(comp, "exchange", recorder), \
        Patch(transport.os, "open", fake_open):
    link = open_link()
    assert link.path == tmp.name
    assert link.timeout == transport.DEFAULT_TIMEOUT
    assert link.send("dev", b"\xfe\x00") == REPLY
    link.close()
    link.close()  # idempotent: closing a link twice must not raise on a dead fd
assert opened == [(tmp.name, os.O_RDWR)], opened
assert len(recorder.frames) == 1

# the interface exists but cannot be opened (EBUSY, or a missing udev rule)
def busy_open(path, flags):
    raise OSError(errno.EBUSY, "Device or resource busy")


with Patch(transport.sys, "platform", "linux"), \
        Patch(comp, "find_device", lambda vid, pid: tmp.name), \
        Patch(transport.os, "open", busy_open):
    try:
        open_link()
        raise AssertionError("a held interface must raise")
    except TransportError as exc:
        assert exc.reason == "busy" and "busy" in str(exc)

# no node at all: distinguish "someone else has it" from "not plugged in"
with Patch(transport.sys, "platform", "linux"), \
        Patch(comp, "find_device", lambda vid, pid: None), \
        Patch(server, "_kb_on_usb", lambda: False):
    try:
        open_link()
        raise AssertionError("nothing to open must raise")
    except TransportError as exc:
        assert exc.reason == "gone", exc.reason

with Patch(transport.sys, "platform", "linux"), \
        Patch(comp, "find_device", lambda vid, pid: None), \
        Patch(server, "_kb_on_usb", lambda: True):
    try:
        open_link()
        raise AssertionError("nothing to open must raise")
    except TransportError as exc:
        assert exc.reason == "busy", "on USB but unreachable means someone else holds it"

# ------------------------------------------------------------------ open_link over IOKit
class MacDevice:
    label = "IOHID(7171:0012:ff60)"

    def __init__(self):
        self.closed = 0

    def exchange(self, data, timeout=0.5):
        self.frames = getattr(self, "frames", []) + [data]
        return REPLY

    def close(self):
        self.closed += 1


device = MacDevice()
with Patch(transport.sys, "platform", "darwin"), Patch(comp, "_open_mac_hid", lambda vid, pid, **kw: device):
    link = open_link()
    assert link.path == device.label, "the macOS path labels the link with the IOKit device"
    assert link.send("dev", b"\xfe\x00") == REPLY and device.frames[0] == b"\xfe\x00" + bytes(30)
    link.close()
assert device.closed == 1

# `_kb_on_usb` is the one enumeration, so present() has to be the same answer
with Patch(server, "_kb_on_usb", lambda: True):
    assert transport.present() is True
with Patch(server, "_kb_on_usb", lambda: False):
    assert transport.present() is False

os.unlink(tmp.name)
print("transport: padding, retries, deadline, busy/gone, hidraw and IOKit open paths")
print("all good")
