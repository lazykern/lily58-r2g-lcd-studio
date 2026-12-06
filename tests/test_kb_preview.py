"""The pane's board before anything is plugged in: `/api/kb/preview` built from `vial.json`.

    .venv/bin/python tests/test_kb_preview.py

The preview exists because a hardcoded skeleton draws a keyboard you do not own -- the wrong key
count, the wrong stagger, the wrong keycodes behind the tray. What is asserted here is that the
payload is the *same shape* a connected keyboard returns (so `kb/api.js::validateState` accepts it
and every panel works), that the numbers come from the definition rather than from a table, and
that it needs no session: no USB, no `/api/kb/connect`, one GET.

Both halves are covered: a small synthetic definition that always travels with the test (so the
contract is checked on a machine with no QMK tree), and this project's real `vial.json` when it is
on disk (so the numbers the pane actually draws with are pinned).
"""
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import server
from studio.vial import preview

FAILS = []


def ok(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


# A definition with one of everything the preview has to survive: a legend, a cell that is a decal
# until the split-backspace option says otherwise, a select option, a boolean option, and one knob.
SYNTHETIC = r"""{
    "lighting": "none",
    "matrix": {"rows": 2, "cols": 2},
    "layouts": {
        "labels": [["Split Backspace", "ANSI", "ISO"], "Encoder"],
        "keymap": [
            ["0,1\nTAB", {"x": 1}, "1,1\nENT"],
            [{"x": 0, "d": true}, "0,0\n\n\n0,0", {"x": 5}, "0,0\n\n\n0,1"],
            [{"x": 3}, "0,0\n\n\n\n\n\n\n\n\ne"]
        ]
    }
}"""


def write(tmp, text, name="vial.json"):
    path = Path(tmp, name)
    path.write_text(text)
    return path


def check_state(state, where):
    """Every shape rule `kb/api.js::validateState` enforces, because that is what accepts the payload."""
    for key in ("connected", "preview", "locked"):
        ok(isinstance(state.get(key), bool), f"{where}: {key} is a boolean")
    for key in ("layers", "rows", "cols", "encoders", "layout_options"):
        ok(isinstance(state.get(key), int), f"{where}: {key} is an integer")
    ok(isinstance(state.get("protocol", {}).get("via"), int), f"{where}: protocol.via is an integer")
    ok(isinstance(state.get("uid"), str), f"{where}: uid is a string")
    ok(isinstance(state.get("catalogRev"), str) and state["catalogRev"], f"{where}: catalogRev is a non-empty string")

    caps = state.get("capabilities") or {}
    for key in ("keymap", "macros", "dynamic", "settings", "matrix", "bootloader", "definition"):
        ok(isinstance(caps.get(key), bool), f"{where}: capabilities.{key} is a boolean")
    ok(isinstance(caps.get("lighting"), str), f"{where}: capabilities.lighting is a string")

    geometry = state.get("geometry") or {}
    ok(isinstance(geometry.get("keys"), list) and geometry["keys"], f"{where}: geometry has keys")
    for key in geometry["keys"]:
        placed = (isinstance(key.get("row"), int) and isinstance(key.get("col"), int)) or \
                 (isinstance(key.get("index"), int) and isinstance(key.get("direction"), int))
        ok(placed, f"{where}: a geometry key at {key.get('x')},{key.get('y')} has row/col or index/direction")
        ok(isinstance(key.get("x"), (int, float)) and isinstance(key.get("rot"), (int, float)),
           f"{where}: that key carries x/rot")
    ok(isinstance(geometry.get("options"), list), f"{where}: geometry.options is an array")

    keymap = state.get("keymap") or []
    ok(len(keymap) == state["layers"], f"{where}: keymap has one entry per layer")
    ok(all(len(rows) == state["rows"] and all(len(row) == state["cols"] for row in rows) for rows in keymap),
       f"{where}: keymap[layer] is rows x cols")
    ok(all(isinstance(code, int) and 0 <= code <= 0xFFFF for rows in keymap for row in rows for code in row),
       f"{where}: every keycode is a u16")
    encoder_map = state.get("encoder_map") or []
    ok(len(encoder_map) == state["layers"], f"{where}: encoder_map has one entry per layer")
    ok(all(len(layer) == state["encoders"] and all(len(pair) == 2 for pair in layer) for layer in encoder_map),
       f"{where}: encoder_map[layer] is encoders x [cw, ccw]")


def check_payload(payload, where):
    ok(set(payload) == {"state", "catalog", "source"}, f"{where}: the payload is exactly state + catalog + source")
    check_state(payload["state"], where)
    catalog = payload["catalog"]
    ok(isinstance(payload["source"], str) and payload["source"].endswith("vial.json"),
       f"{where}: source names the definition it was built from")
    ok(isinstance(catalog.get("groups"), list) and catalog["groups"], f"{where}: the catalogue has groups")
    ok(all(group.get("id") and group.get("title") and isinstance(group.get("entries"), list) for group in catalog["groups"]),
       f"{where}: every group has an id, a title and entries")
    entries = [entry for group in catalog["groups"] for entry in group["entries"]]
    ok(len(entries) > 100, f"{where}: the catalogue is the real one ({len(entries)} keycodes)")
    ok(all(entry.get("id") and "label" in entry and isinstance(entry.get("code"), int) for entry in entries),
       f"{where}: every keycode has an id, a label and a code")
    ok(catalog.get("rev") == payload["state"]["catalogRev"], f"{where}: the catalogue rev is the state's rev")
    ok(isinstance(catalog.get("settings"), dict), f"{where}: the catalogue carries the settings shapes")
    return entries


with tempfile.TemporaryDirectory(prefix="lcdstudio-preview-") as tmp:
    # ---- a synthetic definition: the contract, on any machine --------------------------------
    small = preview.build(write(tmp, SYNTHETIC))
    state = small["state"]
    check_payload(small, "synthetic")
    ok(state["preview"] is True and state["connected"] is False,
       "synthetic: the snapshot says preview, not connected")
    ok((state["rows"], state["cols"], state["layers"]) == (2, 2, preview.LAYERS),
       f"synthetic: matrix and layers come from the definition ({state['rows']}x{state['cols']} x{state['layers']})")
    ok(state["encoders"] == 1, f"synthetic: one knob, counted by index not by layout entry ({state['encoders']})")
    ok(state["capabilities"]["settings"] is True,
       "synthetic: the firmware answers QMK settings whatever the definition's lighting is")
    ok(state["capabilities"]["lighting"] == "none", f"synthetic: lighting {state['capabilities']['lighting']!r}")
    ok(state["keymap"] == [[[0] * 2] * 2] * len(state["keymap"]),
       "synthetic: with no compiled keymap in hand the grid is empty, not invented")
    ok(all(code == 0 for rows in state["keymap"] for row in rows for code in row),
       "synthetic: KC_NO everywhere, rather than made-up keycodes")
    ok(state["keymapFrom"] is None, "synthetic: and it says it has no keymap source")
    decal = [key for key in state["geometry"]["keys"] if key.get("decal")]
    ok(len(decal) == 1 and (decal[0]["row"], decal[0]["col"]) == (0, 0),
       f"synthetic: the cell that is only a decal under choice 0 is kept and marked ({len(decal)})")
    ok(decal and [variant["decal"] for variant in decal[0]["variants"]] == [True, False],
       "synthetic: its variants say decal-then-key, which is what the grid gates on")
    legends = {(key["row"], key["col"]): key["labels"] for key in state["geometry"]["keys"] if key.get("row") is not None}
    ok(legends.get((0, 1)) == ["TAB"] and legends.get((1, 1)) == ["ENT"],
       f"synthetic: legends survive the trip ({legends})")
    titles = [option["title"] for option in state["geometry"]["options"]]
    ok(titles == ["Split Backspace", "Encoder"], f"synthetic: layout options {titles}")

    # ---- a missing definition is an error with a message, not an empty board -----------------
    missing = Path(tmp, "nope", "vial.json")
    ok(not missing.exists(), "there is no definition at a path that does not exist")
    try:
        preview.build(missing)
        ok(False, "building from a missing vial.json raises")
    except OSError:
        ok(True, "building from a missing vial.json raises OSError")
    try:
        preview.build(write(tmp, "not json", "broken.json"))
        ok(False, "invalid JSON raises")
    except json.JSONDecodeError:
        ok(True, "invalid JSON raises JSONDecodeError")

    # ---- the compiled keymap: LAYOUT() order -> [layer][row][col] -----------------------------
    placed = preview.place({"layers": [[0x29, 0x1E, 0x04, 0x05]], "positions": [(0, 0), (0, 1), (1, 1)]},
                           rows=2, cols=2, layers=2)
    ok(placed[0][0] == [0x29, 0x1E] and placed[0][1] == [0, 0x04],
       f"keycodes land on their matrix cells in LAYOUT order ({placed[0]})")
    ok(placed[1] == [[0, 0], [0, 0]], "a layer keymap.c does not have stays empty")
    offgrid = preview.place({"layers": [[1, 2]], "positions": [(5, 5), (0, 0)]}, rows=2, cols=2)
    ok(offgrid[0][0] == [2, 0] and offgrid[0][1] == [0, 0],
       f"a keycode outside the matrix is dropped instead of shifting the rest ({offgrid[0]})")
    ok(preview.place(None, rows=2, cols=2, layers=1) == [[[0, 0], [0, 0]]], "no defaults means an empty grid")

    defaults = {"layers": [[0x29, 0x1E, 0x04, 0x05]], "positions": [(0, 0), (0, 1), (1, 1), (1, 0)],
                "source": "keymap.c"}
    with_defaults = preview.build(write(tmp, SYNTHETIC, "with-keymap.json"), defaults=defaults)
    ok(with_defaults["state"]["keymapFrom"] == "keymap.c",
       "the snapshot names where its keycodes came from")
    ok(with_defaults["state"]["keymap"][0] == [[0x29, 0x1E], [0x05, 0x04]],
       f"and carries them as [row][col] ({with_defaults['state']['keymap'][0]})")

    # ---- the cache is keyed on the file, not on the process ----------------------------------
    path = write(tmp, SYNTHETIC, "cached.json")
    first = preview.cached(path)
    ok(preview.cached(path) is first, "a second call hits the cache instead of rebuilding")
    path.write_text(SYNTHETIC.replace('"rows": 2', '"rows": 2').replace('"cols": 2', '"cols": 3'))
    path.touch()
    second = preview.cached(path)
    ok(second is not first, "touching the file rebuilds the preview")
    ok(second["state"]["cols"] == 3, f"and the rebuild sees the edit (cols {second['state']['cols']})")

    # ---- this project's own definition, when it is on disk ------------------------------------
    real = server.KEYMAP_DIR / "vial.json"
    if real.is_file():
        payload = preview.build(real)
        entries = check_payload(payload, "lily58")
        state = payload["state"]
        ok((state["rows"], state["cols"], state["layers"]) == (10, 6, 4),
           f"lily58: {state['rows']}x{state['cols']} matrix, {state['layers']} layers")
        ok(state["encoders"] == 2, f"lily58: two knobs, not eight layout entries ({state['encoders']})")
        ok(state["capabilities"]["lighting"] == "vialrgb", "lily58: lighting is vialrgb")
        ok(len(state["geometry"]["keys"]) == 64, f"lily58: 64 geometry entries ({len(state['geometry']['keys'])})")
        cells = [key for key in state["geometry"]["keys"] if key.get("row") is not None]
        ok(len(cells) == 60, f"lily58: 60 matrix cells, 58 of them real switches ({len(cells)})")
        ok(len([key for key in cells if key.get("decal")]) == 2,
           "lily58: the two encoder placeholders are decals, so the grid must not draw them")
        ok(len(entries) == 635, f"lily58: the real keycode catalogue ({len(entries)} entries)")
        ok(abs(state["geometry"]["width"] - 17.0) < 1e-6 and abs(state["geometry"]["height"] - 5.7606) < 1e-6,
           f"lily58: 17 x 5.7606 key units ({state['geometry']['width']} x {state['geometry']['height']})")
        thumbs = [key for key in cells if abs(key.get("rot", 0)) == 30]
        ok(len(thumbs) == 2, f"lily58: the two inner thumbs are rotated 30 degrees ({len(thumbs)})")
        ok(all(key.get("rot") for key in thumbs), "lily58: and that rotation travels in the geometry")

        # the keymap the route hands the pane: this project's keymap.c defaults (or a Vial backup)
        got = server.keymap_layers()
        ok(bool(got.get("layers")), f"lily58: the studio can read a keymap ({got.get('source')})")
        with_map = server.kb_preview()
        live, source = with_map["state"]["keymap"], with_map["state"]["keymapFrom"]
        ok(source == got.get("source"), f"lily58: the preview names the source it used ({source})")
        ok(any(code for layer in live for row in layer for code in row),
           "lily58: the preview is not a blank board when a keymap is on disk")
        flat = got["layers"][0]
        ok([live[0][int(row)][int(col)] for row, col, *_ in server.codegen.KEYS] == flat,
           "lily58: layer 0 is the compiled LAYOUT, key for key, in keyboard.json order")
        ok(live[0][0][5] == flat[[(int(k[0]), int(k[1])) for k in server.codegen.KEYS].index((0, 5))],
           "lily58: the top-left key holds the keycode keymap.c puts there")
    else:
        print(f"SKIP no definition at {real}, so only the synthetic checks ran")

    # ---- the route: one GET, no session, no X-Studio header ---------------------------------
    keep_keymap_dir, keep_session = server.KEYMAP_DIR, server.KB_SESSION
    server.KEYMAP_DIR = Path(tmp, "keymap")
    server.KEYMAP_DIR.mkdir()
    write(server.KEYMAP_DIR, SYNTHETIC)
    server.KB_SESSION = None  # nothing is plugged in, which is the whole point of the preview
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def get(path, headers=True):
        req = urllib.request.Request(base + path, headers={"X-Studio": "1"} if headers else {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    try:
        code, payload = get("/api/kb/preview", headers=False)
        ok(code == 200, f"GET /api/kb/preview with no session and no header is a 200 ({code})")
        check_payload(payload, "route")
        code, _ = get("/api/kb/state")
        ok(code == 409, f"GET /api/kb/state is still a 409 with nothing plugged in ({code})")

        server.KEYMAP_DIR = Path(tmp, "empty")
        server.KEYMAP_DIR.mkdir()
        preview._CACHE.clear()
        code, error = get("/api/kb/preview")
        ok(code == 400 and "definition" in error.get("error", ""),
           f"a missing definition is a 400 that names the problem ({code}: {error.get('error')})")
    finally:
        httpd.shutdown()
        server.KEYMAP_DIR, server.KB_SESSION = keep_keymap_dir, keep_session

print()
if FAILS:
    print(f"{len(FAILS)} failed")
    sys.exit(1)
print("all good")
