"""Back up and restore the Vial keymap over raw HID, using the same VIA/Vial commands as Vial's Save/Load layout.

Covers the keymap, encoders, layout options, macros, tap dance, combos, key overrides, alt-repeat keys, the QMK
Settings tab and the VialRGB lighting (effect, speed, colour, brightness; Vial's .vil files leave that out). Values are stored raw (keycode numbers), so a backup only restores onto the same keyboard and Vial protocol.
"""
import json
import time
from pathlib import Path

REPORT = 32
QK_BOOT = 0x7C00
UNLOCK_HINT = "hold the 4 and 5 keys (left half, top row, the two inner keys)"
HALF_NAME = {"L": "left", "R": "right"}
# Vial dynamic-entry kinds: (get op, set op, entry size, offsets of keycodes Vial's firewall turns QK_BOOT into KC_NO)
ENTRIES = {
    "tapDance": (0x01, 0x02, 10, (0, 2, 4, 6)),
    "combos": (0x03, 0x04, 10, (8,)),
    "keyOverrides": (0x05, 0x06, 10, (2,)),
    "altRepeat": (0x07, 0x08, 6, (0, 2)),
}


class VialError(OSError):
    pass


class Vial:
    def __init__(self, xfer):
        self.xfer = xfer

    def raw(self, *b: int) -> bytes:
        pkt = bytes(b) + bytes(REPORT - len(b))
        r = self.xfer(pkt)
        if not r or len(r) < REPORT:
            raise VialError(f"no reply to command 0x{b[0]:02X}")
        return bytes(r[:REPORT])

    def via(self, *b: int) -> bytes:
        r = self.raw(*b)
        if r[0] != b[0]:
            raise VialError(f"command 0x{b[0]:02X} not supported by this firmware")
        return r

    def vial(self, *b: int) -> bytes:
        return self.raw(0xFE, *b)

    def read_chunks(self, cmd: int, size: int) -> bytes:
        out = bytearray()
        for off in range(0, size, 28):
            n = min(28, size - off)
            out += self.via(cmd, off >> 8, off & 0xFF, n)[4:4 + n]
        return bytes(out)

    def write_chunks(self, cmd: int, old: bytes, new: bytes) -> int:
        writes = 0
        for off in range(0, len(new), 28):
            chunk = new[off:off + 28]
            if old[off:off + 28] != chunk:
                self.via(cmd, off >> 8, off & 0xFF, len(chunk), *chunk)
                writes += 1
        return writes

    def unlocked(self) -> bool:
        return self.vial(0x05)[0] == 1

    def unlock(self, timeout: float = 30.0, on_wait=None) -> bool:
        if self.unlocked():
            return True
        self.vial(0x06)
        if on_wait:
            on_wait()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.vial(0x07)[0] == 1:
                return True
            time.sleep(0.1)
        return False

    def lock(self) -> None:
        self.vial(0x08)


def read_lighting(v: Vial) -> str | None:
    """VialRGB effect id (LE16), speed, hue, sat, val as hex; None if the firmware has no VialRGB."""
    info = v.raw(0x08, 0x40)
    if info[0:2] != b"\x08\x40" or not (info[2] | info[3]):
        return None
    r = v.raw(0x08, 0x41)
    return r[2:8].hex() if r[0:2] == b"\x08\x41" else None


def which_half(v: Vial) -> str | None:
    """'L'/'R' from a studio firmware's ping (byte 12); None for stock or older studio firmware."""
    r = v.raw(0xFD, 0x01)
    return chr(r[12]) if r[0] == 0xFD and r[1] == 0xAC and r[12] in b"LR" else None


def read_all(v: Vial, rows: int, cols: int, encoders: int) -> dict:
    kid = v.vial(0x00)
    layers = v.via(0x11)[1]
    b = {
        "format": 1,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "vialProtocol": int.from_bytes(kid[0:4], "little"),
        "uid": kid[4:12].hex(),
        "viaProtocol": int.from_bytes(v.via(0x01)[1:3], "big"),
        "half": which_half(v),
        "layers": layers, "rows": rows, "cols": cols, "encoders": encoders,
        "keymap": v.read_chunks(0x12, layers * rows * cols * 2).hex(),
        "encoderMap": [[v.vial(0x03, layer, i)[0:4].hex() for i in range(encoders)] for layer in range(layers)],
        "layoutOptions": v.via(0x02, 0x02)[2:6].hex(),
        "macroCount": v.via(0x0C)[1],
    }
    msize = int.from_bytes(v.via(0x0D)[1:3], "big")
    b["macros"] = v.read_chunks(0x0E, msize).hex()
    counts = v.vial(0x0D, 0x00)
    for i, (kind, (get, _set, size, _fw)) in enumerate(ENTRIES.items()):
        items = []
        for idx in range(counts[i]):
            r = v.vial(0x0D, get, idx)
            items.append(r[1:1 + size].hex() if r[0] == 0 else None)
        b[kind] = items
    b["lighting"] = read_lighting(v)
    b["qmkSettings"] = {}
    gt = 0
    while True:
        q = v.vial(0x09, gt & 0xFF, gt >> 8)
        ids = [int.from_bytes(q[i:i + 2], "little") for i in range(0, REPORT, 2)]
        ids = [x for x in ids if x != 0xFFFF]
        if not ids:
            break
        for qsid in ids:
            r = v.vial(0x0A, qsid & 0xFF, qsid >> 8)
            if r[0] == 0:
                b["qmkSettings"][str(qsid)] = r[1:].hex()
        if max(ids) <= gt:
            break
        gt = max(ids)
    return b


def _has_boot(data: bytes, offsets, big_endian=False) -> bool:
    return any(int.from_bytes(data[o:o + 2], "big" if big_endian else "little") == QK_BOOT for o in offsets)


def fit_macros(want_hex: str, size: int, count: int) -> str | None:
    """The backup's macros resized to this firmware's buffer (stock and studio builds differ), or None if they don't fit.
    Only the first `count` NUL-terminated macros matter; whatever follows them is stale."""
    data, end = bytes.fromhex(want_hex), 0
    for _ in range(count):
        nul = data.find(b"\0", end)
        end = len(data) if nul < 0 else nul + 1
    used = data[:end].rstrip(b"\0")
    return (used + bytes(size - len(used))).hex() if len(used) <= size else None


def diff(cur: dict, want: dict) -> dict:
    """Sections that differ (`want` adjusted to this firmware), and whether writing them back needs Vial unlocked."""
    for k in ("uid", "vialProtocol", "viaProtocol", "layers", "rows", "cols", "encoders", "macroCount"):
        if cur.get(k) != want.get(k):
            raise VialError(f"backup doesn't match this keyboard/firmware ({k}: {want.get(k)} vs {cur.get(k)})")
    want, dropped = dict(want), []
    if len(cur["macros"]) != len(want["macros"]):
        fitted = fit_macros(want["macros"], len(cur["macros"]) // 2, want["macroCount"])
        if fitted is None:
            want["macros"] = cur["macros"]
            dropped.append("macros (too big for this firmware's macro buffer)")
        else:
            want["macros"] = fitted
    changed, locked = [], False
    for k in ("keymap", "layoutOptions", "encoderMap", "qmkSettings", *ENTRIES):
        if cur.get(k) != want.get(k):
            changed.append(k)
    if cur.get("lighting") and want.get("lighting") and cur["lighting"] != want["lighting"]:
        changed.append("lighting")
    if cur["macros"] != want["macros"]:
        changed.append("macros")
        locked = True
    for layer, row in enumerate(want["encoderMap"]):
        for i, h in enumerate(row):
            if h != cur["encoderMap"][layer][i] and _has_boot(bytes.fromhex(h), (0, 2), big_endian=True):
                locked = True
    for kind, (_g, _s, _size, fw) in ENTRIES.items():
        for idx, h in enumerate(want.get(kind) or []):
            if h and h != (cur.get(kind) or [None] * (idx + 1))[idx] and _has_boot(bytes.fromhex(h), fw):
                locked = True
    return {"changed": changed, "needsUnlock": locked, "want": want, "dropped": dropped}


def restore(v: Vial, cur: dict, want: dict, allow_unlock: bool = False, on_wait=None) -> dict:
    """Write back every section of `want` that differs from `cur`. Sections that need Vial unlocked are skipped unless
    `allow_unlock` (then the user must hold the unlock keys while we poll)."""
    d = diff(cur, want)
    want = d["want"]
    if not d["changed"]:
        return {"changed": [], "skipped": [], "dropped": d["dropped"], "writes": 0}
    unlocked_here = False
    can_locked = not d["needsUnlock"] or v.unlocked()
    if not can_locked and allow_unlock:
        if not v.unlock(on_wait=on_wait):
            raise VialError(f"Vial unlock timed out ({UNLOCK_HINT} until it finishes)")
        unlocked_here = can_locked = True
    writes, skipped = 0, []
    try:
        if "keymap" in d["changed"]:
            writes += v.write_chunks(0x13, bytes.fromhex(cur["keymap"]), bytes.fromhex(want["keymap"]))
        if "layoutOptions" in d["changed"]:
            v.via(0x03, 0x02, *bytes.fromhex(want["layoutOptions"]))
            writes += 1
        if "encoderMap" in d["changed"]:
            for layer, row in enumerate(want["encoderMap"]):
                for i, h in enumerate(row):
                    if h == cur["encoderMap"][layer][i]:
                        continue
                    kc = bytes.fromhex(h)
                    if not can_locked and _has_boot(kc, (0, 2), big_endian=True):
                        skipped.append(f"encoder {i} layer {layer}")
                        continue
                    for cw, off in ((0, 0), (1, 2)):
                        v.vial(0x04, layer, i, cw, kc[off], kc[off + 1])
                        writes += 1
        if "qmkSettings" in d["changed"]:
            for qsid, h in want["qmkSettings"].items():
                if cur["qmkSettings"].get(qsid) != h:
                    q = int(qsid)
                    v.vial(0x0B, q & 0xFF, q >> 8, *bytes.fromhex(h)[:REPORT - 4])
                    writes += 1
        if "lighting" in d["changed"]:
            v.via(0x07, 0x41, *bytes.fromhex(want["lighting"]))
            v.via(0x09)
            writes += 2
        for kind, (_get, setop, size, fw) in ENTRIES.items():
            if kind not in d["changed"]:
                continue
            for idx, h in enumerate(want.get(kind) or []):
                if h is None or h == cur[kind][idx]:
                    continue
                data = bytes.fromhex(h)[:size]
                if not can_locked and _has_boot(data, fw):
                    skipped.append(f"{kind} {idx}")
                    continue
                v.vial(0x0D, setop, idx, *data)
                writes += 1
        if "macros" in d["changed"]:
            if can_locked:
                writes += v.write_chunks(0x0F, bytes.fromhex(cur["macros"]), bytes.fromhex(want["macros"]))
            else:
                skipped.append("macros")
    finally:
        if unlocked_here:
            v.lock()
    return {"changed": d["changed"], "skipped": skipped, "dropped": d["dropped"], "writes": writes}


def geometry(keyboard_json: Path) -> tuple[int, int, int]:
    """(matrix rows, cols, encoders) as the firmware sees them: split boards double the rows, and the right half
    mirrors the left's encoders unless it defines its own."""
    kb = json.loads(keyboard_json.read_text())
    pins = kb.get("matrix_pins") or {}
    rows, cols = len(pins.get("rows") or []), len(pins.get("cols") or [])
    enc = len((kb.get("encoder") or {}).get("rotary") or [])
    split = (kb.get("split") or {})
    if split.get("enabled") or "split" in kb:
        rows *= 2
        right = ((split.get("encoder") or {}).get("right") or {}).get("rotary")
        enc += len(right) if right is not None else enc
    return rows, cols, enc


class Store:
    def __init__(self, folder: Path, keep: int = 30):
        self.folder, self.keep = folder, keep

    def save(self, b: dict) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        p = self.folder / (time.strftime("vial-%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}.json")
        p.write_text(json.dumps(b, indent=1))
        for old in self.list()[self.keep:]:
            old.unlink(missing_ok=True)
        return p

    def list(self) -> list[Path]:
        return sorted(self.folder.glob("vial-*.json"), reverse=True) if self.folder.exists() else []

    def load(self, name: str | None = None) -> tuple[Path, dict] | None:
        files = self.list()
        if name:
            files = [p for p in files if p.name == name]
        return (files[0], json.loads(files[0].read_text())) if files else None
