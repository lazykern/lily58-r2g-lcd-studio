# Interfaces between the parallel workstreams

Written before the work starts so that three people (or agents) can code against the same
shapes without touching each other's files. Anything not listed here is free.

Rule: **one file, one owner.** If a workstream needs a change in someone else's file, it
adds a note here or asks; it does not edit.

## Wire format reminders

Every request and reply is 32 bytes. `usb_send(dev, packet, retries=1) -> bytes` is the
only way to the keyboard; `studio/vial/upstream/util_base.set_transport(fn)` installs it.
`dev` is an opaque handle owned by the transport. VIA commands reply by mutating the
request (`reply[0] == 0xFF` means "not handled"), Vial commands live under `0xFE`.

---

## WS1 — `studio/vial/transport.py`, `studio/vial/fake.py`, `tests/test_transport.py`, `tests/test_fake.py`

```python
class TransportError(OSError):
    """"busy" when Vial.app or the companion holds the device; "gone" when it unplugged."""

class HidLink:
    def send(self, dev, packet: bytes, retries: int = 1) -> bytes:  # matches util_base.hid_send
    def close(self) -> None
    @property
    def path(self) -> str

def open_link(vid: int | None = None, pid: int | None = None) -> HidLink   # raises TransportError
def present() -> bool                                                      # is a keyboard on USB
```

`transport.py` reuses what the flash flow already does: `companion/lily58_lcd_companion.py`
`find_device`/`exchange` on Linux (hidraw) and `_open_mac_hid` on macOS, `open_serial` when
a serial port answers. `send` must pad to 32 bytes, apply a deadline, and raise
`TransportError` instead of returning b"".

`fake.py` is the firmware: `class FakeKeyboard` with

```python
def __init__(self, uid=..., rows=10, cols=6, encoders=2, layers=4,
             tap_dance=32, combos=32, key_overrides=32, alt_repeat=32,
             macro_count=16, macro_size=2351, lighting="vialrgb", features=())
def send(self, dev, packet: bytes, retries: int = 1) -> bytes   # drop-in for HidLink.send
```
plus inspection/affordances for tests: `.keymap`, `.encoder_map`, `.layout_options`,
`.macros`, `.settings`, `.unlocked`, `.packets` (list of sent packets), `.press(row, col)`
/ `.release(row, col)` for the matrix, `.reset_factory()`.

Semantics that must match the firmware (from `quantum/via.c`, `quantum/vial.c`):
unhandled VIA id → `reply[0] = 0xFF`; unhandled Vial sub-command → reply untouched
(`reply[0]` stays `0xFE`); `size > 28` on a buffer command is dropped silently; keymap
buffer writes with `offset >= size` are dropped; macro writes need unlock and must be
invalidated by a non-zero last byte until it is cleared; matrix reads return nothing when
locked; the QK_BOOT firewall rewrites `0x7C00` on encoder/tap-dance/combo/override/alt-repeat
writes **but not** on `0x05`; unlock takes `VIAL_UNLOCK_COUNTER_MAX` = 50 polls ≥ 100 ms
apart and only `FE 00/01/02/05/06/07` are answered while it is in progress; settings replies
are not zero-padded; `get_def`/`get_size` replies are not zero-padded.

## WS2 — `studio/vial/definition.py`, `studio/vial/catalog.py`, `tests/test_definition.py`, `tests/test_catalog.py`

Input is the vendored `Keyboard` after `reload()` (it already fetched and parsed
`vial.json`: `.definition`, `.keys`, `.rowcol`, `.encoderpos`, `.layout_labels`,
`.custom_keycodes`, `.vibl`, `.midi`, lighting flags, `.layers`, `.rows`, `.cols`).

```python
def geometry(kb) -> dict
def pack_options(values: list[int], labels) -> int        # layout options -> u32 for 0x03
def unpack_options(value: int, labels) -> list[int]
```

```jsonc
{"rows": 10, "cols": 6, "lighting": "vialrgb", "vibl": false, "name": null,
 "width": 18.5, "height": 6.5,                 // in key units, for the SVG/DOM grid
 "keys": [{"row": 0, "col": 2, "x": 3.5, "y": 0, "w": 1, "h": 1,
           "rot": 0, "rx": 0, "ry": 0,
           "labels": ["!1"],                   // display legend from vial.json, may be []
           "alt": [[0, 1]],                    // positions this key takes for other layout options
           "encoder": null}],                   // or 0/1 for a knob
 "encoders": [{"index": 0, "row": 0, "col": 0}],
 "options": [{"type": "bool", "title": "Left Encoder"},
             {"type": "select", "title": "Split Backspace", "choices": ["ANSI", "ISO"]}]}
```

```python
def keycodes(kb) -> dict
```
```jsonc
{"protocol": 6,
 "groups": [{"id": "basic", "title": "Basic",
             "entries": [{"id": "KC_A", "label": "A", "title": "KC_A - a", "code": 4,
                          "hidden": false}]}],
 "aliases": {"KC_ENT": "KC_ENTER"}}
```
Groups follow Vial's tabs: basic, iso, layers, quantum, backlight, app-media-mouse, midi,
tap-dance, user, macro. `hidden` mirrors Vial's `requires_feature` / `hidden` flags and is
what the UI greys out. Build from `KEYCODES` (+ `KEYCODES_*` lists) in
`studio/vial/upstream/keycodes/keycodes.py`; strip the CJK/emscripten branch.

```python
def settings(kb) -> dict
```
```jsonc
{"tabs": [{"id": "tap-hold", "title": "Tap-Hold",
           "fields": [{"qsid": 7, "title": "Tapping term", "type": "int",
                       "min": 0, "max": 65535, "bit": null, "width": 2,
                       "value": 200, "supported": true}]}]}
```
Source: `studio/vial/upstream/qmk_settings.json` for titles/ranges/bits, `kb.supported_settings`
and `kb.settings` for what this keyboard actually has.

## WS3 — `studio/web/kb/*.js`, `studio/web/kb.css`, `tests/kb_contract.mjs`

New files only; `studio/web/{core,model,input,...}.js` belong to the existing editor and are
not touched in this wave. The public shape the UI consumes is in `docs/vial-parity-plan.md`
and, once WS4 lands, `GET /api/kb/state`:

```jsonc
{"connected": true, "half": "L", "locked": true,
 "protocol": {"via": 9, "vial": 6},
 "uid": "61a370ea...", "capabilities": {"keymap": true, "macros": true, "dynamic": true,
   "settings": true, "lighting": "vialrgb", "matrix": true, "bootloader": true,
   "definition": true},
 "layers": 4, "rows": 10, "cols": 6, "encoders": 2,
 "geometry": { /* WS2 geometry */ },
 "keymap": [[[4, 5, 6, 7, 8, 9], ["...10 rows..."], ["...6 cols..."]], "...4 layers..."],
 "encoder_map": [[[165, 166]]],
 "layout_options": 1,
 "dirty": [], "rejected": [],
 "catalogRev": "aef8222"}
```
`keymap[layer][row][col]` is a raw u16. Mutations go through one endpoint in wave 4:
`POST /api/kb/keymap {"changes": [{"layer":0,"row":0,"col":0,"keycode":4}]} -> {"ok":true,"applied":1,"rejected":[]}`

---

## Corrections found while building wave 1

These override the text above where they disagree.

1. **`0x13` (keymap buffer write) applies the QK_BOOT firewall; `0x05` does not.** The
   firmware rewrites `0x7C00` to `0xFFFF` inside `nvm_dynamic_keymap_update_buffer`, so a
   batched write silently turns a bootloader key into "no key", while a single `0x05` write
   lets it through. Rule for the session: never batch `QK_BOOT`, `QK_CLEAR_EEPROM` or any
   reset keycode through `0x13`; send those one at a time with a confirmation, and report
   them as outside undo. `FakeKeyboard(..., keymap_buffer_firewall=False)` reproduces the
   no-firewall behaviour if we ever need to test the older assumption.
2. **The transport is raw HID only.** The CDC serial port speaks this project's own framed
   protocol (`0xA5 0x5A`), not `raw_hid_receive`, so VIA/Vial cannot travel over it;
   `transport.open_link` does not try. `TransportError.reason` is `"busy"` (another process
   holds the device) or `"gone"` (unplugged) — branch on that, not on the message.
3. **Geometry reality for the Lily58 R2G**: 60 matrix cells, 4 encoder entries (2 knobs x
   CW/CCW), 17.0 x 5.7606 key units. An encoder has no matrix position, so its `row`/`col`
   are `null`; use `index`/`direction`. The contract's example numbers were illustrative.
4. **`editor.qmk_settings` is resolved**: the vendor script rewrites that import to
   `upstream/qmk_settings_compat.py`, so `Keyboard.reload()` needs no sys.modules games.
   Tests must not install their own shim any more (one source of truth).
5. **Catalogue cost**: `catalog.keycodes(kb)` re-runs `recreate_keyboard_keycodes`, which
   rebuilds the vendored `Keycode` objects and mutates the global tables that
   `Keycode.deserialize` depends on. Build it once per session, before any keycode decoding
   in a request, and cache it for the life of the connection.
