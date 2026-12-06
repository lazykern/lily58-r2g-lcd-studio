// Contract test for the keymap pane's browser half. No browser, no jsdom: everything asserted here is a pure
// function, which is why shortcuts.js / grid.js's layout / search.js / mock.js keep their rendering separate.
//   node tests/kb_contract.mjs          exits non-zero on the first failing assertion group

import { mockState, createMockApi, MOCK_CATALOG, QK_BOOT } from "../studio/web/kb/mock.js";
import { createApi, validateState } from "../studio/web/kb/api.js";
import {
  REGISTRY, SCOPES, RESERVED, ariaKeyshortcuts, comboStrings, isCharacterBinding, reservedCombos, resolve, formatKeys, scopesFor,
} from "../studio/web/kb/shortcuts.js";
import { layoutCells, layoutChoices, findOverlaps, cellQuad } from "../studio/web/kb/grid.js";
import { rankEntries, rankKeycodes } from "../studio/web/kb/search.js";
import { trayModel } from "../studio/web/kb/tray.js";
import { layerView } from "../studio/web/kb/layers.js";
import { buildCommands, filterCommands, groupCommands } from "../studio/web/kb/palette.js";
import { buildHelpSheet } from "../studio/web/kb/help.js";
import { KC_NO, KC_TRNS, createStore, cellKey } from "../studio/web/kb/store.js";

let failures = 0, checks = 0;
function ok(cond, msg) {
  checks++;
  if (cond) { console.log(`OK   ${msg}`); return; }
  failures++;
  console.log(`FAIL ${msg}`);
}
const eq = (actual, expected, msg) => {
  const same = JSON.stringify(actual) === JSON.stringify(expected);
  ok(same, `${msg}${same ? "" : ` (got ${JSON.stringify(actual)}, wanted ${JSON.stringify(expected)})`}`);
};
const key = (k, mods = {}) => ({ key: k, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...mods });

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# registry shape");
for (const entry of REGISTRY) {
  ok(typeof entry.id === "string" && entry.id.length > 0, `entry has an id (${entry.id ?? "?"})`);
  ok(typeof entry.label === "string" && entry.label.length > 2, `${entry.id}: has a label`);
  ok(typeof entry.group === "string" && entry.group.length > 0, `${entry.id}: has a group`);
  ok(SCOPES.includes(entry.when), `${entry.id}: scope "${entry.when}" is one of ${SCOPES.join("/")}`);
  ok(typeof entry.run === "function", `${entry.id}: has a run`);
  const combos = Array.isArray(entry.keys) ? entry.keys : [];
  ok(combos.length > 0 && combos.every((c) => typeof c === "string" && c.length > 0), `${entry.id}: has at least one key combo`);
  ok(ariaKeyshortcuts(entry, { isMac: false }).length > 0, `${entry.id}: produces aria-keyshortcuts`);
}
eq(new Set(REGISTRY.map((e) => e.id)).size, REGISTRY.length, "entry ids are unique");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# reserved keys and duplicates");
const reserved = reservedCombos();
ok(reserved.size >= RESERVED.length, `reserved set covers every platform variant (${reserved.size} combos)`);
for (const entry of REGISTRY) {
  for (const isMac of [false, true]) {
    const clashes = comboStrings(entry, isMac).filter((c) => reserved.has(c));
    ok(clashes.length === 0, `${entry.id}: no browser-reserved combo${clashes.length ? ` (${clashes.join(", ")} = ${reserved.get(clashes[0])})` : ""} on ${isMac ? "macOS" : "Windows/Linux"}`);
  }
}
// A binding without a `mac` override expands to the same combo on both platforms, so the collision check
// runs over the union of the two platform views rather than each view separately.
const withinScope = new Map();
for (const entry of REGISTRY) {
  const combos = new Set([...comboStrings(entry, false), ...comboStrings(entry, true)]);
  for (const combo of combos) {
    const id = `${entry.when}|${combo}`;
    const prev = withinScope.get(id);
    ok(!prev, `${entry.when}: "${combo}" is bound once${prev ? ` (also ${prev})` : ""}`);
    if (!prev) withinScope.set(id, entry.id);
  }
}
// WCAG 2.1.4: a bare character key must not be a global shortcut, or typing "1" in a field jumps layers.
for (const entry of REGISTRY) {
  if (isCharacterBinding(entry)) ok(entry.when === "grid", `${entry.id}: single-character binding is grid-scoped`);
}
for (const [entry, expected] of [
  ["layer.prev", "Mod+Alt+ArrowUp"], ["layer.next", "Mod+Alt+ArrowDown"], ["kb.push", "Mod+Enter"],
  ["palette.open", "Mod+K"], ["help.open", "Mod+/"], ["edit.undo", "Mod+Z"], ["edit.redo", "Mod+Shift+Z"],
  ["edit.copy", "Mod+C"], ["edit.cut", "Mod+X"], ["edit.paste", "Mod+V"], ["edit.duplicate", "Mod+D"],
  ["edit.selectAll", "Mod+A"], ["tray.focus", "Mod+F"], ["file.save", "Mod+S"], ["file.open", "Mod+O"],
  ["grid.apply", "Enter"], ["grid.clear", "Delete"], ["app.escape", "Escape"],
]) {
  const found = REGISTRY.find((e) => e.id === entry);
  ok(!!found && found.keys.includes(expected), `documented binding present: ${entry} = ${expected}`);
}
ok(REGISTRY.filter((e) => e.when === "grid" && /^Shift\+Arrow/.test(e.keys[0])).length === 4, "Shift+arrows are bound");
ok(REGISTRY.filter((e) => e.when === "grid" && /^[0-9]$/.test(e.keys[0])).length === 10, "digits 0-9 select layers directly");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# scope resolution");
eq(scopesFor("global"), ["global"], "a global event only sees global bindings");
eq(scopesFor("editor"), ["global", "editor"], "an editor event sees global and editor bindings");
eq(scopesFor("grid"), ["global", "editor", "grid"], "a grid event sees all three scopes");

const synthetic = [
  { id: "s.global", label: "Global thing", group: "Test", when: "global", keys: ["Mod+K"], run: () => "global" },
  { id: "s.editor", label: "Editor thing", group: "Test", when: "editor", keys: ["Mod+K"], run: () => "editor" },
  { id: "s.grid", label: "Grid thing", group: "Test", when: "grid", keys: ["Mod+K"], run: () => "grid" },
  { id: "s.gridonly", label: "Grid only thing", group: "Test", when: "grid", keys: ["x"], run: () => "gridonly" },
];
eq(resolve(synthetic, key("k", { ctrlKey: true }), { scope: "grid" })?.run(), "global", "with all scopes active, global wins first match");
eq(resolve(synthetic, key("k", { ctrlKey: true }), { scope: "editor" })?.run(), "global", "editor scope still reaches global");
eq(resolve(synthetic, key("k", { metaKey: true }), { scope: "grid", isMac: true })?.run(), "global", "Mod expands to Meta on macOS and still matches");
eq(resolve(synthetic, key("k", { ctrlKey: true }), { scope: "grid", isMac: true }), null, "Ctrl+K is not Cmd+K on macOS");
eq(resolve(synthetic, key("x"), { scope: "editor" }), null, "a grid-only binding does not fire in the editor");
eq(resolve(synthetic, key("x"), { scope: "grid" })?.run(), "gridonly", "a grid-only binding fires in the grid");
eq(resolve(synthetic, key("k", { ctrlKey: true, shiftKey: true }), { scope: "grid" }), null, "extra modifiers do not match");

eq(resolve(REGISTRY, key("z", { ctrlKey: true }), { scope: "editor" })?.id, "edit.undo", "Ctrl+Z resolves to undo");
eq(resolve(REGISTRY, key("Z", { ctrlKey: true, shiftKey: true }), { scope: "editor" })?.id, "edit.redo", "Ctrl+Shift+Z resolves to redo");
eq(resolve(REGISTRY, key("z", { metaKey: true }), { scope: "editor", isMac: true })?.id, "edit.undo", "Cmd+Z resolves to undo on macOS");
eq(resolve(REGISTRY, key("1"), { scope: "editor" }), null, "digits do nothing while the grid is not focused");
eq(resolve(REGISTRY, key("1"), { scope: "grid" })?.id, "layer.0", "digit 1 selects layer 0 when the grid has focus");
eq(resolve(REGISTRY, key("0"), { scope: "grid" })?.id, "layer.9", "digit 0 selects layer 9");
eq(resolve(REGISTRY, key("PageDown"), { scope: "editor" })?.id, "layer.next", "PageDown goes to the next layer");
eq(resolve(REGISTRY, key("ArrowLeft", { shiftKey: true }), { scope: "grid" })?.id, "grid.extendLeft", "Shift+Left extends");
eq(resolve(REGISTRY, key("ArrowLeft"), { scope: "grid" })?.id, "grid.moveLeft", "Left moves");
eq(resolve(REGISTRY, key("Escape"), { scope: "grid" })?.id, "app.escape", "Escape is one global level, whatever the scope");
eq(resolve(REGISTRY, key("w", { ctrlKey: true }), { scope: "grid" }), null, "browser-reserved keys are not bound in practice");
eq(formatKeys(REGISTRY.find((e) => e.id === "edit.redo"), { isMac: false }), "Ctrl+Shift+Z / Ctrl+Y", "formatKeys renders both redo combos");
eq(formatKeys(REGISTRY.find((e) => e.id === "edit.undo"), { isMac: true }), "\u2318Z", "formatKeys uses macOS symbols");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# mock state against CONTRACTS.md");
const state = mockState();
eq(validateState(state), [], "mock state passes validateState");
eq([state.layers, state.rows, state.cols, state.encoders], [4, 10, 6, 2], "mock is 4 layers x 10 rows x 6 cols with 2 knobs");
ok(state.keymap.every((l) => l.length === state.rows && l.every((r) => r.length === state.cols)), "keymap[layer][row][col] dimensions match");
ok(state.keymap.every((l) => l.every((r) => r.every((kc) => Number.isInteger(kc) && kc >= 0 && kc <= 0xffff))), "every keycode is a u16");
const problems = validateState({ ...state, layers: "four" });
ok(problems.length > 0, "validateState rejects a broken shape (so a rogue server cannot silently break the UI)");
ok(validateState({ ...state, keymap: state.keymap.slice(0, 2) }).length > 0, "validateState catches a keymap that disagrees with layers");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# grid layout");
const cells = layoutCells(state.geometry);
const positions = new Set(cells.map((c) => `${c.row}:${c.col}`));
eq(cells.length, positions.size, "one cell per matrix position");
const matrixKeys = state.geometry.keys.filter((k) => k.encoder == null || (k.row != null && k.col != null));
eq(cells.length, matrixKeys.length, "one cell per geometry key that has a matrix position");
eq(state.geometry.keys.length - matrixKeys.length, state.geometry.encoders.length,
   "every knob is excluded from the grid and still listed in encoders");
const overlaps = findOverlaps(cells);
eq(overlaps.length, 0, `no cells overlap${overlaps.length ? ` (${overlaps.slice(0, 2).map(([a, b]) => `${a.row},${a.col} vs ${b.row},${b.col}`).join("; ")})` : ""}`);
ok(cells.every((c) => Number.isFinite(c.x) && Number.isFinite(c.y) && c.w > 0 && c.h > 0), "every cell has a usable rectangle");
// A rotated key's bounding box is slightly larger than its rectangle, so allow the rotation overhang.
ok(cells.every((c) => c.x >= 0 && c.y >= 0 && c.x + c.w <= state.geometry.width + 0.25 && c.y + c.h <= state.geometry.height + 0.25), "cells stay inside the reported geometry");
const rotated = cells.filter((c) => c.rot !== 0);
ok(rotated.length >= 4, `geometry exercises rotation (${rotated.length} rotated keys)`);
const quad = cellQuad(rotated[0]);
const plain = cellQuad({ ...rotated[0], rot: 0, rx: 0, ry: 0 });
ok(quad.some((p, i) => Math.abs(p.x - plain[i].x) > 1e-6 || Math.abs(p.y - plain[i].y) > 1e-6), "cellQuad honours rot/rx/ry");
eq(cellQuad({ x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0 }).map((p) => [p.x, p.y]), [[0, 0], [1, 0], [1, 1], [0, 1]], "an unrotated cell is its own rectangle");
const turned = cellQuad({ x: 0, y: 0, w: 1, h: 1, rot: 90, rx: 0, ry: 0 });
ok(Math.abs(turned[1].x - 0) < 1e-9 && Math.abs(turned[1].y - 1) < 1e-9, "a 90 degree rotation about (0,0) maps (1,0) to (0,1)");
eq(layoutCells({ keys: [{ row: 0, col: 0, x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0 }] }).length, 1, "layoutCells tolerates a minimal key");
eq(layoutCells({ keys: [] }).length, 0, "layoutCells tolerates empty geometry");

// A cell that is only a decal until its layout option is on: the shape the real Lily58's encoder
// placeholders have. The decal is not a key, so the grid must not draw one, and choosing the option
// must put the real key where the definition says (plus the option's shift).
const gated = {
  rows: 1, cols: 2, width: 8, height: 1,
  options: [{ index: 0, type: "bool", title: "Encoder", choices: null, bits: 1, shifts: [[0, 0], [5, -1]] }],
  keys: [
    {
      row: 0, col: 0, encoder: null, direction: null, layout: [0, 0], decal: true, labels: [], alt: [[0, 1]],
      variants: [{ x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: [0, 0], decal: true },
        { x: 5, y: 1, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: [0, 1], decal: false }],
      x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0,
    },
    { row: 0, col: 1, encoder: null, direction: null, layout: null, decal: false, labels: [], alt: [],
      variants: [{ x: 2, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: null, decal: false }],
      x: 2, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0 },
  ],
};
eq(layoutCells(gated, { options: [0] }).map((c) => `${c.row}:${c.col}`), ["0:1"],
   "a decal-only cell is not a keycap, so it is not in the grid");
eq(layoutCells(gated, { options: [1] }).map((c) => `${c.row}:${c.col}`), ["0:0", "0:1"],
   "turning the option on puts the real key back in the grid");
const atOne = layoutCells(gated, { options: [1] })[0];
eq([atOne.x, atOne.y], [10, 0], "the chosen variant is drawn at its rectangle plus the option's shift");
eq(layoutCells(gated).map((c) => `${c.row}:${c.col}`), ["0:1"],
   "with no choices in hand the default (choice 0) is drawn, so a caller that ignores options still gets a board");
eq(layoutCells(gated, { options: [3] }).map((c) => `${c.row}:${c.col}`), ["0:1"],
   "a choice the definition does not have falls back to what is drawn, rather than throwing");
eq(layoutChoices({ layout_options: 0, geometry: gated }), [0], "layout_options 0 unpacks to every option at choice 0");
eq(layoutChoices({ layout_options: 1, geometry: gated }), [1], "and 1 turns the single boolean option on");
eq(layoutChoices({ layout_options: 0, geometry: { keys: [] } }), [], "a keyboard with no options unpacks to nothing");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# catalogue, tray ranking and layers");
const flat = MOCK_CATALOG.groups.flatMap((g) => g.entries);
ok(flat.length > 80, `mock catalogue is big enough to be worth searching (${flat.length} entries)`);
ok(MOCK_CATALOG.groups.every((g) => g.id && g.title && Array.isArray(g.entries)), "every catalogue group has id/title/entries");
ok(flat.every((e) => e.id && "label" in e && typeof e.code === "number" && "hidden" in e), "every catalogue entry has id/label/code/hidden");
eq(rankKeycodes(MOCK_CATALOG, "kc_ent")[0]?.id, "KC_ENT", "an exact id search lands first");
ok(rankKeycodes(MOCK_CATALOG, "ent").slice(0, 3).some((e) => e.id === "KC_ENT"), "prefix search puts KC_ENT near the top");
ok(rankKeycodes(MOCK_CATALOG, "transp").some((e) => e.id === "KC_TRNS"), "search reaches descriptions, not just ids");
eq(rankKeycodes(MOCK_CATALOG, "zzzz").length, 0, "a query with no match returns nothing");
const pinned = rankEntries(flat, "", { pins: ["KC_DEL"] })[0];
eq(pinned.entry.id, "KC_DEL", "pins come first when there is no query");
eq(rankEntries(flat, "", { recents: ["KC_ESC"] })[0].entry.id, "KC_ESC", "recents come first when there is no query");
const noPinsModels = trayModel(MOCK_CATALOG, { group: "layers" });
const pinnedModels = trayModel(MOCK_CATALOG, { group: "layers", pins: ["MO(2)"] });
eq(pinnedModels.sections[0].entries[0].id, "MO(2)", "a pinned keycode leads its category");
eq(noPinsModels.sections[0].entries.length, MOCK_CATALOG.groups.find((g) => g.id === "layers").entries.length, "a category lists all of its entries");
eq(trayModel(MOCK_CATALOG, { query: "kc_a" }).sections[0].entries[0].id, "KC_A", "searching spans every category");

const moves = createStore(state, { api: null });
moves.select(0, 0, 0, "replace");
eq(moves.move(0, 1), { layer: 0, row: 0, col: 1 }, "right is +1 column");
eq(moves.move(1, 0), { layer: 0, row: 1, col: 1 }, "down is +1 row");
eq(moves.move(0, -1, true).col, 0, "shift+left extends back towards the anchor");
ok(moves.selection.length >= 2, "extending grows the selection");

const store = createStore(state, { api: null });
const view = layerView(store);
eq(view.length, 4, "one layer tab per layer");
ok(view.every((v) => Number.isInteger(v.assigned) && Number.isInteger(v.total) && v.total > 0), "layer tabs report counts from the document");
ok(view[0].assigned > view[1].assigned, "the base layer has more keys defined than a transit-heavy layer");
ok(view[0].current === true && view[1].current === false, "exactly the current layer is marked current");
eq(layerView(store, { 0: "Base" })[0].label, "Base", "host-side layer names override the default label");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# palette and help are generated from the registry");
const commands = buildCommands(REGISTRY);
eq(commands.length, REGISTRY.filter((e) => typeof e.run === "function").length, "every runnable registry entry is a palette command");
ok(commands.every((c) => REGISTRY.some((e) => e.id === c.id)), "palette ids come from the registry");
const sheet = buildHelpSheet(REGISTRY);
eq(sheet.flatMap((s) => s.items).length, commands.length, "help sheet rows match palette commands");
ok(groupCommands(commands).every((g) => g.items.every((i) => i.group === g.group)), "commands group by their registry group");
ok(sheet.every((s) => s.items.every((i) => i.keys.length > 0)), "every help row shows its keys");

// Change the registry and watch both lists change: this is the anti-drift assertion.
const probe = { id: "test.probe", label: "Probe command", keys: ["Mod+Shift+U"], when: "global", group: "Test", run: () => {} };
REGISTRY.push(probe);
try {
  ok(buildCommands(REGISTRY).some((c) => c.id === "test.probe"), "a new registry entry appears in the palette");
  ok(buildHelpSheet(REGISTRY).flatMap((s) => s.items).some((i) => i.id === "test.probe"), "a new registry entry appears in the help sheet");
  ok(filterCommands(buildCommands(REGISTRY), "probe").some((c) => c.id === "test.probe"), "the palette search finds it");
  eq(resolve(REGISTRY, key("u", { ctrlKey: true, shiftKey: true }), { scope: "editor" })?.id, "test.probe", "the new entry is dispatchable");
  REGISTRY[REGISTRY.length - 1].label = "Renamed probe";
  ok(buildHelpSheet(REGISTRY).flatMap((s) => s.items).some((i) => i.label === "Renamed probe"), "a renamed entry renames in the sheet");
} finally {
  REGISTRY.pop();
}
ok(!buildCommands(REGISTRY).some((c) => c.id === "test.probe"), "removing it removes it from the palette");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# store: selection, journal, batched push");
const scoped = createStore(mockState(), { api: createMockApi() });
eq(scoped.cellState(0, 1, 0), "clean", "a fresh cell is clean");
scoped.select(0, 1, 0);
eq(scoped.selection.length, 1, "click selects one cell");
scoped.select(0, 1, 3, "range");
eq(scoped.selection.length, 4, "shift-click selects a range");
scoped.select(0, 1, 0, "replace");
scoped.select(0, 1, 1, "toggle");
eq(scoped.selection.length, 2, "ctrl-click toggles one more cell");
eq(scoped.selectAll(), "layer", "Ctrl+A selects the layer first");
eq(scoped.selectAll(), "board", "Ctrl+A again selects the board");
scoped.clearSelection();
eq(scoped.selection.length, 0, "Escape clears the selection");

scoped.select(0, 1, 0, "replace");
scoped.applyKeycode(MOCK_CATALOG.groups[0].entries[0].code);
eq(scoped.cellState(0, 1, 0), "dirty", "assigning marks the cell dirty");
eq(scoped.changes().length, 1, "one dirty cell");
scoped.undo();
eq(scoped.keycode(0, 1, 0), state.keymap[0][1][0], "undo restores the document");
scoped.redo();
eq(scoped.cellState(0, 1, 0), "dirty", "redo brings the edit back, still dirty");
const pushed = await scoped.push();
eq(pushed.applied, 1, "push sends one change");
eq(scoped.cellState(0, 1, 0), "clean", "after a successful push the cell is clean");
eq(scoped.changes().length, 0, "nothing left to push");

scoped.select(0, 2, 0, "replace");
scoped.applyKeycode(QK_BOOT);
const rejected = await scoped.push();
eq(rejected.rejected.length, 1, "the keyboard refuses a bootloader keycode in a batch");
eq(scoped.cellState(0, 2, 0), "rejected", "the refused cell says so instead of pretending");
ok((scoped.rejectionReason(0, 2, 0) || "").length > 0, "the rejection carries a reason");

const calls = [];
const countingApi = {
  mode: "mock",
  async pushKeymap(changes) { calls.push(changes.length); return { ok: true, applied: changes.length, rejected: [] }; },
};
const batched = createStore(mockState(), { api: countingApi });
batched.setKeycodes(Array.from({ length: 12 }, (_, i) => ({ layer: 0, row: 1, col: i % 6, keycode: 0x04 + i })));
await batched.push();
eq(calls.length, 1, "a 12-cell edit costs one request, not twelve");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# keycode semantics");
const sem = createStore(mockState(), { api: null });
eq(sem.resolve(0, 4, 2).code, 0xe0, "a real keycode resolves to itself");
const trns = sem.resolve(1, 1, 0);
eq([trns.transparent, trns.layer], [true, 0], "KC_TRNS resolves down to the layer that defines it");
eq(sem.resolve(3, 1, 0).code, state.keymap[0][1][0], "layers 2 and 3 fall through to the base layer");
ok(sem.hasKey(4, 2), "a thumb position exists");
ok(!sem.hasKey(4, 1), "the gap in the mock matrix is known to be empty, so arrows step over it");
sem.setLayer(99);
eq(sem.layer, 3, "setLayer clamps to the last layer");
eq(KC_NO, 0x0000, "KC_NO is exported for callers");
eq(KC_TRNS, 0x0001, "KC_TRNS is exported for callers");
eq(cellKey(2, 3, 4), "2:3:4", "cell keys are stable strings");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# api: connect, and what happens when there is nothing to talk to");
// A fetch stub keyed on path: `routes[path]` is (status, body), so each case below reads as the server's answer.
const stub = (routes, calls = []) => async (url, opts = {}) => {
  const path = url.replace(/^https?:\/\/[^/]+/, "");
  calls.push(`${opts.method || "GET"} ${path}`);
  const answer = routes[path];
  if (answer === undefined) throw new Error(`no stub for ${path}`);
  const [status, body] = typeof answer === "function" ? answer(opts) : answer;
  return { ok: status >= 200 && status < 300, status, statusText: "", json: async () => body };
};

const live = mockState();
const connectCalls = [];
const connecting = createApi({ fetchImpl: stub({
  "/api/kb/state": [409, { ok: false, error: "no keyboard session: POST /api/kb/connect first" }],
  "/api/kb/connect": [200, { ok: true, reused: false, state: live }],
}, connectCalls) });
const fromDevice = await connecting.loadState();
eq(connecting.mode, "live", "a 409 from /api/kb/state is followed by a connect, not by the mock");
eq(connectCalls, ["GET /api/kb/state", "POST /api/kb/connect"],
   "and the connect is the request that makes it live");
eq(fromDevice.keymap[0][0], live.keymap[0][0], "the snapshot is the keyboard's own keymap");
eq(connecting.connectError, null, "a successful connect leaves no error behind");

const nothing = createApi({ fetchImpl: stub({
  "/api/kb/state": [409, { ok: false, error: "no keyboard session: POST /api/kb/connect first" }],
  "/api/kb/connect": [409, { ok: false, error: "the keyboard is not on USB" }],
  "/api/kb/preview": [404, { ok: false, error: "no keyboard definition to preview" }],
}) });
const fallback = await nothing.loadState();
eq(nothing.mode, "mock", "no session, no keyboard and no definition ends at the mock, which says so");
eq(nothing.connectError, "the keyboard is not on USB", "and the reason the keyboard did not answer is kept");
ok(Array.isArray(fallback.keymap) && fallback.keymap.length > 0, "the mock still draws something");

const previewing = createApi({ fetchImpl: stub({
  "/api/kb/state": [409, { ok: false, error: "no keyboard session" }],
  "/api/kb/connect": [409, { ok: false, error: "the keyboard is not on USB" }],
  "/api/kb/preview": [200, { state: { ...mockState(), preview: true, keymapFrom: "keymap.c" }, catalog: MOCK_CATALOG, source: "x/vial.json" }],
}) });
const board = await previewing.loadState();
eq(previewing.mode, "preview", "with a definition but no keyboard the preview wins over the mock");
eq(board.keymapFrom, "keymap.c", "and the preview says where its keycodes came from");
ok(previewing.catalog === MOCK_CATALOG, "the preview hands the tray the real catalogue");

const broken = createApi({ fetchImpl: async () => { throw new Error("network down"); } });
await broken.loadState();
eq(broken.mode, "mock", "a fetch that throws does not take the pane down with it");
ok(/network down/.test(broken.connectError || broken.lastError || ""), "the failure is reported once, as a sentence");

// ---------------------------------------------------------------------------------------------------------------
console.log(`\n${failures ? `${failures} of ${checks} checks FAILED` : `all ${checks} checks passed`}`);
process.exit(failures ? 1 : 0);
