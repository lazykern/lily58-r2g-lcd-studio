#!/usr/bin/env python3
"""Lily58 LCD companion: feeds the PC's clock, CPU/RAM/temperature, network, volume, now-playing and your own
command output to the keyboard screens.

Talks to the keyboard's VIA raw HID interface (usage page 0xFF60) through /dev/hidraw*, stdlib only.
The keyboard keeps counting seconds between packets and shows placeholders if packets stop for 5s.

    python3 lily58_lcd_companion.py            # run in the foreground
    python3 lily58_lcd_companion.py --once     # send one packet, print the reply, exit
    python3 lily58_lcd_companion.py --dump     # print what would be sent (no keyboard needed)

Text slots (shown by the studio's "Companion text" element) are configured in
~/.config/lily58-lcd-companion.toml; slot 0 shows the current song when no config exists:

    [[slot]]
    id = 1                                   # 0..3
    cmd = "git -C ~/code branch --show-current"
    every = 30                               # seconds between runs (default 10)

    [[slot]]
    id = 0
    builtin = "media"                        # "artist - title" from playerctl
"""
import argparse
import ctypes
import os
import queue
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

try:
    from companion import imgproc
except ImportError:  # run as a script from the companion folder
    import imgproc

HID_ID = 0x5C          # must match codegen.HID_ID
VID, PID = 0x7171, 0x0012  # Mechboards Lily58 Pro R2G (keyboard.json usb.vid / usb.pid)
REPORT = 32
N_SLOTS = 4            # codegen.N_SLOTS
SLOT_CHARS = 28
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lily58-lcd-companion.toml"
DEFAULT_SLOTS = [{"id": 0, "builtin": "media", "every": 2}]


# --------------------------------------------------------------------------------------------------------------------
# discovery + HID

def _open_mac_hid(vid: int, pid: int, any_reply: bool = False):
    """Open the raw HID interface (usage page 0xFF60) on macOS via IOKit, stdlib ctypes only."""
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")

    c_void_p, c_int, c_uint32, c_long, c_double = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_long, ctypes.c_double
    kCFAllocatorDefault = None
    kCFStringEncodingUTF8 = 0x08000100
    kCFNumberSInt32Type = 3
    kIOReturnSuccess = 0
    kIOHIDReportTypeOutput = 1

    cf.CFStringCreateWithCString.restype = c_void_p
    cf.CFStringCreateWithCString.argtypes = [c_void_p, ctypes.c_char_p, c_uint32]
    cf.CFNumberCreate.restype = c_void_p
    cf.CFNumberCreate.argtypes = [c_void_p, c_int, c_void_p]
    cf.CFDictionaryCreate.restype = c_void_p
    cf.CFDictionaryCreate.argtypes = [c_void_p, ctypes.POINTER(c_void_p), ctypes.POINTER(c_void_p), c_long, c_void_p, c_void_p]
    cf.CFSetGetCount.restype = c_long
    cf.CFSetGetCount.argtypes = [c_void_p]
    cf.CFSetGetValues.argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
    cf.CFRelease.argtypes = [c_void_p]
    cf.CFRunLoopGetCurrent.restype = c_void_p
    cf.CFRunLoopRunInMode.restype = c_int
    cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, ctypes.c_bool]
    cf.CFRunLoopStop.argtypes = [c_void_p]

    iokit.IOHIDManagerCreate.restype = c_void_p
    iokit.IOHIDManagerCreate.argtypes = [c_void_p, c_uint32]
    iokit.IOHIDManagerSetDeviceMatching.argtypes = [c_void_p, c_void_p]
    iokit.IOHIDManagerOpen.restype = c_int
    iokit.IOHIDManagerOpen.argtypes = [c_void_p, c_uint32]
    iokit.IOHIDManagerCopyDevices.restype = c_void_p
    iokit.IOHIDManagerCopyDevices.argtypes = [c_void_p]
    iokit.IOHIDManagerClose.restype = c_int
    iokit.IOHIDManagerClose.argtypes = [c_void_p, c_uint32]
    iokit.IOHIDDeviceOpen.restype = c_int
    iokit.IOHIDDeviceOpen.argtypes = [c_void_p, c_uint32]
    iokit.IOHIDDeviceClose.restype = c_int
    iokit.IOHIDDeviceClose.argtypes = [c_void_p, c_uint32]
    iokit.IOHIDDeviceSetReport.restype = c_int
    iokit.IOHIDDeviceSetReport.argtypes = [c_void_p, c_int, c_long, ctypes.c_char_p, c_long]
    iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]
    iokit.IOHIDDeviceUnscheduleFromRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]

    REPORT_CB = ctypes.CFUNCTYPE(None, c_void_p, c_int, c_void_p, c_int, c_uint32, ctypes.POINTER(ctypes.c_ubyte), c_long)
    iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [c_void_p, ctypes.c_char_p, c_long, REPORT_CB, c_void_p]

    def cfstr(s: str):
        return cf.CFStringCreateWithCString(kCFAllocatorDefault, s.encode(), kCFStringEncodingUTF8)

    def cfnum(v: int):
        val = c_int(v)
        return cf.CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, ctypes.byref(val))

    mgr = iokit.IOHIDManagerCreate(kCFAllocatorDefault, 0)
    keys = (c_void_p * 3)(cfstr("VendorID"), cfstr("ProductID"), cfstr("PrimaryUsagePage"))
    vals = (c_void_p * 3)(cfnum(vid), cfnum(pid), cfnum(0xFF60))
    match = cf.CFDictionaryCreate(kCFAllocatorDefault, keys, vals, 3, None, None)
    iokit.IOHIDManagerSetDeviceMatching(mgr, match)
    for k, v in zip(keys, vals):
        cf.CFRelease(k)
        cf.CFRelease(v)
    cf.CFRelease(match)
    if iokit.IOHIDManagerOpen(mgr, 0) != kIOReturnSuccess:
        cf.CFRelease(mgr)
        return None
    dev_set = iokit.IOHIDManagerCopyDevices(mgr)
    if not dev_set or cf.CFSetGetCount(dev_set) == 0:
        if dev_set:
            cf.CFRelease(dev_set)
        iokit.IOHIDManagerClose(mgr, 0)
        cf.CFRelease(mgr)
        return None
    n = cf.CFSetGetCount(dev_set)
    arr = (c_void_p * n)()
    cf.CFSetGetValues(dev_set, arr)
    device = arr[0]
    if iokit.IOHIDDeviceOpen(device, 0) != kIOReturnSuccess:
        cf.CFRelease(dev_set)
        iokit.IOHIDManagerClose(mgr, 0)
        cf.CFRelease(mgr)
        return None

    run_loop = cf.CFRunLoopGetCurrent()
    mode = cfstr("kCFRunLoopDefaultMode")
    in_buf = ctypes.create_string_buffer(64)
    replies: list[bytes] = []

    def on_report(_ctx, _res, _sender, _rtype, _rid, report_ptr, report_len):
        data = bytes(report_ptr[:report_len])
        if any_reply or data[:1] in (bytes([HID_ID]), b"\xfc", b"\xfd", b"\xff"):
            replies.append(data)
            cf.CFRunLoopStop(run_loop)

    cb = REPORT_CB(on_report)
    iokit.IOHIDDeviceRegisterInputReportCallback(device, in_buf, 64, cb, None)
    iokit.IOHIDDeviceScheduleWithRunLoop(device, run_loop, mode)

    class MacHID:
        def __init__(self):
            self.label = f"IOHID({vid:04x}:{pid:04x}:ff60)"
            self._cb = cb  # keep alive
            self._in_buf = in_buf
            self._mgr = mgr
            self._dev_set = dev_set

        def exchange(self, data: bytes, timeout: float = 0.5) -> bytes | None:
            replies.clear()
            buf = ctypes.create_string_buffer(data, len(data))
            rc = iokit.IOHIDDeviceSetReport(device, kIOHIDReportTypeOutput, 0, buf, len(data))
            if rc != kIOReturnSuccess:
                raise OSError(f"IOHIDDeviceSetReport failed: {rc}")
            deadline = time.monotonic() + timeout
            while not replies and (left := deadline - time.monotonic()) > 0:
                cf.CFRunLoopRunInMode(mode, min(left, 0.05), True)
            return next((reply for reply in replies if any_reply or reply[:1] in (data[:1], b"\xff")), None)

        def close(self):
            iokit.IOHIDDeviceUnscheduleFromRunLoop(device, run_loop, mode)
            iokit.IOHIDDeviceClose(device, 0)
            cf.CFRelease(mode)
            cf.CFRelease(dev_set)
            iokit.IOHIDManagerClose(mgr, 0)
            cf.CFRelease(mgr)

    return MacHID()


def find_serial(vid: int = VID, pid: int = PID) -> str | None:
    if sys.platform == "darwin":
        r = subprocess.run(["ioreg", "-r", "-c", "IOUSBHostDevice", "-l", "-w", "0"], capture_output=True, text=True)
        cur_vid = cur_pid = None
        for line in r.stdout.splitlines():
            if "<class IOUSBHostDevice" in line:
                cur_vid = cur_pid = None
            elif m := re.search(r'"idVendor"\s*=\s*(\d+)', line):
                cur_vid = int(m.group(1))
            elif m := re.search(r'"idProduct"\s*=\s*(\d+)', line):
                cur_pid = int(m.group(1))
            elif '"IOCalloutDevice"' in line and cur_vid == vid and cur_pid == pid:
                return line.split('"')[-2]
        return None
    for p in sorted(Path("/sys/class/tty").glob("ttyACM*")):
        uev = p / "device/../uevent"
        if uev.exists() and f"{vid:x}/{pid:x}" in uev.read_text(errors="replace").lower():
            return f"/dev/{p.name}"
    return None


_SERIAL_HINT = False


def open_serial(vid: int = VID, pid: int = PID):
    port = find_serial(vid, pid)
    if not port:
        return None
    import termios
    import tty
    try:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except PermissionError:
        global _SERIAL_HINT
        if not _SERIAL_HINT:
            _SERIAL_HINT = True
            print(f"no permission for {port}, using raw HID instead (packaging/install.sh --udev grants access)", file=sys.stderr)
        return None
    except OSError:
        return None
    try:
        tty.setraw(fd)
        attrs = termios.tcgetattr(fd)
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIOFLUSH)
    except OSError:
        os.close(fd)
        return None

    class SerialDev:
        def __init__(self, d: int, p: str):
            self.fd = d
            self.label = f"Serial({p})"

        def exchange(self, data: bytes, timeout: float = 0.5) -> bytes | None:
            termios.tcflush(self.fd, termios.TCIFLUSH)
            frame = (b"\xA5\x5A" + data).ljust(64, b"\x00")
            sent = 0
            while sent < len(frame):
                _, w, _ = select.select([], [self.fd], [], timeout)
                if not w:
                    return None
                sent += os.write(self.fd, frame[sent:])
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while len(buf) < 32:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                r, _, _ = select.select([self.fd], [], [], rem)
                if not r:
                    break
                chunk = os.read(self.fd, 32 - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            return bytes(buf) if len(buf) == 32 else None

        def close(self):
            try:
                os.close(self.fd)
            except OSError:
                pass

    return SerialDev(fd, port)


def find_device(vid: int = VID, pid: int = PID) -> str | None:
    """The hidraw node of the raw HID interface (report descriptor starts with usage page 0xFF60)."""
    want = f"{vid:08X}:{pid:08X}"
    for d in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        try:
            uevent = (d / "device/uevent").read_text()
            desc = (d / "device/report_descriptor").read_bytes()
        except OSError:
            continue
        if want in uevent.upper() and desc[:3] == b"\x06\x60\xff":
            return f"/dev/{d.name}"
    return None


def exchange(fd: int, data: bytes, timeout: float = 0.5, any_reply: bool = False) -> bytes | None:
    os.write(fd, b"\0" + data)  # leading 0 = report id (raw HID uses unnumbered reports)
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        r, _, _ = select.select([fd], [], [], left)
        if not r:
            break
        reply = os.read(fd, 64)
        if any_reply or reply[:1] in (data[:1], b"\xff"):  # ignore unrelated VIA traffic
            return reply
    return None


# --------------------------------------------------------------------------------------------------------------------
# packets (layouts documented in codegen.STATE_C; test_companion.py feeds them to the compiled firmware parser)

def stats_packet(t: time.struct_time, s: "Stats") -> bytes:
    b = bytearray(REPORT)
    b[0], b[1], b[2] = HID_ID, 1, 1
    b[3:5] = struct.pack("<H", t.tm_year)
    b[5], b[6], b[7], b[8], b[9], b[10] = t.tm_mon, t.tm_mday, t.tm_wday, t.tm_hour, t.tm_min, t.tm_sec
    b[11], b[12], b[13], b[14], b[15], b[16], b[17] = s.cpu, s.ram, s.temp, s.vol, int(s.mic_muted), s.media, s.media_pos
    b[18:20] = struct.pack("<H", min(s.net_down, 0xFFFF))
    b[20:22] = struct.pack("<H", min(s.net_up, 0xFFFF))
    return bytes(b)


_MAC_LATIN = None


def _to_latin(text: str) -> str:
    if text.isascii():
        return text
    if sys.platform == "darwin":
        global _MAC_LATIN
        try:
            if _MAC_LATIN is None:
                cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
                cf.CFStringCreateMutableCopy.restype = ctypes.c_void_p
                cf.CFStringCreateMutableCopy.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
                cf.CFStringCreateWithCString.restype = ctypes.c_void_p
                cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
                cf.CFStringTransform.restype = ctypes.c_bool
                cf.CFStringTransform.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
                cf.CFStringGetCString.restype = ctypes.c_bool
                cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
                cf.CFRelease.argtypes = [ctypes.c_void_p]
                t_ref = cf.CFStringCreateWithCString(None, b"Any-Latin; Latin-ASCII", 0x08000100)
                _MAC_LATIN = (cf, t_ref)
            cf, t_ref = _MAC_LATIN
            src = cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)
            if src:
                m = cf.CFStringCreateMutableCopy(None, 0, src)
                if m:
                    cf.CFStringTransform(m, None, t_ref, False)
                    buf = ctypes.create_string_buffer(len(text.encode()) * 4 + 16)
                    ok = cf.CFStringGetCString(m, buf, len(buf), 0x08000100)
                    cf.CFRelease(m)
                    cf.CFRelease(src)
                    if ok:
                        return buf.value.decode("utf-8", errors="ignore")
                else:
                    cf.CFRelease(src)
        except OSError:
            pass
    return "".join(_latin_char(c) for c in text)


_LATIN_EXTRA = {"Ø": "O", "ø": "o", "Æ": "AE", "æ": "ae", "Œ": "OE", "œ": "oe", "ß": "ss", "Đ": "D", "đ": "d", "Ł": "L", "ł": "l",
                "Þ": "TH", "þ": "th", "Ð": "D", "ð": "d", "ı": "i"}
try:
    from unidecode import unidecode as _unidecode  # optional: kana, hangul, thai, kanji (pinyin), cyrillic, greek...
except ImportError:
    _unidecode = None


def _latin_char(c: str) -> str:
    """Latin-ish spelling of one letter (symbols, spaces and ASCII are left for _ascii_char)."""
    import unicodedata
    if c.isascii() or c in _SYMBOLS or not unicodedata.category(c).startswith("L"):
        return c
    if c in _LATIN_EXTRA:
        return _LATIN_EXTRA[c]
    if _unidecode:
        out = _unidecode(c)
        if out and out != "[?]":
            return out
    out = unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode()
    return out or c  # unknown letters stay and become "?" in _ascii_char


_SYMBOLS = {
    **dict.fromkeys("・･·•‧∙⋅", " "),
    **dict.fromkeys("ー－‒", "-"),
    **dict.fromkeys("〜～∼", "~"),
    **dict.fromkeys("【〔［〖〘", "["), **dict.fromkeys("】〕］〗〙", "]"),
    **dict.fromkeys("〈《", "<"), **dict.fromkeys("〉》", ">"),
    **dict.fromkeys("★☆✩✪✦✧", "*"),
    "↑": "^", "↓": "v", "⇒": "=>", "⇐": "<=", "♯": "#", "♭": "b", "‼": "!!", "⁉": "!?", "⁈": "?!",
    "™": "TM", "℃": "C", "℉": "F", "№": "No.", "€": "EUR", "£": "GBP", "¥": "JPY", "￥": "JPY", "₩": "KRW", "฿": "THB",
}
_DROP = {"Cc", "Cf", "Cn", "Co", "Cs", "Mn", "Me", "Sk", "So"}


def _ascii_char(c: str) -> str:
    if 0x20 <= ord(c) < 0x7F:
        return c
    if c in _SYMBOLS:
        return _SYMBOLS[c]
    import unicodedata
    if c.isspace():
        return " "
    return "" if c == "°" or unicodedata.category(c) in _DROP else "?"


def ascii_text(text: str) -> bytes:
    """Printable ASCII, one line, at most 28 bytes: transliterates non-ASCII (JP/TH/KR/accents) to Latin,
    maps common symbols, drops emoji/marks/invisible characters and leaves "?" only for unknown letters."""
    text = "".join(_ascii_char(c) for c in _to_latin(text))
    return " ".join(text.split()).encode()[:SLOT_CHARS]


def text_packet(slot: int, text: str) -> bytes:
    raw = ascii_text(text)
    b = bytearray(REPORT)
    b[0], b[1], b[2], b[3] = HID_ID, 2, slot, len(raw)
    b[4:4 + len(raw)] = raw
    return bytes(b)


# --------------------------------------------------------------------------------------------------------------------
# data sources (each parser is a pure function so tests can feed it real command output)

class Cpu:
    """CPU busy % from /proc/stat (Linux) or host_statistics (macOS) deltas."""

    def __init__(self):
        self.prev = self._read()

    @staticmethod
    def _read():
        if sys.platform == "darwin":
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            host = libc.mach_host_self()
            info = (ctypes.c_uint * 4)()
            count = ctypes.c_uint(4)
            if libc.host_statistics(host, 3, info, ctypes.byref(count)) == 0:  # HOST_CPU_LOAD_INFO = 3
                user, system, idle, nice = info[0], info[1], info[2], info[3]
                return user + system + idle + nice, idle
            return 0, 0
        v = list(map(int, Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]))
        return sum(v), v[3] + (v[4] if len(v) > 4 else 0)

    def percent(self) -> int:
        total, idle = self._read()
        dt, di = total - self.prev[0], idle - self.prev[1]
        self.prev = (total, idle)
        return max(0, min(100, round(100 * (dt - di) / dt))) if dt > 0 else 0


def parse_meminfo(text: str) -> int:
    info = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in text.splitlines() if ":" in line)}
    return max(0, min(100, round(100 * (1 - info["MemAvailable"] / info["MemTotal"]))))


def parse_wpctl(out: str) -> tuple[int, bool] | None:
    """`wpctl get-volume @DEFAULT_AUDIO_SINK@` -> 'Volume: 0.45 [MUTED]' -> (45, True)."""
    m = re.search(r"Volume:\s*([0-9.]+)(\s*\[MUTED\])?", out)
    return (max(0, min(255, round(float(m.group(1)) * 100))), bool(m.group(2))) if m else None


def parse_pactl_volume(out: str) -> int | None:
    """`pactl get-sink-volume @DEFAULT_SINK@` -> 'Volume: front-left: 36044 /  55% / -15.0 dB, ...' -> 55."""
    m = re.search(r"(\d+)%", out)
    return max(0, min(255, int(m.group(1)))) if m else None


def parse_pactl_mute(out: str) -> bool | None:
    """`pactl get-sink-mute ...` -> 'Mute: yes'."""
    m = re.search(r"Mute:\s*(yes|no)", out)
    return m.group(1) == "yes" if m else None


def parse_amixer(out: str) -> tuple[int | None, bool | None]:
    """`amixer get Master` -> '... [55%] [on]' -> (55, False muted); capture controls show [on]/[off] only."""
    vol = re.search(r"\[(\d+)%\]", out)
    sw = re.search(r"\[(on|off)\]", out)
    return (int(vol.group(1)) if vol else None, (sw.group(1) == "off") if sw else None)


def read_audio_linux() -> tuple[int | None, bool | None]:
    """(output volume %, input muted) from wpctl (PipeWire), else pactl (PulseAudio), else amixer (ALSA); None = unknown."""
    if shutil.which("wpctl"):
        out, inp = parse_wpctl(sh(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])), parse_wpctl(sh(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]))
        if out or inp:
            return (out[0] if out else None), (inp[1] if inp else None)
    if shutil.which("pactl"):
        vol = parse_pactl_volume(sh(["pactl", "get-sink-volume", "@DEFAULT_SINK@"]))
        mic = parse_pactl_mute(sh(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"]))
        if vol is not None or mic is not None:
            return vol, mic
    if shutil.which("amixer"):
        vol, _ = parse_amixer(sh(["amixer", "get", "Master"]))
        _, mic = parse_amixer(sh(["amixer", "get", "Capture"]))
        return vol, mic
    return None, None


def parse_net_dev(text: str) -> tuple[int, int]:
    """/proc/net/dev -> (rx bytes, tx bytes) summed over real interfaces."""
    rx = tx = 0
    for line in text.splitlines()[2:]:
        name, _, rest = line.partition(":")
        name = name.strip()
        if not rest or name == "lo" or name.startswith(("veth", "docker", "br-", "virbr")):
            continue
        f = rest.split()
        rx, tx = rx + int(f[0]), tx + int(f[8])
    return rx, tx


def read_temp_c() -> int:
    """CPU temperature: k10temp / coretemp on Linux, or osx-cpu-temp on macOS if installed."""
    if sys.platform == "darwin":
        if shutil.which("osx-cpu-temp"):
            m = re.search(r"([0-9.]+)", sh(["osx-cpu-temp"]))
            if m:
                return max(0, min(255, round(float(m.group(1)))))
        return 0
    for d in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            if (d / "name").read_text().strip() in ("k10temp", "coretemp", "zenpower"):
                return max(0, min(255, round(int((d / "temp1_input").read_text()) / 1000)))
        except (OSError, ValueError):
            continue
    try:
        return max(0, min(255, round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000)))
    except (OSError, ValueError):
        return 0


_MAC_MEM_TOTAL: int | None = None
_MAC_VM = None
_CA_AT = None


def read_ram_darwin() -> int:
    global _MAC_MEM_TOTAL, _MAC_VM
    try:
        if _MAC_MEM_TOTAL is None:
            _MAC_MEM_TOTAL = int(sh(["sysctl", "-n", "hw.memsize"]) or 0)
        if _MAC_VM is None:
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            class _VMStat64(ctypes.Structure):
                _fields_ = [
                    ("free_count", ctypes.c_uint32), ("active_count", ctypes.c_uint32),
                    ("inactive_count", ctypes.c_uint32), ("wire_count", ctypes.c_uint32),
                    ("zero_fill_count", ctypes.c_uint64), ("reactivations", ctypes.c_uint64),
                    ("pageins", ctypes.c_uint64), ("pageouts", ctypes.c_uint64),
                    ("faults", ctypes.c_uint64), ("cow_faults", ctypes.c_uint64),
                    ("lookups", ctypes.c_uint64), ("hits", ctypes.c_uint64), ("purges", ctypes.c_uint64),
                    ("purgeable_count", ctypes.c_uint32), ("speculative_count", ctypes.c_uint32),
                    ("decompressions", ctypes.c_uint64), ("compressions", ctypes.c_uint64),
                    ("swapins", ctypes.c_uint64), ("swapouts", ctypes.c_uint64),
                    ("compressor_page_count", ctypes.c_uint32), ("throttled_count", ctypes.c_uint32),
                    ("external_page_count", ctypes.c_uint32), ("internal_page_count", ctypes.c_uint32),
                    ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
                ]
            host = libc.mach_host_self()
            ps = ctypes.c_size_t()
            libc.host_page_size(host, ctypes.byref(ps))
            _MAC_VM = (libc, host, _VMStat64, ps.value or 16384)
        libc, host, VMStat64, page_size = _MAC_VM
        vm = VMStat64()
        cnt = ctypes.c_uint32(ctypes.sizeof(vm) // 4)
        if libc.host_statistics64(host, 4, ctypes.byref(vm), ctypes.byref(cnt)) != 0 or _MAC_MEM_TOTAL <= 0:
            return 0
        used = (vm.active_count + vm.wire_count + vm.compressor_page_count) * page_size
        return max(0, min(100, round(100 * used / _MAC_MEM_TOTAL)))
    except (ValueError, OSError):
        return 0


def read_net_darwin() -> tuple[int, int]:
    rx = tx = 0
    for line in sh(["netstat", "-ibn"]).splitlines()[1:]:
        f = line.split()
        if len(f) >= 10 and f[2].startswith("<Link#") and f[0] != "lo0":
            try:
                rx += int(f[6])
                tx += int(f[9])
            except ValueError:
                continue
    return rx, tx


def read_audio_darwin() -> tuple[int, bool]:
    global _CA_AT
    try:
        if _CA_AT is None:
            at = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
            class _PropAddr(ctypes.Structure):
                _fields_ = [("mSelector", ctypes.c_uint32), ("mScope", ctypes.c_uint32), ("mElement", ctypes.c_uint32)]
            _CA_AT = (at, _PropAddr)
        at, PropAddr = _CA_AT
        def prop(obj: int, sel: str, scope: str, ctype):
            addr = PropAddr(int.from_bytes(sel.encode("ascii"), "big"), int.from_bytes(scope.encode("ascii"), "big"), 0)
            val = ctype()
            sz = ctypes.c_uint32(ctypes.sizeof(ctype))
            err = at.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(sz), ctypes.byref(val))
            return err == 0, val.value
        ok_o, out_dev = prop(1, "dOut", "glob", ctypes.c_uint32)
        vol = 0
        if ok_o and out_dev:
            ok_m, muted = prop(out_dev, "mute", "outp", ctypes.c_uint32)
            ok_v, fvol = prop(out_dev, "vmvc", "outp", ctypes.c_float)
            if ok_v and not (ok_m and muted):
                vol = max(0, min(100, round(fvol * 100)))
        ok_i, in_dev = prop(1, "dIn ", "glob", ctypes.c_uint32)
        mic_muted = False
        if ok_i and in_dev:
            ok_im, im = prop(in_dev, "mute", "inpt", ctypes.c_uint32)
            if ok_im:
                mic_muted = bool(im)
        return vol, mic_muted
    except OSError:
        return 0, False


def sh(cmd: str | list, timeout: float = 2.0) -> str:
    try:
        args = cmd if isinstance(cmd, list) else ["/bin/sh", "-c", cmd]
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def media_info() -> tuple[str, int, int]:
    """(`artist - title`, state 0/1/2 none/playing/paused, position %) from playerctl (Linux) or AppleScript (macOS)."""
    if sys.platform == "darwin":
        for app in ("Spotify", "Music"):
            if subprocess.run(["pgrep", "-x", app], capture_output=True).returncode != 0:
                continue
            dur_expr = "(duration of current track / 1000)" if app == "Spotify" else "(duration of current track)"
            out = sh(["osascript", "-e",
                      f'tell application "{app}" to '
                      'if player state is playing or player state is paused then '
                      f'return (player state as string) & "|" & (player position as string) & "|" & ({dur_expr} as string) & "|" & (artist of current track as string) & " - " & (name of current track as string)'])
            parts = out.split("|", 3)
            if len(parts) == 4:
                st, pos_s, dur_s, title = parts
                try:
                    pos_f, dur_f = float(pos_s), float(dur_s)
                    pct = max(0, min(100, round(100 * pos_f / dur_f))) if dur_f > 0 else 0
                except ValueError:
                    pct = 0
                return title.strip(" -"), 1 if st.strip().lower() == "playing" else 2, pct
        return "", 0, 0
    status = sh(["playerctl", "status"])
    if status not in ("Playing", "Paused"):
        return "", 0, 0
    text = sh(["playerctl", "metadata", "--format", "{{artist}} - {{title}}"]).strip(" -")
    pos = 0
    try:
        length = int(sh(["playerctl", "metadata", "mpris:length"]) or 0)  # microseconds
        if length > 0:
            pos = max(0, min(100, round(100 * float(sh(["playerctl", "position"]) or 0) * 1e6 / length)))
    except ValueError:
        pass
    return text, 1 if status == "Playing" else 2, pos


def _read_art_url(url: str) -> bytes | None:
    """Bytes of an http(s):// or file:// image URL (at most 8 MB)."""
    import urllib.parse
    import urllib.request
    try:
        if url.startswith("file://"):
            path = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path))
            return path.read_bytes() if path.stat().st_size <= 8 << 20 else None
        if url.startswith(("http://", "https://")):
            with urllib.request.urlopen(url, timeout=3.0) as r:
                return r.read(8 << 20)
    except (OSError, ValueError):
        pass
    return None


def fetch_cover_bytes() -> bytes | None:
    """Current track's album art: MPRIS `mpris:artUrl` via playerctl on Linux, Spotify / Apple Music on macOS.

    Three answers, because the caller acts on them differently: the image bytes, `b""` when there is no art at all
    (nothing playing, or a source that publishes none) so the keyboard drops the previous song's picture, and None
    when the art could not be fetched this time (a timeout, a 404, an undecodable file) so the caller keeps what is
    on screen and tries again instead of blanking it.
    """
    if sys.platform != "darwin":
        if sh(["playerctl", "status"]) not in ("Playing", "Paused"):
            return b""
        url = sh(["playerctl", "metadata", "mpris:artUrl"])
        if not url:  # Firefox gives no art for YouTube: use the video's own thumbnail
            m = re.search(r"(?:youtube\.com/watch\?(?:[^ ]*&)?v=|youtu\.be/|music\.youtube\.com/watch\?(?:[^ ]*&)?v=)([\w-]{11})",
                          sh(["playerctl", "metadata", "xesam:url"]))
            url = f"https://i.ytimg.com/vi/{m.group(1)}/mqdefault.jpg" if m else ""
        return _read_art_url(url) if url else b""
    for app in ("Spotify", "Music"):
        if subprocess.run(["pgrep", "-x", app], capture_output=True).returncode != 0:
            continue
        if app == "Spotify":
            url = sh(["osascript", "-e",
                      'tell application "Spotify" to if player state is playing or player state is paused then return artwork url of current track'])
            if url.startswith("http"):
                import urllib.request
                try:
                    with urllib.request.urlopen(url, timeout=3.0) as r:
                        return r.read()
                except OSError:
                    return None  # retry: the URL exists, we just could not read it yet
            return b""  # Spotify is playing something with no artwork
        else:
            tmp = f"/tmp/lily58_cover_{os.getpid()}.img"
            rc = subprocess.run(["osascript", "-e",
                                 f'tell application "Music" to if player state is playing or player state is paused then '
                                 f'set d to raw data of artwork 1 of current track\n'
                                 f'set f to open for access POSIX file "{tmp}" with write permission\n'
                                 f'set eof f to 0\nwrite d to f\nclose access f'], capture_output=True).returncode
            if rc == 0 and os.path.exists(tmp):
                try:
                    data = Path(tmp).read_bytes()
                    os.unlink(tmp)
                    return data if data else b""
                except OSError:
                    return None  # retry: the file was there, reading it failed
    return b""


def cover_image(img_bytes: bytes, w: int, h: int, sharpen: int = 0, linear: bool = False, dither: bool = False):
    """Cover art as the keyboard shows it: scaled to (w, h) (optionally gamma-correct), sharpened, then reduced to
    256 RGB565 colours (optionally dithered). The editor preview uses this too."""
    import io
    from PIL import Image
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    return imgproc.quantize([imgproc.process(img, (w, h), True, linear, sharpen)], 256, dither)[0]


def encode_cover_packets(img_bytes: bytes, w: int, h: int, gen: int, sharpen: int = 0, flags: int = 0) -> list[bytes]:
    """cover_image() as a 256-colour palette (byte-swapped RGB565) + pixels in 0xFC HID packets.
    flags: bit 0 gamma-correct scaling, bit 1 dither (both come from the firmware's cover query reply)."""
    from PIL import Image
    img = cover_image(img_bytes, w, h, sharpen, bool(flags & 1), bool(flags & 2))
    q = img.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    raw_pal = q.getpalette() or [0] * 768
    pal_bytes = bytearray(512)
    for i in range(min(256, len(raw_pal) // 3)):
        r, g, b = raw_pal[i * 3], raw_pal[i * 3 + 1], raw_pal[i * 3 + 2]
        rgb565 = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        struct.pack_into(">H", pal_bytes, i * 2, rgb565)
    pix = bytes(q.getdata())
    # Pick most vibrant non-dark color from the quantized palette for cover-art accent
    best_score, best_rgb = -1.0, (255, 198, 0)
    used_idx = set(pix)
    for idx in used_idx:
        if idx * 3 + 2 >= len(raw_pal):
            continue
        r, g, b = raw_pal[idx * 3], raw_pal[idx * 3 + 1], raw_pal[idx * 3 + 2]
        mx, mn = max(r, g, b), min(r, g, b)
        if mx < 45:
            continue
        sat = (mx - mn) / mx if mx else 0.0
        score = sat * (0.4 + 0.6 * (mx / 255.0))
        if score > best_score:
            best_score, best_rgb = score, (r, g, b)
    import colorsys
    hf, sf, _ = colorsys.rgb_to_hsv(best_rgb[0] / 255.0, best_rgb[1] / 255.0, best_rgb[2] / 255.0)
    ch, cs = round(hf * 255) & 0xFF, round(sf * 255) & 0xFF
    pkts = []
    pkts.append(struct.pack("<BBBBHHB", 0xFC, 0x01, w, h, len(pal_bytes), len(pix), gen & 0xFF).ljust(REPORT, b"\x00"))
    for off in range(0, len(pal_bytes), 27):
        chunk = pal_bytes[off:off + 27]
        pkts.append(struct.pack("<BBHB", 0xFC, 0x02, off, len(chunk)) + bytes(chunk).ljust(27, b"\x00"))
    for off in range(0, len(pix), 27):
        chunk = pix[off:off + 27]
        pkts.append(struct.pack("<BBHB", 0xFC, 0x03, off, len(chunk)) + chunk.ljust(27, b"\x00"))
    pkts.append(struct.pack("<BBBBBB", 0xFC, 0x04, gen & 0xFF, ch, cs, 1).ljust(REPORT, b"\x00"))
    return pkts


def clear_cover_packets(gen: int) -> list[bytes]:
    """A 0x0 cover: the firmware drops the old picture (and accent) instead of showing the previous song's art."""
    return [struct.pack("<BBBBHHB", 0xFC, 0x01, 0, 0, 0, 0, gen & 0xFF).ljust(REPORT, b"\x00"),
            struct.pack("<BBBBBB", 0xFC, 0x04, gen & 0xFF, 0, 0, 0).ljust(REPORT, b"\x00")]


class CoverTransfer:
    def __init__(self):
        self.results = queue.SimpleQueue()
        self.target = None
        self.pending = None
        self.sent = None
        self.packets = []
        self.index = 0
        self.generation = 0
        self.retry_at = 0.0

    def update(self, title: str, size: tuple):
        target = (title, size) if title and size[0] > 0 else None
        if target != self.target:
            self.target, self.sent = target, None
            self.packets, self.index, self.retry_at = [], 0, 0.0
        while not self.results.empty():
            job, packets = self.results.get_nowait()
            self.pending = None
            if job == self.target:
                if packets:
                    self.packets, self.index = packets, 0
                else:
                    self.retry_at = time.monotonic() + 10
        if self.target and self.target != self.sent and not self.pending and not self.packets and time.monotonic() >= self.retry_at:
            job = self.pending = self.target
            self.generation = (self.generation + 1) & 0xFF
            generation = self.generation
            def prepare():
                try:
                    raw = fetch_cover_bytes()
                    if raw is None:  # not fetched: keep the picture on screen and retry in 10 s
                        packets = []
                    elif raw:
                        packets = encode_cover_packets(raw, *job[1][:2], generation, *job[1][2:])
                    else:  # nothing is playing, or the source has no art: drop the old cover
                        packets = clear_cover_packets(generation)
                except Exception:
                    packets = []
                self.results.put((job, packets))
            threading.Thread(target=prepare, daemon=True).start()

    def pump(self, xfer, limit=8):
        for _ in range(limit):
            if self.index >= len(self.packets):
                break
            reply = xfer(self.packets[self.index], timeout=0.2)
            if not reply or reply[:2] != b"\xfc\xac":
                self.packets, self.index = [], 0
                self.retry_at = time.monotonic() + 10
                return
            self.index += 1
        if self.packets and self.index == len(self.packets):
            self.sent = self.target
            self.packets, self.index = [], 0


class Stats:
    """Latest values; slow sources are refreshed by a background thread so the 1 s packet loop never blocks."""

    def __init__(self, slots: list[dict]):
        self.cpu = self.ram = self.temp = self.vol = self.media_pos = self.net_down = self.net_up = 0
        self.mic_muted, self.media = False, 0
        self.texts = {s["id"]: "" for s in slots}
        self.slots = slots
        self.media_title = ""
        self._cpu, self._net = Cpu(), None
        self._due: dict[int, float] = {}
        self._wake = threading.Event()
        threading.Thread(target=self._slow, daemon=True).start()

    def tick(self):  # fast sources, called once a second
        self.cpu = self._cpu.percent()
        if sys.platform == "darwin":
            self.ram = read_ram_darwin()
            now, (rx, tx) = time.monotonic(), read_net_darwin()
        else:
            self.ram = parse_meminfo(Path("/proc/meminfo").read_text())
            now, (rx, tx) = time.monotonic(), parse_net_dev(Path("/proc/net/dev").read_text())
        if self._net:
            dt = max(now - self._net[0], 1e-3)
            self.net_down = round((rx - self._net[1]) / 1024 / dt)
            self.net_up = round((tx - self._net[2]) / 1024 / dt)
        self._net = (now, rx, tx)

    def _slow(self):
        next_temp = next_media = next_audio = 0.0
        cur_media_text = ""
        while True:
            now = time.monotonic()
            changed = False
            if now >= next_temp:
                next_temp = now + 5.0
                self.temp = read_temp_c()
            if sys.platform == "darwin":
                v, mm = read_audio_darwin()
                if v != self.vol or mm != self.mic_muted:
                    self.vol, self.mic_muted = v, mm
                    changed = True
            elif now >= next_audio:
                next_audio = now + 2.0
                v, m = read_audio_linux()
                if v is not None and v != self.vol:
                    self.vol = v
                    changed = True
                if m is not None and m != self.mic_muted:
                    self.mic_muted = m
                    changed = True
            if now >= next_media:
                next_media = now + 1.0
                cur_media_text, mstate, mpos = media_info()
                if cur_media_text != self.media_title:
                    self.media_title = cur_media_text
                    changed = True
                if mstate != self.media or mpos != self.media_pos:
                    self.media, self.media_pos = mstate, mpos
                    changed = True
            for s in self.slots:
                if now < self._due.get(s["id"], 0):
                    continue
                self._due[s["id"]] = now + float(s.get("every", 10))
                b_type = s.get("builtin")
                if b_type == "media":
                    val = cur_media_text
                elif b_type == "title":
                    _, _, t = cur_media_text.partition(" - ")
                    val = t or cur_media_text
                elif b_type == "artist":
                    a, sep, _ = cur_media_text.partition(" - ")
                    val = a if sep else ""
                else:
                    val = sh(s["cmd"]) if s.get("cmd") else ""
                if val != self.texts.get(s["id"]):
                    self.texts[s["id"]] = val
                    changed = True
            if changed:
                self._wake.set()
            time.sleep(0.25 if sys.platform == "darwin" else 0.5)


def load_slots(path: Path = CONFIG) -> list[dict]:
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return DEFAULT_SLOTS
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"ignoring {path}: {exc}", file=sys.stderr)
        return DEFAULT_SLOTS
    slots = []
    for s in data.get("slot", []):
        if isinstance(s, dict) and isinstance(s.get("id"), int) and 0 <= s["id"] < N_SLOTS and (s.get("cmd") or s.get("builtin") == "media"):
            slots.append({**s, "cmd": os.path.expanduser(s["cmd"]) if s.get("cmd") else None})
    return slots or DEFAULT_SLOTS


# --------------------------------------------------------------------------------------------------------------------

UNIT = "lily58-lcd-companion.service"


def _install_systemd() -> int:
    """Write ~/.config/systemd/user/lily58-lcd-companion.service for this interpreter and script, enable and start it."""
    unit = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user" / UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(f"""[Unit]
Description=Lily58 LCD companion (clock, CPU and RAM for the keyboard screens)

[Service]
ExecStart={sys.executable} {Path(__file__).resolve()}
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
""")
    for cmd in (["daemon-reload"], ["enable", UNIT], ["restart", UNIT]):
        res = subprocess.run(["systemctl", "--user", *cmd], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"systemctl --user {' '.join(cmd)} failed: {res.stderr.strip()}", file=sys.stderr)
            return 1
    print(f"installed and started {UNIT} ({unit})\nlogs: journalctl --user -u {UNIT}")
    return 0


def _uninstall_systemd() -> int:
    unit = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user" / UNIT
    subprocess.run(["systemctl", "--user", "disable", "--now", UNIT], capture_output=True)
    unit.unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    print(f"stopped and removed {UNIT}")
    return 0


def install_service() -> int:
    return _install_launchagent() if sys.platform == "darwin" else _install_systemd()


def uninstall_service() -> int:
    return _uninstall_launchagent() if sys.platform == "darwin" else _uninstall_systemd()


def _install_launchagent() -> int:
    label = "com.lily58.lcd-companion"
    plist = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    log = Path.home() / "Library/Logs/lily58-lcd-companion.log"
    script = Path(__file__).resolve()
    plist.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>{script}</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
""")
    uid = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{uid}/{label}"], capture_output=True)
    res = subprocess.run(["launchctl", "bootstrap", uid, str(plist)], capture_output=True, text=True)
    if res.returncode != 0:
        print(f"launchctl bootstrap failed: {res.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"installed and started {label} ({plist})\nlogs: {log}")
    return 0


def _uninstall_launchagent() -> int:
    label = "com.lily58.lcd-companion"
    plist = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
    plist.unlink(missing_ok=True)
    print(f"stopped and removed {label}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--once", action="store_true", help="send one packet, print the reply and exit")
    ap.add_argument("--dump", action="store_true", help="print what would be sent and exit (no keyboard needed)")
    ap.add_argument("--install", action="store_true", help="install/restart the login service (systemd user unit on Linux, LaunchAgent on macOS)")
    ap.add_argument("--uninstall", action="store_true", help="stop and remove the login service")
    ap.add_argument("--vid", type=lambda s: int(s, 0), default=VID)
    ap.add_argument("--pid", type=lambda s: int(s, 0), default=PID)
    args = ap.parse_args()

    if args.install:
        return install_service()
    if args.uninstall:
        return uninstall_service()

    slots = load_slots()
    stats = Stats(slots)
    stats.tick()
    if args.dump:
        time.sleep(1.5)
        stats.tick()
        print(f"time {time.strftime('%F %T')}  cpu {stats.cpu}%  ram {stats.ram}%  temp {stats.temp}C  vol {stats.vol}%  "
              f"mic muted {stats.mic_muted}  media {stats.media} {stats.media_pos}%  net down {stats.net_down} KB/s up {stats.net_up} KB/s")
        for s in slots:
            print(f"slot {s['id']}: {ascii_text(stats.texts.get(s['id'], '')).decode()!r}")
        return 0

    fd, handle, dev, warned, last_text, sent_at = None, None, None, False, {}, {}
    cover_wh: tuple[int, int] = (0, 0)
    cover = CoverTransfer()
    while True:
        try:
            if fd is None and handle is None:
                handle = open_serial(args.vid, args.pid)
                if handle:
                    dev = handle.label
                elif sys.platform == "darwin":
                    handle = _open_mac_hid(args.vid, args.pid)
                    if not handle:
                        if args.once:
                            print("keyboard not found", file=sys.stderr)
                            return 1
                        time.sleep(2)
                        continue
                    dev = handle.label
                else:
                    dev = find_device(args.vid, args.pid)
                    if not dev:
                        if args.once:
                            print("keyboard not found", file=sys.stderr)
                            return 1
                        time.sleep(2)
                        continue
                    fd = os.open(dev, os.O_RDWR)
                last_text.clear()
                cover = CoverTransfer()
                cover_wh = (0, 0)
                print(f"connected: {dev}", flush=True)
            stats.tick()
            pkt = stats_packet(time.localtime(), stats)
            reply = handle.exchange(pkt) if handle else exchange(fd, pkt)
            supported = bool(reply) and reply[0] == HID_ID and reply[1] == 0xAC
            if args.once:
                print(f"{dev}: reply {reply[:4].hex() if reply else None} -> "
                      f"{'firmware supports the companion' if supported else 'firmware has no companion support (build a layout that uses the clock/stats/text elements)'}")
                return 0 if supported else 2
            if supported:
                warned = False
                now = time.monotonic()
                def _xfer(p: bytes, timeout: float = 0.2):
                    return handle.exchange(p, timeout=timeout) if handle else exchange(fd, p, timeout=timeout)
                if cover_wh == (0, 0):
                    crep = _xfer(b"\xFC\x00" + b"\x00" * 30, timeout=0.15)
                    if crep and len(crep) >= 4 and crep[0] == 0xFC and crep[1] == 0xAC and crep[2] > 0:
                        cover_wh = (crep[2], crep[3], *(crep[5:7] if len(crep) >= 7 else b"\0\0"))
                    else:
                        cover_wh = (-1, -1)
                cover.update(stats.media_title if stats.media else "", cover_wh)
                for sid, text in list(stats.texts.items()):  # resend periodically so a rebooted half catches up
                    if text != last_text.get(sid) or now - sent_at.get(sid, 0) > 10:
                        _xfer(text_packet(sid, text), timeout=0.2)
                        last_text[sid], sent_at[sid] = text, now
            elif reply and not warned:
                print("keyboard firmware doesn't use the companion yet: add a Clock / PC stat / Companion text element in the studio, "
                      "build and flash", flush=True)
                warned = True
            deadline = time.monotonic() + max(0.05, 1 - time.time() % 1)
            while supported and time.monotonic() < deadline and not stats._wake.is_set():
                cover.update(stats.media_title if stats.media else "", cover_wh)
                cover.pump(_xfer)
                stats._wake.wait(timeout=min(0.05, max(0, deadline - time.monotonic())))
            if not supported:
                stats._wake.wait(timeout=max(0, deadline - time.monotonic()))
            stats._wake.clear()
        except OSError as exc:  # unplugged / permission
            print(f"lost keyboard ({exc}); retrying", flush=True)
            if fd is not None:
                os.close(fd)
            if handle is not None:
                handle.close()
            fd = handle = None
            if args.once:
                return 1
            time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
