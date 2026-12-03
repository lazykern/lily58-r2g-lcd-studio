#!/usr/bin/env python3
"""Lily58 LCD companion: sends the PC's clock, CPU and RAM usage to the keyboard once a second.

Feeds the studio's Clock element, the CPU/RAM sources and the "companion connected" condition.
Talks to the keyboard's VIA raw HID interface (usage page 0xFF60) through /dev/hidraw* -- stdlib only.
The keyboard counts seconds itself between packets and shows "--:--" if packets stop for 5s.

    python3 lily58_lcd_companion.py            # run in the foreground
    python3 lily58_lcd_companion.py --once     # send one packet, print the reply, exit
"""
import argparse
import os
import select
import struct
import sys
import time
from pathlib import Path

HID_ID = 0x5C          # must match codegen.HID_ID
VID, PID = 0x7171, 0x0012  # Mechboards Lily58 Pro R2G (keyboard.json usb.vid / usb.pid)
REPORT = 32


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


class Cpu:
    """CPU busy % from /proc/stat deltas."""

    def __init__(self):
        self.prev = self._read()

    @staticmethod
    def _read():
        v = list(map(int, Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]))
        idle = v[3] + (v[4] if len(v) > 4 else 0)
        return sum(v), idle

    def percent(self) -> int:
        total, idle = self._read()
        dt, di = total - self.prev[0], idle - self.prev[1]
        self.prev = (total, idle)
        return max(0, min(100, round(100 * (dt - di) / dt))) if dt > 0 else 0


def ram_percent() -> int:
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.split()[0])
    return max(0, min(100, round(100 * (1 - info["MemAvailable"] / info["MemTotal"]))))


def packet(t: time.struct_time, cpu: int, ram: int) -> bytes:
    body = struct.pack("<BBBHBBBBBBBB", HID_ID, 1, 1, t.tm_year, t.tm_mon, t.tm_mday, t.tm_wday,
                       t.tm_hour, t.tm_min, t.tm_sec, cpu, ram)
    return body.ljust(REPORT, b"\0")


def exchange(fd: int, data: bytes, timeout: float = 0.5) -> bytes | None:
    os.write(fd, b"\0" + data)  # leading 0 = report id (raw HID uses unnumbered reports)
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        r, _, _ = select.select([fd], [], [], left)
        if not r:
            break
        reply = os.read(fd, 64)
        if reply[:1] in (bytes([HID_ID]), b"\xff"):  # ignore unrelated VIA traffic
            return reply
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--once", action="store_true", help="send one packet, print the reply and exit")
    ap.add_argument("--vid", type=lambda s: int(s, 0), default=VID)
    ap.add_argument("--pid", type=lambda s: int(s, 0), default=PID)
    args = ap.parse_args()

    cpu, warned, fd, dev = Cpu(), False, None, None
    while True:
        try:
            if fd is None:
                dev = find_device(args.vid, args.pid)
                if not dev:
                    if args.once:
                        print("keyboard not found", file=sys.stderr)
                        return 1
                    time.sleep(2)
                    continue
                fd = os.open(dev, os.O_RDWR)
                print(f"connected: {dev}", flush=True)
            reply = exchange(fd, packet(time.localtime(), cpu.percent(), ram_percent()))
            supported = bool(reply) and reply[0] == HID_ID and reply[1] == 0xAC
            if args.once:
                print(f"{dev}: reply {reply[:4].hex() if reply else None} -> "
                      f"{'firmware supports the companion' if supported else 'firmware has no companion support (build a layout that uses the clock/CPU/RAM)'}")
                return 0 if supported else 2
            if reply and not supported and not warned:
                print("keyboard firmware doesn't use the companion yet: add a Clock / CPU / RAM element in the studio, build and flash",
                      flush=True)
                warned = True
            if supported:
                warned = False
            time.sleep(1 - time.time() % 1)  # tick on the second boundary
        except OSError as exc:  # unplugged / permission
            print(f"lost keyboard ({exc}); retrying", flush=True)
            if fd is not None:
                os.close(fd)
            fd = None
            if args.once:
                return 1
            time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
