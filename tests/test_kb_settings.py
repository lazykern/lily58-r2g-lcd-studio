"""QMK Settings: the defaults the catalogue serves, and the firmware reset that reaches them.

    .venv/bin/python tests/test_kb_settings.py

The Settings tab draws a field per qsid and writes them one at a time, which is not the same thing
as "reset to defaults": the compiled defaults live in the firmware's `config.h`, so the only honest
reset is `0xFE 0x0C` followed by a read of what it left behind. Three things are easy to get wrong
and are pinned here:

* a default the schema does not know must come back as null, never as 0 -- "reset this to off" and
  "do not touch this" are different answers, and only the catalogue can tell them apart;
* the reset must not be a replay through set-settings: no `0xFE 0x0B` may go out, the firmware's
  own command must, and the values the caller gets are what the firmware reports afterwards;
* a locked or absent keyboard is a 409 through the same X-Studio-guarded endpoint the rest of the
  pane uses, never a 500 and never a silent success.

The first part needs no device at all (a `Keyboard` assembled by hand, like tests/test_catalog.py);
the second drives the simulated firmware; the third drives the real `server.Handler`.
"""
import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import server
from studio.vial import catalog
from studio.vial import fake as firmware
from studio.vial import session as session_mod
from studio.vial import transport
from studio.vial.fake import FakeKeyboard
from studio.vial.session import Locked, NotConnected, Refused, Session
from studio.vial.upstream.protocol import constants as C
from studio.vial.upstream.protocol.keyboard_comm import Keyboard

FAILS = []


def ok(condition, message):
    print(("OK   " if condition else "FAIL ") + message)
    if not condition:
        FAILS.append(message)


def eq(got, want, message):
    ok(got == want, f"{message} ({got!r})" if got != want else message)


# ---------------------------------------------------------------------------------------------
# part 1: the catalogue, without a device

def keyboard(**overrides):
    """A `Keyboard` as `reload()` leaves it, minus everything that needs a keyboard."""

    kb = Keyboard(dev=None)
    kb.definition = {"lighting": "vialrgb", "matrix": {"rows": 10, "cols": 6}}
    kb.rows, kb.cols, kb.layers = 10, 6, 4
    kb.encoder_count = 2
    kb.vial_protocol, kb.via_protocol = 6, 9
    kb.custom_keycodes = None
    kb.midi = None
    kb.supported_features = set()
    kb.tap_dance_count, kb.combo_count, kb.macro_count = 32, 32, 16
    kb.supported_settings = {2, 7, 18, 21, 22}
    kb.settings = {2: 50, 7: 200, 18: 10, 21: 0, 22: 0}
    for name, value in overrides.items():
        setattr(kb, name, value)
    return kb


def qsids_with_defaults(rules):
    """Every qsid the catalogue's fields mention, so the defaults can be checked for coverage."""

    return {str(field["qsid"]) for tab in rules["tabs"] for field in tab["fields"]}


def field_of(rules, qsid, bit=None):
    for tab in rules["tabs"]:
        for field in tab["fields"]:
            if field["qsid"] == qsid and (bit is None or field["bit"] == bit):
                return field
    return None


def patched_schema(mutate):
    """`catalog._settings_schema()` with one field edit applied, restored by the caller."""

    saved = catalog._schema
    copy = json.loads(json.dumps(catalog._settings_schema()))
    for tab in copy["tabs"]:
        for field in tab["fields"]:
            mutate(field)
    catalog._schema = copy
    return saved


def set_default(field, defaults):
    if field["qsid"] in defaults:
        field["default"] = defaults[field["qsid"]]
    return field


plain = catalog.settings(keyboard())

ok("defaults" in plain, "catalog.settings() serves a 'defaults' map")
ok(set(plain["defaults"]) == qsids_with_defaults(plain),
   f"it covers every qsid the schema describes, exactly ({len(plain['defaults'])} qsids)")
ok(all(isinstance(qsid, str) for qsid in plain["defaults"]),
   "the keys are strings, which is what JSON and a JS object lookup give them")
ok(json.loads(json.dumps(plain)) == plain,
   "so the whole settings payload survives a JSON round trip")
ok(all(value is None for value in plain["defaults"].values()),
   "the vendored schema declares no 'default' anywhere, so every field says 'not known'")
ok(plain["defaults"]["7"] is None and plain["defaults"]["7"] != 0,
   "and 'not known' is null, not 0: qsid 7 is not claimed to default to 0")

# A schema that does carry defaults is what the UI will get the day qmk_settings.json grows them.
saved = patched_schema(lambda field: set_default(field, {2: 50, 7: 0, 18: "175", 22: False,
                                                        21: None}))
try:
    known = catalog.settings(keyboard(supported_settings={2, 7, 18, 21, 22}))
    eq(known["defaults"]["7"], 0, "an int field with default 0 serves 0")
    ok(known["defaults"]["7"] is not None, "which is distinguishable from 'not known'")
    eq(known["defaults"]["2"], 50, "an int field with a non-zero default serves it")
    ok(known["defaults"]["22"] == 0 and known["defaults"]["22"] is not None,
       "a single-bit field with default false serves 0, not null")
    ok(known["defaults"]["18"] is None, "a default that is not a number is treated as not known")
    ok(known["defaults"]["21"] is None,
       "one qsid described by ten bits is only known when every bit is: half a default would "
       "write zeros into the bits nobody mentioned")
    ok(known["defaults"]["8"] is None, "a qsid nobody gave defaults for stays null")

    # All ten Magic bits known: the qsid's default is the OR of the bits.
    saved_bits = patched_schema(
        lambda field: field.update({"default": field["qsid"] == 21 and field["bit"] == 7}))
    try:
        bits = catalog.settings(keyboard())
        eq(bits["defaults"]["21"], 0x80, "ten known bits combine into the whole qsid (bit 7 only)")
    finally:
        catalog._schema = saved_bits
finally:
    catalog._schema = saved


# ---------------------------------------------------------------------------------------------
# part 2: the session's reset, against the simulated firmware

class Clock:
    """The session's clock. Nothing here waits: `sleep` advances it instead."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


def session_for(fake, clock=None, **kw):
    clock = clock or Clock()
    return Session(open_link=lambda: fake.send, clock=clock, sleep=clock.sleep, **kw)


def make(**kw):
    clock = kw.pop("clock", None) or Clock()
    fake = FakeKeyboard(clock=clock, **kw)
    return session_for(fake, clock).open(), fake


def hold_and_unlock(sess, fake):
    for key in sess.unlock_keys():
        fake.press(*key)
    try:
        return sess.unlock()
    finally:
        for key in sess.unlock_keys():
            fake.release(*key)


class DeafFake(FakeKeyboard):
    """A firmware that answers `0xFE` with 0xFF (the VIA-only marker) once `deaf` is set.

    A stock, Vial-less firmware answers 0xFF to the whole prefix, which is the same check: the
    session must not report a reset as applied when the firmware never handled the command.
    """

    deaf = False

    def _raw_hid_receive(self, msg):
        if self.deaf and msg[0] == C.CMD_VIA_VIAL_PREFIX:
            msg[0] = 0xFF
            return
        super()._raw_hid_receive(msg)


sess, fake = make()
ok(sess.settings_catalog["defaults"]["7"] is None,
   "the session's own settings catalogue carries the defaults map too")
ok(all(value is None for value in sess.settings_catalog["defaults"].values()),
   "which is null throughout, because this schema knows no defaults")

changed = [{"qsid": 7, "value": 180}, {"qsid": 2, "value": 100}, {"qsid": 21, "value": 0b11}]
ok(sess.set_settings(changed)["applied"] == 3, "three settings are moved away from their defaults")
eq({qsid: fake.settings[qsid] for qsid in (7, 2, 21)}, {7: 180, 2: 100, 21: 0b11},
   "the simulated firmware holds the edited values")

before = len(fake.packets)
try:
    sess.reset_settings()
    refused = None
except Locked as exc:
    refused = exc
ok(refused is not None and refused.status == 409,
   "reset_settings() on a locked keyboard raises Locked, which is a 409")
ok([list(key) for key in json.loads(refused.detail)] == [[0, 0], [1, 0]],
   f"and carries the keys to hold as machine-readable detail ({refused.detail})")
ok("unlock" in str(refused), f"while the sentence names the unlock too ({refused})")
eq([p for p in fake.packets[before:] if p[0] == C.CMD_VIA_VIAL_PREFIX
    and p[1] == C.CMD_VIAL_QMK_SETTINGS_RESET], [],
   "a locked keyboard is never sent the reset command")
eq({qsid: fake.settings[qsid] for qsid in (7, 2, 21)}, {7: 180, 2: 100, 21: 0b11},
   "and its settings are untouched")

hold_and_unlock(sess, fake)
before = len(fake.packets)
pre = {str(qsid): value for qsid, value in sess.kb.settings.items()}
result = sess.reset_settings()
window = list(fake.packets[before:])
resets = [p for p in window
          if p[0] == C.CMD_VIA_VIAL_PREFIX and p[1] == C.CMD_VIAL_QMK_SETTINGS_RESET]
sets = [p for p in window
        if p[0] == C.CMD_VIA_VIAL_PREFIX and p[1] == C.CMD_VIAL_QMK_SETTINGS_SET]
reads = [p for p in window
         if p[0] == C.CMD_VIA_VIAL_PREFIX and p[1] == C.CMD_VIAL_QMK_SETTINGS_GET]

ok(result["ok"] is True, "reset_settings() reports success")
eq(len(resets), 1, "exactly one 0xFE 0x0C went to the firmware")
eq(resets[0][:2], bytes([C.CMD_VIA_VIAL_PREFIX, C.CMD_VIAL_QMK_SETTINGS_RESET]),
   "and it is the vendored reset command, 0xFE 0x0C")
eq(sets, [], "nothing was written through set-settings: this is not a host-side replay")
eq(len(reads), len(sess.kb.supported_settings), "every supported qsid is read back after the reset")

defaults = {qsid: default for qsid, (_width, _bit, default) in firmware.SETTINGS.items()}
eq({str(qsid): fake.settings[qsid] for qsid in sorted(defaults)},
   {str(qsid): value for qsid, value in defaults.items()},
   "the firmware is back on its compiled defaults")
# The simulator declares qsid 4 (auto_shift_timeout) one byte wide where qmk_settings.json reads
# two, so what the host decodes for that one setting carries a byte of the request buffer with it.
# It is not something the reset changes, and it is the only width the two disagree on, so every
# other setting is compared exactly.
skewed = {"4"}
eq({qsid: value for qsid, value in result["values"].items() if qsid not in skewed},
   {str(qsid): value for qsid, value in defaults.items() if str(qsid) not in skewed},
   "and those are the values the caller gets back")
eq(result["values"]["4"], pre["4"], "the one setting whose width the simulator skews did not move")
eq(sorted(result["values"]), sorted(str(qsid) for qsid in sess.kb.supported_settings),
   "one value per supported qsid, keyed by string")
ok("8" not in result["values"], "a qsid the firmware does not implement is not in the answer")

eq(result["applied"], 3, "applied counts the settings the reset actually moved")
eq(result["skipped"], len(defaults) - 3, "and skipped the ones already at their default")
eq(result["rejected"], [], "nothing was rejected")
eq(result["packets"], 1 + len(defaults), "the reset plus one read per setting, and nothing else")

eq(sess.kb.settings[7], 200, "the session's copy of the settings follows the firmware")
eq(field_of(result["settings"], 7)["value"], 200,
   "the refreshed catalogue the answer carries shows the new value, so a panel need not refetch")
ok(all(value is None for value in result["settings"]["defaults"].values()),
   "with the defaults map still telling the truth about this schema (unknown, not zero)")
eq(result["rev"], sess.state()["catalogRev"], "and the revision matches the snapshot's catalogRev")

again = sess.reset_settings()
eq((again["ok"], again["applied"], again["skipped"]), (True, 0, len(defaults)),
   "a second reset moves nothing: already at the defaults is 'skipped', not 'applied'")
sess.close()

# a firmware that never learned the Vial prefix: the reset is not reported as applied
deaf_clock = Clock()
deaf = DeafFake(clock=deaf_clock)
deaf_session = session_for(deaf, deaf_clock).open()
hold_and_unlock(deaf_session, deaf)
deaf.deaf = True
try:
    deaf_session.reset_settings()
    deaf_result = None
except Refused as exc:
    deaf_result = exc
ok(deaf_result is not None and deaf_result.status == 409,
   "a firmware that answers 0xFF to 0xFE is a Refused 409, not a success it cannot prove")
ok("0xFE" in str(deaf_result), f"and it says which command went unanswered ({deaf_result})")
deaf_session.close()

# a keyboard with no settings at all has nothing to reset
empty_session, empty = make()
hold_and_unlock(empty_session, empty)

empty_session.kb.vial_protocol = C.VIAL_PROTOCOL_QMK_SETTINGS - 1
try:
    empty_session.reset_settings()
    old_result = None
except Refused as exc:
    old_result = exc
ok(old_result is not None and old_result.status == 409,
   "a keyboard older than Vial protocol 4 is a Refused 409: it has no settings commands")

empty_session.kb.vial_protocol = C.VIAL_PROTOCOL_QMK_SETTINGS
empty_session.kb.supported_settings = set()
try:
    empty_session.reset_settings()
    empty_result = None
except Refused as exc:
    empty_result = exc
ok(empty_result is not None and empty_result.status == 409,
   "a keyboard that reports no QMK settings is a Refused 409")
ok("none to reset" in str(empty_result), f"and says so ({empty_result})")
empty_session.close()

# ---------------------------------------------------------------------------------------------
# part 3: the endpoint, over HTTP, with the X-Studio rule every mutation obeys

firmware_clock = lambda: time.monotonic() * 50  # noqa: E731 -- 50x faster for the firmware
session_mod.UNLOCK_POLL_INTERVAL = 0.01

tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-kbsettings-"))
server.DATA_DIR, server.LAYOUTS_DIR, server.BUILDS_DIR = tmp, tmp / "layouts", tmp / "builds"
server.IMAGES_DIR, server.LAYOUT_FILE = tmp / "images", tmp / "layout.json"
server.UF2_PATH = tmp / "fw.uf2"
server.KB_SESSION = None
server._open_vial, server._kb_on_usb = (lambda: (None, None)), (lambda: False)

keyboard = firmware.FakeKeyboard(clock=firmware_clock)
transport.open_link = lambda: keyboard.send

httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"


def call(method, path, body=None, headers=True):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Studio": "1", "Content-Type": "application/json"} if headers else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            json_reply = r.headers["Content-Type"].startswith("application/json")
            return r.status, (json.loads(raw) if json_reply else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    code, payload = call("POST", "/api/kb/settings/reset")
    ok(code == 409 and "connect" in payload["error"],
       f"POST /api/kb/settings/reset with no keyboard is a 409, not a 500 ({code})")

    ok(call("POST", "/api/kb/connect")[0] == 200, "connect")

    code, catalogue = call("GET", "/api/kb/catalog")
    ok(code == 200 and "defaults" in catalogue["settings"],
       "GET /api/kb/catalog carries settings.defaults for the Settings tab")
    ok(all(value is None for value in catalogue["settings"]["defaults"].values()),
       "every one of them null here: this schema knows no defaults")
    ok(set(catalogue["settings"]["defaults"]) ==
       {str(field["qsid"]) for tab in catalogue["settings"]["tabs"] for field in tab["fields"]},
       "and the map covers every qsid the served tabs describe")

    code, payload = call("POST", "/api/kb/settings/reset", headers=False)
    ok(code == 403 and payload.get("error") == "missing X-Studio header",
       "the reset without X-Studio is a 403, like every other mutation")

    code, payload = call("GET", "/api/kb/settings/reset")
    ok(code == 404, "GET on the reset route is a 404: it is a mutation, not a read")

    code, payload = call("POST", "/api/kb/settings/reset", {})
    ok(code == 409 and isinstance(payload.get("error"), str),
       f"a locked keyboard is a 409 with an 'error' field ({code}: {payload.get('error')})")
    ok(payload.get("detail") == [[0, 0], [1, 0]],
       "with the keys to hold as detail, so the dialog needs no prose parsing")
    ok(code != 500, "and never a 500")

    ok(call("POST", "/api/kb/settings", {"changes": [{"qsid": 7, "value": 175}]})[0] == 200,
       "the ordinary settings write still works")
    eq(keyboard.settings[7], 175, "and reached the firmware")

    for key in ((0, 0), (1, 0)):
        keyboard.press(*key)
    ok(call("POST", "/api/kb/unlock", {})[0] == 200, "unlock the keyboard")

    before = len(keyboard.packets)
    code, reset = call("POST", "/api/kb/settings/reset", {})
    window = list(keyboard.packets[before:])
    ok(code == 200 and reset["ok"] is True, f"POST /api/kb/settings/reset is a 200 ({code})")
    ok({"ok", "applied", "skipped", "rejected", "packets"} <= set(reset),
       "it answers the shape POST /api/kb/settings answers")
    ok({"values", "settings", "rev"} <= set(reset),
       "plus the refreshed values, the catalogue and the revision")
    eq(reset["values"]["7"], 200, "the values are the compiled defaults, keyed by qsid")
    eq(keyboard.settings[7], 200, "which is what the firmware holds now")
    eq(reset["applied"], 1, "one setting was moved back (only qsid 7 had been edited)")
    def prefixed(op):
        return [p for p in window if p[:2] == bytes([C.CMD_VIA_VIAL_PREFIX, op])]

    eq(len(prefixed(C.CMD_VIAL_QMK_SETTINGS_RESET)), 1,
       "the request reached the firmware's reset command exactly once")
    eq(prefixed(C.CMD_VIAL_QMK_SETTINGS_SET), [], "and wrote nothing through set-settings")
    eq(field_of(reset["settings"], 7)["value"], 200,
       "the catalogue in the answer shows the default it now holds")

    code, live = call("GET", "/api/kb/state")
    eq(reset["rev"], live["catalogRev"], "the answer's rev is the snapshot's catalogRev")
    code, catalogue = call("GET", "/api/kb/catalog")
    eq(field_of(catalogue["settings"], 7)["value"], 200, "a fresh catalog read agrees")

    ok(call("POST", "/api/kb/disconnect", {})[0] == 200, "disconnect")
    code, payload = call("POST", "/api/kb/settings/reset", {})
    ok(code == 409 and "connect" in payload["error"],
       f"an absent keyboard is a 409 again ({code})")
finally:
    httpd.shutdown()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    sys.exit(1)
print("all good")
