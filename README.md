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

## PC companion (clock, stats, now playing, your own text)
The keyboard has no real-time clock and doesn't know what your PC is doing. `companion/lily58_lcd_companion.py`
(stdlib only) sends, once a second over the VIA raw HID interface: time/date, CPU %, RAM %, CPU temperature,
volume, mic mute, media state + song progress, and network speed; plus up to 4 **text slots** (slot 0 = the current
song by default, the others run any command you configure in `~/.config/lily58-lcd-companion.toml`).
The keyboard keeps counting seconds between packets and shows placeholders if packets stop for 5 s.

```sh
python3 companion/lily58_lcd_companion.py --dump        # what would be sent (no keyboard needed)
python3 companion/lily58_lcd_companion.py --once        # does the flashed firmware answer?
systemctl --user enable --now "$PWD/companion/lily58-lcd-companion.service"   # run at login
```
```toml
# ~/.config/lily58-lcd-companion.toml
[[slot]]
id = 1
cmd = "git -C ~/code branch --show-current"
every = 30
```

Layouts that use the clock, PC stats, text slots, knob feedback, Caps Word or held-modifier features add
`raw_hid_receive_kb`, `process_record_user`, `housekeeping_task_user` and `keyboard_post_init_user` to the
generated keymap code (plus split RPCs that copy that state to the other half). Don't define them in `keymap.c`.

## Elements
text, value, layer boxes / badge, layer name, lock / modifier / mic-mute / playing indicators, host OS, RGB effect,
bar, graph, **ring gauge**, shape, image / GIF / **slideshow**, clock (PC time or uptime), **analog clock**,
**companion text** (with **marquee** scrolling), **knob feedback**. Every element can be limited with **Show when**:
layers, typing/idle, WPM range, Caps Lock / Caps Word, held modifiers, companion connected, **blink**, and
**pages** that rotate automatically. A **screen sleep** timer turns the panels and backlight off when idle.

## Tests
```sh
python3 test_build.py                       # every element/preset/hostile input through real qmk compile
python3 test_preview.py <colortest-binary>  # preview math vs codegen + QMK color.c, JS == python geometry
python3 test_geometry.py                    # firmware line/polar/marquee helpers (compiled C) == python reference
python3 test_companion.py                   # companion parsers + packets accepted by the compiled firmware receiver
node test_ui.mjs [--build]                  # headless Chromium drives the running editor
```

## Local fixes in ~/vial-qmk (Pillow 13 compatibility)
- `lib/python/qmk/painter.py`: pad short palettes (pal256/pal16 conversion crashed).
- `lib/python/qmk/painter_qgf.py`: integer frame delays (APNG durations are floats).
