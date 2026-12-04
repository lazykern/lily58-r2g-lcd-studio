"""Run the `qmk` CLI with the Pillow fixes QMK's painter code needs, without patching ~/vial-qmk:
newer Pillow trims palettes to the colours used (pal256/pal16 index past the end) and reads APNG frame delays
as floats (the .qgf writer can only pack ints).

    <qmk's python> qmk_shim.py painter-convert-graphics ...
"""
import runpy
import shutil
import sys

from PIL import Image, PngImagePlugin


def _int_duration(method):
    def wrapper(self, *args, **kwargs):
        res = method(self, *args, **kwargs)
        if isinstance(self.info.get("duration"), float):
            self.info["duration"] = int(round(self.info["duration"]))
        return res
    return wrapper


PngImagePlugin.PngImageFile.seek = _int_duration(PngImagePlugin.PngImageFile.seek)
PngImagePlugin.PngImageFile.load = _int_duration(PngImagePlugin.PngImageFile.load)

_getpalette = Image.Image.getpalette


def _padded_palette(self, rawmode="RGB"):
    pal = _getpalette(self, rawmode)
    if pal is not None and rawmode == "RGB" and len(pal) < 768:
        pal = pal + [0] * (768 - len(pal))
    return pal


Image.Image.getpalette = _padded_palette

qmk = shutil.which("qmk")
if not qmk:
    sys.exit("qmk not found on PATH")
sys.argv = [qmk, *sys.argv[1:]]
runpy.run_path(qmk, run_name="__main__")
