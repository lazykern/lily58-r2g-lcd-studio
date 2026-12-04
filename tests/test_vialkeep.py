"""Vial keymap preservation: HID backup/restore against a simulated Vial keyboard (lock + QK_BOOT firewall as in
vial-qmk), the flash flow putting back what a reset wiped, and the generated via_init_kb() fingerprint logic compiled
on the host with stub QMK headers.

    python3 test_vialkeep.py
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import json
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from studio import codegen
from studio import server
from studio import vialkeep

ROWS, COLS, ENC, LAYERS = 10, 6, 2, 4
SIZES = {"tapDance": (10, 4), "combos": (10, 4), "keyOverrides": (10, 2), "altRepeat": (6, 2)}


class FakeVial:
    """Raw-HID side of vial-qmk's via.c / vial.c for the commands vialkeep uses."""

    def __init__(self, uid=b"\x61\xa3\x70\xea\xd8\xf2\x6f\x5b", half="L"):
        self.uid, self.half, self.unlocked, self.polls, self.cmds = uid, half, False, 0, []
        self.rgb, self.rgb_saved, self.vialrgb = bytearray(b"\x02\x00\x80\x00\xff\xc8"), None, True
        self.factory()

    def factory(self):  # what eeconfig_init_via() + qmk_settings_reset() leave behind
        self.keymap = bytearray((i % 251) for i in range(LAYERS * ROWS * COLS * 2))
        self.enc = [[bytearray(b"\x00\x80\x00\x81") for _ in range(ENC)] for _ in range(LAYERS)]
        self.layout = bytearray(4)
        self.macros = bytearray(200)
        self.entries = {k: [bytearray(n) for _ in range(c)] for k, (n, c) in SIZES.items()}
        self.qs = {1: bytearray(b"\xc8\x00"), 2: bytearray(b"\x00"), 7: bytearray(b"\x05\x00\x00\x00")}

    def firewall(self, kc):
        return 0 if kc == vialkeep.QK_BOOT and not self.unlocked else kc

    def __call__(self, pkt):
        m = bytearray(pkt)
        self.cmds.append(bytes(m[:3]))
        c = m[0]
        if c == 0x01:
            m[1:3] = (12).to_bytes(2, "big")
        elif c == 0x11:
            m[1] = LAYERS
        elif c in (0x12, 0x13, 0x0E, 0x0F):
            off, n = (m[1] << 8) | m[2], m[3]
            buf = self.keymap if c in (0x12, 0x13) else self.macros
            if c in (0x13, 0x0F):
                if c == 0x0F and not self.unlocked:
                    return bytes(m)
                buf[off:off + n] = m[4:4 + n]
            else:
                m[4:4 + n] = buf[off:off + n]
        elif c == 0x02 and m[1] == 0x02:
            m[2:6] = self.layout
        elif c == 0x03 and m[1] == 0x02:
            self.layout[:] = m[2:6]
        elif c == 0x0C:
            m[1] = 16
        elif c == 0x0D:
            m[1:3] = len(self.macros).to_bytes(2, "big")
        elif c == 0xFE:
            return self.vial(m)
        elif c == 0x08 and self.vialrgb and m[1] == 0x40:
            m[2:5] = b"\x01\x00\xc8"
        elif c == 0x08 and self.vialrgb and m[1] == 0x41:
            m[2:8] = self.rgb
        elif c == 0x07 and self.vialrgb and m[1] == 0x41:
            self.rgb[:] = m[2:8]
        elif c == 0x09 and self.vialrgb:
            self.rgb_saved = bytes(self.rgb)
        elif c == 0xFD and self.half:  # studio ping: byte 12 = which half (absent on stock/older firmware)
            m[1], m[12] = 0xAC, ord(self.half)
        else:
            m[0] = 0xFF
        return bytes(m)

    def vial(self, m):
        sub = m[1]
        if sub == 0x00:
            out = bytearray(32)
            out[0:4] = (6).to_bytes(4, "little")
            out[4:12] = self.uid
            return bytes(out)
        if sub == 0x03:
            return bytes(self.enc[m[2]][m[3]]) + bytes(28)
        if sub == 0x04:
            kc = self.firewall((m[5] << 8) | m[6])
            self.enc[m[2]][m[3]][m[4] * 2:m[4] * 2 + 2] = kc.to_bytes(2, "big")
            return bytes(m)
        if sub == 0x05:
            return bytes([int(self.unlocked), 0]) + b"\xff" * 30
        if sub == 0x06:
            self.polls = 0
            return bytes(m)
        if sub == 0x07:
            self.polls += 1
            if self.polls >= 3:  # the user holds the unlock keys
                self.unlocked = True
            return bytes([int(self.unlocked), 0, 0]) + bytes(29)
        if sub == 0x08:
            self.unlocked = False
            return bytes(m)
        if sub == 0x09:
            gt = m[2] | (m[3] << 8)
            out = bytearray(b"\xff" * 32)
            for i, q in enumerate(q for q in sorted(self.qs) if q > gt):
                out[i * 2:i * 2 + 2] = q.to_bytes(2, "little")
            return bytes(out)
        if sub == 0x0A:
            q = m[2] | (m[3] << 8)
            return bytes([0]) + bytes(self.qs[q]) + bytes(31 - len(self.qs[q]))
        if sub == 0x0B:
            q = m[2] | (m[3] << 8)
            self.qs[q][:] = m[4:4 + len(self.qs[q])]
            return bytes([0]) + bytes(31)
        if sub == 0x0D:
            op = m[2]
            if op == 0x00:
                out = bytearray(32)
                out[0:4] = bytes(SIZES[k][1] for k in ("tapDance", "combos", "keyOverrides", "altRepeat"))
                return bytes(out)
            for kind, (get, setop, size, fw) in vialkeep.ENTRIES.items():
                if op == get:
                    return bytes([0]) + bytes(self.entries[kind][m[3]]) + bytes(31 - size)
                if op == setop:
                    e = bytearray(m[4:4 + size])
                    for o in fw:
                        e[o:o + 2] = self.firewall(int.from_bytes(e[o:o + 2], "little")).to_bytes(2, "little")
                    self.entries[kind][m[3]][:] = e
                    return bytes([0]) + bytes(31)
        return bytes(m)

    def customise(self):  # a user's Vial edits, including a Bootloader key and a macro
        self.keymap[0:4] = b"\x00\x29\x00\x3a"
        self.keymap[300:302] = vialkeep.QK_BOOT.to_bytes(2, "big")
        self.enc[1][0][:] = b"\x00\xe9\x00\xea"
        self.layout[3] = 1
        self.macros[0:6] = b"\x01\x04hi\x00\x00"
        self.entries["tapDance"][0][0:4] = b"\x04\x00\x05\x00"
        self.entries["combos"][1][0:10] = b"\x04\x00\x05\x00\x00\x00\x00\x00\x00\x7c"
        self.qs[1][:] = b"\x2c\x01"
        self.rgb[:] = b"\x06\x00\x40\x55\xff\x96"  # breathing, slow, green


def is_write(c: bytes) -> bool:
    return c[0] in (0x03, 0x07, 0x09, 0x0F, 0x13) or (c[0] == 0xFE and (c[1] in (0x04, 0x0B) or (c[1] == 0x0D and c[2] in (2, 4, 6, 8))))


def state(dev):
    return vialkeep.read_all(vialkeep.Vial(dev), ROWS, COLS, ENC)


# ---- read / diff / restore -------------------------------------------------------------------------------------------
assert vialkeep.geometry(server.QMK_HOME / "keyboards" / server.KEYBOARD / "keyboard.json") == (ROWS, COLS, ENC)
dev = FakeVial()
dev.customise()
saved = state(dev)
assert saved["uid"] == dev.uid.hex() and saved["layers"] == LAYERS and len(saved["keymap"]) == LAYERS * ROWS * COLS * 4
assert sorted(saved["qmkSettings"]) == ["1", "2", "7"] and saved["qmkSettings"]["1"].startswith("2c01")
d = vialkeep.diff(state(dev), saved)
assert (d["changed"], d["needsUnlock"], d["dropped"]) == ([], False, [])

dev.factory()  # what a fresh build's first boot does today
d = vialkeep.diff(state(dev), saved)
assert set(d["changed"]) == {"keymap", "layoutOptions", "encoderMap", "qmkSettings", "tapDance", "combos", "macros"} and d["needsUnlock"], d
res = vialkeep.restore(vialkeep.Vial(dev), state(dev), saved)
assert res["skipped"] == ["combos 1", "macros"], res  # QK_BOOT combo output and macros wait for an unlock
after = state(dev)
assert after["keymap"] == saved["keymap"], "keymap writes need no unlock, QK_BOOT included (set_buffer has no firewall)"
assert vialkeep.diff(after, saved)["changed"] == ["combos", "macros"]
assert not dev.unlocked
waited = []
res = vialkeep.restore(vialkeep.Vial(dev), state(dev), saved, allow_unlock=True, on_wait=lambda: waited.append(1))
assert res["skipped"] == [] and waited and not dev.unlocked, (res, "relocks after restoring")
assert vialkeep.diff(state(dev), saved)["changed"] == []
n = len(dev.cmds)
assert vialkeep.restore(vialkeep.Vial(dev), state(dev), saved)["writes"] == 0
assert not any(is_write(c) for c in dev.cmds[n:]), "no writes when equal"

assert saved["lighting"] == "06004055ff96"
wiped = FakeVial()
wiped.customise()
wiped.rgb[:] = b"\x02\x00\x80\x00\xff\xc8"  # a full EEPROM wipe also resets the lighting
assert vialkeep.diff(state(wiped), saved)["changed"] == ["lighting"]
vialkeep.restore(vialkeep.Vial(wiped), state(wiped), saved)
assert wiped.rgb.hex() == saved["lighting"] and wiped.rgb_saved == bytes(wiped.rgb), "set, then saved to EEPROM"
norgb = FakeVial()
norgb.vialrgb = False
assert state(norgb)["lighting"] is None
assert "lighting" not in vialkeep.diff(state(norgb), dict(state(norgb), lighting="06004055ff96"))["changed"]
assert "lighting" not in vialkeep.diff(state(wiped), {k: v for k, v in saved.items() if k != "lighting"})["changed"], "older backups"

other = FakeVial(uid=b"\x00" * 8)
try:
    vialkeep.diff(state(other), saved)
    raise AssertionError("a backup of another keyboard must not be restored")
except vialkeep.VialError as exc:
    assert "uid" in str(exc)

# ---- flash flow: backup before, restore after ------------------------------------------------------------------------
tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-vial-"))
server.DATA_DIR, server.BUILDS_DIR, server.LAYOUTS_DIR = tmp, tmp / "builds", tmp / "layouts"
server.UF2_PATH = tmp / "fw.uf2"
server.UF2_PATH.write_bytes(b"FW")
server.VIAL_RECONNECT = 8
drive = tmp / "RPI-RP2"
left, right = FakeVial(half="L"), FakeVial(half="R")  # same Vial UID, separate EEPROMs
left.customise()
right_before = state(right)
usb = {"dev": left}
server._open_vial = lambda: ((usb["dev"], lambda: None) if usb["dev"] else (None, None))
server._kb_on_usb = lambda: usb["dev"] is not None
server.find_rp2_drive = lambda timeout: next((drive for _ in range(int(timeout / 0.05)) if (drive / "INFO_UF2.TXT").exists() or time.sleep(0.05)), None)


def bootloader(halves, reset: bool, back=None):  # each half: off USB, takes the file, reboots onto USB (reset or not)
    for dev in halves:
        time.sleep(0.2)
        usb["dev"] = None
        drive.mkdir(exist_ok=True)
        (drive / "INFO_UF2.TXT").write_text("UF2")
        while not list(drive.glob("*.uf2")):
            time.sleep(0.05)
        shutil.rmtree(drive)
        if reset:
            dev.factory()
        time.sleep(0.3)
        usb["dev"] = dev
    if back:  # the user moves the cable back to their usual half
        time.sleep(1.5)
        usb["dev"] = back


def flash(halves, reset: bool, back=None, **body) -> tuple[dict, set]:
    threading.Thread(target=bootloader, args=(halves, reset, back), daemon=True).start()
    server.start_flash(None, len(halves), **body)
    msgs, end = set(), time.monotonic() + 20
    while server.flash_state["state"] not in ("done", "error") and time.monotonic() < end:
        msgs.add(server.flash_state["message"])
        time.sleep(0.05)
    return dict(server.flash_state), msgs


st, _ = flash([left], reset=False)
assert st["state"] == "done" and "Vial keymap kept" in st["message"], st
assert len(server.vial_store().list()) == 1
st, _ = flash([left], reset=True)
assert st["state"] == "done" and "restored, except" in st["message"] and st.get("vialUnlock"), st
assert vialkeep.diff(state(left), saved)["changed"] == ["combos", "macros"]

httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/vial/restore", method="POST",
                             data=json.dumps({"unlock": True}).encode(), headers={"X-Studio": "1", "Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=20) as r:
    out = json.loads(r.read())
assert out["ok"] and out["remaining"] == [] and set(out["changed"]) == {"combos", "macros"} and out["half"] == "L", out
assert vialkeep.diff(state(left), saved)["changed"] == []
httpd.shutdown()

# both halves: the right half reboots last and is on USB first; it must not be compared or written to
right.half = "R"
st, msgs = flash([left, right], reset=False, back=left)
assert st["state"] == "done" and "Vial keymap kept" in st["message"], st
assert any("Plug the USB cable into the left half" in m for m in msgs), msgs
assert vialkeep.diff(state(right), right_before)["changed"] == [] and not any(is_write(c) for c in right.cmds), "the other half is left alone"
st, msgs = flash([left, right], reset=True, back=left)
assert st["state"] == "done" and "restored" in st["message"], st
assert vialkeep.diff(state(left), saved)["changed"] == ["combos", "macros"] and vialkeep.diff(state(right), right_before)["changed"] == []

# a backup from firmware that can't report its half (first flash with this feature, or stock): never auto-restored
left.half = None
before = len(left.cmds)
st, _ = flash([left], reset=True)
assert st["state"] == "done" and "couldn't say which half" in st["message"], st
assert not any(is_write(c) for c in left.cmds[before:]), "nothing written"
left.half = "L"

# sync option: both halves end up with the keymap of the half that was on USB before flashing, in either order
time.sleep(0.5)
usb["dev"] = left
replaced = server.vial_replaced_store()
right.factory()
right_old = state(right)
assert vialkeep.diff(right_old, state(left))["changed"], "the halves start out different"
st, msgs = flash([left, right], reset=False, back=left, vial_sync=True)
assert st["state"] == "done" and "Right half: Vial keymap copied from the left half" in st["message"] and "Left half: Vial keymap kept" in st["message"], st
assert any("Plug the USB cable into the left half" in m for m in msgs), msgs
assert vialkeep.diff(state(right), state(left))["changed"] == [], "right half now matches the left"
assert len(replaced.list()) == 1 and json.loads(replaced.list()[0].read_text())["keymap"] == right_old["keymap"], "what the right half had is kept"
assert server.vial_store().load()[1]["half"] == "L", "Restore still picks the real backup, not the replaced copy"
left.customise()
st, msgs = flash([left, right], reset=True, back=left, vial_sync=True)
assert st["state"] == "done" and "Right half:" in st["message"] and "Left half:" in st["message"], st
assert state(right)["keymap"] == state(left)["keymap"] == server.vial_store().load()[1]["keymap"] != right_old["keymap"], "a resetting flash puts the keymap back on both halves"


def sync(move_to=None, after=1.0) -> tuple[dict, set]:
    if move_to:
        threading.Thread(target=lambda: (time.sleep(after), usb.__setitem__("dev", move_to)), daemon=True).start()
    server.start_vial_sync()
    msgs, end = set(), time.monotonic() + 20
    while server.flash_state["state"] not in ("done", "error") and time.monotonic() < end:
        msgs.add(server.flash_state["message"])
        time.sleep(0.05)
    return dict(server.flash_state), msgs


# Sync to other half: back up the half on USB, wait for the cable to move, copy onto the other half
right.factory()
usb["dev"] = left
st, msgs = sync(move_to=right)
assert st["state"] == "done" and "Backed up the left half" in st["message"] and "copied from the left half" in st["message"], st
assert any("Plug the USB cable into the right half to copy" in m for m in msgs), msgs
assert state(right)["keymap"] == state(left)["keymap"]
try:
    server.start_vial_sync(); server.start_vial_sync()
    raise AssertionError("one job at a time")
except server.BuildBusy:
    pass
while server.flash_state["state"] not in ("done", "error"):
    time.sleep(0.05)
usb["dev"] = left
reconnect, server.VIAL_RECONNECT = server.VIAL_RECONNECT, 1.5
st, _ = sync()
assert st["state"] == "done" and "wasn't synced" in st["message"], st
server.VIAL_RECONNECT = reconnect
left.half = None
st, _ = sync()
assert st["state"] == "error" and "can't say which half" in st["message"], st
left.half = "L"

# stock firmware has a bigger macro buffer (no studio user datablock): macros still come back if they fit
small = dict(saved)
small["macros"] = vialkeep.fit_macros(saved["macros"], 120, saved["macroCount"])
d = vialkeep.diff(small, saved)
assert d["dropped"] == [] and d["want"]["macros"][:12] == saved["macros"][:12] and len(d["want"]["macros"]) == 240
assert vialkeep.diff(dict(small, macros="00" * 3), saved)["dropped"], "too big for the buffer: dropped, not refused"

usb["dev"] = None
st, _ = flash([left], reset=False)
assert st["state"] == "done" and "No Vial backup" in st["message"], st
real_open = server._open_vial
server._open_vial = lambda: (None, None)  # plugged in, but Vial.app holds it exclusively
usb["dev"] = left
server.start_flash(None, 1)
end = time.monotonic() + 5
while server.flash_state["state"] not in ("done", "error") and time.monotonic() < end:
    time.sleep(0.05)
assert server.flash_state["state"] == "error" and "Vial.app" in server.flash_state["message"], server.flash_state
server._open_vial = lambda: ((lambda pkt: None), lambda: None)
server.start_flash(None, 1)
end = time.monotonic() + 5
while server.flash_state["state"] not in ("done", "error") and time.monotonic() < end:
    time.sleep(0.05)
assert server.flash_state["state"] == "error" and "Nothing was flashed" in server.flash_state["message"], server.flash_state
server._open_vial = real_open
st, _ = flash([left], reset=True, vial_backup=False)
assert st["state"] == "done" and "Vial" not in st["message"], st

# ---- generated via_init_kb(): keep Vial data only for a matching studio build -----------------------------------------
cc = shutil.which("cc") or shutil.which("gcc")
if cc:
    stub = tmp / "stub"
    stub.mkdir()
    (stub / "via.h").write_text("#include <stdbool.h>\nbool via_eeprom_is_valid(void); void via_eeprom_set_valid(bool v);\n")
    (stub / "eeprom.h").write_text("#include <stdint.h>\nvoid eeprom_read_block(void *d, const void *a, uint32_t n);\n")
    (stub / "dynamic_keymap.h").write_text("#include <stdint.h>\nuint8_t dynamic_keymap_macro_get_count(void); uint16_t dynamic_keymap_macro_get_buffer_size(void);\n")
    (stub / "nvm_eeprom_eeconfig_internal.h").write_text("#define EECONFIG_SIZE (37 + EECONFIG_USER_DATA_SIZE)\n")
    (stub / "nvm_eeprom_via_internal.h").write_text("#define VIA_EEPROM_MAGIC_ADDR (EECONFIG_SIZE)\n#define VIA_EEPROM_CONFIG_END (VIA_EEPROM_MAGIC_ADDR + 4)\n")
    harness = """
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
static uint8_t ee[4096];
static bool user_valid;
uint32_t eeconfig_read_user_datablock(void *d, uint32_t off, uint32_t n) { if (user_valid) memcpy(d, ee + 37 + off, n); else memset(d, 0, n); return n; }
uint32_t eeconfig_update_user_datablock(const void *d, uint32_t off, uint32_t n) { user_valid = true; memcpy(ee + 37 + off, d, n); return n; }
void eeprom_read_block(void *d, const void *a, uint32_t n) { memcpy(d, ee + (uintptr_t)a, n); }
static uint8_t build_id[3];
bool via_eeprom_is_valid(void) { return !memcmp(ee + 37 + EECONFIG_USER_DATA_SIZE, build_id, 3); }
void via_eeprom_set_valid(bool v) { if (v) memcpy(ee + 37 + EECONFIG_USER_DATA_SIZE, build_id, 3); else memset(ee + 37 + EECONFIG_USER_DATA_SIZE, 0xFF, 3); }
uint8_t dynamic_keymap_macro_get_count(void) { return 16; }
uint16_t dynamic_keymap_macro_get_buffer_size(void) { return MACRO_SIZE; }
%s
static void via_init(void) {  /* vial-qmk: via_init_kb(), then reset unless valid */
    via_init_kb();
    if (!via_eeprom_is_valid()) { via_eeprom_set_valid(false); ee[4000] = 0; via_eeprom_set_valid(true); }
}
int main(int argc, char **argv) {
    FILE *f = fopen(argv[1], "rb"); if (f) { fread(ee, 1, sizeof ee, f); fread(&user_valid, 1, 1, f); fclose(f); }
    build_id[0] = argv[2][0]; build_id[1] = 1; build_id[2] = 2;
    if (argc > 3) memset(ee + 37 + EECONFIG_USER_DATA_SIZE, 0xFF, 3);  /* a reset was cut off half way */
    ee[4000] = ee[4000] ? ee[4000] : 0;
    via_init();
    studio_via_fp_save();
    printf("%%d\\n", ee[4000]);
    ee[4000] = 7;  /* the user's Vial edit */
    f = fopen(argv[1], "wb"); fwrite(ee, 1, sizeof ee, f); fwrite(&user_valid, 1, 1, f); fclose(f);
    return 0;
}
""" % "\n".join(codegen.VIA_KEEP_C)

    def compile_fw(name, *defs):
        src = tmp / f"{name}.c"
        src.write_text(harness)
        out = tmp / name
        subprocess.run([cc, "-std=c11", "-w", "-I", str(stub), "-o", str(out), str(src), "-DEECONFIG_USER_DATA_SIZE=512",
                        "-DMATRIX_ROWS=10", "-DMATRIX_COLS=6", "-DMACRO_SIZE=900", *defs], check=True)
        return out

    ee = tmp / "eeprom.bin"
    fw_a = compile_fw("a", "-DDYNAMIC_KEYMAP_LAYER_COUNT=4", "-DSTUDIO_QMK_FP=0x1234UL")
    fw_b = compile_fw("b", "-DDYNAMIC_KEYMAP_LAYER_COUNT=4", "-DSTUDIO_QMK_FP=0x1234UL", "-DNUM_ENCODERS=2")
    fw_c = compile_fw("c", "-DDYNAMIC_KEYMAP_LAYER_COUNT=5", "-DSTUDIO_QMK_FP=0x1234UL", "-DNUM_ENCODERS=2")
    fw_d = compile_fw("d", "-DDYNAMIC_KEYMAP_LAYER_COUNT=4", "-DSTUDIO_QMK_FP=0x9999UL", "-DNUM_ENCODERS=2")

    def boot(fw, build, *extra):
        return subprocess.run([str(fw), str(ee), build, *extra], capture_output=True, text=True, check=True).stdout.strip()

    assert boot(fw_b, "A") == "0", "first studio firmware: nothing stored yet, Vial resets as before"
    assert boot(fw_b, "B") == "7", "new build, same EEPROM layout: the Vial edit survives"
    assert boot(fw_b, "C") == "7"
    assert boot(fw_c, "D") == "0", "layer count changed: reset"
    assert boot(fw_c, "E") == "7"
    assert boot(fw_d, "F") == "0", "vial-qmk sources changed: reset"
    assert boot(fw_a, "G") == "0", "encoders differ: reset"
    assert boot(fw_a, "H") == "7"
    assert boot(fw_a, "I", "interrupted") == "0", "a half-finished reset is never accepted"
    assert codegen.LIVE_EE_MAX_ELS * 17 + 19 <= 512 - 4, "live overrides must not reach the fingerprint"

print("OK  vial keymap: HID backup/diff/restore (lock + QK_BOOT firewall), flash keeps/restores it, via_init_kb fingerprint compiled on host")
