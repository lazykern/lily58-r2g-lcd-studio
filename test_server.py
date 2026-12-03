"""HTTP API checks that need no compiler or keyboard: saved layouts, build history, and the guided two-half flash
against a simulated RP2040 bootloader drive (it appears, takes the .uf2, vanishes, and the next half appears).

    python3 test_server.py
"""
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

import server

tmp = Path(tempfile.mkdtemp(prefix="lcdstudio-api-"))
server.DATA_DIR, server.LAYOUTS_DIR, server.BUILDS_DIR = tmp, tmp / "layouts", tmp / "builds"
server.UF2_PATH = tmp / "fw.uf2"
server.IMAGES_DIR = tmp / "images"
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
    print("OK  server API: pixel editor compose/frames, saved layouts, build history (prune/download/layout/delete), guided 2-half flash, error + lock release")
finally:
    httpd.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)
