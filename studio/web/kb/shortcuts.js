// One shortcut registry is the single source of truth for behaviour: the key handler, the tooltips, the
// help sheet, the command palette and aria-keyshortcuts all read REGISTRY, so they cannot drift apart.
// The module is DOM-free on purpose: tests/kb_contract.mjs imports it under plain node.
//
// Binding grammar: "Mod+Shift+Z". `Mod` is Ctrl on Windows/Linux and Command on macOS, so one entry covers
// both; `mac` overrides `keys` where Apple's convention really differs. Modifier words are mod, ctrl/control,
// cmd/meta/command, alt/option, shift; the last token is the key, compared case-insensitively for letters
// and by name for everything else.
//
// Scopes nest global > editor > grid and the most specific scope is also the narrowest: an event that
// arrives while the keycap grid has focus may match all three, one that arrives anywhere else in the keymap
// pane only global and editor. Within the allowed set the first match wins, so global beats grid. Every
// binding that is a single printable character ("1", "/") lives in the grid scope: WCAG 2.1.4 says a
// character key shortcut must be switchable off or only active on focus, and focus is the cheaper answer.

export const SCOPES = ["global", "editor", "grid"];

const MOD_ALIASES = {
  mod: "mod", ctrl: "ctrl", control: "ctrl", cmd: "meta", meta: "meta", command: "meta", alt: "alt",
  option: "alt", shift: "shift",
};

const KEY_ALIASES = {
  esc: "escape", escape: "escape", del: "delete", delete: "delete", backspace: "backspace", bs: "backspace",
  enter: "enter", return: "enter", space: " ", spacebar: " ", tab: "tab",
  up: "arrowup", down: "arrowdown", left: "arrowleft", right: "arrowright",
  pageup: "pageup", pagedown: "pagedown", home: "home", end: "end", ins: "insert", insert: "insert",
};

const MAC_SYMBOL = { ctrl: "\u2303", alt: "\u2325", shift: "\u21e7", meta: "\u2318" };
const PC_WORD = { ctrl: "Ctrl", alt: "Alt", shift: "Shift", meta: "Meta" };
const ARIA_WORD = { ctrl: "Control", alt: "Alt", shift: "Shift", meta: "Meta" };
// aria-keyshortcuts wants the DOM key names ("ArrowLeft"), not the short display labels ("Left"), so the two
// tables are separate on purpose.
const ARIA_KEY = {
  arrowup: "ArrowUp", arrowdown: "ArrowDown", arrowleft: "ArrowLeft", arrowright: "ArrowRight", escape: "Escape",
  enter: "Enter", delete: "Delete", backspace: "Backspace", " ": "Space", pageup: "PageUp", pagedown: "PageDown",
  home: "Home", end: "End", tab: "Tab", insert: "Insert",
};
const KEY_LABEL = {
  arrowup: "Up", arrowdown: "Down", arrowleft: "Left", arrowright: "Right", pageup: "PageUp",
  pagedown: "PageDown", escape: "Esc", delete: "Del", enter: "Enter", backspace: "Backspace",
  " ": "Space", home: "Home", end: "End", insert: "Ins", tab: "Tab",
};

export function normalizeKey(key) {
  if (typeof key !== "string" || !key) return "";
  if (Array.from(key).length === 1) return key.toLowerCase();
  const low = key.toLowerCase();
  return KEY_ALIASES[low] || low;
}

export function parseCombo(combo) {
  const parts = String(combo).split("+");
  const key = normalizeKey(parts.pop());
  const mods = { ctrl: false, meta: false, alt: false, shift: false };
  let modWord = false;
  for (const raw of parts) {
    const word = MOD_ALIASES[raw.trim().toLowerCase()];
    if (!word) throw new Error(`unknown modifier "${raw}" in "${combo}"`);
    if (word === "mod") modWord = true; else mods[word] = true;
  }
  return { key, mods, mod: modWord };
}

// Combos are compared as one canonical string, e.g. "ctrl+alt+arrowdown"; that keeps matching cheap and
// makes collisions visible in the test.
function canonical({ key, mods }) {
  return [mods.alt ? "alt" : "", mods.ctrl ? "ctrl" : "", mods.meta ? "meta" : "", mods.shift ? "shift" : "", key]
    .filter(Boolean).join("+");
}

export function expandCombo(combo, isMac) {
  const { key, mods, mod } = parseCombo(combo);
  if (!mod) return { key, mods };
  return { key, mods: isMac ? { ...mods, meta: true } : { ...mods, ctrl: true } };
}

export function comboStrings(entry, isMac) {
  const raw = isMac && entry.mac ? entry.mac : entry.keys;
  return (Array.isArray(raw) ? raw : [raw]).filter(Boolean).map((c) => canonical(expandCombo(c, isMac)));
}

export function comboFromEvent(ev, { isMac = false } = {}) {
  const key = normalizeKey(ev.key);
  if (!key || ev.key === "Unidentified" || ev.key === "Dead") return null;
  return canonical({ key, mods: { ctrl: !!ev.ctrlKey, meta: !!ev.metaKey, alt: !!ev.altKey, shift: !!ev.shiftKey } });
}

// A binding is a "character key shortcut" when it needs no modifier and its key is a printable character.
// Those must not fire unless the grid has focus, or typing a digit in a text field would jump layers.
export function isCharacterBinding(entry) {
  const set = new Set([...comboStrings(entry, false), ...comboStrings(entry, true)]);
  for (const combo of set) {
    const bits = combo.split("+");
    const key = bits.pop();
    if (!bits.length && Array.from(key).length === 1) return true;
  }
  return false;
}

export function scopesFor(scope) {
  const i = SCOPES.indexOf(scope);
  return i < 0 ? [SCOPES[0]] : SCOPES.slice(0, i + 1);
}

// `ev` may be a real KeyboardEvent or a plain {key, ctrlKey, ...} object (that is what the test passes).
export function resolve(registry, ev, { scope = "editor", isMac = false } = {}) {
  const combo = comboFromEvent(ev, { isMac });
  if (!combo) return null;
  for (const want of scopesFor(scope)) {
    for (const entry of registry) {
      if (entry.when !== want || typeof entry.run !== "function") continue;
      if (comboStrings(entry, isMac).includes(combo)) return entry;
    }
  }
  return null;
}

// ---------------------------------------------------------------------------------------------------------------
// formatting for tooltips, the sheet, the palette and aria-keyshortcuts
export function formatCombo(combo, { isMac = false } = {}) {
  const { key, mods } = expandCombo(combo, isMac);
  const label = KEY_LABEL[key] || (key.length === 1 ? key.toUpperCase() : key);
  const order = isMac ? ["meta", "ctrl", "alt", "shift"] : ["ctrl", "meta", "alt", "shift"];
  const words = order.filter((m) => mods[m]).map((m) => (isMac ? MAC_SYMBOL[m] : PC_WORD[m]));
  return isMac ? words.join("") + label : [...words, label].join("+");
}

export function formatKeys(entry, { isMac = false } = {}) {
  const raw = isMac && entry.mac ? entry.mac : entry.keys;
  return (Array.isArray(raw) ? raw : [raw]).filter(Boolean).map((c) => formatCombo(c, { isMac })).join(" / ");
}

export function ariaKeyshortcuts(entry, { isMac = false } = {}) {
  const raw = isMac && entry.mac ? entry.mac : entry.keys;
  return (Array.isArray(raw) ? raw : [raw]).filter(Boolean).map((combo) => {
    const { key, mods } = expandCombo(combo, isMac);
    const ariaKey = key.length === 1 ? key.toUpperCase() : (ARIA_KEY[key] || key);
    return [...["ctrl", "meta", "alt", "shift"].filter((m) => mods[m]).map((m) => ARIA_WORD[m]), ariaKey].join("+");
  }).join(" ");
}

// Keys the browser owns and never gives back. Binding any of them means the app loses a tab, a reload or the
// address bar, so the test asserts the registry stays clear of this list. `Mod` expands to both platforms.
export const RESERVED = [
  { combo: "Mod+W", why: "close tab" }, { combo: "Mod+T", why: "new tab" }, { combo: "Mod+N", why: "new window" },
  { combo: "Mod+Shift+N", why: "new incognito window" }, { combo: "Mod+Shift+T", why: "reopen tab" },
  { combo: "Mod+Q", why: "quit (macOS)" }, { combo: "Mod+R", why: "reload" }, { combo: "Mod+Shift+R", why: "hard reload" },
  { combo: "Mod+P", why: "print" }, { combo: "Mod+L", why: "address bar" }, { combo: "Mod+U", why: "view source" },
  { combo: "Mod+B", why: "bookmarks bar" }, { combo: "Mod+Shift+B", why: "bookmarks manager" },
  { combo: "Ctrl+Tab", why: "next tab" }, { combo: "Ctrl+Shift+Tab", why: "previous tab" },
  { combo: "Alt+ArrowLeft", why: "history back" }, { combo: "Alt+ArrowRight", why: "history forward" },
  { combo: "Mod+Alt+ArrowLeft", why: "history back (macOS)" }, { combo: "Mod+Alt+ArrowRight", why: "history forward (macOS)" },
  { combo: "F5", why: "reload" }, { combo: "F11", why: "fullscreen" }, { combo: "F12", why: "devtools" },
  { combo: "Mod+Shift+I", why: "devtools" }, { combo: "Mod+Shift+J", why: "devtools console" },
  { combo: "Mod+Shift+C", why: "devtools inspector" },
];

export function reservedCombos() {
  const set = new Map();
  for (const { combo, why } of RESERVED) for (const isMac of [false, true]) {
    for (const c of (Array.isArray(combo) ? combo : [combo])) set.set(canonical(expandCombo(c, isMac)), why);
  }
  return set;
}

// ---------------------------------------------------------------------------------------------------------------
// the registry: {id, keys, mac, when, group, run, label}. `run(ctx, ev)` receives the pane's context object,
// which is where the store, the DOM and the status line live; the registry itself stays declarative.
// [rowDelta, colDelta]: the store moves through the matrix, so down is +1 row and right is +1 column.
const ARROWS = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] };

function layerEntry(index) {
  const key = index === 9 ? "0" : String(index + 1);
  return {
    id: `layer.${index}`, label: `Layer ${index}`, keys: [key], when: "grid", group: "Layers",
    run: (ctx) => ctx.setLayer(index),
  };
}

export const REGISTRY = [
  // global: highest priority, works wherever the keymap pane is on screen
  { id: "palette.open", label: "Command palette", keys: ["Mod+K", "Mod+Shift+P"], when: "global", group: "Navigation", run: (ctx) => ctx.openPalette() },
  { id: "help.open", label: "Keyboard shortcuts", keys: ["Mod+/"], when: "global", group: "Navigation", run: (ctx) => ctx.openHelp() },
  { id: "app.escape", label: "Deselect / close one level", keys: ["Escape"], when: "global", group: "Navigation", run: (ctx) => ctx.escapeOne() },
  { id: "file.save", label: "Save keymap snapshot", keys: ["Mod+S"], when: "global", group: "File", run: (ctx) => ctx.save() },
  { id: "file.open", label: "Open keymap snapshot", keys: ["Mod+O"], when: "global", group: "File", run: (ctx) => ctx.open() },

  // editor: the keymap pane, grid focused or not
  { id: "edit.undo", label: "Undo", keys: ["Mod+Z"], when: "editor", group: "Edit", run: (ctx) => ctx.undo() },
  { id: "edit.redo", label: "Redo", keys: ["Mod+Shift+Z", "Mod+Y"], when: "editor", group: "Edit", run: (ctx) => ctx.redo() },
  { id: "edit.cut", label: "Cut selection", keys: ["Mod+X"], when: "editor", group: "Edit", run: (ctx) => ctx.cut() },
  { id: "edit.copy", label: "Copy selection", keys: ["Mod+C"], when: "editor", group: "Edit", run: (ctx) => ctx.copy() },
  { id: "edit.paste", label: "Paste at selection", keys: ["Mod+V"], when: "editor", group: "Edit", run: (ctx) => ctx.paste() },
  { id: "edit.duplicate", label: "Duplicate value", keys: ["Mod+D"], when: "editor", group: "Edit", run: (ctx) => ctx.duplicate() },
  { id: "edit.selectAll", label: "Select layer, then board", keys: ["Mod+A"], when: "editor", group: "Selection", run: (ctx) => ctx.selectAll() },
  { id: "tray.focus", label: "Search keycodes", keys: ["Mod+F"], when: "editor", group: "Navigation", run: (ctx) => ctx.focusSearch() },
  { id: "layer.prev", label: "Previous layer", keys: ["Mod+Alt+ArrowUp", "PageUp"], when: "editor", group: "Layers", run: (ctx) => ctx.setLayer(ctx.layer() - 1) },
  { id: "layer.next", label: "Next layer", keys: ["Mod+Alt+ArrowDown", "PageDown"], when: "editor", group: "Layers", run: (ctx) => ctx.setLayer(ctx.layer() + 1) },
  { id: "kb.push", label: "Push changes to the keyboard", keys: ["Mod+Enter"], when: "editor", group: "Device", run: (ctx) => ctx.push() },
  { id: "kb.revert", label: "Revert to keyboard state", keys: ["Mod+Shift+Backspace"], when: "editor", group: "Device", run: (ctx) => ctx.revert() },
  { id: "device.listen", label: "Listen to the keyboard (matrix tester)", keys: ["Mod+Alt+L"], when: "editor", group: "Device", run: (ctx) => ctx.toggleMatrix() },

  // the tabs beside the grid, in Vial's order. Mod+Alt+digit is free in every browser we target (Mod+digit
  // selects a browser tab, Mod+Alt+digit does nothing), so one keystroke reaches each tab. Ten tabs, ten digits.
  ...[
    ["keymap", 1, "Show the Keymap tab"], ["knobs", 2, "Show the Knobs tab"],
    ["layout", 3, "Show the Layout tab"], ["macros", 4, "Show the Macros tab"],
    ["lighting", 5, "Show the Lighting tab"], ["settings", 6, "Show the Settings tab"],
    ["tap_dance", 7, "Show the Tap Dance tab"], ["combo", 8, "Show the Combos tab"],
    ["key_override", 9, "Show the Key Overrides tab"], ["alt_repeat", 0, "Show the Alt Repeat tab"],
  ].map(([tab, digit, label]) => ({
    id: `tab.${tab}`, label, keys: [`Mod+Alt+${digit}`], when: "editor", group: "Navigation",
    run: (ctx) => ctx.showTab(tab),
  })),
  { id: "tab.save", label: "Save the open tab", keys: ["Mod+Alt+Enter"], when: "editor", group: "Device", run: (ctx) => ctx.saveTab() },
  { id: "tab.reset", label: "Reset the open tab to the keyboard's values", keys: ["Mod+Alt+Backspace"], when: "editor", group: "Edit", run: (ctx) => ctx.resetTab() },
  { id: "settings.defaults", label: "Settings: reset every setting to the firmware defaults", keys: ["Mod+Alt+Shift+R"], when: "editor", group: "Device", run: (ctx) => ctx.settingDefaults() },
  // Macros: the four edits Vial cannot do at all, so they are worth a binding as well as a palette row.
  { id: "macro.addAction", label: "Macro: add an action", keys: ["Mod+Alt+N"], when: "editor", group: "Edit", run: (ctx) => ctx.macroAddAction() },
  { id: "macro.copyAction", label: "Macro: copy the selected action", keys: ["Mod+Alt+C"], when: "editor", group: "Edit", run: (ctx) => ctx.macroCopyAction() },
  { id: "macro.deleteAction", label: "Macro: delete the selected action", keys: ["Mod+Alt+Delete"], when: "editor", group: "Edit", run: (ctx) => ctx.macroDeleteAction() },
  { id: "macro.moveActionUp", label: "Macro: move the selected action up", keys: ["Mod+Alt+Shift+ArrowUp"], when: "editor", group: "Edit", run: (ctx) => ctx.macroMoveAction(-1) },
  { id: "macro.moveActionDown", label: "Macro: move the selected action down", keys: ["Mod+Alt+Shift+ArrowDown"], when: "editor", group: "Edit", run: (ctx) => ctx.macroMoveAction(1) },

  // grid: only while a keycap has focus (accessibility: character keys must not fire elsewhere)
  { id: "grid.apply", label: "Apply keycode to selection", keys: ["Enter"], when: "grid", group: "Selection", run: (ctx) => ctx.applyPending() },
  { id: "grid.clear", label: "Clear selected keys", keys: ["Delete", "Backspace"], when: "grid", group: "Selection", run: (ctx) => ctx.clearSelection() },
  ...[...Object.keys(ARROWS)].map((key) => ({
    id: `grid.move${key.slice(5)}`, label: `Move selection ${key.slice(5).toLowerCase()}`,
    keys: [key], when: "grid", group: "Selection", run: (ctx) => ctx.move(ARROWS[key][0], ARROWS[key][1], false),
  })),
  ...[...Object.keys(ARROWS)].map((key) => ({
    id: `grid.extend${key.slice(5)}`, label: `Extend selection ${key.slice(5).toLowerCase()}`,
    keys: [`Shift+${key}`], when: "grid", group: "Selection", run: (ctx) => ctx.move(ARROWS[key][0], ARROWS[key][1], true),
  })),
  ...[0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map(layerEntry),
];

export function byId(id) { return REGISTRY.find((e) => e.id === id) || null; }
