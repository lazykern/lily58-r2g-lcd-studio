"""Companion checks: parsers on real command output formats, and the packets it builds fed to the *compiled* firmware
receive code (raw_hid_receive_kb pulled out of codegen.STATE_C), so both ends are proven to agree on every offset.

    python3 test_companion.py        (needs gcc)
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "companion"))
import lily58_lcd_companion as comp  # noqa: E402

from studio import codegen  # noqa: E402

# ---- parsers ---------------------------------------------------------------------------------------------------------
assert comp.parse_wpctl("Volume: 0.45") == (45, False)
assert comp.parse_wpctl("Volume: 1.00 [MUTED]") == (100, True)
assert comp.parse_wpctl("garbage") is None
assert comp.parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 250 kB\n") == 75
NET = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0
  wlan0: 1000 5 0 0 0 0 0 0 2000 6 0 0 0 0 0 0
 docker0: 500 5 0 0 0 0 0 0 500 6 0 0 0 0 0 0
  eth0: 10 5 0 0 0 0 0 0 20 6 0 0 0 0 0 0
"""
assert comp.parse_net_dev(NET) == (1010, 2020)
assert comp.parse_pactl_volume("Volume: front-left: 36044 /  55% / -15.00 dB,   front-right: 36044 /  55% / -15.00 dB") == 55
assert comp.parse_pactl_mute("Mute: yes") is True and comp.parse_pactl_mute("Mute: no") is False and comp.parse_pactl_mute("") is None
assert comp.parse_amixer("  Front Left: Playback 40 [61%] [on]\n") == (61, False)
assert comp.parse_amixer("  Mono: Capture 0 [0%] [off]") == (0, True)
import tempfile as _tf
with _tf.TemporaryDirectory() as _d:
    _img = Path(_d) / "a b.png"
    _img.write_bytes(b"PNG")
    assert comp._read_art_url("file://" + str(_img).replace(" ", "%20")) == b"PNG"
    assert comp._read_art_url("ftp://x") is None
assert comp.ascii_text("  café\n  ☃ song  by   me  ") == b"cafe song by me"
assert comp.ascii_text("A・B 【MV】 ★ +25°C \u200b🎵 €5") == b"A B [MV] * +25C EUR5"
assert comp.ascii_text("Ørsted Straße Łódź") == b"Orsted Strasse Lodz"
if sys.platform == "darwin" or comp._unidecode:
    assert b"?" not in comp.ascii_text("YOASOBI - 夜に駆ける")
    assert b"?" not in comp.ascii_text("สวัสดีครับ")
    assert comp.ascii_text("한국어") != b""
else:
    assert b"?" in comp.ascii_text("สวัสดี")  # no transliterator: marked, not silently blank
if sys.platform == "darwin":
    assert b"?" not in comp.ascii_text("YOASOBI - 夜に駆ける")
    assert b"?" not in comp.ascii_text("สวัสดีครับ")
    assert comp.ascii_text("サニーボーイ・ラプソディ") == b"saniboi rapusodi"
assert len(comp.ascii_text("x" * 100)) == 28
assert [s["id"] for s in comp.load_slots(Path(__file__).resolve().parent.parent / "companion" / "slots.example.toml")] == [0, 1, 2, 3]
slots = comp.load_slots(Path("/nonexistent.toml"))
assert slots == comp.DEFAULT_SLOTS
with tempfile.TemporaryDirectory() as td:
    cfg = Path(td) / "c.toml"
    cfg.write_text('[[slot]]\nid = 2\ncmd = "~/x"\nevery = 5\n[[slot]]\nid = 9\ncmd = "bad slot"\n[[slot]]\nid = 1\n')
    got = comp.load_slots(cfg)
    assert [s["id"] for s in got] == [2] and got[0]["cmd"].endswith("/x") and not got[0]["cmd"].startswith("~"), got

# ---- packets -> compiled firmware receiver ---------------------------------------------------------------------------
src = "\n".join(codegen.STATE_C)
src = src[src.index("typedef struct __attribute__((packed)) {"):src.index("static void studio_sync_slave")]
harness = r"""
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
enum { id_unhandled = 0xFF };
static uint32_t now_ms;
static uint32_t timer_read32(void) { return now_ms; }
""" + src + r"""
static void hex_in(uint8_t *buf, const char *h) { for (int i = 0; i < 32; i++) { unsigned v; sscanf(h + 2 * i, "%2x", &v); buf[i] = v; } }
int main(int argc, char **argv) {
    now_ms = 1234;
    for (int i = 1; i < argc; i++) {
        uint8_t buf[32];
        hex_in(buf, argv[i]);
        raw_hid_receive_kb(buf, 32);
        printf("reply %02x %02x\n", buf[0], buf[1]);
    }
    printf("year %u month %u day %u wday %u cpu %u ram %u temp %u vol %u mic %u media %u pos %u down %u up %u sod %lu rx %lu seen %d\n",
           st.year, st.month, st.day, st.wday, st.cpu, st.ram, st.temp, st.vol, st.mic_mute, st.media, st.media_pos, st.net_down,
           st.net_up, (unsigned long)host_sod, (unsigned long)host_rx, host_seen);
    for (int i = 0; i < 4; i++) printf("slot%d '%s'\n", i, slot_text[i]);
    printf("dirty %u\n", slot_dirty);
    return 0;
}
"""
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "fw.c").write_text(harness)
    subprocess.run(["gcc", "-Wall", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-o", f"{td}/fw", f"{td}/fw.c"], check=True)

    stats = comp.Stats.__new__(comp.Stats)  # no threads / no real system reads
    stats.cpu, stats.ram, stats.temp, stats.vol, stats.mic_muted = 37, 81, 62, 55, True
    stats.media, stats.media_pos, stats.net_down, stats.net_up = 1, 42, 70000, 321  # net_down above 0xFFFF must clamp
    t = time.struct_time((2026, 12, 4, 13, 45, 59, 4, 338, -1))
    pkts = [comp.stats_packet(t, stats).hex(), comp.text_packet(2, "Hello ☃ world").hex(), comp.text_packet(0, "").hex()]
    out = subprocess.run([f"{td}/fw", *pkts, "00" * 32], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[:3] == ["reply 5c ac"] * 3, out        # the three companion packets are acked
    assert out[3] == "reply ff 00", out                # anything else is "unhandled"
    # tm_wday is 0 = Monday in python, the same convention as codegen.WDAYS
    assert out[4] == ("year 2026 month 12 day 4 wday 4 cpu 37 ram 81 temp 62 vol 55 mic 1 media 1 pos 42 down 65535 up 321 "
                      "sod 49559 rx 1234 seen 1"), out[4]
    assert out[5:] == ["slot0 ''", "slot1 ''", "slot2 'Hello world'", "slot3 ''", "dirty 5"], out[5:]

    # malformed packets must not touch state: bad slot, over-long text, wrong version
    bad = bytearray(32); bad[0], bad[1], bad[2], bad[3] = comp.HID_ID, 2, 7, 3
    long_ = bytearray(32); long_[0], long_[1], long_[2], long_[3] = comp.HID_ID, 2, 1, 29
    wrongtype = bytearray(32); wrongtype[0], wrongtype[1] = comp.HID_ID, 9
    out = subprocess.run([f"{td}/fw", bad.hex(), long_.hex(), wrongtype.hex()], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[:3] == ["reply ff 02", "reply ff 02", "reply ff 09"] or all(l.startswith("reply ff") for l in out[:3]), out
    assert "seen 0" in out[3] and "dirty 0" in out[-1], out

# ---- cover art: companion encoder -> compiled 0xFC receiver (palette byte order, pixel indices, accent, size clamp) ----
cover_main = r"""
#define STUDIO_COVER_ENABLE 1
#define STUDIO_COVER_DRAW 1
#define STUDIO_COVER_W 4
#define STUDIO_COVER_H 3
#define STUDIO_COVER 0
""" + harness.split("static void hex_in")[0].replace("static uint32_t timer_read32", "static bool transaction_rpc_send(int id, uint8_t len, const void *p) { (void)id; (void)len; (void)p; return true; }\nstatic uint32_t timer_read32") + r"""
static void hex_in(uint8_t *buf, const char *h) { for (int i = 0; i < 32; i++) { unsigned v; sscanf(h + 2 * i, "%2x", &v); buf[i] = v; } }
int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) { uint8_t buf[32]; hex_in(buf, argv[i]); raw_hid_receive_kb(buf, 32); if (buf[1] != 0xAC) printf("nack %d\n", i); }
    printf("wh %u %u ready %d gen %u acc %d %u %u\n", cover_w, cover_h, cover_ready, cover_gen, cover_acc_ok, cover_h_acc, cover_s_acc);
    for (int i = 0; i < STUDIO_COVER_W * STUDIO_COVER_H; i++) { const uint8_t *c = (const uint8_t *)&cover_pal[cover_pix[i]]; printf("%02x%02x ", c[0], c[1]); }
    printf("\n");
    return 0;
}
"""
import io
from PIL import Image
cols = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]
img = Image.new("RGB", (4, 3))
img.putdata([cols[(x + y) % 4] for y in range(3) for x in range(4)])
buf = io.BytesIO(); img.save(buf, format="PNG")
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "cover.c").write_text(cover_main)
    subprocess.run(["gcc", "-Wall", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-unused-but-set-variable",
                    "-o", f"{td}/cover", f"{td}/cover.c"], check=True)
    pkts = comp.encode_cover_packets(buf.getvalue(), 4, 3, 7)
    assert all(len(p) == 32 for p in pkts)
    out = subprocess.run([f"{td}/cover", *[p.hex() for p in pkts]], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0].startswith("wh 4 3 ready 1 gen 7 acc 1 "), out
    rgb565 = lambda r, g, b: f"{((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3):04x}"  # big-endian bytes, as QP pushes them
    assert out[1].split() == [rgb565(*cols[(x + y) % 4]) for y in range(3) for x in range(4)], out[1]
    oversize = struct.pack("<BBBBHHB", 0xFC, 0x01, 200, 200, 512, 0, 1).ljust(32, b"\0")
    out = subprocess.run([f"{td}/cover", oversize.hex(), bytes([0xFC, 4, 1]).ljust(32, b"\0").hex()], capture_output=True, text=True, check=True).stdout
    assert out.startswith("wh 4 3 ready 1"), "a too-large header is clamped to the compiled buffer size"
    # A song with no artwork sends a 0x0 header, which the firmware reads as "no cover": the previous song's
    # picture must not stay on the screen when the next track has none.
    clear = comp.clear_cover_packets(9)
    assert len(clear) == 2 and all(len(p) == 32 for p in clear)
    out = subprocess.run([f"{td}/cover", *[p.hex() for p in clear]], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0].startswith("wh 0 0 ready 0 gen 9 "), out
print("OK  companion: parsers, config, packets + cover art accepted by the compiled firmware receiver")
