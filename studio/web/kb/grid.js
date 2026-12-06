// The keycap grid. DOM, never canvas: the LCD preview can be a bitmap because nobody focuses a bitmap, but the
// key grid needs focus, hit-testing, ARIA and text, and reimplementing those by hand is how canvas editors end
// up unusable with a screen reader. Layout is a pure function of `geometry` (key units, rot around rx/ry) so
// the contract test can prove one cell per key and no overlaps without a DOM.

import { h } from "./dom.js";

const DEG = Math.PI / 180;

export function rotatePoint(px, py, ox, oy, deg) {
  if (!deg) return { x: px, y: py };
  const cos = Math.cos(deg * DEG), sin = Math.sin(deg * DEG);
  const dx = px - ox, dy = py - oy;
  return { x: ox + dx * cos - dy * sin, y: oy + dx * sin + dy * cos };
}

// A key's rectangle is described in its own rotated frame; rx/ry is the pivot in the parent frame (KLE style).
export function cellQuad(cell) {
  const { x, y, w, h, rot = 0, rx = 0, ry = 0 } = cell;
  return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]].map(([px, py]) => rotatePoint(px, py, rx, ry, rot));
}

function project(points, ax, ay) {
  let min = Infinity, max = -Infinity;
  for (const p of points) {
    const v = p.x * ax + p.y * ay;
    if (v < min) min = v;
    if (v > max) max = v;
  }
  return [min, max];
}

// Separating-axis test for convex quads; `eps` keeps touching edges (which keyboards are full of) from
// counting as overlaps.
export function quadsOverlap(a, b, eps = 1e-9) {
  for (const poly of [a, b]) {
    for (let i = 0; i < poly.length; i++) {
      const p = poly[i], q = poly[(i + 1) % poly.length];
      const ax = -(q.y - p.y), ay = q.x - p.x;
      const len = Math.hypot(ax, ay);
      if (!len) continue;
      const [a1, a2] = project(a, ax / len, ay / len);
      const [b1, b2] = project(b, ax / len, ay / len);
      if (a2 <= b1 + eps || b2 <= a1 + eps) return false;
    }
  }
  return true;
}

export function findOverlaps(cells) {
  const quads = cells.map(cellQuad);
  const out = [];
  for (let i = 0; i < cells.length; i++) {
    for (let j = i + 1; j < cells.length; j++) {
      if (quadsOverlap(quads[i], quads[j])) out.push([cells[i], cells[j]]);
    }
  }
  return out;
}

// CONTRACTS.md: `alt: [[optionIndex, value], ...]` marks the positions this key takes under a layout option.
// `alts` is the parallel array of that geometry. Until definition.py says otherwise we treat `alt` as a
// position override only: presence gating would make cells vanish mid-edit, which is worse than a key that
// looks stale for one frame.
function positionOf(key, options) {
  const pairs = key.alt || [];
  const alts = key.alts || [];
  for (let i = 0; i < pairs.length && i < alts.length; i++) {
    const [optionIndex, value] = pairs[i];
    if (options[optionIndex] === value) return { ...key, ...alts[i] };
  }
  return key;
}

export function layoutCells(geometry, { options = [] } = {}) {
  const seen = new Map();
  for (const raw of geometry?.keys || []) {
    // A knob has no matrix position (row/col are null, index/direction address it), so it has
    // no place in the keycap grid. Knobs get their own control once the encoder map is editable.
    if (raw.encoder != null && (raw.row == null || raw.col == null)) continue;
    const key = positionOf(raw, options);
    const id = `${key.row}:${key.col}`;
    if (seen.has(id)) continue; // one cell per matrix position, first one wins
    seen.set(id, {
      row: key.row, col: key.col, x: key.x, y: key.y, w: key.w, h: key.h,
      rot: key.rot || 0, rx: key.rx || 0, ry: key.ry || 0,
      labels: key.labels || [], encoder: key.encoder ?? null,
    });
  }
  return [...seen.values()].sort((a, b) => a.row - b.row || a.col - b.col);
}

// ---------------------------------------------------------------------------------------------------------------
// rendering (the element helper is the same one core.js uses, in its own module so the pane has no globals)
const STATE_TEXT = { dirty: "changed, not pushed", pending: "writing", rejected: "rejected" };

export function cellAriaLabel(cell, { layer, layers, label, state, reason }) {
  const bits = [`Layer ${layer + 1} of ${layers}`, `row ${cell.row + 1}`, `column ${cell.col + 1}`, label];
  if (cell.encoder != null) bits.push(`knob ${cell.encoder + 1}`);
  if (state !== "clean") bits.push(STATE_TEXT[state] ? `${STATE_TEXT[state]}${reason ? `: ${reason}` : ""}` : state);
  return bits.join(", ");
}

// store: the object from store.js. labelOf(keycode, {transparent}) -> display text.
export function mountGrid(root, { store, labelOf }) {
  const cells = layoutCells(store.state.geometry);
  const byRow = new Map();
  root.innerHTML = "";
  if (!cells.length) {
    root.append(h("p", { class: "kbg-empty" }, "This keyboard sends no layout, so there is nothing to show."));
    return { cells, paint() {}, focusRoving() {}, destroy() {} };
  }
  root.classList.add("kbg");
  root.setAttribute("role", "grid");
  root.setAttribute("aria-multiselectable", "true");
  root.setAttribute("aria-label", "Keymap");
  root.style.setProperty("--kb-unit", "var(--kb-unit-base, 44px)");
  // Explicit size in key units: the container can then scroll instead of squashing the board, and the aspect
  // ratio follows the geometry rather than whatever the cells happen to sum to.
  root.style.width = `calc(${store.state.geometry.width} * var(--kb-unit))`;
  root.style.height = `calc(${store.state.geometry.height} * var(--kb-unit))`;

  const nodes = new Map();
  for (const cell of cells) {
    const id = `${cell.row}:${cell.col}`;
    if (!byRow.has(cell.row)) {
      const rowEl = h("div", { class: "kbg-row", role: "row" });
      byRow.set(cell.row, rowEl);
    }
    const pos = (v) => `calc(${v} * var(--kb-unit))`;
    const node = h("div", {
      class: `kbc${cell.encoder != null ? " kbc-enc" : ""}`,
      role: "gridcell",
      tabindex: "-1",
      "data-cell": id,
      style: [
        `left:${pos(cell.x)}`, `top:${pos(cell.y)}`, `width:${pos(cell.w)}`, `height:${pos(cell.h)}`,
        cell.rot ? `transform:rotate(${cell.rot}deg)` : "",
        cell.rot ? `transform-origin:${pos(cell.rx - cell.x)} ${pos(cell.ry - cell.y)}` : "",
      ].filter(Boolean).join(";"),
    }, h("span", { class: "kbc-label" }), h("span", { class: "kbc-badge", "aria-hidden": "true" }), h("span", { class: "kbc-legend" }));
    byRow.get(cell.row).append(node);
    nodes.set(id, { node, cell });
  }
  for (const [row, rowEl] of byRow) { rowEl.setAttribute("aria-rowindex", String(row + 1)); root.append(rowEl); }
  for (const { node, cell } of nodes.values()) node.setAttribute("aria-colindex", String(cell.col + 1));

  function paint() {
    const focus = store.focusCell && store.focusCell.layer === store.layer ? store.focusCell : null;
    const first = cells[0];
    const roving = focus ? `${focus.row}:${focus.col}` : `${first.row}:${first.col}`;
    for (const [id, { node, cell }] of nodes) {
      const { code, transparent } = store.resolve(store.layer, cell.row, cell.col);
      const state = store.cellState(store.layer, cell.row, cell.col);
      const reason = store.rejectionReason(store.layer, cell.row, cell.col);
      const label = labelOf(code, { transparent });
      node.querySelector(".kbc-label").textContent = label;
      const legend = cell.labels && cell.labels[0] ? cell.labels[0] : "";
      node.querySelector(".kbc-legend").textContent = legend && legend !== label ? legend : "";
      node.querySelector(".kbc-badge").textContent = { dirty: "\u2022", pending: "\u2026", rejected: "!" }[state] || "";
      node.className = `kbc${cell.encoder != null ? " kbc-enc" : ""}${transparent ? " kbc-trns" : ""}`;
      node.dataset.state = state;
      node.dataset.layer = String(store.layer);
      node.setAttribute("aria-selected", store.isSelected(store.layer, cell.row, cell.col) ? "true" : "false");
      node.setAttribute("tabindex", id === roving ? "0" : "-1");
      node.setAttribute("aria-label", cellAriaLabel(cell, { layer: store.layer, layers: store.layers, label, state, reason }));
      node.title = `${label}${state === "rejected" && reason ? ` - rejected: ${reason}` : ""}`;
      node.dataset.code = String(code);
    }
  }

  // One handler for the whole grid: click selects, shift+click extends, ctrl/cmd+click toggles. Pointer, not
  // click, so text selection never starts on the keycaps.
  root.addEventListener("pointerdown", (ev) => {
    const node = ev.target.closest("[data-cell]");
    if (!node) return;
    ev.preventDefault();
    const [row, col] = node.dataset.cell.split(":").map(Number);
    const mode = ev.shiftKey ? "range" : (ev.ctrlKey || ev.metaKey) ? "toggle" : "replace";
    store.select(store.layer, row, col, mode);
    node.focus();
  });
  root.addEventListener("focusin", (ev) => {
    const node = ev.target.closest("[data-cell]");
    if (!node) return;
    const [row, col] = node.dataset.cell.split(":").map(Number);
    store.focus(store.layer, row, col);
    for (const other of nodes.values()) other.node.setAttribute("tabindex", other.node === node ? "0" : "-1");
  });

  // Keyboard moves focus; scroll the roving cell into view so arrows work on a board wider than the pane.
  function focusRoving() {
    const focus = store.focusCell;
    const id = focus && focus.layer === store.layer ? `${focus.row}:${focus.col}` : `${cells[0].row}:${cells[0].col}`;
    const target = nodes.get(id)?.node;
    if (target && document.activeElement !== target) {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  paint();
  const unsubscribe = store.subscribe((reason) => {
    paint();
    if (reason === "selection" && root.contains(document.activeElement)) focusRoving();
  });
  return { cells, paint, focusRoving, destroy: unsubscribe };
}
