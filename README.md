# Lily58 LCD Studio

Design what the two 135×240 screens on a Mechboards **Lily58 Pro R2G** show and edit the keymap, then build
and flash it, all from a browser. Built on [Vial](https://get.vial.today) / QMK Quantum Painter.

![Editor](docs/editor.png)

![Screens: now playing, typing heatmap, watch face, key legends](docs/screens.png)

## Features

- **Drag-and-drop editor** with a pixel-exact preview: text, clocks, gauges, graphs, layer indicators, images, GIFs,
  slideshows, and a pixel-art editor.
- **PC companion**: time, CPU/RAM/temperature, volume, network, now playing with **album cover art**, and your own
  text from any command.
- **Key map** that lights up as you type, with **legends** that follow the layer, Shift and your OS (⌘ on macOS,
  ⊞ on Windows).
- **Show when** rules: layers, typing/idle, Caps Lock, held modifiers, blinking, rotating pages.
- **Image quality** controls: sharpen, gamma-correct scaling, dithering.
- **Keeps your Vial keymap** across flashes, and **Push live** changes colours and positions without reflashing.
- Screen dim/sleep, accent colour that follows RGB or the album cover, custom boot screen.
- **Keymap editor** in the same page: a full Vial editor — keymap, encoders, layout options, macros, tap
  dance, combos, key overrides, alt repeat keys, QMK settings, lighting, matrix tester and `.vil` files.
  With what Vial lacks: undo/redo, keycode search, multi-select, block copy/paste, layer names and layer
  operations, a command palette, and shortcuts documented from one registry.
- **Knob editor, layout options with a live preview of keys that move, a matrix tester that highlights the key
  you press on the caps you are editing, and export to `.vil`, PNG or a printable cheat sheet.**

## Quick start

Needs `~/vial-qmk` (Vial's QMK fork, builds `mechboards/lily58/r2g:vial`), [uv](https://docs.astral.sh/uv/), macOS or
Linux.

```sh
uv sync
uv run studio --open     # http://127.0.0.1:8765
```

Pick a preset or design your own, then **Build & Flash…** and follow the steps (hold BOOT on one half, then the
other). On macOS quit Vial.app first. **Restore stock** puts the factory screens back.

On Linux, run `packaging/install.sh --udev` once (needs sudo) so the keyboard opens without root; flashing needs
udisks2, or mount `RPI-RP2` yourself.

For the clock, stats and now playing, run the companion on your computer:

```sh
uv run companion --install   # start at login: systemd user unit on Linux, LaunchAgent on macOS (--uninstall removes it)
uv run companion --once      # check the keyboard answers
```

## More

[docs/details.md](docs/details.md) covers how your Vial keymap is kept, live push, legends, the image pipeline,
companion text slots, the build, and the tests.

[docs/vial-parity-plan.md](docs/vial-parity-plan.md) is the plan for a full keymap editor: Vial parity, then the
quality-of-life work Vial never had.

## License

GPL-2.0-or-later, see [LICENSE](LICENSE). The GPL is what Vial, VIA and QMK use, so code and keycode
tables can be shared with them in both directions. The bundled Departure Mono font keeps its own licence
([studio/assets/DepartureMono-LICENSE.txt](studio/assets/DepartureMono-LICENSE.txt)).
