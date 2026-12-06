// `.vil` files and the exports Vial never had.
//
// WHY this file exists. Two of the most-requested things on Vial's board are not protocol work at all, they are
// host-side: a keymap you can keep in git and diff (vial-gui issue #405 -- upstream writes a `.vil` as one line
// of JSON, so a one-key change is a diff of the whole file) and something you can print and pin next to the
// board (83 + 40 votes, and vial-gui #132 has been open since 2022). Both are cheap in a browser and impossible
// in a firmware feature, so they live in the pane.
//
// Three decisions worth stating, because they are what the rest of the shape follows:
//
//   * Saving is a POST. `studio/vial/vil.py` owns `.vil` serialisation (pretty-printed, UID-guarded, gaps
//     filled from the keyboard), so the browser never re-implements the format: it asks the server for the
//     text and downloads that text. Two serialisers would drift within a week.
//   * A UID mismatch is a decision, not an error. The server answers 400 with a sentence instead of writing
//     another board's keymap; the panel turns that into a confirm and retries with `allowUidMismatch`, which
//     is the same choice Vial makes silently. A dead end here would be a regression against Vial.
//   * A printed sheet and the screen must not disagree about where a key is, so the PNG is laid out from the
//     very same `layoutCells`/`cellQuad` the grid uses, with rotation included.
//
// The model half is pure and DOM-free: `pngPlan` returns the geometry in canvas pixels, `drawPlan` paints it
// through an injected 2D context, `cheatSheetModel` / `cheatSheetHtml` / `cheatSheetCsv` turn the keymap into
// text tables. `createFileApi` is the only network code and `mountFileOps` the only DOM code, so
// tests/kb_fileops.mjs drives everything without jsdom (a stub context and a stub fetch).

import { h, readLocal } from "./dom.js";
import { cellQuad, layoutCells } from "./grid.js";
import { KC_NO, KC_TRNS } from "./store.js";
import { codeIndex } from "./tray.js";
import { entryDefined, entryFromArray, entrySummary } from "./dynamic.js";

// layers.js owns the host-side layer names; reading its key is how a printed sheet and the layer bar agree
// without either module importing the other.
export const LAYER_NAMES_KEY = "kbLayerNames";

export const VIL_TYPE = "application/vnd.vial+json";
export const SHEET_HTML_TYPE = "text/html";
export const SHEET_CSV_TYPE = "text/csv";

// 2x and 3x are the two sizes that print well on A4/Letter without a rescale: a Lily58 is 17 key units wide, so
// 2x at 46px per unit is ~1560px, which is 190 dpi at the 8.2 inch a printed board occupies.
export const PRINT_SCALES = [2, 3];
export const DEFAULT_PNG_SCALE = 2;
export const DEFAULT_UNIT = 46;

const hexCode = (code) => `0x${Number(code ?? 0).toString(16).padStart(4, "0")}`;
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// ---------------------------------------------------------------------------------------------------------------
// keycode resolution, shared by the PNG and the sheet

// The grid shows what a transparent key resolves to, so both exports do the same: a printed layer that says
// "TRNS" everywhere is not a cheat sheet, it is a puzzle.
export function resolveCode(keymap, layer, row, col) {
  let at = Number(layer) || 0;
  let code = keymap?.[at]?.[row]?.[col] ?? KC_NO;
  let transparent = false;
  while (code === KC_TRNS && at > 0) {
    at -= 1;
    code = keymap?.[at]?.[row]?.[col] ?? KC_NO;
    transparent = true;
  }
  return { code, layer: at, transparent };
}

// ---------------------------------------------------------------------------------------------------------------
// .vil: the download side (no fetch here)

export function vilFilename(payload = {}) {
  const raw = String(payload?.name ?? "").split(/[\\/]/).pop().trim();
  const uid = typeof payload?.uid === "string" ? payload.uid.replace(/[^0-9a-z]/gi, "") : "";
  const base = raw || (uid ? `lily58-${uid.slice(0, 8)}.vil` : "keymap.vil");
  const cleaned = base.replace(/[\u0000-\u001f<>:"|?*]+/g, "-").slice(0, 96) || "keymap.vil";
  return /\.vil$/i.test(cleaned) ? cleaned : `${cleaned.replace(/\.(json|txt)$/i, "")}.vil`;
}

// The Blob is built here, away from the request, so a test can pass its own BlobImpl and assert the bytes a
// download would carry without a browser.
export function vilDownload(payload, { BlobImpl = globalThis.Blob ?? null } = {}) {
  const text = typeof payload?.vil === "string" ? payload.vil : "";
  if (!text) return { ok: false, error: "the server did not return a .vil document", name: null, blob: null, text: "" };
  const name = vilFilename(payload);
  const blob = typeof BlobImpl === "function" ? new BlobImpl([text], { type: VIL_TYPE }) : null;
  return { ok: true, name, blob, text, type: VIL_TYPE };
}

// The request body for a load. `allowUidMismatch` is only sent when it is true, because the server reads it with
// a truthiness test and a body that says "false" invites a reader to think the opposite happened.
export function loadBody(text, { allowUidMismatch = false } = {}) {
  const clean = String(text ?? "").replace(/^\uFEFF/, "");
  if (!clean.trim()) throw new Error("that file is empty");
  return allowUidMismatch ? { vil: clean, allowUidMismatch: true } : { vil: clean };
}

// The server refuses a foreign `.vil` with 400 plus a sentence; this is the one refusal the panel retries
// instead of reporting. Kept tolerant of wording because the check must not depend on prose alone: the
// structured detail wins, the message is the fallback.
export function isUidMismatch(status, payload = null) {
  if (Number(status) !== 400 || !payload) return false;
  const detail = payload.detail;
  if (detail && typeof detail === "object") {
    if (detail.uidMismatch === true) return true;
    if (detail.want != null && detail.got != null) return true;
  }
  return /another keyboard|uid mismatch|allowUidMismatch|belongs to a different/i.test(String(payload.error ?? ""));
}

// One rejected entry from `vil.load` into the line the panel shows. Four shapes exist because a `.vil` carries
// four kinds of value: matrix cells, encoder directions, the layout-option word and QMK settings.
export function rejectionRow(entry = {}) {
  const int = Number.isInteger;
  let where = "unknown location";
  if (int(entry.layer) && int(entry.row) && int(entry.col)) {
    where = `layer ${entry.layer + 1} row ${entry.row + 1} column ${entry.col + 1}`;
  } else if (int(entry.layer) && int(entry.index)) {
    where = `layer ${entry.layer + 1} knob ${entry.index + 1} ${entry.direction === 1 ? "counter-clockwise" : "clockwise"}`;
  } else if (entry.layoutOptions != null) {
    where = "layout options";
  } else if (entry.qsid != null) {
    where = `QMK setting ${entry.qsid}`;
  }
  const reason = entry.reason || "the keyboard did not keep this value";
  const want = entry.keycode ?? entry.value ?? entry.layoutOptions ?? null;
  const read = entry.read ?? null;
  return {
    where, reason, want, read,
    text: want == null ? `${where}: ${reason}` : `${where}: ${reason} (wanted ${want}, kept ${read})`,
  };
}

// What a load actually did, in the pane's voice. `ok` is false when the keyboard dropped anything, even though
// the restore itself succeeded -- that distinction is why vil.py verifies instead of trusting a write.
export function describeLoad(payload = {}) {
  const rejected = Array.isArray(payload?.rejected) ? payload.rejected : [];
  const layers = Number(payload?.layers) || 0;
  const rows = Number(payload?.rows) || 0;
  const cols = Number(payload?.cols) || 0;
  const cells = Number.isFinite(payload?.cells) ? payload.cells : layers * rows * cols;
  const headline = rejected.length
    ? `Loaded the .vil, but ${plural(rejected.length, "value")} did not stick`
    : `Loaded ${plural(layers, "layer")} of ${rows} x ${cols} (${cells} cells) from the .vil`;
  const lines = [];
  const uid = typeof payload?.uid === "string" ? payload.uid : "";
  if (uid) lines.push(`keyboard uid ${uid.slice(0, 8)}`);
  if (Number.isFinite(payload?.encoders)) lines.push(plural(payload.encoders, "knob"));
  if (Number.isFinite(payload?.layoutOptions)) lines.push(`layout options 0x${Number(payload.layoutOptions).toString(16)}`);
  return {
    ok: rejected.length === 0 && payload?.ok !== false,
    headline, lines, rejected,
    rejectedRows: rejected.map(rejectionRow),
  };
}

// ---------------------------------------------------------------------------------------------------------------
// PNG: pure layout maths, then a painter that only needs a 2d context

const AUTO_LABEL_CHAR_WIDTH = 0.6;

// A keycode id is not a two-character legend, so the type has to fit the box it is drawn in rather than a fixed
// size: KC_LSFT in a 1u cap needs a smaller face than "A".
export function fitFont(text, boxWidth, unitPx) {
  const byHeight = unitPx * 0.3;
  const chars = Math.max(1, String(text).length);
  const byWidth = (boxWidth - unitPx * 0.18) / (AUTO_LABEL_CHAR_WIDTH * chars);
  return Math.max(6, Math.round(Math.min(byHeight, byWidth)));
}

// The whole printable sheet as numbers: canvas size, one record per key with its rotated quad, its
// axis-aligned box for the text, and the label it carries. Layers stack downwards, each with its own heading.
//
// `layers` is the list of layer indices to draw ([current] or every layer); `options` is the layout-option
// vector `layoutCells` expects, so a caller that knows the chosen options gets the keys where the board has them.
export function pngPlan({
  geometry = null, keymap = [], layers = null, layer = 0, options = [],
  idOf = null, layerNames = {},
  unit = DEFAULT_UNIT, scale = DEFAULT_PNG_SCALE, padding = 20, gap = 22, heading = 26,
  background = true, title = "Keymap", uid = "",
} = {}) {
  const cells = layoutCells(geometry, { options });
  const wanted = (Array.isArray(layers) && layers.length ? layers : [Number.isInteger(layer) ? layer : 0])
    .map((l) => Math.max(0, Number(l) || 0));
  const geomW = Number(geometry?.width) || 1;
  const geomH = Number(geometry?.height) || 1;
  const k = Number(scale) > 0 ? Number(scale) : DEFAULT_PNG_SCALE;
  const sheetsCssH = wanted.length * (heading + geomH * unit) + Math.max(0, wanted.length - 1) * gap;
  const widthCss = padding * 2 + geomW * unit;
  const heightCss = padding * 2 + sheetsCssH;

  const plan = {
    width: Math.max(1, Math.round(widthCss * k)),
    height: Math.max(1, Math.round(heightCss * k)),
    unit: unit * k, scale: k, padding: padding * k, gap: gap * k, heading: heading * k,
    // `title` and `uid` are metadata: the sheet headings are the layer names, and the keyboard's own name belongs
    // on whatever document the caller wraps the image in (the cheat sheet draws it as its h1).
    background: !!background, title: String(title ?? "Keymap"), uid: String(uid ?? ""),
    layers: wanted, sheets: [], keys: [], cellCount: cells.length,
  };

  wanted.forEach((lyr, sheetIndex) => {
    const topCss = padding + sheetIndex * (heading + geomH * unit + gap);
    const originYCss = topCss + heading;
    const sheet = {
      layer: lyr,
      title: layerNames[lyr] || `Layer ${lyr + 1}`,
      y: topCss * k,
      titleY: (topCss + heading * 0.7) * k,
      x: padding * k,
    };
    plan.sheets.push(sheet);

    for (const cell of cells) {
      const { code, transparent } = resolveCode(keymap, lyr, cell.row, cell.col);
      const text = idOf ? idOf(code) : hexCode(code);
      const quad = cellQuad(cell).map((p) => ({ x: (padding + p.x * unit) * k, y: (originYCss + p.y * unit) * k }));
      const xs = quad.map((p) => p.x);
      const ys = quad.map((p) => p.y);
      const box = {
        x: Math.min(...xs), y: Math.min(...ys),
        w: Math.max(...xs) - Math.min(...xs), h: Math.max(...ys) - Math.min(...ys),
      };
      const font = fitFont(text, box.w, unit * k);
      const legend = cell.labels?.[0] || "";
      plan.keys.push({
        layer: lyr, row: cell.row, col: cell.col, code, transparent,
        text, legend: legend === text ? "" : legend,
        box, quad, rot: cell.rot || 0,
        pivot: { x: (padding + (cell.rx ?? 0) * unit) * k, y: (originYCss + (cell.ry ?? 0) * unit) * k },
        font,
        legendFont: Math.max(5, Math.round(font * 0.68)),
        textX: box.x + box.w / 2, textY: box.y + box.h / 2,
        legendX: box.x + box.w / 2, legendY: box.y + font * 1.1,
      });
    }
  });

  return plan;
}

const DEFAULT_INK = "#1b1d21";
const DEFAULT_INK_DARK = "#e8e9ec";

// painter
export function drawPlan(ctx, plan, { background = null, ink = null } = {}) {
  if (!ctx || typeof ctx.fillRect !== "function" || typeof ctx.fillText !== "function") {
    throw new TypeError("drawPlan needs a canvas 2d context (fillRect, fillText, paths)");
  }
  const light = background == null ? plan.background : !!background;
  const inkColour = ink || (light ? DEFAULT_INK : DEFAULT_INK_DARK);
  const fillColour = light ? "#f6f7f9" : "#1b1e24";
  const strokeColour = light ? "#3c4048" : "#8a8f9a";
  const family = "ui-monospace, SFMono-Regular, Menlo, monospace";
  const line = Math.max(1, Math.round(plan.unit * 0.03));

  ctx.save();
  ctx.fillStyle = light ? "#ffffff" : "#101216";
  ctx.fillRect(0, 0, plan.width, plan.height);

  for (const sheet of plan.sheets) {
    ctx.fillStyle = inkColour;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.font = `600 ${Math.round(plan.unit * 0.42)}px system-ui, sans-serif`;
    ctx.fillText(sheet.title, sheet.x, sheet.titleY);
  }

  for (const key of plan.keys) {
    ctx.beginPath();
    key.quad.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.closePath();
    ctx.fillStyle = fillColour;
    ctx.strokeStyle = strokeColour;
    ctx.lineWidth = line;
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = inkColour;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = `600 ${key.font}px ${family}`;
    ctx.fillText(key.text, key.textX, key.textY);
    if (key.legend) {
      ctx.font = `${key.legendFont}px system-ui, sans-serif`;
      ctx.fillText(key.legend, key.legendX, key.legendY);
    }
  }
  ctx.restore();
  return plan;
}

export function canvasFactory() {
  if (typeof document !== "undefined" && typeof document.createElement === "function") {
    return (width, height) => {
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      return canvas;
    };
  }
  if (typeof OffscreenCanvas === "function") return (width, height) => new OffscreenCanvas(width, height);
  return null;
}

// The one function the task asks for: geometry + keymap + which layers -> a data URL. The canvas comes from an
// injected factory so the test can substitute a stub; the maths lives in pngPlan, which needs no canvas at all.
export function pngExport(opts = {}, { createCanvas = null } = {}) {
  const plan = pngPlan(opts);
  const make = createCanvas || canvasFactory();
  if (typeof make !== "function") throw new Error("PNG export needs a canvas: this environment has none");
  const canvas = make(plan.width, plan.height);
  const ctx = canvas.getContext?.("2d");
  if (!ctx) throw new Error("PNG export needs a 2d context");
  drawPlan(ctx, plan, { background: plan.background });
  const dataUrl = typeof canvas.toDataURL === "function" ? canvas.toDataURL("image/png") : null;
  return { dataUrl, plan, name: pngFilename({ ...opts, layers: plan.layers }) };
}

export const pngDataUrl = (opts = {}, factory = {}) => pngExport(opts, factory).dataUrl;

export function pngFilename({ layers = [0], total = null, stem = "keymap" } = {}) {
  const list = Array.isArray(layers) && layers.length ? layers : [0];
  const base = String(stem || "keymap").replace(/[^0-9a-z._-]+/gi, "-");
  if (total != null && total > 1 && list.length === total) return `${base}-all-layers.png`;
  if (list.length === 1) return `${base}-layer-${list[0] + 1}.png`;
  return `${base}-layers-${list.map((l) => l + 1).join("-")}.png`;
}

// ---------------------------------------------------------------------------------------------------------------
// the cheat sheet: one model, two renderings (a board-shaped table for paper, a flat table for a spreadsheet)

const COMBOS = ["combo", "combos"];
const TAP_DANCES = ["tap_dance", "tapDances", "tap_dance_entries"];

const firstList = (source, keys) => {
  for (const key of keys) if (Array.isArray(source?.[key])) return source[key];
  return [];
};

// Whatever the state happens to carry. The dynamic endpoints are optional, so the sheet has to work before they
// exist and get better once they do; an absent list is an absent section, not an error.
export function dynamicFromState(state = {}) {
  const dyn = state?.dynamic || {};
  return {
    combo: firstList(dyn, COMBOS),
    tap_dance: firstList(dyn, TAP_DANCES),
    key_override: firstList(dyn, ["key_override", "keyOverrides"]),
    alt_repeat: firstList(dyn, ["alt_repeat", "altRepeats"]),
  };
}

function dynamicRows(kind, list, { labelOf = null, codeOf = null, limit = 32 } = {}) {
  const rows = [];
  (Array.isArray(list) ? list : []).slice(0, limit).forEach((entry, index) => {
    const draft = Array.isArray(entry) ? entryFromArray(kind, entry, { codeOf }) : entry;
    if (!draft || !entryDefined(kind, draft)) return;
    rows.push({ slot: index + 1, text: entrySummary(kind, draft, { labelOf }) });
  });
  return rows;
}

export function cheatSheetModel({
  geometry = null, keymap = [], options = [], layerNames = {}, encoderMap = null,
  labelOf = null, idOf = null, codeOf = null, dynamic = null, title = "Keymap", uid = "",
} = {}) {
  const cells = layoutCells(geometry, { options });
  const sheets = [];
  const flat = [];

  for (let lyr = 0; lyr < (keymap?.length || 0); lyr++) {
    const byRow = new Map();
    for (const cell of cells) {
      const { code, transparent } = resolveCode(keymap, lyr, cell.row, cell.col);
      const entry = {
        row: cell.row, col: cell.col, code, transparent,
        id: idOf ? idOf(code) : hexCode(code),
        label: labelOf ? labelOf(code) : hexCode(code),
        legend: cell.labels?.[0] || "",
      };
      if (!byRow.has(cell.row)) byRow.set(cell.row, []);
      byRow.get(cell.row).push(entry);
      flat.push({
        layer: lyr, layerLabel: layerNames[lyr] || `Layer ${lyr + 1}`,
        where: `row ${cell.row + 1} column ${cell.col + 1}`,
        ...entry,
      });
    }
    const knobs = [];
    for (const knob of encoderMap?.[lyr] || []) {
      if (!Array.isArray(knob) || knob.length < 2) continue;
      const index = knobs.length;
      const cw = idOf ? idOf(knob[0]) : hexCode(knob[0]);
      const ccw = idOf ? idOf(knob[1]) : hexCode(knob[1]);
      knobs.push({ index, cw, ccw });
      flat.push({
        layer: lyr, layerLabel: layerNames[lyr] || `Layer ${lyr + 1}`,
        where: `knob ${index + 1} clockwise`, code: knob[0], id: cw, label: labelOf ? labelOf(knob[0]) : hexCode(knob[0]), legend: "", transparent: false,
      });
      flat.push({
        layer: lyr, layerLabel: layerNames[lyr] || `Layer ${lyr + 1}`,
        where: `knob ${index + 1} counter-clockwise`, code: knob[1], id: ccw, label: labelOf ? labelOf(knob[1]) : hexCode(knob[1]), legend: "", transparent: false,
      });
    }
    sheets.push({
      index: lyr,
      label: layerNames[lyr] || `Layer ${lyr + 1}`,
      knobs,
      rows: [...byRow.entries()]
        .sort((a, b) => a[0] - b[0])
        .map(([row, list]) => ({ row, cells: list.slice().sort((a, b) => a.col - b.col) })),
    });
  }

  return {
    title: String(title ?? "Keymap"),
    uid: String(uid ?? ""),
    layers: sheets,
    flat,
    combos: dynamicRows("combo", firstList(dynamic, COMBOS), { labelOf, codeOf }),
    tapDances: dynamicRows("tap_dance", firstList(dynamic, TAP_DANCES), { labelOf, codeOf }),
  };
}

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[ch]));

const csvCell = (value) => {
  const text = String(value ?? "");
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
};

const SHEET_CSS = [
  ":root { color-scheme: light; }",
  "body { font: 13px/1.45 system-ui, sans-serif; margin: 24px; color: #16181d; background: #fff; }",
  "h1 { font-size: 20px; margin: 0 0 4px; }",
  "h2 { font-size: 15px; margin: 22px 0 6px; }",
  ".meta { color: #5c6068; margin: 0 0 12px; }",
  "table.keys { border-collapse: collapse; }",
  "table.keys th, table.keys td { border: 1px solid #c9ccd2; padding: 3px 6px; text-align: left; vertical-align: top; }",
  "table.keys th { background: #f1f2f4; font-weight: 600; }",
  "table.keys th small { display: block; font-weight: 400; color: #5c6068; }",
  "td b { font-family: ui-monospace, Menlo, monospace; font-weight: 600; display: block; }",
  "td small { color: #5c6068; }",
  ".sheet { page-break-after: always; }",
  ".empty { color: #5c6068; font-style: italic; }",
  "@media print { body { margin: 10mm; } .sheet:last-of-type { page-break-after: auto; } }",
].join("\n");

function sheetTableHtml(layer) {
  const head = ["<table class=\"keys\">",
    `<caption><h2>${escapeHtml(layer.label)}</h2></caption>`,
    "<thead><tr><th scope=\"col\">Row</th><th scope=\"col\">Keys</th></tr></thead>",
    "<tbody>"];
  for (const row of layer.rows) {
    const cells = row.cells.map((cell) => {
      const legend = cell.legend && cell.legend !== cell.id ? `<small>${escapeHtml(cell.legend)}</small>` : "";
      return `<td data-column="${cell.col + 1}"><b>${escapeHtml(cell.id)}</b>${legend}</td>`;
    });
    head.push(`<tr><th scope="row">${row.row + 1}</th><td><span class="row">${cells.join(" ")}</span></td></tr>`);
  }
  head.push("</tbody></table>");
  if (layer.knobs.length) {
    head.push(`<p class="meta">${layer.knobs.map((knob) => `Knob ${knob.index + 1}: <b>${escapeHtml(knob.cw)}</b> clockwise, <b>${escapeHtml(knob.ccw)}</b> counter-clockwise`).join(" \u00b7 ")}</p>`);
  }
  return `<section class="sheet">\n${head.join("\n")}\n</section>`;
}

function rowsTableHtml(caption, rows) {
  if (!rows.length) return "";
  const body = rows.map((row) => `<tr><td>${row.slot}</td><td>${escapeHtml(row.text)}</td></tr>`).join("\n");
  return [
    "<section class=\"sheet\">",
    `<table class="keys"><caption><h2>${escapeHtml(caption)}</h2></caption>`,
    "<thead><tr><th scope=\"col\">Slot</th><th scope=\"col\">Definition</th></tr></thead>",
    `<tbody>\n${body}\n</tbody>`,
    "</table></section>",
  ].join("\n");
}

export function cheatSheetHtml(model) {
  const meta = [
    plural(model.layers.length, "layer"),
    plural(model.layers.reduce((n, layer) => n + layer.rows.reduce((m, row) => m + row.cells.length, 0), 0), "key"),
  ];
  if (model.uid) meta.push(`uid ${escapeHtml(model.uid.slice(0, 8))}`);
  const sections = model.layers.map(sheetTableHtml);
  return [
    "<!doctype html>",
    "<html lang=\"en\">",
    "<head>",
    "<meta charset=\"utf-8\">",
    `<title>${escapeHtml(model.title)} cheat sheet</title>`,
    `<style>\n${SHEET_CSS}\n</style>`,
    "</head>",
    "<body>",
    `<h1>${escapeHtml(model.title)}</h1>`,
    `<p class="meta">${meta.join(" \u00b7 ")}</p>`,
    ...sections,
    rowsTableHtml("Combos", model.combos),
    rowsTableHtml("Tap dances", model.tapDances),
    "</body>",
    "</html>",
    "",
  ].filter((line) => line !== "").join("\n");
}

// One flat table so a spreadsheet can sort and filter it: a key is a key whichever layer it sits on, and a knob
// direction is a row like any other because it is a keycode the firmware stores.
export function cheatSheetCsv(model) {
  const lines = ["layer,layer_name,where,keycode_id,label,legend"];
  for (const row of model.flat) {
    lines.push([
      row.layer + 1, row.layerLabel, row.where, row.id, row.label, row.legend,
    ].map(csvCell).join(","));
  }
  if (model.combos.length || model.tapDances.length) {
    lines.push("");
    lines.push("kind,slot,definition");
    for (const row of model.combos) lines.push(["combo", row.slot, row.text].map(csvCell).join(","));
    for (const row of model.tapDances) lines.push(["tap_dance", row.slot, row.text].map(csvCell).join(","));
  }
  return `${lines.join("\n")}\n`;
}

export function cheatSheet(model, { format = "html" } = {}) {
  const kind = String(format || "html").toLowerCase();
  if (kind === "csv") return { text: cheatSheetCsv(model), type: SHEET_CSV_TYPE, ext: "csv" };
  if (kind === "html") return { text: cheatSheetHtml(model), type: SHEET_HTML_TYPE, ext: "html" };
  throw new Error(`unknown cheat-sheet format "${format}" (use html or csv)`);
}

// ---------------------------------------------------------------------------------------------------------------
// the network half: three requests, and nothing else in this file speaks HTTP

export function createFileApi({ base = "", fetchImpl = null, header = "1" } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);

  async function request(path, body) {
    if (!doFetch) throw new Error("no fetch in this environment");
    const reply = await doFetch(`${base}${path}`, {
      method: "POST",
      headers: { "X-Studio": header, Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    });
    const payload = await reply.json().catch(() => null);
    return { status: reply.status, ok: reply.ok, payload };
  }

  const api = {
    mode: "mock",
    lastError: null,

    // `{ok, vil, uid, name}` from the session: the text is the server's, we only carry it to the download.
    async saveVil() {
      if (!doFetch) { api.lastError = "no fetch in this environment"; return { ok: false, error: api.lastError, status: 0, payload: null }; }
      try {
        const { status, ok, payload } = await request("/api/kb/vil/save", {});
        if (!ok || !payload) {
          api.mode = "mock";
          api.lastError = payload?.error || `POST /api/kb/vil/save -> ${status}`;
          return { ok: false, status, payload, error: api.lastError };
        }
        api.mode = "live";
        api.lastError = null;
        return { ok: true, status, payload, error: null };
      } catch (exc) {
        api.mode = "mock";
        api.lastError = exc.message;
        return { ok: false, status: 0, payload: null, error: exc.message };
      }
    },

    // A refusal is data, not an exception: the caller has to tell a UID mismatch (retryable) from a bad file.
    async loadVil(text, { allowUidMismatch = false } = {}) {
      let body;
      try { body = loadBody(text, { allowUidMismatch }); } catch (exc) {
        return { ok: false, status: 0, payload: null, error: exc.message };
      }
      if (!doFetch) { api.lastError = "no fetch in this environment"; return { ok: false, status: 0, payload: null, error: api.lastError }; }
      try {
        const { status, ok, payload } = await request("/api/kb/vil/load", body);
        if (!ok || !payload) {
          const error = payload?.error || `POST /api/kb/vil/load -> ${status}`;
          api.lastError = error;
          return { ok: false, status, payload, error };
        }
        api.mode = "live";
        api.lastError = null;
        return { ok: !!payload.ok, status, payload, error: payload.ok ? null : (payload.error || "the keyboard did not keep the whole file") };
      } catch (exc) {
        api.lastError = exc.message;
        return { ok: false, status: 0, payload: null, error: exc.message };
      }
    },

    // Only the cheat sheet wants these, and only when the endpoint exists; a missing one is an empty list.
    async loadDynamic(kind) {
      if (!doFetch) return null;
      try {
        const reply = await doFetch(`${base}/api/kb/dynamic?kind=${encodeURIComponent(kind)}`, {
          method: "GET", headers: { "X-Studio": header, Accept: "application/json" },
        });
        if (!reply.ok) return null;
        const payload = await reply.json().catch(() => null);
        return Array.isArray(payload?.entries) ? payload.entries : null;
      } catch {
        return null;
      }
    },
  };
  return api;
}

// ---------------------------------------------------------------------------------------------------------------
// the two flows, kept apart from the DOM so the confirm-then-retry can be tested with a stub client

const defaultStatus = () => {};

export async function saveVilFile({ client, download = null, status = defaultStatus }) {
  if (!client || typeof client.saveVil !== "function") return { ok: false, error: "no .vil endpoint" };
  const res = await client.saveVil();
  if (!res?.ok) {
    const error = res?.error || res?.payload?.error || "the keyboard did not answer";
    status(`Could not save the .vil: ${error}`, "err");
    return { ok: false, error };
  }
  const file = vilDownload(res.payload);
  if (!file.ok) {
    status(`Could not save the .vil: ${file.error}`, "err");
    return { ok: false, error: file.error };
  }
  download?.(file);
  status(`Saved ${file.name}`, "ok");
  return { ok: true, file };
}

// The UID guard, as a conversation: refuse -> ask -> retry with permission. `confirm` is injected so the flow is
// testable and so the pane keeps using the browser's own modal instead of a bespoke dialog.
export async function loadVilFile({ text, client, confirm = null, status = defaultStatus, onLoaded = null }) {
  if (!client || typeof client.loadVil !== "function") return { ok: false, error: "no .vil endpoint" };
  let res = await client.loadVil(text);
  let mismatch = false;

  if (!res?.ok && isUidMismatch(res?.status, res?.payload)) {
    mismatch = true;
    const question = res.payload?.error
      || "This .vil belongs to another keyboard. Load it anyway?";
    const allowed = confirm ? await confirm(question) : false;
    if (!allowed) {
      status("Load cancelled: the file belongs to another keyboard", "");
      return { ok: false, cancelled: true, mismatch: true, status: res.status, payload: res.payload };
    }
    res = await client.loadVil(text, { allowUidMismatch: true });
  }

  if (!res?.ok) {
    const error = res?.payload?.error || res?.error || "the load failed";
    status(`Could not load the .vil: ${error}`, "err");
    return { ok: false, mismatch, status: res?.status ?? 0, payload: res?.payload ?? null, error };
  }

  const summary = describeLoad(res.payload);
  status(summary.headline, summary.ok ? "ok" : "err");
  onLoaded?.(res.payload, summary);
  return { ok: summary.ok, mismatch, status: res.status, payload: res.payload, summary };
}

// ---------------------------------------------------------------------------------------------------------------
// the panel

const DEFAULT_ON = {
  status: defaultStatus,
  confirm: (message) => (typeof globalThis.confirm === "function" ? globalThis.confirm(message) : false),
  // `{name, blob}` for a .vil (object URL), `{name, url}` for a PNG (already a data URL).
  download: ({ name, blob = null, url = null }) => {
    const href = url || (blob && typeof URL !== "undefined" ? URL.createObjectURL(blob) : null);
    if (!href) return false;
    const anchor = h("a", { href, download: name || "download" });
    anchor.click();
    if (!url && blob) setTimeout(() => URL.revokeObjectURL(href), 4000);
    return true;
  },
};

const hasVil = (api) => !!api && typeof api.saveVil === "function" && typeof api.loadVil === "function";

// The panel's own rules, shipped with the panel: kb.css belongs to the pane's owner, and a module that cannot add
// a rule there would otherwise render a bare table. Everything here is scoped under `.kbf`.
const PANEL_CSS = [
  ".kbf { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; }",
  ".kbf .kbf-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }",
  ".kbf .kbf-scale { background: var(--kb-bg, #0f1013); color: inherit; border: 1px solid var(--kb-strong, #333); font: inherit; padding: 3px 6px; }",
  ".kbf .kbf-bg { display: inline-flex; align-items: center; gap: 4px; color: var(--kb-muted, #8a8f9a); }",
  ".kbf .kbf-status { margin-left: 0; max-width: none; white-space: normal; }",
  ".kbf .kbf-rejected { border-collapse: collapse; font-size: 12px; }",
  ".kbf .kbf-rejected th, .kbf .kbf-rejected td { border: 1px solid var(--kb-border, #2a2c31); padding: 2px 6px; text-align: left; }",
  ".kbf .kbf-rejected th { color: var(--kb-muted, #8a8f9a); font-weight: 600; }",
].join("\n");

async function readTextFile(file) {
  if (file && typeof file.text === "function") return file.text();
  if (file && typeof FileReader === "function") {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result ?? ""));
      reader.onerror = () => reject(reader.error || new Error("could not read that file"));
      reader.readAsText(file);
    });
  }
  throw new Error("this browser cannot read a file");
}

function makeBlob(text, type) {
  return typeof Blob === "function" ? new Blob([text], { type }) : null;
}

// mountFileOps({root, api, store, state, on}) -- the documented wiring. A second call shape,
// mountFileOps(element, ctx), is also accepted because that is how tabs.js mounts a panel; `ctx.onStatus`
// is mapped onto `on.status` so the pane's one status line keeps working.
export function mountFileOps(first, second = {}) {
  const isElement = !!first && typeof first === "object"
    && (first.nodeType || typeof first.appendChild === "function");
  const opts = isElement ? { ...second, root: first } : { ...(first || {}) };
  const root = opts.root;
  if (!root || typeof root.appendChild !== "function") throw new TypeError("mountFileOps needs a root element");

  const store = opts.store || null;
  const state = opts.state || store?.state || {};
  const on = { ...DEFAULT_ON, ...(opts.on || {}) };
  if (!opts.on?.status && typeof opts.onStatus === "function") on.status = opts.onStatus;
  const client = hasVil(opts.api) ? opts.api : createFileApi({
    base: opts.base || "", fetchImpl: opts.fetchImpl || null, header: opts.header || "1",
  });

  // The catalogue is the only thing that knows the ids, so a handed-over one turns hex into KC_LSFT in every
  // export; without it the exports still work, in hex.
  const codes = opts.catalog ? codeIndex(opts.catalog) : null;
  const byId = new Map();
  if (codes) for (const [code, entry] of codes) if (!byId.has(entry.id)) byId.set(entry.id, code);
  const idOf = opts.idOf || ((code) => codes?.get(code)?.id || hexCode(code));
  const labelOf = opts.labelOf || ((code) => codes?.get(code)?.label || hexCode(code));
  const codeOf = opts.codeOf || ((id) => byId.get(id) ?? null);

  const doc = () => store?.doc || state.keymap || [];
  const layerCount = () => store?.layers ?? state.layers ?? doc().length;
  const geometry = () => state.geometry || store?.state?.geometry || null;
  const layerNames = () => ({ ...readLocal(LAYER_NAMES_KEY, {}), ...(opts.layerNames || {}) });
  const stem = () => opts.stem || "keymap";
  const titleOf = () => opts.title || state.geometry?.name || "Keymap";
  const background = () => opts.background !== false;

  async function dynamicEntries() {
    const fromOptions = opts.dynamic || dynamicFromState(state);
    const load = typeof client.loadDynamic === "function" ? client.loadDynamic.bind(client) : null;
    if (!load) return fromOptions;
    const out = { ...fromOptions };
    for (const kind of ["combo", "tap_dance"]) {
      if (Array.isArray(out[kind]) && out[kind].length) continue;
      const rows = await load(kind);
      if (rows) out[kind] = rows;
    }
    return out;
  }

  const statusEl = h("div", { class: "kb-status kbf-status", role: "status", "aria-live": "polite" });
  const say = (message, cls = "") => {
    statusEl.className = `kb-status kbf-status ${cls}`;
    statusEl.textContent = message;
    on.status(message, cls);
  };
  const rejectedEl = h("table", { class: "kbf-rejected", hidden: true });

  root.classList.add("kbf");
  root.innerHTML = "";

  const saveBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => save() }, "Save .vil");
  saveBtn.title = "Save the whole keyboard as a .vil, pretty-printed so a git diff shows the keys that changed";
  const loadBtn = h("button", { type: "button", class: "kb-btn", onclick: () => pickFile() }, "Load .vil");
  loadBtn.title = "Load a .vil into the keyboard; a file from another board asks before it is written";
  const input = h("input", {
    type: "file", accept: ".vil,application/json", class: "kbf-file", "aria-label": "Open a .vil file",
    style: "display:none", onchange: (ev) => onFile(ev),
  });

  const scaleSelect = h("select", { class: "kbf-scale", "aria-label": "PNG scale" },
    ...PRINT_SCALES.map((n) => h("option", { value: String(n), selected: n === DEFAULT_PNG_SCALE ? true : false }, `${n}x`)));
  const bgLabel = h("label", { class: "kbf-bg" },
    h("input", { type: "checkbox", checked: true, "aria-label": "White background" }), "White background");
  const pngOneBtn = h("button", { type: "button", class: "kb-btn", onclick: () => exportPng({ all: false }) }, "PNG current layer");
  const pngAllBtn = h("button", { type: "button", class: "kb-btn", onclick: () => exportPng({ all: true }) }, "PNG all layers");
  const htmlBtn = h("button", { type: "button", class: "kb-btn", onclick: () => sheet("html") }, "Cheat sheet HTML");
  const csvBtn = h("button", { type: "button", class: "kb-btn", onclick: () => sheet("csv") }, "Cheat sheet CSV");

  root.append(
    h("style", {}, PANEL_CSS),
    h("div", { class: "kbf-row", role: "group", "aria-label": "File" }, saveBtn, loadBtn, input),
    h("div", { class: "kbf-row", role: "group", "aria-label": "Print" },
      pngOneBtn, pngAllBtn, scaleSelect, bgLabel, htmlBtn, csvBtn),
    statusEl,
    rejectedEl,
  );

  function pickFile() {
    input.value = "";
    input.click();
  }

  async function onFile(ev) {
    const file = ev?.target?.files?.[0];
    if (!file) return;
    try {
      const text = await readTextFile(file);
      await loadVil(text);
    } catch (exc) {
      say(`Could not read ${file.name}: ${exc.message}`, "err");
    }
  }

  async function save() {
    saveBtn.disabled = true;
    try {
      await saveVilFile({ client, status: say, download: on.download });
    } finally {
      saveBtn.disabled = false;
    }
  }

  async function loadVil(text) {
    loadBtn.disabled = true;
    try {
      const res = await loadVilFile({
        text, client, status: say, confirm: on.confirm,
        onLoaded: (payload, summary) => {
          renderRejected(summary.rejectedRows);
          on.loaded?.(payload, summary);
        },
      });
      if (!res.ok && !res.cancelled) renderRejected(res.payload ? describeLoad(res.payload).rejectedRows : []);
      return res;
    } finally {
      loadBtn.disabled = false;
    }
  }

  function renderRejected(rows = []) {
    rejectedEl.innerHTML = "";
    if (!rows.length) { rejectedEl.hidden = true; return; }
    rejectedEl.hidden = false;
    const head = h("thead", {}, h("tr", {},
      h("th", { scope: "col" }, "Where"), h("th", { scope: "col" }, "Wanted"), h("th", { scope: "col" }, "Keyboard kept")));
    const body = h("tbody", {});
    for (const row of rows) {
      body.append(h("tr", {},
        h("td", {}, row.where),
        h("td", {}, row.want == null ? "-" : String(row.want)),
        h("td", {}, row.read == null ? "-" : String(row.read))));
    }
    rejectedEl.append(head, body);
  }

  function exportPng({ all = false } = {}) {
    const total = layerCount();
    const wanted = all ? Array.from({ length: total }, (_, i) => i) : [store?.layer ?? 0];
    let result;
    try {
      result = pngExport({
        geometry: geometry(),
        keymap: doc(),
        layers: wanted,
        total,
        stem: stem(),
        options: opts.options || [],
        layerNames: layerNames(),
        idOf,
        unit: opts.unit || DEFAULT_UNIT,
        scale: Number(scaleSelect.value) || DEFAULT_PNG_SCALE,
        background: backgroundBox(),
        title: titleOf(),
        uid: state.uid || "",
      }, { createCanvas: opts.createCanvas || null });
    } catch (exc) {
      say(`Could not draw the PNG: ${exc.message}`, "err");
      return null;
    }
    if (!result.dataUrl) { say("Could not draw the PNG: this browser gave no image data", "err"); return null; }
    on.download({ name: result.name, url: result.dataUrl });
    say(`Exported ${result.name} (${result.plan.width}x${result.plan.height})`, "ok");
    return result;
  }

  function backgroundBox() {
    const box = root.querySelector(".kbf-bg input");
    return box ? !!box.checked : background();
  }

  async function sheet(format) {
    let model;
    try {
      model = cheatSheetModel({
        geometry: geometry(),
        keymap: doc(),
        options: opts.options || [],
        layerNames: layerNames(),
        encoderMap: opts.encoderMap || state.encoder_map || null,
        labelOf, idOf, codeOf,
        dynamic: await dynamicEntries(),
        title: titleOf(),
        uid: state.uid || "",
      });
    } catch (exc) {
      say(`Could not build the cheat sheet: ${exc.message}`, "err");
      return null;
    }
    const out = cheatSheet(model, { format });
    const name = `${stem()}-cheat-sheet.${out.ext}`;
    const blob = makeBlob(out.text, out.type);
    on.download(blob
      ? { name, blob }
      : { name, url: `data:text/plain;charset=utf-8,${encodeURIComponent(out.text)}` });
    say(`Exported ${name}`, "ok");
    return { ...out, name, model };
  }

  function refresh() {
    const total = layerCount();
    pngOneBtn.title = `The layer on screen, at ${Number(scaleSelect.value) || DEFAULT_PNG_SCALE}x`;
    pngAllBtn.title = `All ${total} layers, one sheet each`;
    pngAllBtn.disabled = total < 1;
    const keyless = !geometry() || !doc()?.length;
    for (const button of [pngOneBtn, pngAllBtn, htmlBtn, csvBtn]) button.disabled = keyless;
  }

  refresh();
  return {
    element: root,
    client,
    save,
    loadVil,
    loadText: loadVil,
    exportPng,
    cheatSheet: sheet,
    refresh,
    status: say,
    destroy() {
      for (const node of [saveBtn, loadBtn, pngOneBtn, pngAllBtn, htmlBtn, csvBtn]) node.onclick = null;
      input.onchange = null;
      root.classList.remove("kbf");
    },
  };
}
