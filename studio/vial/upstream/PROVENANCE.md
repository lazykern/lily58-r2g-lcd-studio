# Provenance

Vendored from **vial-kb/vial-gui** at `a54deaddbddac8f53dc9ac2f799855e1e55bfbee` (`Decouple protocol layer from Qt`), the head of PR #382
"Decouple protocol layer from Qt" — that PR is what makes the protocol importable
without PyQt5, which this package depends on.

Licence: GPL-2.0-or-later, the same as this project. Every file keeps its
`SPDX-License-Identifier` header. Do not edit the vendored files; add behaviour in
`studio/vial/*.py` instead, or re-run `tools/vendor_vial.py` and record the change here.

## Vendored (imports rewritten to relative, nothing else)

| Vial file | ours | sha256[:12] of the copy |
|---|---|---|
| `kle_serial.py` | `kle_serial.py` | 1feb495081dc |
| `any_keycode.py` | `any_keycode.py` | 87ffff9ad125 |
| `keycodes/keycodes.py` | `keycodes/keycodes.py` | 6eebac478c35 |
| `keycodes/keycodes_v5.py` | `keycodes/keycodes_v5.py` | 02399bd2fdb5 |
| `keycodes/keycodes_v6.py` | `keycodes/keycodes_v6.py` | 8d3d128bd9c2 |
| `macro/macro_action.py` | `macro/macro_action.py` | 51d9ccc2714c |
| `protocol/base_protocol.py` | `protocol/base_protocol.py` | af5563f9467b |
| `protocol/constants.py` | `protocol/constants.py` | e944a87d6bf5 |
| `protocol/keyboard_comm.py` | `protocol/keyboard_comm.py` | 482fc449f6b3 |
| `protocol/dynamic.py` | `protocol/dynamic.py` | 2b8534f5e9c6 |
| `protocol/tap_dance.py` | `protocol/tap_dance.py` | 670aace179b9 |
| `protocol/combo.py` | `protocol/combo.py` | 3adb27fbd64f |
| `protocol/key_override.py` | `protocol/key_override.py` | b478522aebbf |
| `protocol/alt_repeat_key.py` | `protocol/alt_repeat_key.py` | 816d260f7494 |
| `protocol/macro.py` | `protocol/macro.py` | 30ebc4d41d74 |
| `resources/base/qmk_settings.json` | `qmk_settings.json` | 5b8bf8644915 |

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
python3 tools/vendor_vial.py --src /tmp/vial-gui/src/main/python \
                             --data /tmp/vial-gui/src/main/resources/base
```
