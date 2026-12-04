import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from studio import server
from companion import lily58_lcd_companion as comp


class CoverTests(unittest.TestCase):
    def test_background_retry_and_batched_transfer(self):
        ready = threading.Event()
        calls = []

        def fetch():
            calls.append(1)
            ready.set()
            return None if len(calls) == 1 else b"image"

        with patch.object(comp, "fetch_cover_bytes", fetch), patch.object(comp, "encode_cover_packets", return_value=[b"a", b"b", b"c"]):
            transfer = comp.CoverTransfer()
            transfer.update("song", (2, 2))
            self.assertTrue(ready.wait(1))
            for _ in range(100):
                transfer.update("song", (2, 2))
                if transfer.retry_at:
                    break
                time.sleep(0.001)
            self.assertGreater(transfer.retry_at, 0)
            transfer.retry_at = 0
            ready.clear()
            transfer.update("song", (2, 2))
            self.assertTrue(ready.wait(1))
            for _ in range(100):
                transfer.update("song", (2, 2))
                if transfer.packets:
                    break
                time.sleep(0.001)
            sent = []
            transfer.pump(lambda p, timeout: sent.append(p) or b"\xfc\xac", limit=2)
            self.assertEqual(sent, [b"a", b"b"])
            self.assertIsNone(transfer.sent)
            transfer.pump(lambda p, timeout: sent.append(p) or b"\xfc\xac", limit=2)
            self.assertEqual(sent, [b"a", b"b", b"c"])
            self.assertEqual(transfer.sent, ("song", (2, 2)))

    def test_cancel_stale_and_retry_failed_packet(self):
        t = comp.CoverTransfer()
        t.target = ("old", (2, 2))
        t.pending = t.target
        t.results.put((t.target, [b"old"]))
        t.update("", (0, 0))
        self.assertFalse(t.packets)
        t.target = ("new", (2, 2))
        t.packets = [b"x"]
        t.pump(lambda p, timeout: None)
        self.assertFalse(t.packets)
        self.assertGreater(t.retry_at, time.monotonic())


class BuildTests(unittest.TestCase):
    def test_reuses_images_and_invalidates_changed_input(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            keymap, images = root / "keymap", root / "images"
            keymap.mkdir(); images.mkdir()
            iid = "a" * 40
            (images / f"{iid}.bin").write_bytes(b"first")
            for name in ("config.h", "rules.mk"):
                (keymap / name).write_text("")
            key = (iid, 10, 10, 0, 0, 0, False, False, False, "#000000", 1)
            norm = {"format": "rgb565"}
            conversions = []

            def flatten(_key, stem, _crop=True):
                path = stem.with_suffix(".png")
                Image.new("RGB", (10, 10)).save(path)
                return path

            def convert(args, **kwargs):
                conversions.append(args)
                src = Path(args[args.index("-i") + 1])
                for ext in (".qgf.c", ".qgf.h"):
                    (src.parent / (src.stem + ext)).write_text("const int test = 0;\n")
                return subprocess.CompletedProcess(args, 0, "", "")

            with patch.multiple(server, KEYMAP_DIR=keymap, ASSETS_DIR=keymap / "assets", IMAGES_DIR=images, QMK_HOME=root), \
                 patch.object(server, "load_fonts", return_value={}), patch.object(server, "load_images", return_value={}), \
                 patch.object(server.codegen, "normalize", return_value=norm), \
                 patch.object(server.codegen, "resource_counts", return_value={"fonts": set(), "images": {key}}), \
                 patch.object(server.codegen, "generate", return_value=("source", "config")), \
                 patch.object(server, "flatten_image", side_effect=flatten), patch.object(server, "qmk_painter_cmd", return_value=["qmk"]), \
                 patch.object(server, "_image_converter_fingerprint", return_value="converter"), \
                 patch.object(server, "qmk_eeprom_fingerprint", return_value=0), \
                 patch.object(server.subprocess, "run", side_effect=convert), \
                 patch.object(server, "compile_firmware", return_value=subprocess.CompletedProcess([], 1, "", "")):
                server._build({})
                cfile = keymap / "assets" / f"img0_{iid[:8]}.qgf.c"
                stamp = cfile.stat().st_mtime_ns
                server._build({})
                self.assertEqual(len(conversions), 1)
                self.assertEqual(cfile.stat().st_mtime_ns, stamp)
                (images / f"{iid}.bin").write_bytes(b"changed")
                server._build({})
                self.assertEqual(len(conversions), 2)
                self.assertEqual(cfile.stat().st_mtime_ns, stamp)
                cfile.write_text("corrupted")
                server._build({})
                self.assertEqual(len(conversions), 3)
                self.assertEqual(cfile.read_text(), "const int test = 0;\n")

    def test_build_never_reuses_unsafe_firmware_cache(self):
        with patch.object(server, "_find_cached_build", side_effect=AssertionError("unsafe cache lookup")), \
             patch.object(server, "_build", return_value={"ok": True}) as build:
            self.assertTrue(server.build({})["ok"])
            build.assert_called_once()


if __name__ == "__main__":
    unittest.main()
