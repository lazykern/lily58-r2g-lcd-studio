"""WS4: the `/api/kb/*` HTTP API, driven the way the browser drives it.

    .venv/bin/python tests/test_kb_api.py

The real `server.Handler` over a real `ThreadingHTTPServer`, with `transport.open_link` pointed at
a `FakeKeyboard`, so every request is a request: JSON in, JSON out, the same X-Studio rule the
rest of the studio uses. What is asserted here is the part a browser can get wrong -- status
codes, error shapes, and that an absent or locked keyboard is never a 500 and never a silent
success.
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
from studio.vial import fake as firmware
from studio.vial import session as session_mod
from studio.vial import transport

OK, FAILS = "OK  ", []


def ok(condition, message):
    print((OK if condition else "FAIL ") + message)
    if not condition:
        FAILS.append(message)


# A real clock, but 50x faster for the firmware, and a 10 ms host poll: the unlock handshake needs
# 50 polls at more than 100 ms apiece on the keyboard's side, which would be five seconds of a
# test run otherwise. Neither patch changes what is being tested -- the packets are identical.
firmware_clock = lambda: time.monotonic() * 50  # noqa: E731
session_mod.UNLOCK_POLL_INTERVAL = 0.01

tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-kbapi-"))
server.DATA_DIR, server.LAYOUTS_DIR, server.BUILDS_DIR = tmp, tmp / "layouts", tmp / "builds"
server.IMAGES_DIR, server.LAYOUT_FILE = tmp / "images", tmp / "layout.json"
server.UF2_PATH = tmp / "fw.uf2"
server.KB_SESSION = None
server._open_vial, server._kb_on_usb = (lambda: (None, None)), (lambda: False)

keyboard = firmware.FakeKeyboard(clock=firmware_clock)
transport.open_link = lambda: keyboard.send  # the session opens the simulator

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
            return r.status, (json.loads(raw) if r.headers["Content-Type"].startswith("application/json") else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def rejects(status, path, body=None, headers=True, expect=None):
    code, payload = call("POST", path, body if body is not None else {}, headers=headers)
    ok(code == status and isinstance(payload.get("error"), str),
       f"POST {path} -> {status} with an 'error' field ({code}: {payload.get('error')})")
    if expect:
        ok(expect in payload.get("error", ""), f"  the error says why: {payload.get('error')!r}")
    return code, payload


try:
    # ---- no session yet ------------------------------------------------------------------------
    code, payload = call("GET", "/api/kb/state")
    ok(code == 409 and "connect" in payload["error"], f"GET /api/kb/state without a keyboard is a 409, not a 500 ({code})")
    ok(call("GET", "/api/kb/capabilities")[0] == 409, "GET /api/kb/capabilities is a 409 too")
    ok(call("GET", "/api/kb/geometry")[0] == 409, "GET /api/kb/geometry is a 409 too")
    ok(call("GET", "/api/kb/catalog")[0] == 409, "GET /api/kb/catalog is a 409 too")

    # ---- the X-Studio rule covers the new mutations --------------------------------------------
    for path, body in (("/api/kb/connect", {}), ("/api/kb/keymap", {"changes": []}),
                       ("/api/kb/disconnect", {}), ("/api/kb/vil/save", {})):
        code, payload = call("POST", path, body, headers=False)
        ok(code == 403 and payload.get("error") == "missing X-Studio header",
           f"POST {path} without X-Studio is 403, like every other mutation")

    # ---- connect -------------------------------------------------------------------------------
    code, payload = call("POST", "/api/kb/connect")
    ok(code == 200 and payload["ok"] is True and payload["reused"] is False,
       "POST /api/kb/connect opens the session")
    state = payload["state"]
    ok(state["connected"] is True and state["protocol"] == {"via": 9, "vial": 6},
       "connect returns the same snapshot GET /api/kb/state does")
    code, again = call("POST", "/api/kb/connect")
    ok(code == 200 and again["reused"] is True, "a second connect reuses it instead of reopening")

    code, live = call("GET", "/api/kb/state")
    ok(code == 200 and live == state, "GET /api/kb/state is the snapshot, unchanged by the second connect")
    ok(live["keymap"][0][0] == [4, 5, 6, 7, 8, 9] and len(live["encoder_map"]) == 4,
       "the snapshot carries the keymap and the encoder map")

    code, caps = call("GET", "/api/kb/capabilities")
    ok(code == 200 and caps == live["capabilities"], "GET /api/kb/capabilities is the state's capabilities")
    ok(caps["keymap"] is True and caps["lighting"] == "vialrgb", "and it names the lighting mode")

    code, geometry = call("GET", "/api/kb/geometry")
    ok(code == 200 and len(geometry["keys"]) == 64 and geometry["rows"] == 10,
       "GET /api/kb/geometry is WS2's geometry")

    code, catalogue = call("GET", "/api/kb/catalog")
    ok(code == 200 and len(catalogue["groups"]) == 10 and catalogue["protocol"] == 6,
       "GET /api/kb/catalog is the keycode catalogue")
    ok(catalogue["rev"] == live["catalogRev"], "the catalogue and the snapshot agree on catalogRev")
    ok(catalogue["settings"]["supported"] is True and isinstance(catalogue["settings"]["tabs"], list),
       "the catalogue carries the QMK settings schema as well")
    ok(any(entry["id"] == "KC_A" for group in catalogue["groups"] for entry in group["entries"]),
       "with the keycodes the picker needs")

    # ---- keymap --------------------------------------------------------------------------------
    code, result = call("POST", "/api/kb/keymap",
                        {"changes": [{"layer": 0, "row": 0, "col": 0, "keycode": 5},
                                     {"layer": 0, "row": 0, "col": 1, "keycode": 6}]})
    ok(code == 200 and result["ok"] is True and result["applied"] == 2 and result["rejected"] == [],
       "POST /api/kb/keymap applies a change set and reports the contract's shape")
    ok(keyboard.keymap[0][0][:2] == [5, 6], "the simulated firmware holds them")
    ok(len(result["dirty"]) == 2, "and the answer carries the undo journal")

    code, skipped = call("POST", "/api/kb/keymap",
                         {"changes": [{"layer": 0, "row": 0, "col": 0, "keycode": 5}]})
    ok(code == 200 and skipped["applied"] == 0 and skipped["skipped"] == 1,
       "re-sending a value is a no-op (and spends no EEPROM)")

    rejects(400, "/api/kb/keymap", {"changes": [{"layer": 9, "row": 0, "col": 0, "keycode": 4}]}, expect="layer 9")
    rejects(400, "/api/kb/keymap", {"changes": [{"layer": 0, "row": 0, "col": 0}]}, expect="keycode")
    rejects(400, "/api/kb/keymap", {"changes": [{"layer": 0, "row": 0, "col": 0, "keycode": 70000}]})
    rejects(400, "/api/kb/keymap", {})
    code, payload = call("POST", "/api/kb/keymap", {"changes": [{"layer": 0, "row": 0, "col": 0, "keycode": 0x7C00}]})
    ok(code == 409 and "unlock" in payload["error"], "a QK_BOOT push on a locked keyboard is a 409 that names the unlock")
    ok(keyboard.keymap[0][0][0] == 5, "and nothing was written")

    # ---- unlock / lock -------------------------------------------------------------------------
    for key in ((0, 0), (1, 0)):
        keyboard.press(*key)
    code, unlocked = call("POST", "/api/kb/unlock", {})
    ok(code == 200 and unlocked["ok"] is True and unlocked["polls"] > 0,
       f"POST /api/kb/unlock holds the keys the firmware asked for ({unlocked.get('polls')} polls)")
    ok([list(k) for k in unlocked["keys"]] == [[0, 0], [1, 0]], "and reports which keys they were")
    ok(call("GET", "/api/kb/state")[1]["locked"] is False, "the snapshot now says unlocked")
    code, boot = call("POST", "/api/kb/keymap", {"changes": [{"layer": 0, "row": 0, "col": 0, "keycode": 0x7C00}]})
    ok(code == 200 and boot["ok"] is True, "the bootloader keycode now goes through, alone")
    ok(keyboard.keymap[0][0][0] == 0x7C00, "and survives on the keyboard (0x05 skips the firewall)")
    code, locked = call("POST", "/api/kb/lock", {})
    ok(code == 200 and locked["locked"] is True and call("GET", "/api/kb/state")[1]["locked"] is True,
       "POST /api/kb/lock locks it again")

    # ---- undo ----------------------------------------------------------------------------------
    code, undone = call("POST", "/api/kb/undo", {"layer": 0, "row": 0, "col": 1})
    ok(code == 200 and undone["undone"]["restored"] == 5 and keyboard.keymap[0][0][1] == 5,
       "POST /api/kb/undo writes the previous value back")
    rejects(400, "/api/kb/undo", {"layer": 0, "row": 0, "col": 1}, expect="nothing to undo")
    rejects(400, "/api/kb/undo", {"layer": 0, "row": 0, "col": 0}, expect="outside the undo journal")

    # ---- encoders, options, settings, dynamic entries ------------------------------------------
    code, encoder = call("POST", "/api/kb/encoder", {"layer": 0, "index": 0, "direction": 1, "keycode": 0x80})
    ok(code == 200 and encoder["applied"] == 1 and keyboard.encoder_map[0][0] == (0x80, 0x80),
       "POST /api/kb/encoder writes and verifies a direction")
    rejects(400, "/api/kb/encoder", {"layer": 0, "index": 9, "direction": 0, "keycode": 4}, expect="index 9")
    rejects(400, "/api/kb/encoder", {"layer": 0, "index": 0, "direction": 2, "keycode": 4})

    code, options = call("POST", "/api/kb/options", {"options": [1]})
    ok(code == 200 and options["value"] == 1 and keyboard.layout_options == 1,
       "POST /api/kb/options packs the choices and writes the bitfield")
    ok(call("POST", "/api/kb/options", {"value": 0})[1]["value"] == 0, "a packed u32 is accepted as well")
    rejects(400, "/api/kb/options", {"options": [1, 1]}, expect="layout options")
    rejects(400, "/api/kb/options", {})

    code, settings = call("POST", "/api/kb/settings", {"changes": [{"qsid": 7, "value": 190}]})
    ok(code == 200 and settings["applied"] == 1 and keyboard.settings[7] == 190,
       "POST /api/kb/settings writes a setting and reads it back")
    rejects(400, "/api/kb/settings", {"changes": [{"qsid": 8, "value": 1}]}, expect="does not implement")
    rejects(400, "/api/kb/settings", {"changes": [{"qsid": 99, "value": 1}]}, expect="qsid 99")
    rejects(400, "/api/kb/settings", {})

    code, dynamic = call("POST", "/api/kb/dynamic",
                         {"kind": "combo", "index": 0, "entry": ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"]})
    ok(code == 200 and dynamic["ok"] is True and keyboard.combo_entries[0][8:10] == b"\x29\x00",
       "POST /api/kb/dynamic writes a combo entry and verifies it")
    code, tap = call("POST", "/api/kb/dynamic",
                     {"kind": "tap_dance", "index": 1, "entry": ["KC_A", "KC_B", "KC_C", "KC_D", 150]})
    ok(code == 200 and keyboard.tap_dance_entries[1][-2:] == b"\x96\x00", "and a tap dance entry")
    rejects(400, "/api/kb/dynamic", {"kind": "nope", "index": 0, "entry": []}, expect="unknown dynamic entry kind")
    rejects(400, "/api/kb/dynamic", {"kind": "combo", "index": 99, "entry": []}, expect="index 99")

    # ---- .vil save / load ----------------------------------------------------------------------
    code, saved = call("POST", "/api/kb/vil/save", {})
    ok(code == 200 and saved["ok"] is True and isinstance(saved["vil"], str),
       "POST /api/kb/vil/save returns the document as text")
    ok(saved["vil"].startswith('{\n  "version": 1') and saved["vil"].endswith("\n"),
       "pretty-printed, with a trailing newline (a .vil lives in git)")
    ok(saved["name"].endswith(".vil") and saved["uid"] == live["uid"], "with a filename and the uid")
    ok(json.loads(saved["vil"])["layout"][0][0][0] == "QK_BOOT",
       "and the keymap is in it, by Vial id (the bootloader key too)")

    code, payload = call("POST", "/api/kb/vil/load", {"vil": saved["vil"]})
    ok(code == 409 and "unlock" in payload["error"],
       "loading a .vil that holds a bootloader key on a locked keyboard is a 409, before any write")
    for key in ((0, 0), (1, 0)):
        keyboard.press(*key)
    ok(call("POST", "/api/kb/unlock", {})[0] == 200, "unlock it again for the restore")
    code, loaded = call("POST", "/api/kb/vil/load", {"vil": saved["vil"]})
    ok(code == 200 and loaded["ok"] is True and loaded["rejected"] == [],
       "POST /api/kb/vil/load restores it, with nothing rejected")
    ok(call("POST", "/api/kb/vil/save", {})[1]["vil"] == saved["vil"],
       "save -> load -> save is byte-identical over HTTP too")

    foreign = saved["vil"].replace(f'"uid": {json.loads(saved["vil"])["uid"]}', '"uid": 42')
    code, payload = call("POST", "/api/kb/vil/load", {"vil": foreign})
    ok(code == 400 and "another keyboard" in payload["error"],
       "a foreign .vil is refused with a 400 that says whose it is")
    code, forced = call("POST", "/api/kb/vil/load", {"vil": foreign, "allowUidMismatch": True})
    ok(code == 200 and forced["ok"] is True, "allowUidMismatch loads it anyway")
    rejects(400, "/api/kb/vil/load", {"vil": "not a .vil"}, expect="JSON")
    rejects(400, "/api/kb/vil/load", {})

    # ---- the device going away, and coming back ------------------------------------------------
    ok(call("POST", "/api/kb/disconnect", {})[1] == {"ok": True, "connected": False},
       "POST /api/kb/disconnect closes the session")
    ok(call("GET", "/api/kb/state")[0] == 409, "and the snapshot is a 409 again")
    ok(call("POST", "/api/kb/disconnect")[0] == 200, "disconnecting twice is fine")


    def gone():
        raise transport.TransportError("gone", "no keyboard 7171:0012 on USB")


    transport.open_link = gone
    code, payload = call("POST", "/api/kb/connect")
    ok(code == 409 and "not on USB" in payload["error"],
       "connecting with no keyboard on USB is a 409 with the reason, never a 500")
    ok(server.KB_SESSION is None, "and no half-open session is left behind")

    def busy():
        raise transport.TransportError("busy", "EBUSY")


    transport.open_link = busy
    code, payload = call("POST", "/api/kb/connect")
    ok(code == 409 and "Vial.app" in payload["error"], "a keyboard held by Vial.app is a 409 that says so")

    transport.open_link = lambda: keyboard.send
    ok(call("POST", "/api/kb/connect")[0] == 200, "and connecting works again once it is back")

    # ---- plumbing ------------------------------------------------------------------------------
    ok(call("GET", "/api/kb/nope")[0] == 404, "an unknown GET route under /api/kb/ is a 404")
    rejects(404, "/api/kb/nope", {}, expect="not found")
    code, meta = call("GET", "/api/meta")
    ok(code == 200 and "keys" in meta, "the LCD editor's own routes still answer")
    ok(call("GET", "/api/layout")[0] == 200, "and the layout route still answers")
    ok(call("POST", "/api/kb/disconnect")[0] == 200, "cleanup")
finally:
    httpd.shutdown()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

print(f"{len(FAILS)} failures" if FAILS else "OK   all keymap API checks passed")
