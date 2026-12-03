# Lily58 LCD Studio

Visual editor + firmware builder for the two 135×240 LCDs on the Mechboards Lily58 Pro R2G
(`~/vial-qmk`, keyboard `mechboards/lily58/r2g`, keymap `vial`). Your Vial keymap is untouched.

```sh
python3 server.py          # http://127.0.0.1:8765 (re-launches under qmk's Python)
```

Design → **Build** → hold BOOT on one half → **Flash** → repeat for the other half.
**Restore stock** puts the factory display back.

## Files
- `index.html`: the editor. Its preview is a software model of the generated firmware (real Pixellari
  glyphs, same clamping, QMK HSV→RGB565 math), so the preview matches what the LCD shows.
- `codegen.py`: validates/clamps the layout and writes the Quantum Painter C code. The QP surface has no
  bounds checks, so text and live widgets stay fully on screen; images may hang off the edges because only
  their visible crop is converted and drawn.
- `server.py`: fonts (TTF→QFF), images (flattened onto the background, nearest-neighbour scaling), build, flash, export/import.
- `qff.py`: decoder for QMK `.qff` fonts.
- `data/`: your layout, uploaded images and generated fonts.

The build writes `custom_display.c`, `assets/` and generated blocks in `rules.mk` / `config.h`
(originals kept as `*.orig`) inside the keymap folder.

## PC companion (clock, date, CPU, RAM)
The keyboard has no real-time clock. `companion/lily58_lcd_companion.py` (stdlib only) sends the PC's time and
CPU/RAM usage over the VIA raw HID interface once a second; the keyboard keeps counting seconds in between and
shows `--:--` (and "companion connected = off" conditions) if packets stop for 5 s.

```sh
python3 companion/lily58_lcd_companion.py --once                     # check: firmware answers?
systemctl --user enable --now "$PWD/companion/lily58-lcd-companion.service"   # run at login
```

Layouts that use the clock, CPU/RAM, key count, Caps Word or held-modifier features add these hooks to the
generated keymap code: `raw_hid_receive_kb`, `process_record_user`, `housekeeping_task_user`,
`keyboard_post_init_user` (plus a split RPC that copies that state to the other half). Don't define them in
`keymap.c` as well.

## Tests
```sh
python3 test_build.py                       # every element/preset/hostile input through real qmk compile
python3 test_preview.py <colortest-binary>  # preview math vs codegen + QMK color.c, clock vs compiled C
node test_ui.mjs [--build]                  # headless Chromium drives the running editor
```

## Local fixes in ~/vial-qmk (Pillow 13 compatibility)
- `lib/python/qmk/painter.py`: pad short palettes (pal256/pal16 conversion crashed).
- `lib/python/qmk/painter_qgf.py`: integer frame delays (APNG durations are floats).
