"""WS5: the three device-state tabs -- macros, lighting and the matrix -- and the SSE stream.

    .venv/bin/python tests/test_kb_macros.py

All three have the same shape of risk, which is why they are tested together: the firmware has no
useful acknowledgement for any of them.

* A macro write (`0x0F`) echoes the request whether the bytes landed or the keyboard was locked, so
  the session verifies against a fresh read of the whole buffer -- and orders the write around the
  buffer's last-byte validity flag.
* A lighting write (`0x07`) writes nothing back either, so every field is read again and compared.
* A matrix read (`0x02 0x03`) returns *no* matrix bytes while locked, which is byte-for-byte what an
  untouched keyboard looks like. So the lock is checked before the read, and a locked answer is a
  409 carrying the keys to hold.

The stream is the fourth: Server-Sent Events over the studio's `ThreadingHTTPServer`, which must
deliver edges, keep serving other requests meanwhile, and stop polling the moment the client goes
away -- a thread that keeps reading hardware after the browser closed the tab is a leak.
"""
import http.client
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial import session as session_mod  # noqa: E402 -- the sys.path line comes first
from studio.vial import transport  # noqa: E402
from studio.vial import vil  # noqa: E402
from studio.vial.fake import FakeKeyboard  # noqa: E402
from studio.vial.session import Invalid, Locked, Refused, Session  # noqa: E402

FAILS = []


def ok(condition, message):
    print(("OK   " if condition else "FAIL ") + message)
    if not condition:
        FAILS.append(message)


class Clock:
    """The session's clock; `sleep` advances it, so nothing waits in real time."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


def make(fake=None, **kw):
    clock = Clock()
    fake = fake if fake is not None else FakeKeyboard(clock=clock, **kw)
    fake._clock = clock
    return Session(open_link=lambda: fake.send, clock=clock, sleep=clock.sleep).open(), fake


def hold_and_unlock(sess, fake):
    for key in sess.unlock_keys():
        fake.press(*key)
    result = sess.unlock()
    for key in sess.unlock_keys():
        fake.release(*key)
    return result


def refuses(callable_, kind, status, expect=None):
    """Run something that must fail with `kind` and say `expect`; returns it for further asserts."""

    try:
        callable_()
        raised = None
    except kind as exc:
        raised = exc
    ok(raised is not None and getattr(raised, "status", None) == status,
       f"{kind.__name__} ({status}) as expected: {raised}")
    if raised is not None and expect:
        ok(expect in str(raised), f"  and it says {expect!r}: {raised}")
    return raised


# ================================================================== macros

sess, fake = make()
macros = sess.read_macros()
ok((macros["count"], macros["capacity"], macros["protocol"]) == (16, 2351, 6),
   f"read_macros reports the firmware's slots and buffer ({macros['count']} x {macros['capacity']})")
ok(macros["used"] == 0 and macros["free"] == 2351 and macros["usable"] == 2350,
   "'used' is the buffer up to its last byte, 'usable' leaves room for the validity flag")
ok(macros["valid"] is True, "the validity flag is clear on a fresh keyboard")
ok(len(macros["slots"]) == 16 and all(slot["actions"] == [] for slot in macros["slots"]),
   "sixteen empty slots")
ok(macros["slots"][0] == {"index": 0, "actions": [], "used": 0, "free": 2351},
   f"the size meter has one row per slot: {macros['slots'][0]}")
ok(macros["unlocked"] is False, "and it says the keyboard is locked")

before_packets = len(fake.packets)
refuses(lambda: sess.write_macros([[{"text": "hi"}]]), Locked, 409, "unlock")
ok(fake.macros == bytes(2351) and len([p for p in fake.packets[before_packets:] if p[0] == 0x0F]) == 0,
   "a locked keyboard gets no macro write at all, and the buffer is untouched")

hold_and_unlock(sess, fake)
written = sess.write_macros([
    [{"text": "hi"}, {"tap": "KC_A"}, {"delay": 100}],
    [{"down": ["KC_LSHIFT", "KC_A"]}, {"up": ["KC_LSHIFT", "KC_A"]}],
    [{"tap": ["KC_A", "KC_B", "KC_C"]}],
    [{"tap": "LT(2,KC_A)"}, {"delay": 255 * 2 + 7}],
])
ok(written["ok"] is True and written["rejected"] == [] and written["applied"] == 1,
   f"an unlocked keyboard takes them: {written['used']} bytes used, {written['free']} free")
ok(written["used"] == sum(len(fake.macro_send(index)) for index in range(4)) + 3,
   f"the write reports the payload it stored ({written['used']} bytes, terminators included)")
ok(fake.macros[2350] == 0, "the validity flag is clear again, so the firmware would play these")
ok(written["packets"] >= 4, f"the write is flag-payload-flag in {written['packets']} reports")
ok(fake.macro_send(0) == b"hi\x01\x01\x04\x01\x04e\x01",
   f"the bytes on the wire are Vial's macro v2 codec: {fake.macro_send(0)!r}")
ok(fake.macro_send(3).startswith(b"\x01\x05"), "a 16-bit keycode uses the extended opcode")
ok(fake.macro_send(15) == b"", "the slots that were not named were emptied, not left as they were")

back = sess.read_macros()


def tags(actions):
    """The tag form of an action object: the `kind`/`keys` a renderer reads are derived, not data."""

    return [{key: value for key, value in action.items() if key not in ("kind", "keys")}
            for action in actions]


ok(tags(back["slots"][0]["actions"]) == [{"text": "hi"}, {"tap": "KC_A"}, {"delay": 100}],
   f"read_macros gives the .vil tag form back: {back['slots'][0]['actions']}")
ok(back["slots"][0]["actions"][1] == {"tap": "KC_A", "kind": "tap",
                                      "keys": [{"id": "KC_A", "code": 4}]},
   "with the same action spelled out as kind + keys, so a panel needs no keycode table")
ok(tags(back["slots"][1]["actions"]) == [{"down": ["KC_LSHIFT", "KC_A"]},
                                         {"up": ["KC_LSHIFT", "KC_A"]}],
   "including an action that holds several keycodes")
ok(tags(back["slots"][2]["actions"]) == [{"tap": ["KC_A", "KC_B", "KC_C"]}],
   "and three keycodes in one tap")
ok(tags(back["slots"][3]["actions"]) == [{"tap": "LT2(KC_A)"}, {"delay": 517}],
   f"a delay round-trips through its 1-based two-byte encoding, and the keycode through Vial's "
   f"canonical id: {back['slots'][3]['actions']}")
ok(back["used"] == written["used"] and back["free"] == written["free"],
   "the size meter agrees with the write")
ok(back["slots"][0]["used"] == len(fake.macro_send(0)),
   "a slot's 'used' is exactly the bytes it occupies")
ok(back["slots"][0]["free"] == back["capacity"] - back["used"] + back["slots"][0]["used"],
   "and its 'free' is how big that slot could grow: what the meter needs to grow one macro")
saved_macros = json.loads(vil.save(sess))["macro"]
ok(saved_macros[0] == [["text", "hi"], ["tap", "KC_A"], ["delay", 100]]
   and saved_macros[15] == [],
   f"the vendored Keyboard's copy moved too, so a .vil save carries the new macros: "
   f"{saved_macros[0]}")

# The same values again: a macro buffer has no skip path (0x0F either stores the bytes or does
# not), so the write happens again and is verified again -- and lands on exactly the same bytes.
again = sess.write_macros([slot["actions"] for slot in back["slots"]])
ok(again["ok"] is True and again["used"] == written["used"]
   and again["packets"] == written["packets"] and fake.macros.split(b"\x00")[0] == b"hi\x01\x01\x04\x01\x04e\x01",
   "re-writing the same macros is idempotent on the wire and costs the same reports")

# more than the buffer holds is refused before anything is written, with the numbers
too_big = [[{"text": "x" * 200}] for _ in range(16)]
refuses(lambda: sess.write_macros(too_big), Invalid, 400, "too many")
ok(b"x" * 200 not in fake.macros, "and nothing was written")

# the shape of an action is checked
malformed = 0
for bad, why in (("nope", "not a list"),
                 ([{"tap": []}], "an empty sequence"),
                 ([{"hold": "KC_A"}], "an unknown tag"),
                 ([{"delay": 70000}], "a delay past 255*255"),
                 ([{"tap": "NOT_A_KEYCODE"}], "a keycode Vial cannot name"),
                 ([{"text": 5}], "a text action that is not a string")):
    refuses(lambda bad=bad: sess.write_macros(bad), Invalid, 400, None)
    malformed += 1
ok(malformed == 6, "every malformed macro request was a 400")


class ForgetfulMacroFake(FakeKeyboard):
    """A firmware that acknowledges a macro write and keeps the buffer it had (a tired EEPROM, or a
    lock that arrived between the check and the write)."""

    forget = False

    def _buffer_write(self, msg, buffer, size, firewall=False):
        if self.forget and buffer is self._macros:
            return
        super()._buffer_write(msg, buffer, size, firewall=firewall)


clock = Clock()
forgetful = ForgetfulMacroFake(clock=clock)
sess2 = Session(open_link=lambda: forgetful.send, clock=clock, sleep=clock.sleep).open()
hold_and_unlock(sess2, forgetful)
forgetful.forget = True
ignored = sess2.write_macros([[{"text": "ignored"}]])
ok(ignored["ok"] is False and ignored["applied"] == 0,
   "a write the firmware ignored is never reported as applied")
ok(ignored["rejected"] and ignored["rejected"][0]["offset"] == 0
   and "ignored" in ignored["error"] and "unlock" in ignored["error"],
   f"it names the first byte that did not stick and what to do: {ignored['error']}")
ok(b"ignored" not in forgetful.macros, "and the buffer really was unchanged")
ok(sess2.read_macros()["used"] == 0, "so the meter still says the buffer is empty")

# a board with a bigger macro buffer: the size the firmware reports is what counts
big_session, big_fake = make(macro_size=4096)
hold_and_unlock(big_session, big_fake)
big = big_session.write_macros([[{"text": "y" * 2500}]])
ok(big["ok"] is True and big["used"] > 2351,
   f"a 4096-byte buffer takes a 2500-byte macro ({big['used']} bytes)")
ok(big_fake.macros[2499] != 0 and big_fake.macros[2500] == 0 and big_fake.macros[4095] == 0,
   "and the flag byte is the last byte of that buffer, not of the one we assumed")

# a keyboard with no macro slots says so instead of reporting an empty buffer
tall_clock = Clock()
plain = FakeKeyboard(macro_count=0, macro_size=0, clock=tall_clock)
plain_session = Session(open_link=lambda: plain.send, clock=tall_clock,
                        sleep=tall_clock.sleep).open()
ok(plain_session.capabilities()["macros"] is False, "a board without macros says so in capabilities")
refuses(plain_session.read_macros, Refused, 409, "no macro slots")
refuses(lambda: plain_session.write_macros([[{"text": "x"}]]), Refused, 409, "no macro slots")

# ================================================================== lighting

lighting = sess.read_lighting()
ok(lighting["families"] == ["vialrgb"] and lighting["backlight"] is None
   and lighting["rgblight"] is None,
   f"only the family the definition declares is exposed: {lighting['families']}")
vialrgb = lighting["vialrgb"]
ok(vialrgb["effect"] == 2 and vialrgb["on"] is True and vialrgb["speed"] == 128
   and vialrgb["hsv"] == [0, 255, 200],
   f"the current VialRGB values come from the keyboard: {vialrgb['hsv']}")
ok(vialrgb["maxBrightness"] == 255 and vialrgb["protocol"] == 1 and vialrgb["leds"] == 60,
   "with the info block (protocol, maximum brightness, LED count)")
ok([effect["id"] for effect in vialrgb["effects"]] == sorted({0, *fake.supported_effects}),
   f"the effect ids are exactly what the firmware reports: "
   f"{[effect['id'] for effect in vialrgb['effects']]}")
ok(all(isinstance(effect["name"], str) and effect["name"] != f"Effect {effect['id']}"
       for effect in vialrgb["effects"]),
   "and every one of them has a name, not a number")
ok(vialrgb["effects"][0]["name"] == "Off" and vialrgb["effects"][2]["name"] == "Solid Color",
   "the names are VialRGB's own enum order")

ok(lighting["lighting"] == "vialrgb" and lighting["kind"] == "vialrgb"
   and lighting["protocol"] == 6 and lighting["maxBrightness"] == 255,
   f"the answer names the family a single-kind panel should open: {lighting['kind']}")
ok(lighting["supported"] == sorted({0, *fake.supported_effects})
   and len(lighting["served"]) == len(session_mod.VIALRGB_EFFECTS),
   "with the ids the firmware supports and a name for every id we know")
ok(lighting["current"] == {"on": True, "mode": 2, "effect": 2, "speed": 128, "brightness": 200,
                           "hsv": {"h": 0, "s": 255, "v": 200}},
   f"and one flat set of current values: {lighting['current']}")

set_result = sess.write_lighting({"effect": 6, "speed": 200, "hue": 10, "sat": 20, "val": 30,
                                  "save": True})
ok(set_result["ok"] is True and set_result["saved"] is True and set_result["applied"] == 3
   and set_result["persisted"] is True,
   f"a lighting write is three reports, read back and saved ({set_result['packets']} in total)")
ok((fake.rgb_mode, fake.rgb_speed, fake.rgb_hsv) == (6, 200, (10, 20, 30)),
   "the firmware holds the new effect, speed and colour")
ok(fake.lighting_saves == 1 and fake.saved_rgb == bytes([6, 0, 200, 10, 20, 30]),
   "0x09 persisted exactly those values")
ok(set_result["current"]["effect"] == 6 and set_result["current"]["hsv"]["v"] == 30,
   "and the answer carries the whole state, so a panel redraws from one response")
ok(sess.write_lighting({"effect": 6})["applied"] == 0 and fake.lighting_saves == 1,
   "re-sending the same effect writes nothing (no report, no EEPROM)")

off = sess.write_lighting({"on": False})
ok(off["ok"] is True and fake.rgb_on is False and off["current"]["effect"] == 0,
   "turning the lights off is mode 0")
ok(off["vialrgb"]["lastMode"] == 6, "and the effect to come back to is remembered")
on = sess.write_lighting({"on": True})
ok(on["ok"] is True and fake.rgb_mode == 6 and fake.rgb_on is True,
   "turning them on again restores that effect")

panel_shape = sess.write_lighting({"kind": "vialrgb", "fields": {"effect": 13},
                                   "hsv": {"h": 4, "s": 5, "v": 6}, "speed": 70,
                                   "mode": 13, "on": True, "persist": True})
ok(panel_shape["ok"] is True and (fake.rgb_mode, fake.rgb_speed, fake.rgb_hsv) == (13, 70, (4, 5, 6))
   and panel_shape["persisted"] is True,
   f"a panel-shaped request (kind/fields/hsv/persist) is the same write: "
   f"{panel_shape['current']}")

refuses(lambda: sess.write_lighting({"family": "rgblight", "brightness": 10}), Invalid, 400,
        "no rgblight lighting")
refuses(lambda: sess.write_lighting({"speed": 256}), Invalid, 400, "is a byte")
refuses(lambda: sess.write_lighting("nope"), Invalid, 400, "lighting object")

# a board whose definition says qmk_backlight_rgblight: the VIA lighting ids the simulator does not
# implement, answered the way quantum/via.c does (0x09/0x0A backlight, 0x80..0x83 rgblight).
class QmkLightingFake(FakeKeyboard):
    """A board whose definition says `qmk_backlight_rgblight`, answering the VIA lighting ids the
    simulator does not implement. `preserving` makes it acknowledge a value and keep its own, which
    is the case the read-back exists for."""

    def __init__(self, **kw):
        kw.setdefault("lighting", "qmk_backlight_rgblight")
        super().__init__(**kw)
        self.lighting_saves = 0
        self.preserving = False
        self.backlight = {"brightness": 204, "effect": 0}
        self.rgblight = {"brightness": 128, "effect": 2, "speed": 100, "hue": 10, "sat": 20}

    def _lighting_get(self, msg):
        ids = {0x09: self.backlight["brightness"], 0x0A: self.backlight["effect"],
               0x80: self.rgblight["brightness"], 0x81: self.rgblight["effect"],
               0x82: self.rgblight["speed"], 0x83: self.rgblight["hue"]}
        if msg[1] == 0x83:
            msg[2], msg[3] = self.rgblight["hue"], self.rgblight["sat"]
        elif msg[1] in ids:
            msg[2] = ids[msg[1]]
        else:
            msg[0] = 0xFF

    def _lighting_set(self, msg):
        if self.preserving and msg[1] == 0x80:
            return  # acknowledged, ignored
        if msg[1] == 0x09:
            self.backlight["brightness"] = msg[2]
        elif msg[1] == 0x0A:
            self.backlight["effect"] = msg[2]
        elif msg[1] == 0x80:
            self.rgblight["brightness"] = msg[2]
        elif msg[1] == 0x81:
            self.rgblight["effect"] = msg[2]
        elif msg[1] == 0x82:
            self.rgblight["speed"] = msg[2]
        elif msg[1] == 0x83:
            self.rgblight["hue"], self.rgblight["sat"] = msg[2], msg[3]
        else:
            msg[0] = 0xFF

    def _lighting_save(self, msg):
        self.lighting_saves += 1

    def _rgb_bytes(self):
        return bytes(8)


qmk_clock = Clock()
qmk = QmkLightingFake(clock=qmk_clock)
qmk_session = Session(open_link=lambda: qmk.send, clock=qmk_clock, sleep=qmk_clock.sleep).open()
qmk_lighting = qmk_session.read_lighting()
ok(qmk_lighting["families"] == ["backlight", "rgblight"] and qmk_lighting["vialrgb"] is None,
   f"a backlight+rgblight board exposes those two: {qmk_lighting['families']}")
ok(qmk_lighting["backlight"]["brightness"] == 204
   and [effect["name"] for effect in qmk_lighting["backlight"]["effects"]] == ["Steady", "Breathing"],
   "the backlight's effect id is the breathing flag, so that is what it is called")
ok(qmk_lighting["rgblight"]["effect"] == 2
   and any(effect["name"] == "Rainbow Swirl 3" for effect in qmk_lighting["rgblight"]["effects"]),
   "rgblight modes are named from QMK's table")
ok(qmk_lighting["rgblight"]["enumerated"] is False,
   "and marked as a naming table, not a capability claim (qmk_rgblight cannot be queried)")
written = qmk_session.write_lighting({"family": "rgblight", "brightness": 64, "effect": 21,
                                      "save": True})
ok(written["ok"] is True and qmk.rgblight["brightness"] == 64 and qmk.rgblight["effect"] == 21,
   "an rgblight write lands")
ok(qmk.lighting_saves == 1, "and 0x09 goes out when asked")
ok(qmk_session.write_lighting({"family": "backlight", "brightness": 30, "effect": 1})["ok"] is True
   and qmk.backlight == {"brightness": 30, "effect": 1}, "a backlight write lands")
refuses(lambda: qmk_session.write_lighting({"family": "vialrgb", "effect": 1}), Invalid, 400,
        "no vialrgb lighting")
qmk.preserving = True
ignored = qmk_session.write_lighting({"family": "rgblight", "brightness": 200})
ok(ignored["ok"] is False and ignored["rejected"][0]["field"] == "brightness"
   and ignored["rejected"][0]["read"] == 64,
   f"a lighting value the firmware ignored is reported with what it kept: {ignored['rejected']}")

# ================================================================== the matrix, one shot

hold_and_unlock(sess, fake)
fake.press(1, 2)
fake.press(9, 5)
state = sess.matrix_state()
ok(state["pressed"] == [[1, 2], [9, 5]] and state["count"] == 2,
   f"matrix_state reports the cells that are down: {state['pressed']}")
ok(state["rows"] == 10 and state["cols"] == 6 and isinstance(state["t"], int),
   "with the matrix size and a timestamp")
fake.release(1, 2)
ok(sess.matrix_state()["pressed"] == [[9, 5]], "and follows a release")
fake.release(9, 5)
ok(sess.matrix_state()["count"] == 0, "an empty matrix is an empty list, not a missing answer")

sess.lock()
refuses(sess.matrix_state, Locked, 409, "unlock")
refuses(sess.matrix_state, Locked, 409, "0,0 and 1,0")

# a matrix too big for one 32-byte report has no tester at all
wide_clock = Clock()
wide = FakeKeyboard(cols=16, clock=wide_clock)
wide_session = Session(open_link=lambda: wide.send, clock=wide_clock,
                       sleep=wide_clock.sleep).open()
refuses(wide_session.matrix_state, Refused, 409, "does not fit")
ok(wide_session.capabilities()["matrix"] is False,
   "capabilities agrees: (cols // 8 + 1) * rows > 28 means no matrix command")

# ================================================================== the matrix, as edges

ok(1 / 40 <= session_mod.MATRIX_POLL_INTERVAL <= 1 / 25,
   f"the default poll period is inside the plan's band: {1 / session_mod.MATRIX_POLL_INTERVAL:.0f} Hz")

hold_and_unlock(sess, fake)
edges = sess.matrix_edges()
primed = next(edges)  # runs until the first heartbeat, so the baseline matrix is known
ok(primed["event"] == "ping", f"a quiet stream says so rather than going silent: {primed}")
fake.press(3, 4)
frame = next(edges)
ok(frame["event"] == "press" and (frame["row"], frame["col"]) == (3, 4) and frame["seq"] == 1,
   f"a press is one edge with its row, column and a timestamp: {frame}")
ok(frame["pressed"] == 1 and isinstance(frame["t"], int) and frame["t"] > 0,
   "carrying how many keys are down and when")
fake.release(3, 4)
frame = next(edges)
ok(frame["event"] == "release" and (frame["row"], frame["col"]) == (3, 4) and frame["pressed"] == 0,
   "and a release is another")
edges.close()  # a caller that stops iterating is how the stream ends: nothing keeps polling
try:
    next(edges)
    kept_polling = True
except StopIteration:
    kept_polling = False
ok(kept_polling is False, "closing the generator ends the loop: nothing is left polling")

sess.lock()
locked_stream = sess.matrix_edges()
refuses(lambda: next(locked_stream), Locked, 409, "unlock")
locked_stream.close()

# ================================================================== over HTTP, and the SSE stream

# 50 unlock polls at 110 ms would be five seconds of the run. Neither patch changes a packet: the
# firmware's own 100 ms rule is measured on a clock that runs 50x faster, and the host poll is 10 ms.
firmware_clock = lambda: time.monotonic() * 50  # noqa: E731
session_mod.UNLOCK_POLL_INTERVAL = 0.01

from studio import server  # noqa: E402 -- importing it is heavy, and only this part needs it

keyboard = FakeKeyboard(clock=firmware_clock)
transport.open_link = lambda: keyboard.send
server.KB_SESSION = None
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
PORT = httpd.server_address[1]
BASE = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Studio": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def unlock_over_http():
    for key in ((0, 0), (1, 0)):
        keyboard.press(*key)
    code, payload = call("POST", "/api/kb/unlock", {})
    for key in ((0, 0), (1, 0)):
        keyboard.release(*key)
    return code, payload


def wait_for_streams(timeout=10.0):
    """Until no matrix stream is running: the counter is the honest signal (it is decremented in
    the handler's `finally`), and the thread count proves the thread really went away with it."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.KB_STREAMS == 0:
            return True
        time.sleep(0.05)
    return False


def read_frame(response, timeout=5.0):
    """One SSE frame as (event, data). Comments and blank lines are skipped."""

    event, data, deadline = None, None, time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = response.readline()
        if not line:
            return None, None  # the server closed the stream
        text = line.decode().rstrip("\r\n")
        if text.startswith("event:"):
            event = text.split(":", 1)[1].strip()
        elif text.startswith("data:"):
            data = json.loads(text.split(":", 1)[1].strip())
        elif not text and event:
            return event, data
    return None, None


try:
    ok(call("POST", "/api/kb/connect")[0] == 200, "the API connects")

    # ---- the JSON routes that are not the stream
    code, payload = call("GET", "/api/kb/macros")
    ok(code == 200 and payload["count"] == 16 and payload["capacity"] == 2351
       and len(payload["slots"]) == 16,
       f"GET /api/kb/macros is the size meter ({payload['count']} slots)")
    code, payload = call("POST", "/api/kb/macros", {"entries": [[{"text": "http"}]]})
    ok(code == 409 and "unlock" in payload["error"],
       "POST /api/kb/macros on a locked keyboard is a 409 that names the unlock")
    ok(isinstance(payload.get("detail"), list) and payload["detail"] == [[0, 0], [1, 0]],
       f"with the keys to hold in 'detail': {payload.get('detail')}")
    ok(b"http" not in keyboard.macros, "and nothing was written")

    code, payload = call("GET", "/api/kb/lighting")
    ok(code == 200 and payload["families"] == ["vialrgb"],
       "GET /api/kb/lighting names the family this keyboard has")
    code, payload = call("POST", "/api/kb/lighting", {"effect": 13, "speed": 90, "save": True})
    ok(code == 200 and payload["ok"] is True and keyboard.rgb_mode == 13
       and keyboard.lighting_saves == 1,
       "POST /api/kb/lighting writes, verifies and saves")
    code, payload = call("POST", "/api/kb/lighting", {"family": "backlight", "brightness": 1})
    ok(code == 400 and "no backlight" in payload["error"],
       "a family the keyboard does not have is a 400, not a silent no-op")

    code, payload = call("GET", "/api/kb/matrix/state")
    ok(code == 409 and "unlock" in payload["error"],
       "GET /api/kb/matrix/state on a locked keyboard is a 409 (the firmware would answer nothing)")
    code, unlocked = unlock_over_http()
    ok(code == 200 and unlocked["ok"] is True, "unlocking over HTTP works")
    code, payload = call("POST", "/api/kb/macros", {"entries": [[{"text": "http"}]]})
    ok(code == 200 and payload["ok"] is True and keyboard.macro_send(0) == b"http",
       "and the macro write goes through once it is unlocked")
    code, payload = call("POST", "/api/kb/macros",
                        {"slots": [{"actions": [{"kind": "text", "text": "panel"}]},
                                   {"actions": [{"kind": "tap", "keys": [{"id": "KC_A", "code": 4}]}]}],
                         "protocol": 6})
    ok(code == 200 and payload["ok"] is True and keyboard.macro_send(0) == b"panel"
       and payload["slots"][1]["actions"][0]["keys"] == [{"id": "KC_A", "code": 4}],
       "the panel's own body ({slots:[{actions:[{kind,keys}]}]}) is accepted and answered in kind")
    keyboard.press(4, 1)
    code, payload = call("GET", "/api/kb/matrix/state")
    ok(code == 200 and payload["pressed"] == [[4, 1]],
       f"GET /api/kb/matrix/state is one snapshot: {payload['pressed']}")
    keyboard.release(4, 1)

    # ---- the stream: locked is a JSON 409, not an empty stream
    ok(call("POST", "/api/kb/lock", {})[0] == 200, "the API can lock it again")
    code, payload = call("GET", "/api/kb/matrix/stream")
    ok(code == 409 and "unlock" in payload["error"],
       "GET /api/kb/matrix/stream on a locked keyboard answers JSON, before any stream header")
    unlock_over_http()

    # ---- the stream itself
    baseline = threading.active_count()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    conn.request("GET", "/api/kb/matrix/stream?hz=60")
    response = conn.getresponse()
    ok(response.status == 200
       and response.getheader("Content-Type").startswith("text/event-stream"),
       f"the stream opens: {response.getheader('Content-Type')}")
    ok(response.getheader("Cache-Control") == "no-store",
       "and no-store: these frames are device state, nothing may cache them")

    event, hello = read_frame(response)
    ok(event == "hello" and hello["rows"] == 10 and hello["cols"] == 6,
       f"the first frame is the baseline: {hello}")
    ok(hello["hz"] == 40, f"an out-of-band ?hz= is clamped to the plan's 40: {hello['hz']}")

    # The generator reads its baseline on the first poll after `hello`, so a heartbeat has to be
    # waited for before pressing: that proves the baseline exists and the press can only be an edge.
    event, frame = read_frame(response)
    while event not in (None, "ping"):
        event, frame = read_frame(response)
    ok(event == "ping" and frame["seq"] == 0,
       f"a stream with nothing to report still says so once a second: {frame}")

    keyboard.press(2, 2)
    seen = []
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        event, frame = read_frame(response)
        if event is None:
            break
        seen.append((event, frame))
        if event == "press":
            break
    ok(seen and seen[-1][0] == "press" and (seen[-1][1]["row"], seen[-1][1]["col"]) == (2, 2),
       f"a press arrives as an SSE edge: {seen[-1] if seen else None}")
    ok(isinstance(seen[-1][1]["t"], int) and seen[-1][1]["seq"] >= 1,
       "with a timestamp and a sequence number")
    keyboard.release(2, 2)
    event, frame = read_frame(response)
    while event is not None and event != "release":
        event, frame = read_frame(response)
    ok(event == "release" and (frame["row"], frame["col"]) == (2, 2),
       f"and so does a release: {frame}")

    ok(call("GET", "/api/kb/state")[0] == 200,
       "the server keeps serving while the stream is open (one thread per connection)")
    ok(call("GET", "/api/kb/macros")[0] == 200, "and the device is reachable from another request")

    # ---- the client goes away. `response.close()` matters: an HTTPResponse holds a `makefile`
    # reference to the socket, so closing the connection alone leaves the fd open and the server's
    # writes would go nowhere instead of failing -- which is the signal this loop stops on.
    response.close()
    conn.close()
    keyboard.press(7, 3)  # an edge makes the next write fail at once instead of at the heartbeat
    stopped = wait_for_streams()
    keyboard.release(7, 3)
    ok(stopped, f"closing the client ends the handler ({server.KB_STREAMS} streams still open)")
    ok(threading.active_count() <= baseline,
       f"and its thread is gone: {threading.active_count()} threads, baseline {baseline}")
    ok(call("GET", "/api/kb/state")[0] == 200, "and the rest of the server is untouched")
    ok(len([t for t in threading.enumerate() if "matrix" in (t.name or "")]) == 0,
       "no stream thread outlives its request")

    # ---- the thread cap: a browser reconnecting in a loop must not eat the server
    streams = []
    for _ in range(server.KB_STREAM_LIMIT):
        held = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
        held.request("GET", "/api/kb/matrix/stream?hz=40")
        held_response = held.getresponse()
        read_frame(held_response)  # hello: the handler is in its loop
        streams.append((held, held_response))
    ok(all(response.status == 200 for _conn, response in streams),
       f"{len(streams)} streams can be open at once "
       f"({[response.status for _conn, response in streams]})")
    code, payload = call("GET", "/api/kb/matrix/stream")
    ok(code == 429 and str(server.KB_STREAM_LIMIT) in payload["error"],
       f"one more is a 429, not a thread leak: {payload.get('error')}")
    ok(call("GET", "/api/kb/state")[0] == 200, "and ordinary requests still answer while they are open")
    for held, held_response in streams:
        held_response.close()
        held.close()
    ok(wait_for_streams(), "closing them all releases every bit of the server again")
    ok(threading.active_count() <= baseline,
       f"and every thread with them: {threading.active_count()} threads, baseline {baseline}")
    ok(call("GET", "/api/kb/state")[0] == 200, "and the server is fully back")

    # a stream that ends because the keyboard went away says so in-band
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    conn.request("GET", "/api/kb/matrix/stream?hz=40")
    response = conn.getresponse()
    read_frame(response)  # hello
    call("POST", "/api/kb/disconnect", {})
    event, frame = read_frame(response, timeout=5.0)
    while event not in (None, "error"):
        event, frame = read_frame(response, timeout=5.0)
    ok(event == "error" and "connect" in frame["error"],
       f"a stream whose keyboard disappears says so instead of going quiet: {frame}")
    conn.close()
    ok(call("POST", "/api/kb/disconnect", {})[0] == 200, "cleanup")
finally:
    httpd.shutdown()

print(f"{len(FAILS)} failures" if FAILS else "OK   all macro/lighting/matrix checks passed")
