// A hardware-free stand-in for `GET /api/kb/state`, built to the shape in studio/vial/CONTRACTS.md and to
// something Lily58-shaped (10 rows x 6 cols, 4 layers, 2 knobs). Two reasons it exists: the pane has to run
// before the server side lands, and the contract test needs a concrete document to validate. Nothing here
// may touch the DOM -- the test imports this module under node.

const NO = 0x0000, TRNS = 0x0001;
const MO = (n) => 0x5220 + n, TO = (n) => 0x5200 + n, TG = (n) => 0x5260 + n, OSL = (n) => 0x5280 + n;
const LT = (n, kc) => 0x4000 | (n << 8) | kc;
export const QK_BOOT = 0x7c00;
export const MOCK_UID = "61a370ea-6d1e-4b8d-9a55-0f2bd0e61e0c";
export const MOCK_CATALOG_REV = "mock-0";

// Column stagger in key units, outermost column first. Both halves sit side by side: the left half's matrix
// rows 0-4 are the top block, the right half's rows 5-9 are the same block shifted right, so the geometry and
// the wiring agree (on a real vial.json the right half is mirrored; this mock keeps it readable instead).
const STAGGER = [0, 0.15, 0.25, 0.35, 0.35, 0.25];
const RIGHT_X = 7.5; // left edge of the right half's first column

function geometry() {
  const keys = [];
  const put = (row, col, x, y, extra = {}) => keys.push({
    row, col, x, y, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: [], alt: [], encoder: null, ...extra,
  });
  const legend = { 0: ["!1"], 1: ["@2"], 2: ["#3"], 3: ["$4"], 4: ["%5"], 5: ["^6"] };
  for (let col = 0; col < 6; col++) {
    for (let row = 0; row < 4; row++) put(row, col, col, row + STAGGER[col], { labels: row === 0 ? legend[col] : [] });
    for (let row = 0; row < 4; row++) put(row + 5, col, RIGHT_X + col, row + STAGGER[5 - col], { labels: row === 0 ? legend[col] : [] });
  }
  // Thumbs are rotated to exercise rot/rx/ry; 1.25u of pitch keeps the rotated squares apart.
  // No printed legend on the thumbs: a real vial.json only carries the cap's own legends, and the keycode is
  // what an editor is looking at anyway.
  const thumb = (row, col, x, y, rot) => put(row, col, x, y, { rot, rx: x + 0.5, ry: y + 0.5 });
  [[2, -8], [3, -8], [4, 8], [5, 8]].forEach(([col, rot], i) => thumb(4, col, 1.6 + i * 1.25, 4.5 + i * 0.05, rot));
  [[0, 8], [1, 8], [2, -8], [3, -8]].forEach(([col, rot], i) => thumb(9, col, 10.9 - i * 1.25, 4.5 + i * 0.05, rot));
  // Knobs have no matrix position, exactly like definition.py: row/col null, index/direction address them.
  const knob = (index, x, y) => keys.push({
    row: null, col: null, x, y, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: [], alt: [],
    encoder: index, index, direction: 0,
  });
  knob(0, 0.35, 4.4);
  knob(1, 12.1, 4.4);
  keys.sort((a, b) => (a.row ?? 99) - (b.row ?? 99) || (a.col ?? 99) - (b.col ?? 99));
  return {
    rows: 10, cols: 6, lighting: "vialrgb", vibl: false, name: "Lily58 Pro R2G (mock)",
    width: RIGHT_X + 6, height: 5.65, keys,
    encoders: [{ index: 0, direction: 0, row: null, col: null },
               { index: 1, direction: 0, row: null, col: null }],
    options: [
      { type: "bool", title: "Left Encoder" },
      { type: "select", title: "Split Backspace", choices: ["ANSI", "ISO"] },
    ],
  };
}

const L0 = [
  [0x1e, 0x1f, 0x20, 0x21, 0x22, 0x23],
  [0x14, 0x1a, 0x08, 0x15, 0x17, 0x1c],
  [0x04, 0x16, 0x07, 0x09, 0x0a, 0x0b],
  [0x1d, 0x1b, 0x06, 0x19, 0x05, 0x11],
  [NO, NO, 0xe0, 0xe1, 0xe2, 0xe3],
  [0x24, 0x25, 0x26, 0x27, 0x2d, 0x2e],
  [0x18, 0x0c, 0x12, 0x13, 0x2f, 0x30],
  [0x0d, 0x0e, 0x0f, 0x33, 0x34, 0x28],
  [0x10, 0x36, 0x37, 0x38, 0xe5, 0x4c],
  [0xe4, 0xe6, 0x2c, 0x28, NO, NO],
];
const layer = (over) => L0.map((row, r) => row.map((kc, c) => (over[`${r},${c}`] ?? (r === 4 || r === 9 ? kc : TRNS))));
const L1 = layer({ "1,5": 0x4f, "2,3": 0x50, "2,4": 0x51, "2,5": 0x52, "4,3": MO(1), "9,2": MO(1) });
const L2 = layer({ "0,0": 0x3a, "0,1": 0x3b, "0,2": 0x3c, "0,3": 0x3d, "0,4": 0x3e, "0,5": 0x3f, "4,4": MO(2), "9,1": MO(2) });
const L3 = layer({ "0,0": 0xa8, "0,1": 0xa9, "0,2": 0xaa, "0,3": 0xab, "0,4": 0xac, "0,5": 0xae, "4,5": MO(3), "9,0": MO(3) });

const KEYMAP = [L0, L1, L2, L3];

export function mockState() {
  return {
    connected: true, half: "L", locked: false,
    protocol: { via: 9, vial: 6 },
    uid: MOCK_UID,
    capabilities: { keymap: true, macros: true, dynamic: true, settings: true, lighting: "vialrgb", matrix: true, bootloader: true, definition: true },
    layers: KEYMAP.length, rows: 10, cols: 6, encoders: 2,
    geometry: geometry(),
    keymap: KEYMAP.map((l) => l.map((row) => row.slice())),
    encoder_map: [[[0xa8, 0xa9]]],
    layout_options: 1,
    dirty: [], rejected: [], catalogRev: MOCK_CATALOG_REV,
  };
}

// ---------------------------------------------------------------------------------------------------------------
// keycode catalogue: the subset the mock keyboard can name. Real entries come from WS2's catalog.py; the shapes
// (id, label, title, code, hidden) are identical, which is all the tray and the grid legends need.
const GROUPS = [
  { id: "basic", title: "Basic" }, { id: "iso", title: "ISO/JIS" }, { id: "layers", title: "Layers" },
  { id: "quantum", title: "Quantum" }, { id: "backlight", title: "Backlight" }, { id: "app-media-mouse", title: "App, Media and Mouse" },
  { id: "midi", title: "MIDI" }, { id: "tap-dance", title: "Tap Dance" }, { id: "macro", title: "Macro" }, { id: "user", title: "User" },
];

function buildCatalog() {
  const groups = new Map(GROUPS.map((g) => [g.id, { ...g, entries: [] }]));
  const add = (group, id, label, code, title, hidden = false) =>
    groups.get(group).entries.push({ id, label, title: title ?? `${id} - ${label}`, code, hidden });

  Array.from("ABCDEFGHIJKLMNOPQRSTUVWXYZ").forEach((ch, i) => add("basic", `KC_${ch}`, ch, 4 + i));
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"].forEach((d, i) => add("basic", `KC_${d}`, d, 0x1e + i));
  [["KC_ESC", "Esc", 0x29], ["KC_ENT", "Enter", 0x28], ["KC_BSPC", "Backspace", 0x2a], ["KC_TAB", "Tab", 0x2b],
    ["KC_SPC", "Space", 0x2c], ["KC_MINS", "-", 0x2d], ["KC_EQL", "=", 0x2e], ["KC_LBRC", "[", 0x2f],
    ["KC_RBRC", "]", 0x30], ["KC_BSLS", "\\", 0x31], ["KC_SCLN", ";", 0x33], ["KC_QUOT", "'", 0x34],
    ["KC_GRV", "`", 0x35], ["KC_COMM", ",", 0x36], ["KC_DOT", ".", 0x37], ["KC_SLSH", "/", 0x38],
    ["KC_CAPS", "Caps Lock", 0x39], ["KC_INS", "Insert", 0x49], ["KC_HOME", "Home", 0x4a], ["KC_PGUP", "Page Up", 0x4b],
    ["KC_DEL", "Delete", 0x4c], ["KC_END", "End", 0x4d], ["KC_PGDN", "Page Down", 0x4e], ["KC_RGHT", "Right", 0x4f],
    ["KC_LEFT", "Left", 0x50], ["KC_DOWN", "Down", 0x51], ["KC_UP", "Up", 0x52],
    ["KC_LCTL", "Left Ctrl", 0xe0], ["KC_LSFT", "Left Shift", 0xe1], ["KC_LALT", "Left Alt", 0xe2],
    ["KC_LGUI", "Left GUI", 0xe3], ["KC_RCTL", "Right Ctrl", 0xe4], ["KC_RSFT", "Right Shift", 0xe5],
    ["KC_RALT", "Right Alt", 0xe6], ["KC_RGUI", "Right GUI", 0xe7], ["KC_NO", "None", NO], ["KC_TRNS", "Transparent", TRNS],
  ].forEach(([id, label, code]) => add("basic", id, label, code));

  ["F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12"].forEach((f, i) => add("basic", `KC_${f}`, f, 0x3a + i));

  add("iso", "KC_NUHS", "Non-US # and ~", 0x32);
  add("iso", "KC_NUBS", "Non-US \\ and |", 0x64);
  add("iso", "KC_RO", "JIS \\ and _", 0x87);

  for (let n = 0; n < 4; n++) {
    add("layers", `MO(${n})`, `Momentary ${n}`, MO(n), `MO(${n}) - hold for layer ${n}`);
    add("layers", `TO(${n})`, `To ${n}`, TO(n), `TO(${n}) - jump to layer ${n}`);
    add("layers", `TG(${n})`, `Toggle ${n}`, TG(n), `TG(${n}) - toggle layer ${n}`);
    add("layers", `OSL(${n})`, `One-shot ${n}`, OSL(n), `OSL(${n}) - one-shot layer ${n}`);
  }
  add("layers", "LT(1,KC_SPC)", "Space / layer 1", LT(1, 0x2c), "LT(1,KC_SPC) - hold for layer 1, tap for space");
  add("layers", "DF(0)", "Default layer 0", 0x5240, "DF(0) - set default layer");

  [["QK_BOOT", "Reboot to bootloader", QK_BOOT], ["RESET", "Reset (alias)", QK_BOOT],
    ["QK_RBT", "Reboot", 0x7c01], ["RGB_TOG", "RGB toggle", 0x5b00], ["RGB_MOD", "RGB next effect", 0x5b01],
    ["QK_LEAD", "Leader key", 0x5c00], ["KC_GESC", "GRAVE/ESC", 0x5c01], ["QK_CLEAR_EEPROM", "Clear EEPROM", 0x7c03],
  ].forEach(([id, label, code]) => add("quantum", id, label, code));

  [["BL_TOGG", "Backlight toggle", 0x5c02], ["BL_UP", "Backlight up", 0x5c07], ["BL_DOWN", "Backlight down", 0x5c08],
    ["BL_ON", "Backlight on", 0x5c05], ["BL_OFF", "Backlight off", 0x5c06], ["BL_BRTG", "Backlight breathing", 0x5c03],
  ].forEach(([id, label, code]) => add("backlight", id, label, code));

  [["KC_MUTE", "Mute", 0xa8], ["KC_VOLU", "Volume up", 0xa9], ["KC_VOLD", "Volume down", 0xaa],
    ["KC_MNXT", "Next track", 0xab], ["KC_MPRV", "Previous track", 0xac], ["KC_MSTP", "Stop", 0xad],
    ["KC_MPLY", "Play/pause", 0xae], ["KC_MSEL", "Media select", 0xaf], ["KC_MAIL", "Mail", 0xb0],
    ["KC_CALC", "Calculator", 0xb1], ["KC_MS_U", "Mouse up", 0xcd], ["KC_MS_D", "Mouse down", 0xce],
  ].forEach(([id, label, code]) => add("app-media-mouse", id, label, code));
  add("app-media-mouse", "KC_MS_BTN1", "Mouse button 1", 0xd1);
  add("app-media-mouse", "KC_WH_U", "Wheel up", 0xd9);

  [["MI_C", "MIDI note C", 0x5d00], ["MI_Cs", "MIDI note C#", 0x5d01], ["MI_D", "MIDI note D", 0x5d02],
    ["MI_OCTU", "MIDI octave up", 0x5d17], ["MI_OCTD", "MIDI octave down", 0x5d18],
  ].forEach(([id, label, code]) => add("midi", id, label, code));

  for (let n = 0; n < 4; n++) add("tap-dance", `TD(${n})`, `Tap dance ${n}`, 0x5700 + n);
  for (let n = 0; n < 4; n++) add("macro", `QK_MACRO_${n}`, `Macro ${n}`, 0x7700 + n);
  for (let n = 0; n < 4; n++) add("user", `QK_KB_${n}`, `User key ${n}`, 0x7e00 + n, `QK_KB_${n} - user keycode`, n > 1);

  return {
    protocol: 6,
    groups: [...groups.values()],
    aliases: { KC_ENT: "KC_ENTER", KC_ENTER: "KC_ENT", RESET: "QK_BOOT", KC_BSPACE: "KC_BSPC", KC_GRV: "KC_GRAVE" },
  };
}

export const MOCK_CATALOG = buildCatalog();

// ---------------------------------------------------------------------------------------------------------------
// a fake API with the two endpoints the pane uses, so api.js can fall back on it and demo mode has real state
export function createMockApi({ failFirst = false } = {}) {
  const state = mockState();
  let failOnce = failFirst;
  return {
    mode: "mock",
    async loadState() {
      if (failOnce) { failOnce = false; throw new Error("mock: first load fails on purpose"); }
      return structuredClone(state);
    },
    async pushKeymap(changes) {
      const rejected = [];
      let applied = 0;
      for (const { layer, row, col, keycode } of changes) {
        const bad = !Number.isInteger(layer) || !Number.isInteger(row) || !Number.isInteger(col)
          || layer < 0 || layer >= state.layers || row < 0 || row >= state.rows || col < 0 || col >= state.cols;
        if (bad) { rejected.push({ layer, row, col, reason: "out of range" }); continue; }
        if (keycode === QK_BOOT) { rejected.push({ layer, row, col, reason: "bootloader keycodes are refused in a batch" }); continue; }
        if (!Number.isInteger(keycode) || keycode < 0 || keycode > 0xffff) { rejected.push({ layer, row, col, reason: "not a u16" }); continue; }
        state.keymap[layer][row][col] = keycode;
        applied++;
      }
      return { ok: rejected.length === 0, applied, rejected };
    },
  };
}
