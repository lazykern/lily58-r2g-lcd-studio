"""WS4: the device session against the simulated keyboard -- batching, the QK_BOOT firewall, the
undo journal, unlock and `.vil`.

    .venv/bin/python tests/test_kb_session.py

Every assertion here is about packets: `Session(open_link=lambda: fake.send)` makes
`FakeKeyboard.send` the transport, so the session's writes are the same 32-byte reports a real
keyboard would see, and `fake.packets` is the log. The delicate parts are each pinned to the
behaviour they protect:

* 60 changed keys must cost a handful of reports, not 60 (EEPROM wear, and a browser push that
  spans a layer);
* a QK_BOOT keycode must never travel through `0x13` (the firmware rewrites it to `0xFFFF`), must
  go out alone through `0x05`, and must still be there afterwards;
* a cell the firmware drops must come back as `rejected`, not as a silent success;
* undo writes the previous value back through the same verified path;
* a `.vil` save/load/save round trip is byte-identical, and a foreign file is refused.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial import vil
from studio.vial.fake import FakeKeyboard
from studio.vial.session import Invalid, Locked, NotConnected, Session
from studio.vial.upstream.unlocker import Unlocker

MSG_LEN = 32
STATE_KEYS = {"connected", "half", "locked", "protocol", "uid", "capabilities", "layers", "rows",
              "cols", "encoders", "geometry", "keymap", "encoder_map", "layout_options", "dirty",
              "rejected", "catalogRev"}
CAPABILITIES = {"keymap", "macros", "dynamic", "settings", "lighting", "matrix", "bootloader",
                "definition"}
GEOMETRY_KEYS = {"row", "col", "x", "y", "w", "h", "rot", "rx", "ry", "labels", "alt", "encoder"}


class Clock:
    """The session's clock. Nothing here waits in real time: `sleep` advances this instead."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


def session_for(fake, clock=None, **kw):
    """A session on `fake`. The firmware clock is the session clock: the unlock poll interval is
    measured by the firmware and slept by the session, so they have to be the same clock."""

    clock = clock or Clock()
    return Session(open_link=lambda: fake.send, clock=clock, sleep=clock.sleep, **kw)


def make(**kw):
    """A fresh fake keyboard and an open session on it."""

    clock = kw.pop("clock", None) or Clock()
    fake = FakeKeyboard(clock=clock, **kw)
    return session_for(fake, clock).open(), fake


def hold_and_unlock(sess, fake):
    for key in sess.unlock_keys():
        fake.press(*key)
    result = sess.unlock()
    for key in sess.unlock_keys():
        fake.release(*key)
    return result


class StudioFake(FakeKeyboard):
    """`FakeKeyboard` behind a studio firmware's `FD 01` ping, which is how we learn the half."""

    def __init__(self, half="L", **kw):
        self.half = half
        super().__init__(**kw)

    def send(self, dev, packet, retries=1):
        frame = bytes(packet).ljust(MSG_LEN, b"\x00")
        if frame[0] == 0xFD and frame[1] == 0x01:
            self.packets.append(frame)
            reply = bytearray(frame)
            reply[0], reply[1] = 0xFD, 0xAC
            reply[12] = ord(self.half)
            return bytes(reply)
        return super().send(dev, packet, retries)


class StubbornFake(FakeKeyboard):
    """A firmware that acknowledges a batched write and then drops one cell (a tired EEPROM cell)."""

    def __init__(self, cell=(0, 2, 2), **kw):
        self.cell = cell
        super().__init__(**kw)

    def _buffer_write(self, msg, buffer, size, firewall=False):
        saved = bytes(buffer)
        super()._buffer_write(msg, buffer, size, firewall=firewall)
        if buffer is not self._keymap:
            return
        offset, count = (msg[1] << 8) | msg[2], msg[3]
        at = self._keymap_offset(*self.cell)
        if offset <= at < offset + count:
            buffer[at:at + 2] = saved[at:at + 2]


fails = []


def ok(condition, message):
    print(("OK   " if condition else "FAIL ") + message)
    if not condition:
        fails.append(message)


# ------------------------------------------------------------------ connect and the state shape

sess, fake = make()
state = sess.state()

ok(set(state) == STATE_KEYS, f"state() has exactly the contract's keys ({len(state)})")
ok(state["connected"] is True and state["locked"] is True, "a stock keyboard starts locked")
ok(set(state["capabilities"]) == CAPABILITIES, "capabilities has the eight the UI switches on")
ok(state["capabilities"]["lighting"] == "vialrgb" and isinstance(state["capabilities"]["lighting"], str),
   "capabilities.lighting is the definition's lighting mode, as a string")
ok(all(isinstance(state["capabilities"][k], bool) for k in CAPABILITIES - {"lighting"}),
   "the other capabilities are booleans (never None, never missing)")
ok(state["protocol"] == {"via": 9, "vial": 6}, f"protocol versions are read from the device: {state['protocol']}")
ok(state["uid"] == "61a370ead8f26f5b", f"uid is the keyboard's own 8 bytes: {state['uid']}")
ok((state["layers"], state["rows"], state["cols"], state["encoders"]) == (4, 10, 6, 2),
   "layers/rows/cols/encoders come from the device")
ok(isinstance(state["layout_options"], int), "layout_options is an integer")
ok(len(state["keymap"]) == 4 and len(state["keymap"][0]) == 10 and len(state["keymap"][0][0]) == 6,
   "keymap is [layer][row][col]")
ok(state["keymap"][0][0] == [4, 5, 6, 7, 8, 9] and all(isinstance(v, int) for v in state["keymap"][0][0]),
   "keymap holds the raw u16 the firmware stores")
ok(state["keymap"][1][0] == [1] * 6, "layer 1 is transparent on the factory keymap")
ok(state["encoder_map"][0][0] == [0x80, 0x81] and len(state["encoder_map"][0][0]) == 2,
   "encoder_map is [layer][encoder][cw, ccw]")
ok(state["dirty"] == [] and state["rejected"] == [], "nothing is dirty or rejected on a fresh session")
ok(isinstance(state["catalogRev"], str) and len(state["catalogRev"]) >= 8,
   f"catalogRev is a hash of the catalogue inputs: {state['catalogRev']}")

geometry = state["geometry"]
ok(geometry["rows"] == 10 and geometry["cols"] == 6, "geometry carries matrix size")
ok(all(GEOMETRY_KEYS <= set(key) for key in geometry["keys"]), "every geometry key has the UI's fields")
ok(len(geometry["keys"]) == 64 and len(geometry["encoders"]) == 4,
   "60 matrix keys + 4 encoder entries, the geometry WS2 built")
ok([key["row"] for key in geometry["encoders"]] == [None] * 4
   and [key["col"] for key in geometry["encoders"]] == [None] * 4,
   "an encoder has no matrix position: row/col are null (correction 3)")
ok(geometry["width"] > 0 and geometry["height"] > 0, "the drawing extents are positive")

# the catalogue is built once and cached, and its revision moves with its inputs
rev = state["catalogRev"]
catalogue = sess.catalog
ok(len(catalogue["groups"]) == 10 and "basic" in [g["id"] for g in catalogue["groups"]],
   "the keycode catalogue has Vial's ten tabs")
ok(any(entry["id"] == "KC_A" and entry["code"] == 4
       for group in catalogue["groups"] for entry in group["entries"]),
   "the catalogue resolves a keycode to the code the keymap wants")
ok(sess.settings_catalog["supported"] is True and len(sess.settings_catalog["tabs"]) > 0,
   "the settings catalogue reports what this firmware implements")
ok(sess.catalog is catalogue, "the catalogue is built once per session, not once per request")

# half detection rides on the studio firmware's ping
studio_clock = Clock()
studio = StudioFake(half="R", clock=studio_clock)
studio_session = session_for(studio, studio_clock).open()
ok(studio_session.state()["half"] == "R", "the half is read from the firmware's FD 01 ping")
ok(state["half"] == "?", "a firmware without the ping says '?' rather than guessing a half")
studio_session.close()

# ------------------------------------------------------------------ 60 keys in a handful of reports

changes = [{"layer": 1, "row": row, "col": col, "keycode": 0x0400 + row * 6 + col}
           for row in range(10) for col in range(6)]
before = len(fake.packets)
result = sess.apply_keymap(changes)
window = list(fake.packets[before:])
sent = len(window)
ok(result["applied"] == 60 and result["rejected"] == [] and result["ok"] is True,
   f"a 60-cell change set is applied: {result['applied']} cells")
ok(result["packets"] == 5, f"60 keycodes = 5 write reports of 14 cells (got {result['packets']})")
ok(sent <= 12, f"the whole request cost {sent} reports: 5 writes + the read-back, not 60 writes")
ok(fake.keymap[1][0] == [0x400, 0x401, 0x402, 0x403, 0x404, 0x405], "the device really holds them")
ok(sess.state()["keymap"][1][0] == fake.keymap[1][0], "the snapshot follows the device")
ok(fake.keymap[1][9][5] == 0x400 + 59, "the last cell of the layer was written too")
writes = [p for p in window if p[0] == 0x13]
ok(len(writes) == 5 and all(p[3] <= 28 for p in writes), "every batch is one 0x13 of at most 28 bytes")
ok(len(sess.dirty()) == 60, "all 60 changes are in the journal, undoable")

# ------------------------------------------------------------------ idempotent: no write, no packets

before = len(fake.packets)
again = sess.apply_keymap(changes)
ok(again["applied"] == 0 and again["skipped"] == 60 and len(fake.packets) == before,
   "re-sending the same values costs no packets at all (EEPROM wear)")

# ------------------------------------------------------------------ QK_BOOT never rides a batch

boot = {"layer": 0, "row": 0, "col": 0, "keycode": 0x7C00}
before = len(fake.packets)
try:
    sess.apply_keymap([boot])
    raised = None
except Locked as exc:
    raised = exc
ok(raised is not None and raised.status == 409,
   "a QK_BOOT write on a locked keyboard is a 409 before anything is written")
ok(len([p for p in fake.packets[before:] if p[0] in (0x05, 0x13)]) == 0,
   "and it sends no write at all: a locked keyboard is never half-updated")

unlocked = hold_and_unlock(sess, fake)
ok(unlocked["ok"] is True and unlocked["polls"] > 0,
   f"unlock polls the firmware until it opens ({unlocked['polls']} polls)")
ok(unlocked["keys"] == [[0, 0], [1, 0]], "unlock reports the keys the firmware asks for")
ok(sess.state()["locked"] is False, "the snapshot says unlocked")
ok(Unlocker.unlock(sess.kb) is True, "Vial's own unlock call sites reach our handler and succeed")

mixed = ([{"layer": 2, "row": row, "col": col, "keycode": 0x0410 + row * 6 + col}
          for row in range(10) for col in range(6)] + [boot])
before = len(fake.packets)
result = sess.apply_keymap(mixed)
batch_packets = [p for p in fake.packets[before:] if p[0] == 0x13]
single_packets = [p for p in fake.packets[before:] if p[0] == 0x05]
ok(result["ok"] is True and result["applied"] == 61, "the mixed change set applies in full")
ok(len(single_packets) == 1 and single_packets[0][1:4] == b"\x00\x00\x00",
   "QK_BOOT goes out alone, through 0x05, for exactly its own cell")
ok(single_packets[0][4:6] == b"\x7c\x00", "and the report carries the bootloader keycode itself")
ok(all(b"\x7c\x00" not in p[4:4 + p[3]] for p in batch_packets),
   "no 0x13 batch ever carried QK_BOOT (the firmware would rewrite it to 0xFFFF)")
ok(fake.keymap[0][0][0] == 0x7C00, "the bootloader keycode survived on the keyboard")
ok(sess.state()["keymap"][0][0][0] == 0x7C00, "and in the snapshot")
entry = [item for item in sess.journal if (item["layer"], item["row"], item["col"]) == (0, 0, 0)][-1]
ok(entry["pushed"] is True and entry["undo"] is False,
   "the journal records the bootloader write as pushed but outside undo")
ok(all((item["layer"], item["row"], item["col"]) != (0, 0, 0) for item in sess.dirty()),
   "and dirty leaves it out, so the UI cannot offer to undo it")
try:
    sess.undo(0, 0, 0)
    boot_undo = None
except Invalid as exc:
    boot_undo = exc
ok(boot_undo is not None, "undoing a bootloader write is refused instead of doing something odd")

# `0x05` skips the firewall that `0x13` applies: with the batch firewall off the same value would
# have been rewritten, which is precisely why the session isolates it.
firewall_clock = Clock()
firewalled = FakeKeyboard(keymap_buffer_firewall=False, clock=firewall_clock)
fw_session = session_for(firewalled, firewall_clock).open()
ok(0x7C00 in fw_session.reset_keycodes, "QK_BOOT is in the reset set the session derives from Vial's table")
ok(sorted(fw_session.reset_keycodes) == [0x7C00, 0x7C01, 0x7C03],
   f"bootloader, reboot and EEPROM-clear: {[hex(c) for c in sorted(fw_session.reset_keycodes)]}")
fw_session.close()

# ------------------------------------------------------------------ a cell the firmware drops

stubborn_clock = Clock()
stubborn = StubbornFake(cell=(0, 2, 2), clock=stubborn_clock)
stubborn_session = session_for(stubborn, stubborn_clock).open()
result = stubborn_session.apply_keymap([{"layer": 0, "row": 2, "col": 2, "keycode": 0x04},
                                        {"layer": 0, "row": 3, "col": 2, "keycode": 0x05}])
ok(result["ok"] is False and result["applied"] == 1, "a dropped cell makes the answer not-ok")
ok(len(result["rejected"]) == 1
   and (result["rejected"][0]["layer"], result["rejected"][0]["row"], result["rejected"][0]["col"]) == (0, 2, 2),
   "the dropped cell is named in 'rejected'")
ok(result["rejected"][0]["read"] == stubborn.keymap[0][2][2] == 0x12,
   "with the value the keyboard actually holds, which is what the read-back found")
ok(stubborn_session.state()["rejected"] == result["rejected"], "the snapshot carries the rejection too")
ok(stubborn_session.state()["keymap"][0][2][2] == stubborn.keymap[0][2][2],
   "and the snapshot shows the device's value, not the one we wanted")
stubborn_session.close()

# ------------------------------------------------------------------ the undo journal

sess2, fake2 = make()
sess2.apply_keymap([{"layer": 0, "row": 5, "col": 5, "keycode": 0x0052}])
ok(fake2.keymap[0][5][5] == 0x0052, "the new value is on the keyboard")
ok(sess2.dirty() == [{"layer": 0, "row": 5, "col": 5, "before": 39, "keycode": 0x0052}],
   "the journal holds one undoable change with the value it replaced")
undone = sess2.undo(0, 5, 5)
ok(undone["ok"] is True and undone["undone"]["restored"] == 39, "undo reports what it put back")
ok(fake2.keymap[0][5][5] == 39, "the old value is on the keyboard again")
ok(sess2.dirty() == [], "the journal is empty again, so nothing is offered twice")
try:
    sess2.undo(0, 5, 5)
    empty_undo = None
except Invalid as exc:
    empty_undo = exc
ok(empty_undo is not None, "undoing a cell with no journal entry is a 400, not a write")
sess2.close()

# ------------------------------------------------------------------ settings, options, encoders

sess3, fake3 = make()
ok(sess3.set_settings([{"qsid": 7, "value": 180}])["applied"] == 1 and fake3.settings[7] == 180,
   "a QMK setting is written and verified")
ok(sess3.set_settings([{"qsid": 7, "value": 180}])["skipped"] == 1, "the same value is skipped")
ok(sess3.settings_catalog["supported"] is True, "the settings catalogue is still cached")
moved = sess3.catalog_rev
sess3.set_settings([{"qsid": 7, "value": 210}])
ok(sess3.catalog_rev != moved, "catalogRev moves when a setting value moves (the catalogue embeds it)")
for bad in ([{"qsid": 8, "value": 1}], [{"qsid": 99, "value": 1}], [{"qsid": 7}], "nope"):
    try:
        sess3.set_settings(bad)
        refused = None
    except Invalid as exc:
        refused = exc
    ok(refused is not None and refused.status == 400, f"a settings request the firmware cannot take is a 400: {bad!r}")
ok(sess3.set_settings([{"qsid": 7, "value": 180}])["applied"] == 1, "and the good one still works after those")

options = sess3.geometry["options"]
ok(len(options) == 1 and options[0]["type"] == "bool", "the fake's vial.json declares one boolean option")
ok(sess3.set_options(choices=[1])["value"] == 1 and fake3.layout_options == 1, "layout options are packed and written")
ok(sess3.set_options(choices=[1])["skipped"] == 1, "an unchanged bitfield is not written")
ok(sess3.set_options(value=0)["value"] == 0 and fake3.layout_options == 0, "a packed u32 is accepted directly")
try:
    sess3.set_options(choices=[1, 1])
    bad_options = None
except Invalid as exc:
    bad_options = exc
ok(bad_options is not None, "a choice per declared option is enforced")

ok(sess3.set_encoder(0, 0, 1, 0x0080)["applied"] == 1 and fake3.encoder_map[0][0] == (0x80, 0x80),
   "an encoder direction is written and verified")
ok(sess3.set_encoder(0, 0, 1, 0x0080)["skipped"] == 1, "and an unchanged one is skipped")
try:
    sess3.set_encoder(0, 9, 0, 0x04)
    bad_encoder = None
except Invalid as exc:
    bad_encoder = exc
ok(bad_encoder is not None, "an encoder index the keyboard does not have is a 400")

ok(sess3.set_dynamic("tap_dance", 0, ["KC_A", "KC_B", "KC_C", "KC_D", 150])["ok"] is True
   and fake3.tap_dance_entries[0][-2:] == b"\x96\x00", "a tap dance entry is written and verified")
ok(sess3.set_dynamic("combo", 0, ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"])["ok"] is True,
   "a combo entry is written and verified")
try:
    sess3.set_dynamic("nope", 0, [])
    bad_kind = None
except Invalid as exc:
    bad_kind = exc
ok(bad_kind is not None, "an unknown dynamic kind is a 400")

# a settings write the firmware refuses must raise, never report success
class DeafFake(FakeKeyboard):
    """A firmware that answers a QMK-settings set with -1 (`qmk_settings_set` returns 0xFF)."""

    def _settings_set(self, qsid, data, maxsz):
        return 0xFF


deaf_clock = Clock()
deaf = DeafFake(clock=deaf_clock)
deaf_session = session_for(deaf, deaf_clock).open()
try:
    deaf_session.set_settings([{"qsid": 7, "value": 300}])
    deaf_raised = None
except Exception as exc:  # noqa: BLE001 -- the type is the assertion
    deaf_raised = exc
ok(deaf_raised is not None and getattr(deaf_raised, "status", None) == 409,
   f"a setting the firmware refuses raises 409: {deaf_raised!r}")
ok(deaf_session.state()["rejected"] == [] and deaf.settings[7] == 200,
   "and it is not recorded as applied")
deaf_session.close()

# ------------------------------------------------------------------ unlock round trip, both ways

sess4, fake4 = make()
ok(sess4.state()["locked"] is True, "a fresh session is locked")
try:
    sess4.unlock(timeout=0.5)
    timed_out = None
except Locked as exc:
    timed_out = exc
ok(timed_out is not None and timed_out.status == 409,
   "unlock without holding the keys times out as a 409 (nobody held anything)")
ok(sess4.state()["locked"] is True, "and the keyboard is still locked")
try:
    sess4.apply_keymap([{"layer": 0, "row": 0, "col": 0, "keycode": 0x05}])
    parked = None
except Locked as exc:
    parked = exc
ok(parked is not None and "waiting for the keys" in str(parked),
   "a timed-out unlock parks the session instead of sending commands the firmware would drop")
held = hold_and_unlock(sess4, fake4)
ok(held["ok"] is True and sess4.state()["locked"] is False, "holding the keys unlocks it, which un-parks it")
ok(sess4.apply_keymap([{"layer": 0, "row": 0, "col": 0, "keycode": 0x05}])["applied"] == 1,
   "and writes work again")
ok(sess4.lock()["locked"] is True and sess4.state()["locked"] is True, "lock puts it back")
ok(sess4.unlocked() is False, "and the session agrees")

# ------------------------------------------------------------------ .vil round trip and the UID guard

sess5, fake5 = make()
hold_and_unlock(sess5, fake5)
sess5.apply_keymap([{"layer": 0, "row": 2, "col": 3, "keycode": 0x7C00},
                    {"layer": 1, "row": 0, "col": 0, "keycode": 0x5220},
                    {"layer": 3, "row": 9, "col": 5, "keycode": 0x0029}])
sess5.set_encoder(1, 0, 1, 0x00A1)
sess5.set_options(value=1)
sess5.set_settings([{"qsid": 7, "value": 222}])
sess5.set_dynamic("tap_dance", 0, ["KC_A", "KC_B", "KC_C", "KC_D", 150])
sess5.set_dynamic("combo", 1, ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"])

text = vil.save(sess5)
ok(isinstance(text, str), "save() returns text, not bytes")
ok(text.startswith('{\n  "version": 1'), "save() is pretty-printed (indent=2), not one line")
ok(text.endswith("\n"), "and ends with a newline, so a git diff does not say 'no newline at end of file'")
ok('\n      ["KC_A", "KC_B", "KC_C", "KC_D", "KC_E", "KC_F"],\n' in text,
   "a row of keycodes stays on one line, so related keys stay adjacent in a diff")
ok(json.loads(text)["uid"] == int.from_bytes(bytes.fromhex(sess5.uid.hex()), "little"),
   "the file carries the keyboard's 64-bit uid")
ok('"QK_BOOT"' in text,
   "keycodes are written by Vial id, so the file is readable and version-independent")

sess6, fake6 = make()
hold_and_unlock(sess6, fake6)
loaded = vil.load(sess6, text)
ok(loaded["ok"] is True and loaded["rejected"] == [], f"the file loads back cleanly: {loaded['rejected']}")
ok((loaded["layers"], loaded["rows"], loaded["cols"], loaded["encoders"]) == (4, 10, 6, 2),
   "the load report carries the geometry it restored onto")
ok(fake6.keymap[0][2][3] == 0x7C00, "the bootloader keycode came back through 0x05 and survived")
ok(fake6.keymap[1][0][0] == 0x5220 and fake6.keymap[3][9][5] == 0x0029, "every layer came back")
ok(fake6.encoder_map[1][0] == (0x80, 0xA1), "the encoder map came back")
ok(fake6.layout_options == 1, "the layout options came back")
ok(fake6.settings[7] == 222, "the QMK settings came back")
ok(fake6.tap_dance_entries[0][-2:] == b"\x96\x00", "the tap dance entries came back")
ok(fake6.combo_entries[1][8:10] == b"\x29\x00", "the combo entries came back")
ok(vil.save(sess6) == text, "save -> load -> save is byte-identical (lossless round trip)")
sess6.close()

# a foreign .vil is refused unless the caller insists
foreign = text.replace(f'"uid": {int.from_bytes(bytes.fromhex(sess5.uid.hex()), "little")}',
                       '"uid": 1234567890')
ok(foreign != text, "the test's foreign file really has a different uid")
sess7, fake7 = make(uid=b"\x01\x02\x03\x04\x05\x06\x07\x08")
hold_and_unlock(sess7, fake7)  # the foreign file holds a QK_BOOT cell, which needs an unlock
try:
    vil.load(sess7, foreign)
    guard = None
except vil.UidMismatch as exc:
    guard = exc
ok(guard is not None and guard.status == 400,
   "loading another keyboard's .vil is refused (400), not silently written")
ok(fake7.keymap[0][2][3] != 0x7C00, "and nothing was written before the guard fired")
forced = vil.load(sess7, foreign, allow_uid_mismatch=True)
ok(forced["ok"] is True and fake7.keymap[0][2][3] == 0x7C00,
   "allow_uid_mismatch=True loads it anyway, with the uid guard bypassed on purpose")
sess7.close()

# a cell the file marks "-1" (Vial's "no key here") keeps what the keyboard already has
gapped = json.loads(text)
gapped["layout"][0][0][0] = -1
sess9, fake9 = make()
hold_and_unlock(sess9, fake9)
before9 = fake9.keymap[0][0][0]
gapped_result = vil.load(sess9, json.dumps(gapped))
ok(gapped_result["ok"] is True and gapped_result["rejected"] == [],
   "'-1' cells load as no-ops instead of a bogus keycode")
ok(fake9.keymap[0][0][0] == before9, "and the cell keeps the value the keyboard already had")
sess9.close()

# a file that is not a .vil at all
sess8, _fake8 = make()
for junk, what in (("not json", "not JSON"), ("{}", "an empty object"), ('{"layout": 1}', "a broken layout")):
    try:
        vil.load(sess8, junk)
        broken = None
    except vil.VilError as exc:
        broken = exc
    ok(broken is not None and broken.status == 400, f"{what} is a 400 VilError")

# ------------------------------------------------------------------ lifecycle

ok(sess8.connected is True, "the session reports itself connected")
sess8.close()
ok(sess8.connected is False, "close() drops the connection")
try:
    sess8.state()
    closed = None
except NotConnected as exc:
    closed = exc
ok(closed is not None and closed.status == 409, "state() on a closed session is a 409, not a crash")

sess.close()
ok(fails == [], f"{len(fails)} failures" if fails else "all session checks passed")
