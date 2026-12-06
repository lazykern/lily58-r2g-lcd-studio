# Details

## Your Vial keymap across flashes

Vial stamps every compile with a random `BUILD_ID` and, on the first boot of a new build, resets everything it keeps
in EEPROM: keymap, encoders, macros, tap dance, combos, key overrides, QMK settings and layout options (RGB settings
survive). Two things stop that here:

```
studio build N boots ─► via_init_kb(): fingerprint stored by build N-1 == this build's?
                          (vial-qmk HEAD + EEPROM-layout sources, layer/matrix/encoder/macro/entry sizes)
                          yes, and the last reset finished ─► mark Vial data valid ─► nothing is reset
                          no  ─► Vial resets as usual
                        keyboard_post_init: store this build's fingerprint
```

- **On the keyboard** (both halves): the firmware keeps Vial's data when the previous firmware was a studio build with
  the same EEPROM layout. The first studio build, a vial-qmk update, a layer-count or feature change, and
  *Restore stock* still reset it.
- **Backup over HID**: *Build & Flash* reads the plugged-in half first (`data/vial-backups`, newest 30 kept) and puts
  back whatever differs after flashing. Macros and Bootloader keys in combos/encoders can only be written while Vial
  is unlocked; the flash dialog then offers *Restore with unlock* (hold the 4 and 5 keys: left half, top row, the two
  inner keys). Both halves share one Vial ID, so the firmware reports which half is on USB and the restore waits for
  the half the backup came from. A backup from firmware without that report isn't restored automatically: plug into
  your usual half and click *Restore*.
- Each half keeps its own Vial data, and only the half on USB is used. To make both halves match, so either can be
  the main side:
  - tick *Also copy it to the other half* in the flash dialog (remembered; off by default). After flashing, each half
    gets the backup as it shows up on USB, in either order.
  - or click *Firmware → Vial keymap → Sync to other half*: it backs up the half on USB, then waits for you to move
    the cable and copies the backup onto the other half.

  What the other half had at sync time is saved in `data/vial-backups/replaced` first, so *Restore* still uses your
  real backup. A flash that resets Vial's data has already wiped that half by then, so the copy only holds real data
  after a flash that kept it, or after *Sync to other half*.
  Edit in Vial on one half, then sync. A sync only copies what was backed up.
- The backup also holds the lighting (VialRGB effect, speed, colour, brightness), which survives a normal flash but not
  a full EEPROM wipe. Vial's Lighting tab only keeps a change across reboots after you press Save there; a restore
  writes the backed-up lighting and saves it.
- Vial.app holds the keyboard exclusively on macOS: quit it before flashing (Linux has no such lock). *Firmware → Vial keymap* has manual
  Back up / Restore.

## Live push (no reflash)

After one Build & Flash, **Push live** sends positions, sizes, colours, compiled fonts, alignment, visibility,
backgrounds, dim and sleep over USB (**Save EEPROM** keeps them across reboots). Everything else (text, formats,
conditions, images, clock/gauge geometry, adding or reordering elements) is compiled in. The badge next to Push live:

```
 ● Live    every change since the flash can be pushed
 ▲ Flash   something compiled-in changed: Push live won't apply it, Build & Flash
 Live ~    firmware older than change tracking: only the structure can be checked
 Live ?    keyboard not connected / not checked
```

## Key legends

A key map shows the whole board (≤8 px keys) or one half per screen (up to 16 px keys, 19 with **Knob buttons**
off). Legends show what each key sends on the current layer, read live from the keyboard, so Vial edits show up
without a rebuild. They use a 3×5 pixel font plus glyphs that follow the detected host OS:

```
            macOS   Windows   Linux     any OS
GUI         ⌘       ⊞         ◆         Enter ⏎  Bksp ⌫  Tab ⇥  Del ⌦  Caps ⇪  Space ␣
Alt         ⌥       ALT       ALT       arrows ← → ↑ ↓  Home/End ⇱ ⇲  PgUp/PgDn ⇞ ⇟
Ctrl        ⌃       CTL       CTL       media ▶ ⏭ ⏮ ■, volume, brightness, layer keys MO1/TG2/…
Esc         ⎋       ESC       ESC
```

- Big keys show up to 4 characters (`F12`, `MO1`, `⌘C`), small keys one glyph. **Legend size**: Auto, or a fixed
  1×/2×/3× that steps down when a label doesn't fit.
- Legends follow the layer (transparent keys show the layer below), Shift (`1` → `!`) and Num Lock (keypad →
  navigation). Caps Lock changes nothing: letters are already capitals.
- The **Value** element's *Last key pressed* shows the key with held modifiers (`⇧⌘4`, `Ctrl+C`), using the font's
  ⌘/⌥/⇧ glyphs when it has them, else words.
- The editor previews legends from your latest Vial backup, or `keymap.c` when there is none.

## Image quality

Images, GIFs and cover art share one pipeline (`companion/imgproc.py`):

```
source ─► scale ─────────────► sharpen ─► snap to RGB565 ─► palette (+ dither) ─► panel
          Lanczos, or nearest   unsharp    the panel's       256 / 16 colours,
          for pixel art; opt.   mask %     real colours      one palette per GIF
          gamma-correct
```

Per element: **Sharpen** (0–200 %), **Gamma-correct scaling**, **Dither** (can shimmer on animations). Pixel art that
already fits its palette stays exact. With any option on, the preview shows the server's actual output. The firmware
tells the companion the cover settings, so there is no companion config for them.

## Companion

`companion/lily58_lcd_companion.py` sends, once a second over raw HID (or USB serial when present): time/date, CPU,
RAM, CPU temperature, volume, mic mute, media state + progress, network speed, album art, and up to 4 text slots.
The keyboard keeps counting seconds between packets and shows placeholders when packets stop for 5 s.

```toml
# ~/.config/lily58-lcd-companion.toml
[[slot]]
id = 1
cmd = "git -C ~/code branch --show-current"
every = 30
```

More recipes (battery, weather, calendar, Docker, mail, Pomodoro) are in `companion/slots.example.toml`.

Linux notes: volume and mic mute come from `wpctl` (PipeWire), else `pactl`, else `amixer`; now playing and the cover
art (`mpris:artUrl`) from `playerctl`. Non-Latin titles are transliterated with `unidecode` (installed by `uv sync`);
without it they show as `?`. `companion --install` writes and enables the systemd user unit. The keyboard's
hidraw and serial nodes need `packaging/70-lily58-lcd.rules` (`packaging/install.sh --udev`) unless your distro's Vial
rule already covers hidraw; without serial access the companion uses raw HID.

Layouts using the clock, stats, text, knob feedback, Caps Word, held modifiers or legends add
`raw_hid_receive_kb`, `process_record_user`, `housekeeping_task_user` and `keyboard_post_init_user` to the generated
code. Don't define them in `keymap.c`.

## Keymap editor

A second mode in the same page (**Keymap**, next to **Screens**). It is a full Vial editor, not a viewer:
the keymap, encoders, layout options, macros, tap dance, combos, key overrides, alt repeat keys, QMK
settings, lighting and the matrix tester, plus `.vil` files that Vial and this editor can both read.

The protocol layer is Vial's own, vendored under `studio/vial/upstream/` (see
`studio/vial/PROVENANCE.md`) rather than reimplemented — the file keeps Vial's SPDX header and only
imports change. Three upstream modules are replaced because they pull in Qt or the `hid` bindings:
`util_base` (HID goes through a registered transport), `unlocker` (the hold-these-keys dialog becomes a
hook) and `qmk_settings_compat` (the schema without the widgets). `tools/vendor_vial.py` re-does the copy.

What we add on top, because Vial has none of it:

- **Undo and redo** with a device journal. Cells are clean, dirty, pending or rejected; undo moves the
  document, **Push** converges the keyboard, and undoing a pushed cell writes the old value back and says
  so. Vial writes on every click with no history at all.
- **Shortcuts** from one registry that also generates the tooltips, the command palette (`Ctrl+K`), the
  shortcut sheet (`Ctrl+/-`) and `aria-keyshortcuts`, so they cannot drift.
- **Keycode search** across every category with prefix-first ranking, recents and pins. Vial's picker is
  ten tabs with no search field.
- **Multi-select** — click, shift-click, ctrl-click, marquee, shift-arrows, `Ctrl+A` — and block copy,
  cut, paste, duplicate.
- **Layer names** (host-side, kept with the layout) and layer duplicate, clear, swap and move.
- **Batched writes** through `0x13` (14 keycodes per packet) instead of one round trip per key, with
  reset keycodes always sent alone: the firmware rewrites `QK_BOOT` inside a buffer write but not through
  `0x05`, so a batch could eat a bootloader key.
- **`.vil` files formatted for git** — pretty-printed, arrays of keycodes collapsed onto one line, so a
  layer is a diffable row instead of one key per line.
- **A keyboard simulator** (`studio/vial/fake.py`) that reproduces the firmware byte for byte, so all of
  this is tested without hardware.
- **The board before the board** — the pane connects on open: a board on USB means `POST /api/kb/connect`
  and everything downstream reads the keyboard's own EEPROM keymap. Only when nothing answers does
  `GET /api/kb/preview` draw the definition instead, and it draws the real thing: the checked-in
  `vial.json` through the same parser the device path uses, so the stagger, the rotated thumbs, the two
  knobs and the keycode catalogue are the keyboard's own rather than a skeleton that happens to have 58
  cells. Those keycaps are the keymap the board would boot with — the compiled `LAYOUT()` defaults from
  `keymap.c`, or your latest Vial backup when the studio has one, put into `[layer][row][col]` from
  `keyboard.json` order — and the status line says which of the three it is showing, including why the
  keyboard did not answer. Layout options are applied to the grid in both directions: a cell whose only
  variant belongs to another choice is not drawn, and a decal — KLE decoration that owns a matrix cell
  but has no switch behind it — is never a keycap. Vial shows nothing at all until a keyboard answers.

## How it builds

The build writes `custom_display.c`, `assets/` and generated blocks in `rules.mk` / `config.h` (originals kept as
`*.orig`) in the keymap folder; it never edits `keymap.c`. Image conversions are reused when their inputs match.
Newer Pillow crashes QMK's image converter (trimmed palettes, float APNG delays), so conversion runs through
`studio/qmk_shim.py`, which fixes both in-process: `~/vial-qmk` needs no patches.

| File | Role |
|---|---|
| `studio/web/` | editor; the preview is a software model of the firmware (same fonts, clamping, HSV→RGB565 maths) |
| `studio/codegen.py` | validates the layout and writes the Quantum Painter C code |
| `studio/server.py` | fonts, images, build, flash, export/import, live push, Vial backup |
| `studio/legends.py` | key labels and the legend font (Python, C and JS mirrors) |
| `studio/vialkeep.py` | Vial keymap backup/restore over HID |
| `studio/vial/` | keymap editor: vendored Vial protocol (`upstream/`), device session, `.vil` files, catalogues, and a firmware simulator |
| `studio/web/kb/` | the keymap pane: grid, keycode tray, shortcut registry, palette, store |
| `companion/` | PC companion and the shared image pipeline |
| `tests/` | the test suites below |
| `packaging/` | Linux app-menu launcher, systemd user services, udev rule |
| `data/` | your layout, images, fonts, builds and Vial backups (not in git) |

## Tests

```sh
python3 tests/test_build.py                       # every element/preset/hostile input through a real qmk compile
python3 tests/test_preview.py <colortest-binary>  # preview == firmware maths (colortest prints QMK hsv_to_rgb rows)
python3 tests/test_geometry.py                    # firmware drawing helpers (compiled C) == python
python3 tests/test_companion.py                   # companion packets vs the compiled receiver
python3 tests/test_server.py                      # HTTP API against a simulated keyboard
python3 tests/test_imgproc.py                     # image pipeline; palettes survive QMK's converter
python3 tests/test_legends.py                     # legends: C == python == JS for every keycode × OS
python3 tests/test_vialkeep.py                    # Vial backup/restore vs a simulated keyboard
python3 tests/test_vial_upstream.py               # the vendored Vial code: no Qt, correct packets
python3 tests/test_fake.py                        # the firmware simulator's quirks vs the real Keyboard
python3 tests/test_definition.py                  # geometry, layout options, encoders
python3 tests/test_catalog.py                     # keycode and settings catalogues
python3 tests/test_kb_settings.py                 # settings defaults and reset
python3 tests/test_kb_layers.py                   # layer ops rewrite every embedded layer index
python3 tests/test_kb_macros.py                   # macros, lighting, matrix stream and SSE lifecycle
python3 tests/test_kb_session.py                  # session: batches, isolation, journal, unlock
python3 tests/test_kb_api.py                      # /api/kb/* against a simulated keyboard
python3 tests/test_kb_preview.py                  # the board before anything is plugged in
node tests/kb_contract.mjs                       # shortcut registry, grid, tray, palette (no browser)
node tests/kb_tabs.mjs                           # tab model, macro/settings/lighting/dynamic models
node tests/kb_knobs.mjs                          # knob assignments and the layout-option bitfield
node tests/kb_matrix.mjs                         # matrix stream frames, highlight model, key tester
node tests/kb_fileops.mjs                        # .vil flows, PNG plan, cheat sheet
python3 tests/test_optimization.py                # asset reuse, cover transfer
node tests/test_ui.mjs [--build]                  # headless Chrome drives the editor (LCDSTUDIO_URL, CHROME)
```

## Not done

GPU stats. Live push doesn't cover compiled-in content.
