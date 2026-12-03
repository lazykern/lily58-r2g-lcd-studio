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
import os
import re
import select
import struct
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

HID_ID = 0x5C          # must match codegen.HID_ID
VID, PID = 0x7171, 0x0012  # Mechboards Lily58 Pro R2G (keyboard.json usb.vid / usb.pid)
REPORT = 32
N_SLOTS = 4            # codegen.N_SLOTS
SLOT_CHARS = 28
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lily58-lcd-companion.toml"
DEFAULT_SLOTS = [{"id": 0, "builtin": "media", "every": 2}]


# --------------------------------------------------------------------------------------------------------------------
# discovery + HID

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


def ascii_text(text: str) -> bytes:
    """Printable ASCII, one line, at most 28 bytes: the firmware can't draw glyphs a font doesn't have."""
    text = " ".join(text.split())
    return "".join(c if 0x20 <= ord(c) < 0x7F else "?" for c in text).encode()[:SLOT_CHARS]


def text_packet(slot: int, text: str) -> bytes:
    raw = ascii_text(text)
    b = bytearray(REPORT)
    b[0], b[1], b[2], b[3] = HID_ID, 2, slot, len(raw)
    b[4:4 + len(raw)] = raw
    return bytes(b)


# --------------------------------------------------------------------------------------------------------------------
# data sources (each parser is a pure function so tests can feed it real command output)

class Cpu:
    """CPU busy % from /proc/stat deltas."""

    def __init__(self):
        self.prev = self._read()

    @staticmethod
    def _read():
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
    """CPU temperature: k10temp / coretemp if present, else the first thermal zone."""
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


def sh(cmd: str | list, timeout: float = 2.0) -> str:
    try:
        args = cmd if isinstance(cmd, list) else ["/bin/sh", "-c", cmd]
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def media_info() -> tuple[str, int, int]:
    """(`artist - title`, state 0/1/2 none/playing/paused, position %) from playerctl."""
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


class Stats:
    """Latest values; slow sources are refreshed by a background thread so the 1 s packet loop never blocks."""

    def __init__(self, slots: list[dict]):
        self.cpu = self.ram = self.temp = self.vol = self.media_pos = self.net_down = self.net_up = 0
        self.mic_muted, self.media = False, 0
        self.texts = {s["id"]: "" for s in slots}
        self.slots = slots
        self._cpu, self._net = Cpu(), None
        self._due: dict[int, float] = {}
        threading.Thread(target=self._slow, daemon=True).start()

    def tick(self):  # fast sources, called once a second
        self.cpu = self._cpu.percent()
        self.ram = parse_meminfo(Path("/proc/meminfo").read_text())
        now, (rx, tx) = time.monotonic(), parse_net_dev(Path("/proc/net/dev").read_text())
        if self._net:
            dt = max(now - self._net[0], 1e-3)
            self.net_down = round((rx - self._net[1]) / 1024 / dt)
            self.net_up = round((tx - self._net[2]) / 1024 / dt)
        self._net = (now, rx, tx)

    def _slow(self):
        while True:
            self.temp = read_temp_c()
            if (v := parse_wpctl(sh(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]))) is not None:
                self.vol = v[0]
            if (m := parse_wpctl(sh(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]))) is not None:
                self.mic_muted = m[1]
            text, self.media, self.media_pos = media_info()
            now = time.monotonic()
            for s in self.slots:
                if now < self._due.get(s["id"], 0):
                    continue
                self._due[s["id"]] = now + float(s.get("every", 10))
                self.texts[s["id"]] = text if s.get("builtin") == "media" else sh(s["cmd"]) if s.get("cmd") else ""
            time.sleep(1)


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

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--once", action="store_true", help="send one packet, print the reply and exit")
    ap.add_argument("--dump", action="store_true", help="print what would be sent and exit (no keyboard needed)")
    ap.add_argument("--vid", type=lambda s: int(s, 0), default=VID)
    ap.add_argument("--pid", type=lambda s: int(s, 0), default=PID)
    args = ap.parse_args()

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

    fd, dev, warned, last_text, sent_at = None, None, False, {}, {}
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
                last_text.clear()
                print(f"connected: {dev}", flush=True)
            stats.tick()
            reply = exchange(fd, stats_packet(time.localtime(), stats))
            supported = bool(reply) and reply[0] == HID_ID and reply[1] == 0xAC
            if args.once:
                print(f"{dev}: reply {reply[:4].hex() if reply else None} -> "
                      f"{'firmware supports the companion' if supported else 'firmware has no companion support (build a layout that uses the clock/stats/text elements)'}")
                return 0 if supported else 2
            if supported:
                warned = False
                now = time.monotonic()
                for sid, text in list(stats.texts.items()):  # resend periodically so a rebooted half catches up
                    if text != last_text.get(sid) or now - sent_at.get(sid, 0) > 10:
                        exchange(fd, text_packet(sid, text), timeout=0.2)
                        last_text[sid], sent_at[sid] = text, now
            elif reply and not warned:
                print("keyboard firmware doesn't use the companion yet: add a Clock / PC stat / Companion text element in the studio, "
                      "build and flash", flush=True)
                warned = True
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
