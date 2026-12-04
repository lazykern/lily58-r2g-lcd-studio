"""HTTP API checks that need no compiler or keyboard: saved layouts, build history, and the guided two-half flash
against a simulated RP2040 bootloader drive (it appears, takes the .uf2, vanishes, and the next half appears).

    python3 test_server.py
"""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import json
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import base64
import io

from PIL import Image

from studio import server

tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-api-"))
server.DATA_DIR, server.LAYOUTS_DIR, server.BUILDS_DIR = tmp, tmp / "layouts", tmp / "builds"
server.UF2_PATH = tmp / "fw.uf2"
server.IMAGES_DIR = tmp / "images"
server.LAYOUT_FILE = tmp / "layout.json"
server._open_vial, server._kb_on_usb = (lambda: (None, None)), (lambda: False)  # never touch a real keyboard
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"


def call(method, path, body=None, headers=True):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Studio": "1", "Content-Type": "application/json"} if headers else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if r.headers["Content-Type"].startswith("application/json") else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    # ---- CSRF guard -------------------------------------------------------------------------------------------------
    assert call("POST", "/api/layouts", {"name": "x"}, headers=False)[0] == 403
    assert call("DELETE", "/api/builds/b20260101000000000-deadbeef", headers=False)[0] == 403

    # ---- pixel editor: frames -> image asset (APNG) -> frames again ---------------------------------------------------
    def png_url(color, size=(6, 4), alpha=255):
        buf = io.BytesIO()
        Image.new("RGBA", size, (*color, alpha)).save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

    st, info = call("POST", "/api/images/compose", {"frames": [png_url((255, 0, 0)), png_url((0, 255, 0), alpha=0), png_url((0, 0, 255))], "delays": [100, 250, 5]})
    assert st == 200 and (info["w"], info["h"], info["frames"]) == (6, 4, 3), (st, info)
    st, fr = call("GET", f"/api/images/{info['id']}/frames")
    assert st == 200 and (fr["w"], fr["h"], len(fr["frames"])) == (6, 4, 3)
    assert fr["delays"] == [100, 250, 20], fr["delays"]  # a 5 ms frame is raised to the 20 ms minimum
    decoded = [Image.open(io.BytesIO(base64.b64decode(u.split(",", 1)[1]))).convert("RGBA") for u in fr["frames"]]
    assert decoded[0].getpixel((0, 0)) == (255, 0, 0, 255) and decoded[1].getpixel((2, 2))[3] == 0 and decoded[2].getpixel((5, 3)) == (0, 0, 255, 255), "colours and transparency survive"
    st, one = call("POST", "/api/images/compose", {"frames": [png_url((9, 9, 9))]})
    assert st == 200 and one["frames"] == 1 and one["format"] == "PNG"
    assert call("POST", "/api/images/compose", {"frames": []})[0] == 400
    assert call("POST", "/api/images/compose", {"frames": ["data:text/plain;base64,AAAA"]})[0] == 400
    assert call("POST", "/api/images/compose", {"frames": [png_url((1, 1, 1)), png_url((1, 1, 1), size=(7, 4))]})[0] == 400, "frames must match in size"
    assert call("POST", "/api/images/compose", {"frames": [png_url((1, 1, 1), size=(541, 10))]})[0] == 400, "over the largest placeable size"
    assert call("GET", "/api/images/" + "0" * 40 + "/frames")[0] == 404

    # ---- saved layouts --------------------------------------------------------------------------------------------------
    layout = {"format": "pal256", "screens": {"left": {"bg": "#000000", "elements": []}, "right": {"bg": "#000000", "elements": []}}}
    st, a = call("POST", "/api/layouts", {"name": "  My   Face ", "layout": layout, "thumb": "data:image/png;base64,AAAA"})
    assert st == 200 and a["name"] == "My Face" and a["thumb"].startswith("data:image/png"), (st, a)
    st, b = call("POST", "/api/layouts", {"name": "my face", "layout": {**layout, "format": "rgb565"}, "thumb": "javascript:evil"})
    assert st == 200 and b["id"] == a["id"] and b["thumb"] == "", "same name overwrites; non-PNG thumbnails are dropped"
    st, other = call("POST", "/api/layouts", {"name": "Other", "layout": layout})
    assert st == 200 and other["id"] != a["id"]
    assert [m["name"] for m in call("GET", "/api/layouts")[1]] == ["Other", "my face"], "newest first; an overwrite adopts the new spelling"
    assert call("GET", f"/api/layouts/{a['id']}")[1]["layout"]["format"] == "rgb565"
    assert call("POST", "/api/layouts", {"name": "", "layout": layout})[0] == 400
    assert call("POST", "/api/layouts", {"name": "bad", "layout": {"screens": 1}})[0] == 400
    assert call("GET", "/api/layouts/l0000000000")[0] == 404
    assert call("GET", "/api/layouts/../../etc/passwd")[0] == 404
    assert call("DELETE", f"/api/layouts/{other['id']}")[0] == 200
    assert [m["name"] for m in call("GET", "/api/layouts")[1]] == ["my face"]

    # ---- build history: kept, listed newest first, pruned, downloadable, deletable ------------------------------------
    ids = []
    for i in range(server.MAX_BUILDS + 3):
        server.UF2_PATH.write_bytes(b"UF2 build %d" % i)
        ids.append(server.record_build({"screens": {}, "marker": i}, {"assets": [{"name": "x", "bytes": i}], "sizeLine": "size"}))
        time.sleep(0.002)
    builds = call("GET", "/api/builds")[1]
    assert len(builds) == server.MAX_BUILDS, len(builds)
    assert builds[0]["id"] == max(ids) and builds[-1]["id"] == sorted(ids)[3], "oldest builds are pruned"
    assert "layout" not in builds[0]
    bid = builds[0]["id"]
    st, data = call("GET", f"/api/builds/{bid}/download")
    assert st == 200 and data == b"UF2 build %d" % (server.MAX_BUILDS + 2), data
    assert call("GET", f"/api/builds/{bid}/layout")[1]["marker"] == server.MAX_BUILDS + 2
    assert call("GET", "/api/builds/b20260101000000000-deadbeef/download")[0] == 404
    assert call("DELETE", f"/api/builds/{bid}")[0] == 200 and len(call("GET", "/api/builds")[1]) == server.MAX_BUILDS - 1

    # ---- guided two-half flash against a simulated bootloader ------------------------------------------------------------
    drive = tmp / "RPI-RP2"
    server.UF2_PATH.write_bytes(b"CURRENT FIRMWARE")
    seen, halves_done = [], threading.Event()

    def make_drive():
        drive.mkdir(exist_ok=True)
        (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader")

    def board():  # appears, accepts a .uf2, reboots (drive vanishes), then the user presses BOOT on the other half
        for half in range(2):
            time.sleep(0.3)
            make_drive()
            while not list(drive.glob("*.uf2")):
                time.sleep(0.05)
            seen.append(list(drive.glob("*.uf2"))[0].read_bytes())
            shutil.rmtree(drive)
            time.sleep(0.8)
        halves_done.set()

    def wait_drive(timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if (drive / "INFO_UF2.TXT").exists():
                return drive
            time.sleep(0.05)
        return None

    server.find_rp2_drive = wait_drive
    threading.Thread(target=board, daemon=True).start()
    assert call("POST", "/api/flash", {"halves": 2})[0] == 200
    assert call("POST", "/api/flash", {"halves": 2})[0] == 409, "only one flash at a time"
    steps = set()
    end = time.monotonic() + 30
    while time.monotonic() < end:
        status = call("GET", "/api/flash/status")[1]
        steps.add((status["state"], status["step"]))
        if status["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert status["state"] == "done", status
    assert halves_done.wait(5) and seen == [b"CURRENT FIRMWARE"] * 2, seen
    assert {("waiting", 1), ("waiting", 2)} <= {(s, n) for s, n in steps if s == "waiting"} or ("copying", 2) in steps, steps

    # flashing an older build from history, one half only
    old = call("GET", "/api/builds")[1][-1]["id"]
    seen.clear(); halves_done.clear()
    threading.Thread(target=lambda: (time.sleep(0.2), make_drive(), [time.sleep(0.05) for _ in iter(lambda: not list(drive.glob("*.uf2")), False)],
                                     seen.append(list(drive.glob("*.uf2"))[0].read_bytes()), shutil.rmtree(drive)), daemon=True).start()
    assert call("POST", "/api/flash", {"build": old, "halves": 1})[0] == 200
    end = time.monotonic() + 30
    while call("GET", "/api/flash/status")[1]["state"] not in ("done", "error") and time.monotonic() < end:
        time.sleep(0.05)
    assert call("GET", "/api/flash/status")[1]["state"] == "done" and seen and seen[0].startswith(b"UF2 build 3"), seen
    assert call("POST", "/api/flash", {"build": "b20260101000000000-deadbeef"})[0] == 400

    # no bootloader drive: the job ends with a clear error instead of hanging
    server.FLASH_TIMEOUT = 0.3
    server.find_rp2_drive = lambda timeout: None
    assert call("POST", "/api/flash", {"halves": 1})[0] == 200
    end = time.monotonic() + 10
    while call("GET", "/api/flash/status")[1]["state"] not in ("done", "error") and time.monotonic() < end:
        time.sleep(0.05)
    s = call("GET", "/api/flash/status")[1]
    assert s["state"] == "error" and "RPI-RP2" in s["message"], s
    assert call("POST", "/api/flash", {"halves": 1})[0] == 200, "a failed flash releases the lock"
    time.sleep(0.8)
    # ---- content hash vs generated C: an edit that changes the compiled code must change the content hash ---------
    import copy
    import re as _re
    from studio import codegen
    fonts = server.load_fonts()

    def gen(layout):
        norm = codegen.normalize(layout, fonts, {})
        c = codegen.generate(norm, fonts, {})[0]
        c = _re.sub(r"static const live_cfg_t live_defaults = \{.*?\n\};", "", c, flags=_re.S)
        return _re.sub(r"#define STUDIO_(EE_|CONTENT_)?HASH .*", "", c), codegen.content_hash(norm, fonts)
    font2 = next(f for f in fonts if f != "px18")
    muts = {"xy": dict(x=23, y=42), "wh": dict(w=50, h=36), "color": dict(color="#00ff00"), "offColor": dict(offColor="#123456"),
            "idleColor": dict(idleColor="#654321"), "align": dict(align="left"), "hidden": dict(hidden=True), "font": dict(font=font2)}
    lies = []
    for t in codegen.TYPES:
        if t == "image":
            continue
        base = {"screens": {"left": {"elements": [{"id": "a", "type": t, "x": 20, "y": 40, "w": 40, "h": 30, "color": "#ff0000", "text": "hi"}]}}}
        c1, h1 = gen(base)
        for name, m in muts.items():
            other = copy.deepcopy(base); other["screens"]["left"]["elements"][0].update(m)
            c2, h2 = gen(other)
            if c1 != c2 and h1 == h2:
                lies.append(f"{t}.{name}")
    assert not lies, f"compiled-in edits the badge would call live: {lies}"

    # ---- live push vs a simulated keyboard: structure hash gates the push, content hash flags edits only a flash applies --
    lay = {"screens": {"left": {"elements": [{"id": "a", "type": "text", "text": "hi", "x": 10, "y": 10}]}, "right": {"elements": []}}}
    st, saved = call("PUT", "/api/layout", lay)
    assert st == 200 and len(saved["hash"]) == 8 and len(saved["content"]) == 8, saved
    flashed, sent = dict(saved), []

    def fake_kb(legacy=False):
        def xfer(pkt):
            sent.append(pkt)
            rep = bytearray(pkt.ljust(32, b"\0")); rep[1] = 0xAC
            if pkt[1] == 0x01:
                rep[2:6] = int(flashed["hash"], 16).to_bytes(4, "little"); rep[6] = 1; rep[7] = 1
                rep[8:12] = b"\0\0\0\0" if legacy else int(flashed["content"], 16).to_bytes(4, "little")
            return bytes(rep)
        server._open_kb_hid = lambda: (xfer, lambda: None)

    fake_kb()
    st, ping = call("POST", "/api/live", {"action": "ping"})
    assert st == 200 and (ping["hash"], ping["content"]) == (flashed["hash"], flashed["content"]), ping
    moved = json.loads(json.dumps(lay)); moved["screens"]["left"]["elements"][0].update(x=40, color="#ff0000")
    assert call("PUT", "/api/layout", moved)[1]["content"] == flashed["content"], "position/colour edits stay live-pushable"
    st, res = call("POST", "/api/live", {"action": "push", "layout": moved})
    assert st == 200 and res["count"] == 1 and res["partial"] is False, res
    assert any(p[1] == 0x03 and int.from_bytes(p[3:5], "little") == 40 for p in sent), "element packet carries the new x"
    retext = json.loads(json.dumps(lay)); retext["screens"]["left"]["elements"][0]["text"] = "bye"
    assert call("PUT", "/api/layout", retext)[1]["content"] != flashed["content"], "text is compiled in"
    assert call("POST", "/api/live", {"action": "push", "layout": retext})[1]["partial"] is True
    added = json.loads(json.dumps(lay)); added["screens"]["right"]["elements"].append({"id": "b", "type": "text", "text": "x", "x": 5, "y": 5})
    st, res = call("POST", "/api/live", {"action": "push", "layout": added})
    assert st == 400 and res.get("mismatch"), res
    fake_kb(legacy=True)
    assert call("POST", "/api/live", {"action": "ping"})[1]["content"] is None, "old firmware without content hash"
    assert call("POST", "/api/live", {"action": "push", "layout": retext})[1]["partial"] is False
    assert call("POST", "/api/live", {"action": "pull"})[0] == 400, "firmware without embedded bundle"

    # ---- keyboard persistence: pull embedded bundle + live EEPROM overrides -----------------------------------------
    bundle_gz = server.compressed_bundle(lay)
    live_scr = codegen.pack_live_screen(codegen.normalize(moved, fonts, {}))
    live_el = codegen.pack_live_element(codegen.normalize(moved, fonts, {})["screens"]["left"]["elements"][0], ["px18"])

    def fake_kb_bundle(modified=False):
        def xfer(pkt):
            rep = bytearray(pkt.ljust(32, b"\0")); rep[1] = 0xAC
            cmd = pkt[1]
            if cmd == 0x01:
                rep[2:6] = int(flashed["hash"], 16).to_bytes(4, "little"); rep[6] = 1; rep[7] = 1
                rep[8:12] = int(flashed["content"], 16).to_bytes(4, "little")
                rep[13:17] = len(bundle_gz).to_bytes(4, "little")
            elif cmd == 0x06:
                off = int.from_bytes(pkt[2:6], "little")
                chunk = bundle_gz[off:off + 29]
                rep[2] = len(chunk)
                rep[3:3 + len(chunk)] = chunk
            elif cmd == 0x07:
                if pkt[2] == 0:
                    rep[2:2 + len(live_scr)] = live_scr
                    rep[13] = 1
                    rep[14] = 1 if modified else 0
                elif pkt[2] == 1 and pkt[3] == 0:
                    rep[2] = 0
                    rep[3:3 + len(live_el)] = live_el
            return bytes(rep)
        server._open_kb_hid = lambda: (xfer, lambda: None)

    fake_kb_bundle(modified=False)
    st, p_info = call("POST", "/api/live", {"action": "ping"})
    assert st == 200 and p_info["hasBundle"] is True and p_info["bundleBytes"] == len(bundle_gz), p_info
    st, pulled = call("POST", "/api/live", {"action": "pull"})
    assert st == 200 and pulled["liveModified"] is False and pulled["layout"] == lay, pulled

    fake_kb_bundle(modified=True)
    st, pulled_mod = call("POST", "/api/live", {"action": "pull"})
    assert st == 200 and pulled_mod["liveModified"] is True
    assert pulled_mod["layout"]["screens"]["left"]["elements"][0]["x"] == 40
    assert pulled_mod["layout"]["screens"]["left"]["elements"][0]["color"] == "#ff0000"
    assert call("GET", "/api/layout")[1]["screens"]["left"]["elements"][0]["x"] == 40

    server._open_kb_hid = lambda: (None, None)
    assert call("POST", "/api/live", {"action": "ping"})[0] == 400

    print("OK  server API: pixel editor compose/frames, live push hashes, keyboard persistence (bundle + live EEPROM), saved layouts, build history, guided 2-half flash")
finally:
    httpd.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)
