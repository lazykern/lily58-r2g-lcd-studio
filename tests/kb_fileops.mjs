// WS8: `.vil` file handling, PNG export and the cheat sheet, without a browser.
//   node tests/kb_fileops.mjs          exits non-zero on the first failing assertion group
//
// What is asserted here is everything that can be wrong in the dark: the download name and blob, the UID
// mismatch handshake (confirm -> retry with allowUidMismatch), the printable layout maths, the painter's calls
// (through a stub 2D context), the two cheat-sheet renderings, and the four flows against a stub fetch. jsdom is
// not involved and neither is a canvas: `pngExport` takes the canvas factory as an argument precisely so a stub
// can stand in for it.

import { MOCK_CATALOG, MOCK_UID, mockState } from "../studio/web/kb/mock.js";
import { codeIndex } from "../studio/web/kb/tray.js";
import { layoutCells } from "../studio/web/kb/grid.js";
import { KC_TRNS } from "../studio/web/kb/store.js";
import {
  DEFAULT_PNG_SCALE, PRINT_SCALES, SHEET_CSV_TYPE, SHEET_HTML_TYPE, VIL_TYPE,
  cheatSheet, cheatSheetCsv, cheatSheetHtml, cheatSheetModel, createFileApi, describeLoad, drawPlan,
  dynamicFromState, fitFont, isUidMismatch, loadBody, loadVilFile, mountFileOps, pngDataUrl, pngExport,
  pngFilename, pngPlan, rejectionRow, resolveCode, saveVilFile, vilDownload, vilFilename,
} from "../studio/web/kb/fileops.js";

let failures = 0, checks = 0;
function ok(cond, msg) {
  checks++;
  if (cond) { console.log(`OK   ${msg}`); return; }
  failures++;
  console.log(`FAIL ${msg}`);
}
function eq(actual, expected, msg) {
  const same = JSON.stringify(actual) === JSON.stringify(expected);
  ok(same, `${msg}${same ? "" : ` (got ${JSON.stringify(actual)}, wanted ${JSON.stringify(expected)})`}`);
}
const throws = (fn, re, msg) => {
  try { fn(); ok(false, `${msg} (it did not throw)`); } catch (err) { ok(re.test(String(err.message)), `${msg} (${err.message})`); }
};

const state = mockState();
const codes = codeIndex(MOCK_CATALOG);
const idOf = (code) => codes.get(code)?.id ?? `0x${Number(code).toString(16).padStart(4, "0")}`;
const labelOf = (code) => codes.get(code)?.label ?? `0x${Number(code).toString(16).padStart(4, "0")}`;
const codeOf = (id) => { for (const [code, entry] of codes) if (entry.id === id) return code; return null; };
const cells = layoutCells(state.geometry);
const LAYER_NAMES = { 0: "Base", 2: "Symbols" };

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# .vil: the download name and the bytes a download would carry");

eq(vilFilename({ name: "lily58-61a370ea.vil", uid: MOCK_UID }), "lily58-61a370ea.vil", "the server's own name is kept");
eq(vilFilename({ uid: MOCK_UID }), "lily58-61a370ea.vil", "no name: a name is derived from the uid Vial would write");
eq(vilFilename({}), "keymap.vil", "no name and no uid still gives a .vil");
eq(vilFilename({ name: "board.json" }), "board.vil", "a .json name becomes a .vil name");
eq(vilFilename({ name: "../../etc/passwd" }), "passwd.vil", "a path in the name is stripped, not downloaded into a directory");
eq(vilFilename({ name: 'a<b>:"c"|d?.vil' }), "a-b-c-d-.vil", "characters a file system refuses are replaced, runs collapsed to one dash");
eq(vilFilename({ name: "  spaced.vil  " }), "spaced.vil", "surrounding whitespace is trimmed");

class StubBlob {
  constructor(parts, options = {}) { this.parts = parts; this.type = options.type; this.size = parts.join("").length; }
  text() { return Promise.resolve(this.parts.join("")); }
}
const saved = vilDownload({ ok: true, vil: '{\n  "version": 1\n}\n', uid: MOCK_UID, name: "lily58-61a370ea.vil" }, { BlobImpl: StubBlob });
eq([saved.ok, saved.name, saved.type], [true, "lily58-61a370ea.vil", VIL_TYPE], "a download carries the name, the type and the text");
ok(saved.blob instanceof StubBlob && saved.blob.parts[0] === '{\n  "version": 1\n}\n', "the blob carries the server's text unchanged, so git sees pretty-printed JSON");
eq(saved.text, '{\n  "version": 1\n}\n', "the text is returned alongside the blob (the CSV/HTML path uses the same shape)");
eq(vilDownload({ ok: true }).ok, false, "a reply with no .vil text is refused rather than downloaded empty");
ok(String(vilDownload({ ok: true }).error).includes(".vil"), "and says what was missing");
eq(vilDownload({ vil: "{}" }, { BlobImpl: null }).blob, null, "with no Blob implementation the text is still returned");

eq(loadBody('\uFEFF{"version":1}'), { vil: '{"version":1}' }, "a byte-order mark is stripped: JSON.parse on the server would refuse it");
eq(loadBody("{}"), { vil: "{}" }, "without the flag the body has no allowUidMismatch key at all");
eq(loadBody("{}", { allowUidMismatch: true }), { vil: "{}", allowUidMismatch: true }, "the retry says allowUidMismatch: true");
throws(() => loadBody("   "), /empty/, "an empty file is refused before a request is made");
throws(() => loadBody(null), /empty/, "and so is no file at all");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the UID guard: a decision, not a dead end");

ok(isUidMismatch(400, { error: "this .vil belongs to another keyboard (uid 61a370ea..., this one is 0000...)" }),
  "the server's 400 sentence is recognised");
ok(isUidMismatch(400, { error: "", detail: { want: 16, got: 32 } }), "structured detail wins over the prose");
ok(isUidMismatch(400, { detail: { uidMismatch: true } }), "an explicit flag is enough");
ok(!isUidMismatch(400, { error: "this .vil is not valid JSON: Expecting value" }), "a broken file is not a UID mismatch");
ok(!isUidMismatch(409, { error: "this .vil belongs to another keyboard" }), "only 400 is the guarded refusal, not 409");
ok(!isUidMismatch(400, null), "a 400 with no payload is not assumed to be a mismatch");
ok(!isUidMismatch(200, { error: "another keyboard" }), "a success is never a mismatch");

const LOADED = { ok: true, uid: "61a370ea6d1e4b8d", layers: 2, rows: 10, cols: 6, encoders: 2, cells: 120, layoutOptions: 1, rejected: [] };
const loaded = describeLoad(LOADED);
eq(loaded.ok, true, "a clean load is ok");
eq(loaded.headline, "Loaded 2 layers of 10 x 6 (120 cells) from the .vil", "the headline says what was loaded");
eq(loaded.lines, ["keyboard uid 61a370ea", "2 knobs", "layout options 0x1"], "and the footnote carries uid, knobs and the option word");
eq(loaded.rejectedRows, [], "nothing rejected");
eq(describeLoad({ ...LOADED, layers: 1, cells: 60 }).headline, "Loaded 1 layer of 10 x 6 (60 cells) from the .vil", "singular reads as singular");
eq(describeLoad({ ...LOADED, cells: undefined }).headline, "Loaded 2 layers of 10 x 6 (120 cells) from the .vil", "cells are derived when the server omits them");

eq(rejectionRow({ layer: 0, row: 1, col: 2, keycode: 4, read: 0, reason: "the keyboard did not keep this value" }).where,
  "layer 1 row 2 column 3", "a matrix cell is named in one-based positions, like the grid");
eq(rejectionRow({ layer: 1, index: 0, direction: 1, keycode: 0xa9 }).where, "layer 2 knob 1 counter-clockwise", "a knob direction names the direction");
eq(rejectionRow({ layer: 0, index: 1, direction: 0 }).where, "layer 1 knob 2 clockwise", "and the other way round");
eq(rejectionRow({ layoutOptions: 3, read: 1 }).where, "layout options", "the option word has its own line");
eq(rejectionRow({ qsid: 7, value: 190, read: 200 }).where, "QMK setting 7", "settings are named by qsid");
eq(rejectionRow({ qsid: 7 }).text, "QMK setting 7: the keyboard did not keep this value", "a missing reason falls back to the server's meaning");
eq(rejectionRow({ layer: 0, row: 0, col: 5, keycode: 4, read: 5 }).text,
  "layer 1 row 1 column 6: the keyboard did not keep this value (wanted 4, kept 5)", "wanted/kept are shown when the server sent them");

const partial = describeLoad({ ...LOADED, ok: false, rejected: [
  { layer: 0, row: 1, col: 2, keycode: 4, read: 0, reason: "the keyboard did not keep this value" },
  { layer: 1, index: 0, direction: 1, keycode: 0xa9 },
  { qsid: 7, value: 190, read: 200 },
] });
eq(partial.ok, false, "anything dropped means the load is not ok");
eq(partial.headline, "Loaded the .vil, but 3 values did not stick", "the headline counts what did not stick");
eq(partial.rejectedRows.length, 3, "one row per rejected value, ready for the table");
eq(describeLoad({ ...LOADED, ok: false, rejected: [{ layer: 0, row: 0, col: 0 }] }).headline,
  "Loaded the .vil, but 1 value did not stick", "singular again");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# PNG: the layout maths (no canvas involved)");

const one = pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [0], total: 4, idOf, layerNames: LAYER_NAMES });
eq(one.keys.length, cells.length, "one key per matrix cell, exactly as the grid lays them out");
eq(one.sheets.length, 1, "one sheet for one layer");
eq(one.sheets[0].title, "Base", "the host-side layer name is used when there is one");
eq(pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [1] }).sheets[0].title, "Layer 2", "and a default name otherwise");
ok(one.keys.every((key) => key.box.w > 0 && key.box.h > 0 && key.font >= 6), "every key has a box and a readable label size");
ok(one.keys.every((key) => key.quad.every((p) => p.x >= 0 && p.x <= one.width && p.y >= 0 && p.y <= one.height)),
  "every corner is inside the canvas, so nothing is clipped off the paper");
eq(one.keys[0].text, idOf(resolveCode(state.keymap, 0, one.keys[0].row, one.keys[0].col).code), "the keycap is labelled with its keycode id");
ok(one.keys.some((key) => key.legend === "!1"), "a printed legend from vial.json travels with the key (vial-gui #396)");
const over = pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [1], idOf });
ok(over.keys.filter((key) => key.transparent).length > 0, "transparent keys in the plan are marked as resolved");
ok(over.keys.filter((key) => key.transparent).every((key) => key.text !== "KC_TRNS"),
  "a transparent key shows what the key below does, not KC_TRNS");
eq(over.keys.filter((key) => key.transparent).map((key) => key.text),
  over.keys.filter((key) => key.transparent).map((key) => idOf(resolveCode(state.keymap, 1, key.row, key.col).code)),
  "and the label is the resolved keycode's id");

const rotated = one.keys.filter((key) => key.rot !== 0);
ok(rotated.length >= 4, `rotation reaches the plan (${rotated.length} rotated keys)`);
ok(rotated.every((key) => Math.abs(key.quad[0].y - key.quad[1].y) > 0.5), "a rotated key's quad is not an axis-aligned rectangle");

const doubled = pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [0], idOf, scale: 3 });
ok(doubled.width > one.width && doubled.height > one.height, "a larger print scale enlarges the canvas");
eq(doubled.unit, one.unit * (3 / DEFAULT_PNG_SCALE), "the key unit scales with it, so the typography keeps its proportions");
eq([one.width, one.scale], [Math.round((state.geometry.width * 46 + 40) * 2), 2], "the width is the board, its padding and the scale");
eq(PRINT_SCALES, [2, 3], "the two printable sizes are the ones offered");

const all = pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [0, 1, 2, 3], idOf });
eq(all.sheets.length, 4, "all layers is four sheets");
eq(all.keys.length, cells.length * 4, "and one set of keys per sheet");
ok(all.height > one.height * 3, "the sheets stack, so the canvas is taller than one sheet plus its headings");
ok(all.sheets.every((sheet, i) => i === 0 || sheet.y > all.sheets[i - 1].y), "each sheet starts below the one above it");
eq(pngPlan({ geometry: state.geometry, keymap: state.keymap, layer: 2 }).sheets[0].layer, 2, "a plain `layer` index is accepted too");
eq(pngPlan({ geometry: state.geometry, keymap: state.keymap, layers: [0], options: [], idOf }).keys.length, cells.length,
  "the layout-option vector defaults to empty, which is what the grid renders today");

const long = fitFont("KC_LSFT", 92, 92);
const short = fitFont("A", 92, 92);
ok(long < short, `a long keycode id gets a smaller face than a single letter (${long} < ${short})`);
ok(fitFont("KC_LSFT_WITH_A_NAME_THAT_NEVER_FITS", 12, 92) >= 6, "and never goes below a legible floor");
eq(fitFont("A", 92, 92), Math.round(92 * 0.3), "the height of the cap caps the face size");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# PNG: the painter, driven through a stub 2D context");

class StubCtx {
  constructor() { this.log = []; this.fillStyle = ""; this.strokeStyle = ""; this.font = ""; this.lineWidth = 0; this.textAlign = ""; this.textBaseline = ""; }
  save() { this.log.push(["save"]); }
  restore() { this.log.push(["restore"]); }
  fillRect(x, y, w, h) { this.log.push(["fillRect", this.fillStyle, x, y, w, h]); }
  beginPath() { this.log.push(["beginPath"]); }
  moveTo(x, y) { this.log.push(["moveTo", x, y]); }
  lineTo(x, y) { this.log.push(["lineTo", x, y]); }
  closePath() { this.log.push(["closePath"]); }
  fill() { this.log.push(["fill", this.fillStyle]); }
  stroke() { this.log.push(["stroke", this.strokeStyle]); }
  fillText(text, x, y) { this.log.push(["fillText", this.font, text, x, y]); }
  count(kind) { return this.log.filter((row) => row[0] === kind).length; }
}

const ctx = new StubCtx();
drawPlan(ctx, one);
eq(ctx.count("fillRect"), 1, "one background rectangle");
eq(ctx.log.find((row) => row[0] === "fillRect")[1], "#ffffff", "white by default, because a printed sheet is not a dark theme");
eq(ctx.count("beginPath"), one.keys.length, "one path per key");
eq(ctx.count("stroke"), one.keys.length, "each key is stroked, so a pale cap still has an edge");
eq(ctx.count("fillText"), one.sheets.length + one.keys.length + one.keys.filter((k) => k.legend).length,
  "the sheet title, every keycode id and every printed legend");
ok(ctx.log.some((row) => row[0] === "fillText" && row[2] === one.keys[0].text), "the keycode id is what is drawn on the keycap");
eq(ctx.count("save"), 1, "the context is saved once and restored once, so the caller keeps its own state");
eq(ctx.count("restore"), 1, "and restored");
ok(ctx.log.filter((row) => row[0] === "fillText" && row[2] === one.sheets[0].title).length === 1, "the layer name is drawn above the sheet");

const dark = new StubCtx();
drawPlan(dark, { ...one, background: false });
eq(dark.log.find((row) => row[0] === "fillRect")[1], "#101216", "the dark variant is what a screenshot needs, and it is opt-in");
const lightOverride = new StubCtx();
drawPlan(lightOverride, { ...one, background: false }, { background: true });
eq(lightOverride.log.find((row) => row[0] === "fillRect")[1], "#ffffff", "the caller can force the background either way");
throws(() => drawPlan(null, one), /2d context/, "painting without a context fails loudly instead of silently exporting a blank sheet");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# PNG: the data URL, the canvas factory and the file name");

function canvasStub(record = []) {
  return (width, height) => {
    const ctx2 = new StubCtx();
    record.push({ width, height });
    return { width, height, getContext: (kind) => { record.push({ kind }); return ctx2; }, toDataURL: (type) => `data:${type};base64,STUB`, ctx: ctx2 };
  };
}
const made = [];
const exported = pngExport({ geometry: state.geometry, keymap: state.keymap, layers: [1], total: 4, idOf, scale: 3 }, { createCanvas: canvasStub(made) });
ok(exported.dataUrl.startsWith("data:image/png"), `pngExport returns a data URL (${String(exported.dataUrl).slice(0, 24)}...)`);
eq([made[0].width, made[0].height], [exported.plan.width, exported.plan.height], "the canvas is created at the plan's size, not at a guess");
eq(exported.name, "keymap-layer-2.png", "the current layer's file is named after the layer");
eq(pngDataUrl({ geometry: state.geometry, keymap: state.keymap, layers: [0], idOf }, { createCanvas: canvasStub() }).startsWith("data:"), true,
  "pngDataUrl is the one-call form");
throws(() => pngExport({ geometry: state.geometry, keymap: state.keymap, layers: [0] }), /needs a canvas/,
  "with no canvas in the environment the failure names the reason");

eq(pngFilename({ layers: [0], total: 4 }), "keymap-layer-1.png", "single layer");
eq(pngFilename({ layers: [0, 1, 2, 3], total: 4 }), "keymap-all-layers.png", "every layer");
eq(pngFilename({ layers: [0, 2], total: 4 }), "keymap-layers-1-3.png", "a subset says which layers it holds");
eq(pngFilename({ layers: [0], total: 1 }), "keymap-layer-1.png", "a one-layer keyboard is still a layer file");
eq(pngFilename({ layers: [0], total: 4, stem: "lily58-61a370ea" }), "lily58-61a370ea-layer-1.png", "the stem names the board");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# cheat sheet: the model");

const COMBO = ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"];
const DANCE = ["KC_A", "KC_NO", "KC_NO", "KC_NO", 200];
const sheetBase = {
  geometry: state.geometry, keymap: state.keymap, layerNames: LAYER_NAMES,
  labelOf, idOf, codeOf, encoderMap: state.encoder_map, title: "Lily58 Pro R2G",
};
const model = cheatSheetModel({ ...sheetBase, dynamic: { combo: [COMBO, ["KC_NO", "KC_NO", "KC_NO", "KC_NO", "KC_NO"]], tap_dance: [DANCE] } });
eq(model.layers.length, state.layers, "one section per layer, all of them: this is the sheet you print");
eq(model.layers[0].label, "Base", "host-side layer names are used");
eq(model.layers[1].label, "Layer 2", "and a default where there is none");
eq(model.layers[0].rows.length, new Set(cells.map((cell) => cell.row)).size, "rows are the board's matrix rows");
eq(model.layers[0].rows[0].cells.length, cells.filter((cell) => cell.row === 0).length, "a row lists the keys that exist in it");
eq(model.flat.length, state.layers * cells.length + state.encoder_map.flat().length * 2,
  "the flat table has every key of every layer plus two rows per knob direction");
eq(model.flat[0].where, "row 1 column 1", "the flat table names the position the way the panel does");
eq(model.layers[0].knobs.length, state.encoder_map[0].length, "knobs are listed per layer");
ok(model.layers[0].knobs.every((knob) => knob.cw.startsWith("KC_") || knob.cw.startsWith("0x")), "with their clockwise keycode");
eq(model.combos, [{ slot: 1, text: "A+B \u2192 Esc" }], "combos are summarised like the Combos tab, and free slots are skipped");
eq(model.tapDances, [{ slot: 1, text: "A/None/None, 200ms" }], "tap dances likewise");

const noDynamic = cheatSheetModel({ ...sheetBase, dynamic: null });
eq([noDynamic.combos, noDynamic.tapDances], [[], []], "a state with no dynamic entries simply has no such sections");
eq(cheatSheetModel({ ...sheetBase, dynamic: { combos: [COMBO], tapDances: [DANCE] } }).combos.length, 1, "the alternative key names are accepted");
eq(dynamicFromState({ dynamic: { combo: [COMBO] } }).combo.length, 1, "dynamicFromState reads the state's own shape");
eq(dynamicFromState({}).combo, [], "and is empty when nothing was read yet");
eq(dynamicFromState({ dynamic: { count: 3 } }).tap_dance, [], "a count is not a list of entries");

const resolved = model.flat.find((row) => row.layer === 3 && row.transparent);
ok(!!resolved && resolved.id !== "KC_TRNS", `layer 4 falls through to what the key does (${resolved?.where} = ${resolved?.id})`);
eq(state.keymap[3][resolved.row][resolved.col], KC_TRNS, "the document really does hold KC_TRNS there, so the sheet is resolving rather than guessing");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# cheat sheet: CSV, for a spreadsheet");

const csv = cheatSheetCsv(model);
const csvLines = csv.trimEnd().split("\n");
eq(csvLines[0], "layer,layer_name,where,keycode_id,label,legend", "one header, flat columns, quoted where needed");
eq(csvLines[1], "1,Base,row 1 column 1,KC_1,1,!1", "the first row is the top-left key of layer 1");
eq(csvLines.length, 1 + model.flat.length + 1 + 1 + model.combos.length + model.tapDances.length, "every key, every knob direction, then the dynamic sections");
ok(csv.endsWith("\n"), "the file ends with a newline, because a diff without one is a diff of the last line");
eq(csvLines[1 + model.flat.length], "", "a blank line separates the two tables");
eq(csvLines[2 + model.flat.length], "kind,slot,definition", "the second table has its own header");
ok(csv.includes("combo,1,A+B \u2192 Esc"), "the combo section carries the summary the Combos tab shows");
ok(!cheatSheetCsv(noDynamic).includes("kind,slot"), "no dynamic entries means no second table at all");

const quoted = cheatSheetCsv(cheatSheetModel({
  geometry: { width: 1, height: 1, keys: [{ row: 0, col: 0, x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: ['a "quote", a comma'], alt: [], encoder: null }] },
  keymap: [[[4]]], idOf, labelOf,
}));
ok(quoted.includes('"a ""quote"", a comma"'), "a legend with quotes and commas is escaped the CSV way");
const commaSummary = cheatSheetCsv({ title: "t", uid: "", layers: [], flat: [], combos: [{ slot: 1, text: "A+B, quick" }], tapDances: [] });
ok(commaSummary.includes('combo,1,"A+B, quick"'), "a dynamic summary with a comma is quoted, so columns stay columns");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# cheat sheet: HTML, for the wall");

const html = cheatSheetHtml(model);
ok(html.startsWith("<!doctype html>"), "it is a whole document, so it can be saved and opened on its own");
ok(html.includes("<title>Lily58 Pro R2G cheat sheet</title>"), "the document title names the keyboard");
eq(html.match(/<section class="sheet">/g).length, state.layers + 2, "one printable section per layer, plus one per dynamic table");
ok(html.includes("page-break-after"), "the print stylesheet keeps one layer per page");
eq(html.match(/<table class="keys">/g).length, state.layers + 2, "a table per layer plus one for combos and one for tap dances");
ok(html.includes(">KC_1</b>"), "the keycap shows the keycode id");
ok(html.includes("<small>!1</small>"), "and the printed legend underneath it");
ok(html.includes("Combos") && html.includes("Tap dances"), "both dynamic sections have a caption");
ok(html.includes("A+B \u2192 Esc"), "the combo is on the sheet");
ok(html.includes("range=\"row\"") || html.includes('scope="row"'), "matrix rows are table headers, which is what a screen reader needs");
eq(cheatSheetHtml(noDynamic).includes("Combos"), false, "with no combos there is no empty table");

const nasty = cheatSheetHtml(cheatSheetModel({
  geometry: { width: 1, height: 1, keys: [{ row: 0, col: 0, x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: ["<script>alert(1)</script>"], alt: [], encoder: null }] },
  keymap: [[[4]]], title: "<b>board</b>", idOf, labelOf,
}));
ok(!nasty.includes("<script>"), "a title or legend can never inject markup into the sheet");
ok(nasty.includes("&lt;script&gt;"), "it is escaped, not dropped");
ok(nasty.includes("&lt;b&gt;board&lt;/b&gt;"), "the title is escaped too");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# cheatSheet: the format switch");

eq(cheatSheet(model).ext, "html", "HTML is the default, because it is the one you print");
eq(cheatSheet(model).type, SHEET_HTML_TYPE, "with the type the Blob needs");
eq(cheatSheet(model, { format: "csv" }).type, SHEET_CSV_TYPE, "CSV says so");
eq(cheatSheet(model, { format: "CSV" }).ext, "csv", "the format name is case-insensitive");
throws(() => cheatSheet(model, { format: "pdf" }), /unknown cheat-sheet format/, "an unknown format is a programming error, not a blank file");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# createFileApi: the three requests");

const calls = [];
const fakeFetch = (answers) => async (url, init = {}) => {
  const body = init.body ? JSON.parse(init.body) : null;
  calls.push({ url, method: init.method || "GET", body, headers: init.headers });
  const answer = typeof answers === "function" ? answers(url, body) : answers[url];
  const status = answer?.status ?? 200;
  return { ok: status < 400, status, json: async () => answer?.payload ?? null };
};

const saveApi = createFileApi({ fetchImpl: fakeFetch({ "/api/kb/vil/save": { payload: { ok: true, vil: "{}\n", uid: "61a370ea", name: "lily58-61a370ea.vil" } } }) });
const savedRes = await saveApi.saveVil();
eq(savedRes.ok, true, "a working save endpoint is ok");
eq(savedRes.payload.name, "lily58-61a370ea.vil", "and the payload is handed back untouched");
eq(saveApi.mode, "live", "the client reports that it is talking to a server");
eq([calls[0].url, calls[0].method], ["/api/kb/vil/save", "POST"], "the save is a POST to /api/kb/vil/save");
ok(typeof calls[0].body === "object", "and it sends a JSON body, so the server's parser never sees an empty request");

calls.length = 0;
const busyApi = createFileApi({ fetchImpl: fakeFetch({ "/api/kb/vil/save": { status: 409, payload: { ok: false, error: "no keyboard is connected" } } }) });
const busy = await busyApi.saveVil();
eq([busy.ok, busy.status], [false, 409], "a refusal is reported, not thrown");
ok(busy.error.includes("no keyboard"), "with the server's own sentence");
eq(busyApi.mode, "mock", "and the client stops claiming to be live");

calls.length = 0;
const mismatchApi = createFileApi({ fetchImpl: fakeFetch(() => ({ status: 400, payload: { ok: false, error: "this .vil belongs to another keyboard", detail: { want: 1, got: 2 } } })) });
const refused = await mismatchApi.loadVil("{}");
eq([refused.ok, refused.status], [false, 400], "a foreign .vil stays a refusal with its status intact");
ok(isUidMismatch(refused.status, refused.payload), "so the caller can tell it apart from a broken file");
eq(calls[0].body, { vil: "{}" }, "the first attempt asks for nothing special");

calls.length = 0;
const retryApi = createFileApi({ fetchImpl: fakeFetch((url, body) => (body?.allowUidMismatch
  ? { payload: { ok: true, uid: "61a370ea", layers: 2, rows: 10, cols: 6, cells: 120, layoutOptions: 1, rejected: [] } }
  : { status: 400, payload: { ok: false, error: "this .vil belongs to another keyboard" } })) });
const first = await retryApi.loadVil("{}");
eq(first.ok, false, "the guarded attempt fails first");
const second = await retryApi.loadVil("{}", { allowUidMismatch: true });
eq(calls[1].body, { vil: "{}", allowUidMismatch: true }, "the retry tells the server the user said yes");
eq(second.ok, true, "and then the load succeeds");

calls.length = 0;
const emptyApi = createFileApi({ fetchImpl: fakeFetch({}) });
const empty = await emptyApi.loadVil("  ");
eq([empty.ok, empty.status], [false, 0], "an empty file is refused in the client");
eq(calls.length, 0, "without asking the server about it");

// node has a global fetch, so "there is no fetch here" is only true if it is taken away: a client built in a
// browser without fetch must say so rather than build a request against nothing.
const realFetch = globalThis.fetch;
delete globalThis.fetch;
let offline;
try {
  offline = createFileApi({ fetchImpl: null });
  eq(typeof offline.saveVil, "function", "the client exists without fetch, so the panel mounts");
  ok((await offline.saveVil()).error.includes("no fetch"), "and says what is missing when it is used");
  ok((await offline.loadVil("{}")).error.includes("no fetch"), "the load path says it too, without a request");
} finally {
  globalThis.fetch = realFetch;
}
const unreachable = createFileApi({ fetchImpl: async () => { throw new Error("ECONNREFUSED"); } });
const refusedSave = await unreachable.saveVil();
eq(refusedSave.ok, false, "a server that is not listening is a refusal, not an exception");
ok(refusedSave.error.includes("ECONNREFUSED"), "and the reason reaches the status line unchanged");

const dynamicApi = createFileApi({ fetchImpl: fakeFetch({
  "/api/kb/dynamic?kind=combo": { payload: { kind: "combo", count: 2, entries: [COMBO] } },
  "/api/kb/dynamic?kind=tap_dance": { status: 404, payload: { ok: false } },
}) });
eq((await dynamicApi.loadDynamic("combo")).length, 1, "the cheat sheet can read combos when the endpoint exists");
eq(await dynamicApi.loadDynamic("tap_dance"), null, "and treats a missing endpoint as no entries");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the two flows, with the confirm injected");

const statuses = [];
const say = (message, cls = "") => statuses.push([message, cls]);
const downloads = [];
const download = (file) => downloads.push(file);

const workingClient = {
  calls: [],
  async saveVil() { this.calls.push(["save"]); return { ok: true, status: 200, payload: { ok: true, vil: '{\n  "version": 1\n}\n', uid: MOCK_UID, name: "lily58-61a370ea.vil" } }; },
  async loadVil(text, opts = {}) {
    this.calls.push(["load", text, opts]);
    return { ok: true, status: 200, payload: { ...LOADED } };
  },
};
const saved2 = await saveVilFile({ client: workingClient, status: say, download });
eq(saved2.ok, true, "a save with a working server is ok");
eq(downloads.at(-1).name, "lily58-61a370ea.vil", "the download is named after the reply");
eq(downloads.at(-1).type, VIL_TYPE, "and typed as a Vial file");
eq(statuses.at(-1), ["Saved lily58-61a370ea.vil", "ok"], "the status line says what was saved, like every other action in the pane");

const failingClient = { async saveVil() { return { ok: false, status: 409, payload: { ok: false, error: "the keyboard is locked" } }; } };
const before = downloads.length;
const failed = await saveVilFile({ client: failingClient, status: say, download });
eq(failed.ok, false, "a save that the keyboard refuses is not ok");
eq(statuses.at(-1)[1], "err", "and is reported as an error");
eq(downloads.length, before, "nothing is downloaded");
eq(statuses.at(-1)[0], "Could not save the .vil: the keyboard is locked", "with the server's own words");

statuses.length = 0;
const firstTry = await loadVilFile({ text: "{}", client: new (class { async loadVil() { return { ok: true, status: 200, payload: { ...LOADED } }; } })(), status: say });
eq(firstTry.ok, true, "a load from the same keyboard succeeds without a question");
eq(statuses.at(-1)[0], "Loaded 2 layers of 10 x 6 (120 cells) from the .vil", "and the pane says what was loaded");
eq(statuses.at(-1)[1], "ok", "as a success");

let asked = 0;
const cancelled = await loadVilFile({
  text: "{}",
  status: say,
  confirm: async (question) => { asked++; ok(question.includes("another keyboard"), `the question is the server's sentence: ${question}`); return false; },
  client: { calls: 0, async loadVil() { this.calls++; return { ok: false, status: 400, payload: { ok: false, error: "this .vil belongs to another keyboard", detail: { want: 1, got: 2 } } }; } },
});
eq(asked, 1, "a foreign .vil asks exactly one question");
eq(cancelled.cancelled, true, "saying no cancels the load");
eq(cancelled.mismatch, true, "and the answer records why it was asked");
eq(statuses.at(-1)[0], "Load cancelled: the file belongs to another keyboard", "the status line explains the refusal instead of leaving a dead button");

let attempts = 0;
const allowed = await loadVilFile({
  text: "{}",
  status: say,
  confirm: async () => true,
  client: {
    async loadVil(text, opts = {}) {
      attempts++;
      if (!opts.allowUidMismatch) return { ok: false, status: 400, payload: { ok: false, error: "this .vil belongs to another keyboard" } };
      return { ok: true, status: 200, payload: { ...LOADED } };
    },
  },
});
eq(attempts, 2, "saying yes retries once, it does not give up");
eq(allowed.ok, true, "the retry is what makes the mismatch a decision rather than a wall");
eq(allowed.mismatch, true, "the answer still records that the file was foreign");
eq(statuses.at(-1)[1], "ok", "and the pane reports the load, not the detour");

let confirmations = 0;
statuses.length = 0;
const broken = await loadVilFile({
  text: "not json",
  status: say,
  confirm: async () => { confirmations++; return true; },
  client: { async loadVil() { return { ok: false, status: 400, payload: { ok: false, error: "this .vil is not valid JSON: Expecting value" } }; } },
});
eq(confirmations, 0, "a broken file is not a UID question: asking would be a lie");
eq(broken.ok, false, "it fails");
eq(statuses.at(-1)[0], "Could not load the .vil: this .vil is not valid JSON: Expecting value", "and says why");

let loadedPayload = null;
const partialLoad = await loadVilFile({
  text: "{}",
  status: say,
  onLoaded: (payload, summary) => { loadedPayload = { payload, summary }; },
  client: { async loadVil() { return { ok: true, status: 200, payload: { ...LOADED, ok: false, rejected: [{ layer: 0, row: 1, col: 2, keycode: 4, read: 0 }] } }; } },
});
eq(partialLoad.ok, false, "a load the keyboard only partly kept is not a success");
eq(loadedPayload.summary.rejectedRows.length, 1, "the onLoaded hook receives the rows the panel turns into a table");
eq(statuses.at(-1)[0], "Loaded the .vil, but 1 value did not stick", "the status line says so in the same breath");
eq((await loadVilFile({ text: "{}", status: say, client: null })).ok, false, "no client is a programming error, reported not thrown");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# mount: the wiring guard (the only part that needs a document)");

throws(() => mountFileOps(), /root element/, "mountFileOps without a root fails with a sentence that names the argument");
throws(() => mountFileOps({ store: {} }), /root element/, "and so does a root-less options object");
ok(typeof mountFileOps === "function", "mountFileOps({root, api, store, state, on}) is the documented entry point");

// ---------------------------------------------------------------------------------------------------------------
console.log(`\n${failures ? `${failures} of ${checks} checks FAILED` : `all ${checks} checks passed`}`);
process.exit(failures ? 1 : 0);
