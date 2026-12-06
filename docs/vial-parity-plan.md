# Plan: Vial parity, then Vial-plus

Goal: the studio becomes a full replacement for Vial — every tab, every protocol feature, every file format —
and then goes past it with the quality-of-life work Vial has never had. One page, one connection, LCD
screens and keymap in the same place.

Status: research done (byte-level protocol tables, GUI inventory, QoL evidence — the parts that matter are
inlined here; the raw notes stay in the working session). Licence changed (see below). Nothing else is
implemented yet.

---

## 1. Licence: done, and what it unlocks

`LICENSE` is now GPL-2.0, the project metadata says `GPL-2.0-or-later`, matching Vial, VIA and QMK. That was a
real design decision, not a formality:

- We can **vendor Vial's protocol and keycode code** instead of reimplementing it. It is ~2 500 lines of
  protocol handling that has been tested against every Vial keyboard in existence, and it carries the
  hard-won details (macro v2 codec with 16-bit keycodes and delays, the four dynamic-entry wire layouts, the
  28-byte chunking rule, the LZMA definition fetch, the VialRGB effect negotiation).
- We can ship a keycode catalogue that is not a hand-made subset. Vial's `keycodes.py` + `keycodes_v5.py` +
  `keycodes_v6.py` is a curated 537-entry table with per-protocol-version coverage, ISO/JIS, MIDI, media,
  quantum, tap-dance and macro aliases, plus label/`qmk_id`/description for each.
- We can copy `qmk_settings.json` (the QMK Settings schema: titles, qsids, widths, ranges, bit meanings) and
  `kle_serial.py` (KLE layout parser, needed to render `vial.json` layouts with rotations and stagger).

Obligations we accept and will honour:

- Keep the `SPDX-License-Identifier: GPL-2.0-or-later` header on anything vendored, and record provenance
  (upstream repo, commit, files, local patches) in `studio/vial/upstream/PROVENANCE.md`.
- Anything we take from Vial stays GPL — no dual licensing later, no MIT-only future for this repo.
- The bundled Departure Mono font keeps its own licence; it is a separate asset and stays compatible.

## 2. Architecture

Three layers, one rule: the browser never talks to hardware, and never sees a raw report.

```
browser (plain ES modules, no build step)
  web/kb/*.js          keymap grid, tray, tabs, dialogs, palette, shortcuts
        │  JSON over HTTP (typed endpoints), SSE for streams
        ▼
studio/server.py       /api/kb/* router: sessions, batching, journal, capabilities
        │
        ▼
studio/vial/           device layer, ours
  transport.py         32-byte transfers over hidraw/macOS IOKit, busy + half detection
  session.py           connect/probe, state, write queue, undo journal, events
  definition.py        vial.json fetch/decompress/parse, KLE → key geometry
  catalog.py           keycode + settings catalogue served to the web UI
  vil.py               .vil save/load (wraps upstream), UID guard
  fake.py              FakeKeyboard: firmware semantics for tests
studio/vial/upstream/  vendored Vial code (GPL), unmodified where possible
  protocol/            keyboard_comm (VIA+Vial), dynamic, tap_dance, combo, key_override,
                       alt_repeat_key, macro, constants, base_protocol
  keycodes/            keycodes.py, keycodes_v5.py, keycodes_v6.py
  kle_serial.py, macro/macro_action.py, any_keycode.py
  resources/qmk_settings.json
  shims: util.py (MSG_LEN, hid_send), unlocker.py (Unlocker.unlock)
```

The seam that makes vendoring possible: Vial's `Keyboard.__init__(dev, usb_send=hid_send)`. Every protocol
call goes through `usb_send(dev, payload, retries=n) -> 32 bytes`. Our `transport.py` provides that callable
over our own HID code (the same code the flash flow already uses, which knows about the two halves, the
`RPI-RP2` drive, and a busy keyboard). `dev` is an opaque handle we own.

The vendored `Keyboard` is an internal object. The UI never calls it directly — `session.py` owns it, applies
our policies (batching, journal, unlock prompts, capability gating) and publishes state snapshots.

## 3. What we reuse, verbatim vs adapted

| Upstream file | Lines | Use | Change |
|---|---|---|---|
| `protocol/keyboard_comm.py` | 542 | VIA+Vial commands, definition fetch, `.vil` save/restore, lighting, settings | keep; `usb_send` injected; import shims |
| `protocol/constants.py` | ~62 | every command id and protocol version gate | keep verbatim |
| `protocol/{dynamic,tap_dance,combo,key_override,alt_repeat_key}.py` | ~460 | dynamic entries and their wire structs | keep; `Unlocker` shim |
| `protocol/macro.py` | 241 | macro buffer codec, v1 and v2 | keep |
| `macro/macro_action.py` | 159 | macro action model and `.vil` tags | keep |
| `keycodes/keycodes.py` + `v5`/`v6` | 2 160 | keycode catalogue, `Keycode` parse/serialize, per-version tables | keep; strip the emscripten CJK branch |
| `any_keycode.py` | 118 | QMK expression evaluator (`LT1(KC_A)`, `LCTL(KC_C)`, bit ops) | keep; needs `simpleeval` |
| `kle_serial.py` | 210 | KLE layout parser (rotation, 2-part keys, labels) | keep verbatim |
| `resources/base/qmk_settings.json` | — | QMK Settings schema for the UI | copy as data |
| `editor/qmk_settings.py` | 271 | settings read/write/reset | reimplement on our side (~80 lines), keep the JSON |
| `editor/layout_editor.py` | 170 | layout option bit packing | port the algorithm into `definition.py`, with its own tests |
| `util.py`, `hidproxy.py`, `vial_device.py`, `autorefresh/*`, widgets | ~1 400 | Qt + hidapi | **not used**; ours instead — except `util_base.py` from PR #382 (see M0), whose `hid_send`/`find_vial_devices` we replace with our transport |
| `main_window.py`, `tabbed_keycodes.py`, editors | ~3 000 | Qt UI | **not used**; the web UI is the replacement |

`simpleeval` becomes a dependency (MIT, compatible). If we would rather not add it, `any_keycode.py` can be
reimplemented in ~150 lines with `ast`; decide at M0.

## 4. Parity checklist

Every row must end up working against the real board and covered by a test.

| Vial feature | Ours | Milestone |
|---|---|---|
| Device enumeration, connect, protocol probe, UID check | `/api/kb/connect`, capability probe | M1 |
| Definition fetch (LZMA, 16 pages) + layout geometry | `definition.py` via upstream | M1 |
| Keymap grid per layer, key assignment, encoder assignment | `web/kb/grid.js` | M2 |
| Keycode picker: Basic/ISO/Layers/Quantum/Backlight/App-Media-Mouse/MIDI/Tap Dance/User/Macro | `web/kb/tray.js` from the catalogue, **plus search** | M2 |
| "Any" keycode expression dialog with live evaluation | reuse `any_keycode.py` server-side | M2 |
| Layout options (labels → bits → `0x03`) | `definition.py` packer + Options tab | M2 |
| Encoders (CW/CCW per layer) | grid arcs + `0x03/0x04` | M2 |
| Macros: 16 slots, v1+v2 codec, delays, 16-bit keycodes, size meter | Macros tab | M5 |
| Tap Dance (32 entries × 5 fields), Combos (32), Key Overrides (32), Alt Repeat (32) | four tabs | M6 |
| QMK Settings: query, get, set, reset, per-setting widgets | Settings tab from the JSON schema | M7 |
| Lighting: backlight, rgblight, VialRGB (37 effects, save) | Lighting tab | M7 |
| Matrix tester (unlock-gated, 10 rows) | SSE stream + overlay on the grid | M8 |
| Unlock / lock, shown keys, progress | hold-keys modal (reuse flash dialog's pattern) | M1 |
| Reboot to bootloader | Security action, confirm-gated | M1 |
| `.vil` save/load with UID mismatch confirm | `vil.py` + File menu | M9 |
| Firmware updater (`.vfw`, UID match, SHA-256, `VC` commands, layout restore) | optional; our flash path already covers our board | M10 |
| Layout/Keymap tab separation, layout-option-dependent key positions | one grid, options applied live | M2 |
| Keyboard layout relabelling (34 host layouts) | legend tables we already have (`legends.py`) | M2 |
| About keyboard (capability matrix) | "Keyboard" dialog reading `/api/kb/state` | M1 |
| Dummy/hardware-free mode | `fake.py` + `--dummy` flag, used by CI | M1 |

## 5. QoL backlog

Ordered P0 → P3. Everything here is host-side, so it works on stock Vial firmware.

### Prior art: what upstream already tried

Read all 130 `vial-gui` PRs (30 open, 74 merged, 26 closed unmerged) and 184 `the-via/app` PRs. What this
tells us matters more than the vote counts, because it separates "people want it" from "someone tried it":

| Ask | State upstream | Meaning for us |
|---|---|---|
| Qt-free protocol layer | vial-gui **#382 open** | take the patch (M0) |
| Pretty-print `.vil` for git diffs | issue **#405**, PR **#412 open** | do it by default — we are a git-based project too |
| Keycode search | via/app **#440 open** (2026-11), **#230 open** (2024) | two independent attempts, neither merged; unbuilt |
| Undo/redo | **no PR has ever existed**; issue #373 open | green field |
| Multi-select / copy-paste keys | **no PR has ever existed** | green field |
| Layer duplicate/reorder/**names** | vial-gui #257, #252, #81, #165 all **closed**; via/app #50 open | rejected upstream, not just unbuilt |
| Capture keycode from the keyboard | via/app **#251 open** | unbuilt |
| Keycap tooltips | via/app **#188, #175 open** since 2023 | stalled for years |
| Resolved key for `KC_TRNS` | vial-gui **#385 open** | our legends already compute this server-side |
| Shifted labels from active layout | vial-gui **#396 open** | `legends.py` already has the `SHIFTED` table |
| Copy a macro action | vial-gui **#386 open**; delete-one-action issue #250 | do both, plus names (#276, 71 votes) |
| SVG/PNG export of the keymap | vial-gui **#132 open since 2022** | unbuilt; cheap in a browser |

Cheap wins to fold into the milestones rather than leave as "someday": pretty `.vil` (M9), resolved
transparent-key labels (M2, already free), keycap tooltips (M2), single-action macro copy/delete (M5).

### P0 — foundations that everything else needs

1. **One shortcut registry** (`web/kb/shortcuts.js`): a single array of `{id, keys, mac, when, group, run}`.
   Tooltips, the help sheet, the command palette and `aria-keyshortcuts` are all generated from it, so they
   cannot drift. Dispatch order: palette > grid > editor > global; first match wins.
2. **Correct typing guard.** The current `isTyping()` (`web/input.js:5`) misses `isContentEditable` and
   `e.isComposing` (IME), and `Ctrl+Enter` is tested *before* the dialog guard (`input.js:89`). Both get fixed
   as part of the registry work — otherwise a keycap label editor steals layer shortcuts.
3. **Two stacks: document history and device journal.** Undo/redo move the *document*; a cell is
   `clean | dirty | pending | rejected | differs`. An explicit **Push N changes** action converges the device;
   **Revert to keyboard state** pulls it back. If a cell was already written, undo re-writes it and says so.
   This is what makes Ctrl+Z truthful, and it is exactly what Vial lacks (a repo-wide grep for undo/redo in
   vial-gui finds nothing).
4. **DOM grid, not canvas.** `role="grid"`/`row`/`gridcell`, roving tabindex, `aria-selected`,
   `aria-multiselectable`. The LCD preview stays canvas; the key grid must be DOM or we reimplement
   hit-testing, focus and DnD by hand.

### P1 — the things people ask for by name

5. **Keycode search** across label, `qmk_id`, aliases and description; fuzzy with prefix-first ranking;
   recents and pins in `localStorage`; keyboard-only navigation; virtualised rows. Vial has **no search field
   at all** — its picker is ten tabs.
6. **Command palette** (`Ctrl+K` / `Ctrl+Shift+P`, `⌘K` on macOS). Costs one file, makes 30 rare actions
   (sync halves, unlock, bootloader, restore stock, export cheat sheet) reachable without 30 keybindings.
7. **Multi-select on the grid**: click, shift-click range, ctrl-click toggle, marquee, shift-arrows,
   `Ctrl+A` (layer → again for board). Assign to selection, clear selection, copy/cut/paste a whole block.
   Requested verbatim on Vial's feedback board ("Allow for multiple keys to be selected for remapping",
   May 2025, asks for Ctrl-click and drag-select).
8. **Layer operations**: duplicate, copy-to, clear, reorder up/down, swap, rename (host-side names stored with
   the layout and exported in `.vil` as an extra key). Duplicate+reorder is an 80-vote board item; the only
   current workaround is hand-editing the `.vil` JSON. **Trap**: layer indices are embedded in keycodes
   (`MO(2)`, `LT(3,KC_SPC)`), combo `layers` masks, and encoder maps — a reorder must rewrite all of them or
   the keymap silently changes meaning.
9. **Batched writes** over `0x13` (28 bytes = 14 keycodes per packet, which Vial never uses) with a per-key
   `0x05` fallback for firmware that doesn't answer, so a 60-key paste is a handful of round trips instead of
   60.
10. **Generated shortcut sheet** (`Ctrl+/`) replacing the prose paragraph in `index.html:170`, and a
    "single-key shortcuts on/off" preference — single-key bindings only fire while the grid has focus (WCAG
    2.1.4).

### P2

11. **Keycode drag-and-drop** onto keys, with paint-across-cells and drop-on-selection, one undo entry per
    drag. Pointer events, not HTML5 DnD, matching how the LCD editor already drags.
12. **Live key highlighting**: press a key on the board, it lights up in the editor (matrix stream), plus a
    last-key history and a typing test. Vial's matrix tester is a separate tab that draws its own picture.
13. **Automatic backup + restore points**: snapshot on connect and before every bulk write, "restore last
    good", one-click `.vil` export, import by dropping a file. The board's 48-vote item exists because there
    is no undo.
14. **Slot management** for macros/tap dance/combos/overrides: show which slots are defined, what they do, and
    the first free one, instead of clicking through all 32.
15. **Export**: PNG/SVG of the current layer or all layers, printable cheat sheet with our OS-aware legends
    and combo list (83 + 40 votes on Vial's board).
16. **Tie-ins Vial cannot do** (we build firmware): keymap → LCD key-legends element ("use layer 2's legends
    on the right screen"), write the live keymap back into `keymap.c` so a flash does not reset it, edit the
    layer count, and edit feature counts.

### P3

17. i18n scaffold (context-keyed JSON, `data-i18n`), RTL-safe CSS, but the key matrix stays LTR.
18. Theme system incl. the canvas colours (96 hard-coded hex literals across 7 JS files — the real cost).
19. Fragments library: named macro/layer/tap-dance sets that can move between keyboards.

### Shortcut table (to be implemented from the registry)

| Action | Win/Linux | macOS | Scope |
|---|---|---|---|
| Command palette | `Ctrl+K`, `Ctrl+Shift+P` | `⌘K` | global, highest priority |
| Shortcuts sheet | `Ctrl+/` | `⌘/` | global |
| Undo / redo | `Ctrl+Z` / `Ctrl+Shift+Z`, `Ctrl+Y` | `⌘Z` / `⇧⌘Z` | editor |
| Copy / cut / paste / duplicate | `Ctrl+C`/`X`/`V`/`D` | `⌘…` | editor |
| Select all | `Ctrl+A` (layer, again → board) | `⌘A` | editor |
| Search keycode | `Ctrl+F` | `⌘F` | editor |
| Apply to selection | `Enter` with cells selected | `↵` | grid |
| Clear key | `Delete` (then `Backspace`) | `⌫` | grid |
| Move / extend selection | arrows / `Shift+arrows` | same | grid |
| Next / prev layer | `Ctrl+Alt+↓` / `↑`, or `PageDown`/`PageUp` | `⌥⌘↓`/`↑` | editor |
| Layer 0–9 | `1`…`9`, `0` (grid focused only) | same | grid |
| Save / open `.vil` | `Ctrl+S` / `Ctrl+O` | `⌘S` / `⌘O` | global |
| Push changes | `Ctrl+Enter` | `⌘↵` | editor |
| Deselect / close / cancel | `Esc` (one level) | same | all |
| Unlock, bootloader | **no shortcut** — confirm-gated actions only | — | — |

Deliberately unbound: `Ctrl+W/T/N`, `Ctrl+Tab`, `Alt+Left/Right`, `Alt+F4`, `⌘Q/W/N/T`, `F5`. Vial's own
`Ctrl+U`/`Ctrl+L`/`Ctrl+B` are browser shortcuts (view-source, address bar, bookmarks) and must not be copied.
`Ctrl+Enter` is currently Build in the LCD editor — scope it so the two never collide.

## 6. Milestones

Each milestone ends green: tests pass, the thing works against the real board, and the LCD editor still works.

### How the work runs in parallel

The plan is split into workstreams that own disjoint files, so N people or agents work at once
without merge pain. `studio/vial/CONTRACTS.md` is the authority on the shapes at each seam; it is
written before the code, not after.

| WS | owns | depends on | wave |
|---|---|---|---|
| M0 vendoring | `studio/vial/upstream/`, `tools/vendor_vial.py`, `tests/test_vial_upstream.py` | Vial upstream | done |
| contracts | `studio/vial/CONTRACTS.md` | — | done |
| WS1 transport + firmware simulator | `studio/vial/transport.py`, `studio/vial/fake.py`, `tests/test_transport.py`, `tests/test_fake.py` | M0 | 1 |
| WS2 definition + catalogues | `studio/vial/definition.py`, `studio/vial/catalog.py`, `tests/test_definition.py`, `tests/test_catalog.py` | M0 | 1 |
| WS3 web keymap shell | `studio/web/kb/`, `studio/web/kb.css`, `tests/kb_contract.mjs` | contracts only (mock) | 1 |
| WS4 session + API | `studio/vial/session.py`, `studio/vial/vil.py`, server `/api/kb/*`, tests | WS1, WS2 | 2 |
| WS5 editor wiring | tray/grid integration with WS4, macros tab, `.vil` file menu | WS3, WS4 | 3 |
| WS6 dynamic entries, settings, lighting tabs | `studio/web/kb/{macros,dynamic,settings,lighting}.js` + their endpoints | WS4 | 3 |
| WS7 matrix stream + live highlight | SSE endpoint, `studio/web/kb/matrix.js` | WS4 | 4 |
| WS8 QoL pass | palette polish, multi-select, layer ops + index rewrite, export | WS5 | 4 |

Where it stands after the first pass: M0 done; WS1-WS6 done (transport, firmware simulator, geometry,
catalogues, session, `.vil`, API, the pane with grid/tray/layers/palette/help, the four feature tabs,
macros, lighting, matrix stream, layer ops). Open: the layout-options panel in the UI, the matrix overlay
on the grid, `.vil` in the File menu, PNG/cheat-sheet export, drag-and-drop from the tray, and the
firmware-build extras of M10.

Rules that keep this working: one file one owner; never edit another workstream's files (add a note
to `CONTRACTS.md` instead); nobody but the integrator runs git; every workstream ships a test that
passes standalone, because a workstream whose tests need someone else's half-finished file blocks
everyone.

### Milestones

**M0 — Vendor and shim (0.5–1 d).** Not written from scratch: upstream PR **#382 "Decouple protocol layer
from Qt"** (`joshperry:deguify`, +236/−141, 10 files, open since 2026-02) already does exactly this job —
it moves `hid_send`/`MSG_LEN`/`chunks`/`find_vial_devices`/`pad_for_vibl` into a Qt-free `util_base.py`,
makes the `Unlocker` and `macro_action_ui` imports lazy, and adds an AST test that the protocol import chain
has no top-level Qt. Take that tree as our starting point, then: copy the files in §3 into
`studio/vial/upstream/`, replace `util_base`'s two hidapi call sites with our transport hook, write
`PROVENANCE.md` (upstream commit + patch sha + local patches), and `tests/test_vial_upstream.py` driving the
vendored `Keyboard` with a fake `usb_send`. Golden byte vectors come from Vial's own `test/test_keyboard.py`.
*Accept:* `python3 -m pytest tests/test_vial_upstream.py -q` passes; no PyQt and no `hid` package needed
anywhere in `studio/`; the AST test is kept and extended to cover our own additions.

**M1 — Transport, session, API (3–4 d).** `transport.py` (our hidraw/macOS code behind Vial's `usb_send`
signature, with a hard deadline and typed errors), `session.py` (connect, probe, capabilities, halves, lock
state), `fake.py` (FakeKeyboard grown out of `tests/test_vialkeep.py`'s `FakeVial`, adding settings, dynamic
entries, matrix, unlock counter, VialRGB, macro valid-flag), endpoints `/api/kb/{connect,state,unlock,lock,
bootloader,capabilities}`.
*Accept:* real board connects and returns a full state snapshot; `/api/kb/state` against `fake.py` in the
server test; unlock prompt round trip works.

**M2 — Keymap editor (5–8 d).** Grid (DOM, ARIA), layer bar, definitions-driven geometry with layout
options, tray with search, assignment, encoders, "Any" expression dialog, layout options tab, host-layout
relabelling using `legends.py`.
*Accept:* assignment is visible in Vial.app afterwards (or on the board's legends); CDP test drives
click → search → assign → verify state.

**M3 — Writes, journal, undo (3–4 d).** Batched endpoint, `0x13` with `0x05` fallback, journal states,
Push/Revert, per-cell badges, error taxonomy (not connected / locked / rejected / unreachable).
*Accept:* paste of 60 keys issues ≤ 6 packets; reject path shows a per-cell badge; undo of a written cell
re-writes and says so.

**M4 — Shortcuts, multi-select, clipboard, layers, palette (4–6 d).** The registry, generated sheet, palette,
marquee/range selection, block clipboard (module store + `localStorage`, not the OS clipboard), layer ops
with the index-rewrite pass.
*Accept:* a shortcut test in `tests/test_ui.mjs` (CDP `modifiers` bit field: Alt 1, Ctrl 2, Meta 4, Shift 8);
layer reorder test proving keycodes, combos and encoders were rewritten.

**M5 — Macros (3–4 d).** Tab with slots, action list, delays, 16-bit keycodes, size meter against the
reported buffer, the write-validity ordering (last byte non-zero → payload → zero) handled by us.
*Accept:* macro written by us plays identically; round-trips through `.vil`.

**M6 — Dynamic entries (3–4 d).** Tap Dance, Combos, Key Overrides (all option bits incl. the enabled bit),
Alt Repeat, with slot overview.
*Accept:* each entry written, read back, and byte-identical.

**M7 — Settings and lighting (3–4 d).** Settings tab from the JSON schema (bool, int, bitfield, u32 "magic"),
reset; lighting tab for backlight/rgblight/VialRGB with the supported-effect set, save.
*Accept:* setting write persists across a replug; VialRGB effect change survives a save.

**M8 — Matrix stream and live highlight (3–4 d).** SSE endpoint, unlock gating, grid overlay, last-key
history, typing test.
*Accept:* presses appear in the browser within ~50 ms; locked state explains itself.

**M9 — `.vil`, backups, export, i18n scaffold (4–6 d).** Save/load with UID guard, import of our own
`data/vial-backups/*.json`, PNG/cheat-sheet export, backup-on-connect, `i18n.js` + `data-i18n`.
*Accept:* a `.vil` written by Vial opens here and vice versa; unicode/IME safe.

**M10 — Firmware-integrated extras (open-ended).** Write `keymap.c` from the live keymap, layer count and
feature counts, both-halves flow inside the keymap tab, optional `.vfw` updater parity.
*Accept:* whatever we ship here is reversible and documented.

Ordering rule: M0→M3 is the spine and must not be reordered. M5–M8 are independent tabs and can go in any
order or in parallel. M4 needs M2 and M3. M9 needs everything it serialises.

## 7. Test strategy

The protocol is the risky part and it is testable without hardware — that is why `tests/test_vialkeep.py`
already carries a simulated keyboard. Grow it:

- **`fake.py`** — firmware semantics for every command we use: keymap buffer with the `offset >= size` drop
  rule, macro valid-flag ordering, QK_BOOT firewall **including that `0x05` is not filtered**, unlock counter
  (50 polls, ≥100 ms), the unlock-mode command whitelist, settings width checks and immediate persistence,
  dynamic-entry counts and feature bits, VialRGB effect set, `0xFF` for unhandled VIA commands and unchanged
  `0xFE` for unhandled Vial ones.
- **Golden vectors** — port Vial's `test/test_keyboard.py` expectations (`"050101000009"`, `"FE040100010020"`,
  the definition-page and keymap-buffer reads). These double as regression tests for the vendored code.
- **API tests** — extend `tests/test_server.py` for `/api/kb/*` against `fake.py`, including the batch path
  and the reject path.
- **UI tests** — extend `tests/test_ui.mjs`: keyboard-only flows only (no mouse for the shortcut paths), ARIA
  assertions on the grid, one test per milestone's accept criteria.
- **Fixture files** — commit a `.vil` from Vial, a `vial.json`, and a decompressed definition, as
  `tests/fixtures/`, so format changes are caught.

## 8. Risks and traps

| Risk | Why it bites | Mitigation |
|---|---|---|
| Layer reorder rewrites semantics | `MO(2)`/`LT(3,…)`, combo layer masks, encoder maps all carry indices | one `rewrite_layers(mapping)` pass, property-tested |
| `0x13` bulk write missing on some firmware | Vial never uses it, so it may be untested there | probe once, fall back to `0x05` batching |
| Locked writes look successful | macro writes and matrix reads silently do nothing when locked | always check unlock state before, verify after |
| QK_BOOT in a batch | `0x05` **skips** the firewall that other paths apply | filter boot/reset keycodes out of batches, confirm, report "outside undo" |
| EEPROM wear | write-through on every click, like Vial | batched + idempotent skip (don't write unchanged values), journal instead of write-on-hover |
| Vendored code drifts | our tweaks make future upstream merges harder | keep patches in `PROVENANCE.md`, prefer shims over edits, one module = one patch |
| Web app and LCD editor collide | shared `S` state, global keydown, `Ctrl+Enter` already Build | scope model from M4 asked for up front; separate state slice `S.kb` |
| Two halves | each half has its own EEPROM and Vial data | show which half is connected, keep the existing sync flow |
| Vial.app holds the keyboard (macOS) | writes fail while Vial is open | detect and say so in the UI, not a stack trace |

## 9. Decisions taken

- **Staged edits with an explicit Push**, not Vial's write-on-click. Undo stays truthful, batches are cheap,
  and "the keyboard refused this" is a state rather than a lost click. A live-write mode can be added later
  as a preference without changing the model.
- **Vendor and shim**, not reimplement (§3).
- **SSE** for the matrix stream (the server is `ThreadingHTTPServer`; a WebSocket would mean an upgrade path
  we do not need).
- **DOM grid**, canvas only for the LCD preview.
- **Same page**, top-level switch between LCD Studio and Keymap, sharing one device connection.
- **Keep `studio/vialkeep.py` working as-is** through M1–M3; unify it onto the session later. The flash flow
  is the one thing that must not regress, and it has its own tests.
- **Probe capabilities, never `sys.platform`-style feature flags.** One `/api/kb/capabilities` object drives
  which tabs render and why they are disabled.

## 10. Open questions

1. `.vfw` firmware updater parity (M10) — do we want to flash arbitrary Vial packages, or only our own build
   output? Our board already has a working path.
2. Layer count / feature counts (M10) need a matching firmware build; is changing them in scope, or is
   "compile with the maximum, hide the extras in the UI" enough?
3. Do we want per-half profiles (a different keymap per half) or the current "keep them identical" model?
4. i18n: which languages first? Vial has none; VIA ships 6.
