# Lily58 LCD Studio

Visual editor + firmware builder for the two 135×240 LCDs on the Mechboards Lily58 Pro R2G
(`~/vial-qmk`, keyboard `mechboards/lily58/r2g`, keymap `vial`). It never edits your `keymap.c`, and flashing keeps
your Vial keymap (see below).

```sh
uv sync                    # first time: installs dependencies + entrypoints
uv run studio              # http://127.0.0.1:8765 (--open, --reload)
```

Design → **Build & Flash…** → hold BOOT on one half → repeat for the other half.
**Restore stock** puts the factory display back.

## Your Vial keymap across flashes

Vial stamps every compile with a random `BUILD_ID` and, on the first boot of a new build, resets everything it keeps in
EEPROM: keymap, encoders, macros, tap dance, combos, key overrides, QMK settings and layout options (RGB settings
survive). Two things stop that here:

```
studio build N boots ─► via_init_kb(): fingerprint stored by build N-1 == this build's?
                          (vial-qmk HEAD + EEPROM-layout sources, layer/matrix/encoder/macro/entry sizes)
                          yes, and the last reset finished ─► mark Vial data valid ─► nothing is reset
                          no  ─► Vial resets as usual
                        keyboard_post_init: store this build's fingerprint
```

- **On the keyboard** (both halves): the generated firmware keeps Vial's data when the previous firmware was a
  studio build with the same EEPROM layout. The first studio build with this, a vial-qmk update, a layer-count or
  feature change, and *Restore stock* still reset it.
- **Backup over HID**: *Build & Flash* reads the plugged-in half first (data/vial-backups, newest 30 kept), and after
  flashing puts back whatever differs. Macros and Bootloader keys in combos/encoders/etc. can only be written while
  Vial is unlocked; the flash dialog then offers *Restore with unlock* (hold the 4 and 5 keys: left half, top row, the two inner keys).
  Both halves share one Vial ID, so the firmware's studio ping reports which half is on USB; the check after a
  flash waits for the half the backup came from. A backup taken from firmware without that report (the first flash
  with this feature, or stock) is not restored automatically: plug into your usual half and click *Restore*.
  Vial.app holds the keyboard exclusively on macOS: quit it before flashing, or untick the backup option.
  *Firmware → Vial keymap* has manual Back up / Restore.

## Live push (no reflash)
After one Build & Flash, **Push live** sends positions, sizes, colours, compiled fonts, alignment, visibility,
backgrounds, dim and sleep straight to the keyboard over USB (**Save EEPROM** keeps them across reboots). Everything
else (text, formats, conditions, images, clock/gauge geometry, adding or reordering elements) is compiled in.

The badge next to Push live compares your layout with the firmware on the keyboard (click it to re-check):

```
 ● Live    every change since the flash can be pushed
 ▲ Flash   something compiled-in changed: Push live won't apply it, Build & Flash
 Live ~    firmware older than change tracking: only the structure can be checked
 Live ?    keyboard not connected / not checked
```

The firmware reports two hashes: one for the element list and one for everything Push live can't change.

## Files
- `index.html` + `web/`: the editor (markup, `studio.css`, and plain scripts loaded in order: `core`, `model`,
  `render`, `screens`, `document`, `panels`, `build`, `input`, `pixel`, `boot`). Its preview is a software model of the generated firmware (real Pixellari
  glyphs, same clamping, QMK HSV→RGB565 math), so the preview matches what the LCD shows.
- `codegen.py`: validates/clamps the layout and writes the Quantum Painter C code. The QP surface has no
  bounds checks, so text and live widgets stay fully on screen; images may hang off the edges because only
  their visible crop is converted and drawn.
- `server.py`: fonts (TTF→QFF), images (flattened onto the background, nearest-neighbour scaling), build, flash,
  export/import, live push. After a build it reports flash/RAM use from the ELF (of 2048 KB / 256 KB).
- `qff.py`: decoder for QMK `.qff` fonts.
- `qmk_shim.py`: runs QMK's image converter with Pillow compatibility fixes (see below).
- `data/`: your layout, uploaded images and generated fonts.

The build writes `custom_display.c`, `assets/` and generated blocks in `rules.mk` / `config.h`
(originals kept as `*.orig`) inside the keymap folder. Image conversions are reused when their inputs match;
QMK is still invoked for every build so changes to the keymap or toolchain cannot return stale firmware.

## PC companion (clock, stats, now playing, your own text)
The keyboard has no real-time clock and doesn't know what your PC is doing. `companion/lily58_lcd_companion.py`
(stdlib only) sends, once a second over the VIA raw HID interface: time/date, CPU %, RAM %, CPU temperature,
volume, mic mute, media state + song progress, network speed and **album cover art**; plus up to 4 **text slots** (slot 0 = the current
song by default, the others run any command you configure in `~/.config/lily58-lcd-companion.toml`).
The keyboard keeps counting seconds between packets and shows placeholders if packets stop for 5 s. Builds also
enable a USB serial port (`VIRTSER`), which the companion prefers over HID when present.

```sh
uv run companion --dump    # what would be sent (no keyboard needed)
uv run companion --once    # does the flashed firmware answer?
uv run companion --install # macOS: install & start LaunchAgent at login (--uninstall to remove)
```
```toml
# ~/.config/lily58-lcd-companion.toml
[[slot]]
id = 1
cmd = "git -C ~/code branch --show-current"
every = 30
```
More recipes (battery, weather, next calendar event, Docker, unread mail, Pomodoro) are in
`companion/slots.example.toml`.

Layouts that use the clock, PC stats, text slots, knob feedback, Caps Word or held-modifier features add
`raw_hid_receive_kb`, `process_record_user`, `housekeeping_task_user` and `keyboard_post_init_user` to the
generated keymap code (plus split RPCs that copy that state to the other half). Don't define them in `keymap.c`.

## Elements
text, value, layer boxes / badge, layer name, lock / modifier / mic-mute / playing indicators, host OS, RGB effect,
bar, graph, **ring gauge**, shape, image / GIF / **slideshow**, clock (PC time or uptime), **analog clock**,
**companion text** (with **marquee** scrolling), **knob feedback**, **key map** (all 60 keys light up as you type,
with an optional fading heat trail), **cover art** (current album art from the companion, up to 135×135, 1–4×
pixel scaling). Every element can be limited with **Show when**: layers, typing/idle, WPM
range, Caps Lock / Caps Word, held modifiers, companion connected, **blink**, and **pages** that rotate
automatically. **Screen sleep** turns the panels and backlight off when idle, **Screen dim** lowers the backlight
first, and Vial gets LCD On/Off and LCD Dim keycodes. The **accent** colour can follow the RGB lighting, be fixed,
change per layer, or follow the album cover. The **boot screen** can be instant, custom text or an image.

### Image quality
Images, GIFs and cover art go through the same pipeline (`companion/imgproc.py`):

```
source ─► scale ─────────────► sharpen ─► snap to RGB565 ─► palette (+ dither) ─► panel
          Lanczos, or nearest   unsharp    the panel's       256 / 16 colours,
          for pixel art; opt.   mask %     real colours      one palette per GIF
          gamma-correct
```

Per element: **Sharpen** (0–200 %, for smooth-scaled images and cover art), **Gamma-correct scaling** (averages in
linear light so thin lines and small details keep their brightness), and **Dither** (smoother gradients in the
256/16-colour formats; on animations it can shimmer). Palettes are always picked from colours the panel can show
and shared by every frame of a GIF; images that already fit (pixel art) stay exact. When any option is on, the
preview shows the server's actual output. New cover art elements start at Sharpen 50 + gamma-correct; the firmware
tells the companion these settings, so no companion config is needed (older firmware just gets the old look).

### Key legends
A key map can show the whole board (≤8 px keys) or one half per screen (up to 16 px keys, 19 without knobs), and can draw **legends**:
what each key sends on the current layer, read live from the keyboard (so Vial edits show up without a rebuild).
Legends use a built-in 3×5 pixel font plus glyphs that follow the detected host OS:

```
            macOS   Windows   Linux     any OS
GUI         ⌘       ⊞         ◆         Enter ⏎  Bksp ⌫  Tab ⇥  Del ⌦  Caps ⇪  Space ␣
Alt         ⌥       ALT       ALT       arrows ← → ↑ ↓  Home/End ⇱ ⇲  PgUp/PgDn ⇞ ⇟
Ctrl        ⌃       CTL       CTL       media ▶ ⏭ ⏮ ■, volume, brightness, layer keys MO1/TG2/…
Esc         ⎋       ESC       ESC
```

Big keys show up to 4 characters (`F12`, `MO1`, `⌘C`), small keys a single glyph. Shifted symbols show as the
symbol (`!` for Shift+1). Legends follow the keyboard state: the active layer (transparent keys show the layer
below), Shift held (`1` → `!`), and Num Lock off (keypad → arrows/Home/End/…). Caps Lock changes nothing since
letters are already capitals. **Legend size** is Auto (fits the key) or a fixed 1×/2×/3× that steps down when a
label doesn't fit. Untick **Knob buttons** if your board has no encoders: their keys disappear and a half fits
19 px keys instead of 16. The **Value** element's *Last key pressed* source shows the latest key with the modifiers
held, e.g. `⇧⌘4` on macOS or `Ctrl+C` on Windows. It uses the font's own ⌘/⌥/⇧ glyphs when the font has them (add
them in **Fonts**), else words (`Cmd+C`). The editor previews legends from your latest Vial backup, or from
`keymap.c` when there is none.

## Editor
**Text**, **Layer** and **Gauge** each cover several widgets: pick one from the palette, then switch with **Kind**
in the inspector (position, conditions and shared settings are kept). Pixel **rulers** frame both screens and mirror
the pointer across them; snapping covers edges, centres, equal gaps and the grid, plus rows on the other screen while
Ctrl/⌘ is held. Drag elements onto the other screen to move them there.
Multi-select (shift-click, rubber band, Ctrl+A) with group move, align, distribute, lock and group; grid snapping;
resize handles; cut/copy/paste across screens; undo/redo; a **pixel editor** for sprites and animations (frames,
onion skin, playback); saved layouts with thumbnails; firmware history (flash or restore any past build); guided
flashing of both halves; PNG mockup export. `packaging/install.sh` adds an app-menu launcher and systemd user
services (nothing is enabled unless you pass `--enable-studio` / `--enable-companion`).

## Not done
GPU stats are not implemented. Live push doesn't cover compiled-in content (see above).

## Tests
```sh
python3 test_build.py                       # every element/preset/hostile input through real qmk compile
python3 test_preview.py <colortest-binary>  # preview math vs codegen + QMK color.c, JS == python geometry
                                            # colortest: prints "h s v r g b" rows from QMK's hsv_to_rgb_nocie
python3 test_geometry.py                    # firmware line/polar/marquee helpers (compiled C) == python reference
python3 test_companion.py                   # companion parsers + packets (stats, text, cover art) vs the compiled receiver
python3 test_server.py                      # HTTP API: layouts, build history, pixel editor, live push vs a simulated keyboard, guided flash
python3 test_imgproc.py                     # image/cover pipeline: palettes survive QMK's converter, sharpen, gamma, dither, cover packets
python3 test_legends.py                     # key legends: firmware C == python == preview JS, every keycode × OS, pixels
python3 test_vialkeep.py                    # Vial backup/restore vs a simulated Vial keyboard, flash keeps it, via_init_kb fingerprint
python3 test_optimization.py                # asset reuse/invalidation and companion cover transfer
node test_ui.mjs [--build]                  # headless Chromium drives the running editor (LCDSTUDIO_URL, CHROME env)
```

## QMK + Pillow
Newer Pillow trims palettes to the colours used and reads APNG frame delays as floats, which crashes QMK's image
converter (pal256/pal16 and every animation). The studio runs `qmk painter-convert-graphics` through `qmk_shim.py`,
which pads palettes and rounds delays in-process, so `~/vial-qmk` needs no local patches.
