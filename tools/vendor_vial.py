#!/usr/bin/env python3
"""Copy Vial's Qt-free protocol and keycode code into studio/vial/upstream/.

Vial is GPL-2.0-or-later, same as this project (see LICENSE and
studio/vial/upstream/PROVENANCE.md). The copied files keep their SPDX header and are
changed in exactly one way: imports are rewritten for our package layout, so
re-vendoring against a newer Vial is a diff and not a rewrite.

    python3 tools/vendor_vial.py --src ~/src/vial-gui/src/main/python \
                                 --data ~/src/vial-gui/src/main/resources/base

`--src` must be a checkout of vial-kb/vial-gui with PR #382 ("Decouple protocol layer
from Qt") applied, because that PR is what makes the protocol importable without PyQt5.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "studio/vial/upstream"
PROVENANCE = DEST / "PROVENANCE.md"

# vendored path -> our path (both relative to the source python dir / DEST)
FILES = {
    "kle_serial.py": "kle_serial.py",
    "any_keycode.py": "any_keycode.py",
    "keycodes/keycodes.py": "keycodes/keycodes.py",
    "keycodes/keycodes_v5.py": "keycodes/keycodes_v5.py",
    "keycodes/keycodes_v6.py": "keycodes/keycodes_v6.py",
    "macro/macro_action.py": "macro/macro_action.py",
    "protocol/base_protocol.py": "protocol/base_protocol.py",
    "protocol/constants.py": "protocol/constants.py",
    "protocol/keyboard_comm.py": "protocol/keyboard_comm.py",
    "protocol/dynamic.py": "protocol/dynamic.py",
    "protocol/tap_dance.py": "protocol/tap_dance.py",
    "protocol/combo.py": "protocol/combo.py",
    "protocol/key_override.py": "protocol/key_override.py",
    "protocol/alt_repeat_key.py": "protocol/alt_repeat_key.py",
    "protocol/macro.py": "protocol/macro.py",
}

# (substring, replacement) applied in order; upstream modules are top-level imports,
# ours live in a package so they become relative. `{rel}` is "." from upstream/ itself and
# ".." from upstream/<subdir>/, filled in per file.
REWRITES = [
    ("from macro.macro_action_ui import tag_to_action", "from {rel}macro_action_tags import tag_to_action"),
    ("from keycodes.", "from {rel}keycodes."),
    ("from protocol.", "from {rel}protocol."),
    ("from macro.", "from {rel}macro."),
    ("from util_base import", "from {rel}util_base import"),
    ("from kle_serial import", "from {rel}kle_serial import"),
    ("from any_keycode import", "from {rel}any_keycode import"),
    ("from unlocker import", "from {rel}unlocker import"),
    ("from editor.qmk_settings import", "from {rel}qmk_settings_compat import"),
]

# Hand-written, because upstream's versions pull in Qt or the hidapi bindings:
#   util_base.py        - same names and constants, HID replaced by a registered transport
#   unlocker.py         - stand-in for the QDialog the protocol calls before locked writes
#   macro_action_tags.py- the tag -> action map from macro/macro_action_ui.py, without Qt
#   qmk_settings_compat.py - the three class methods protocol/keyboard_comm.py needs from
#                            editor/qmk_settings.py, which is a QTabWidget
OWN = ["util_base.py", "unlocker.py", "macro_action_tags.py", "qmk_settings_compat.py"]

INIT = ["__init__.py", "keycodes/__init__.py", "protocol/__init__.py", "macro/__init__.py"]


def git(src: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, type=Path, help="vial-gui src/main/python")
    ap.add_argument("--data", required=True, type=Path, help="vial-gui src/main/resources/base")
    args = ap.parse_args()

    repo = args.src.parent.parent.parent
    commit = git(repo, "rev-parse", "HEAD")
    subject = git(repo, "log", "-1", "--pretty=%s")
    rows = []

    for src_rel, dst_rel in FILES.items():
        text = (args.src / src_rel).read_text(encoding="utf-8")
        rel = "." * len(Path(dst_rel).parts)  # upstream/x.py -> ".", upstream/protocol/x.py -> ".."
        for old, new in REWRITES:
            text = text.replace(old, new.format(rel=rel))
        dst = DEST / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
        rows.append(f"| `{src_rel}` | `{dst_rel}` | {hashlib.sha256(text.encode()).hexdigest()[:12]} |")

    settings = args.data / "qmk_settings.json"
    shutil.copyfile(settings, DEST / "qmk_settings.json")
    rows.append(f"| `resources/base/qmk_settings.json` | `qmk_settings.json` | "
                f"{hashlib.sha256(settings.read_bytes()).hexdigest()[:12]} |")

    for name in INIT:
        path = DEST / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    PROVENANCE.write_text(f"""# Provenance

Vendored from **vial-kb/vial-gui** at `{commit}` (`{subject}`), the head of PR #382
"Decouple protocol layer from Qt" — that PR is what makes the protocol importable
without PyQt5, which this package depends on.

Licence: GPL-2.0-or-later, the same as this project. Every file keeps its
`SPDX-License-Identifier` header. Do not edit the vendored files; add behaviour in
`studio/vial/*.py` instead, or re-run `tools/vendor_vial.py` and record the change here.

## Vendored (imports rewritten to relative, nothing else)

| Vial file | ours | sha256[:12] of the copy |
|---|---|---|
{chr(10).join(rows)}

## Written by us, same interface as upstream

| file | why |
|---|---|
| `util_base.py` | upstream's imports the `hid` bindings and enumerates HID devices; we keep `MSG_LEN`, `chunks`, `pad_for_vibl` and the serial-number constants, and replace `hid_send` with a registered transport (`set_transport`) |
| `unlocker.py` | upstream's `Unlocker` is a `QDialog`; ours is a hook the server sets, so the browser can draw the hold-these-keys prompt |
| `macro_action_tags.py` | the `tag_to_action` map from `macro/macro_action_ui.py`, which imports PyQt5 at module level |
| `qmk_settings_compat.py` | `protocol/keyboard_comm.py` imports `editor.qmk_settings` (a QTabWidget) for `is_qsid_supported` / `qsid_serialize` / `qsid_deserialize`; this keeps those three and drops the widgets |

## Re-vendoring

```sh
git clone https://github.com/vial-kb/vial-gui /tmp/vial-gui
git -C /tmp/vial-gui fetch origin pull/382/head:pr382 && git -C /tmp/vial-gui checkout pr382
python3 tools/vendor_vial.py --src /tmp/vial-gui/src/main/python \\
                             --data /tmp/vial-gui/src/main/resources/base
```
""", encoding="utf-8")
    print(f"vendored {len(FILES)} files + qmk_settings.json into {DEST}")
    print(f"provenance: {PROVENANCE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
