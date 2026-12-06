// The document the pane edits, and the journal that tracks it. Two stacks, deliberately:
// undo/redo move the *document* (what you see and can keep editing), and an explicit push converges the
// *device* (what the keyboard actually has). Vial writes on every click, so its Ctrl+Z cannot exist; here a
// cell is clean, dirty, pending or rejected and none of those states are lost by pressing undo.
// Kept free of DOM so tests/kb_contract.mjs can drive it under node if it ever needs to.

export const KC_NO = 0x0000;
export const KC_TRNS = 0x0001;

export const cellKey = (layer, row, col) => `${layer}:${row}:${col}`;
export function parseCellKey(key) {
  const [layer, row, col] = key.split(":").map(Number);
  return { layer, row, col };
}
const sortCells = (cells) => cells.slice().sort((a, b) => a.layer - b.layer || a.row - b.row || a.col - b.col);
const clone = (v) => structuredClone(v);

export function createStore(state, { api = null, coalesceMs = 800, now = () => Date.now() } = {}) {
  const device = clone(state.keymap);
  let doc = clone(state.keymap);
  let layer = 0;
  let sel = new Set();
  let anchor = null;
  let focusCell = null;
  const pending = new Set();
  const rejected = new Map();
  const undo = [], redo = [];
  let lastCommit = { key: null, t: 0 };
  let clipboard = null;
  let pendingKeycode = null;
  const listeners = new Set();
  // Positions with geometry: arrows have to step over the gaps in a split keyboard, not into them. A decal has
  // a matrix cell but no keycap, so it is not somewhere the cursor can land.
  const present = new Set((state.geometry?.keys || []).filter((k) => !k.decal).map((k) => `${k.row},${k.col}`));

  const store = {
    state,
    get doc() { return doc; },
    get layer() { return layer; },
    get layers() { return state.layers; },
    get rows() { return state.rows; },
    get cols() { return state.cols; },
    get selection() { return sortCells([...sel].map(parseCellKey)); },
    get anchor() { return anchor ? parseCellKey(anchor) : null; },
    get focusCell() { return focusCell ? parseCellKey(focusCell) : null; },
    get pendingKeycode() { return pendingKeycode; },
    get clipboard() { return clipboard; },
    get canUndo() { return undo.length > 0; },
    get canRedo() { return redo.length > 0; },
    get lastError() { return store._lastError; },
    _lastError: null,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },

    keycode(lyr, row, col) { return doc[lyr]?.[row]?.[col] ?? KC_NO; },
    hasKey(row, col) { return present.has(`${row},${col}`); },

    // KC_TRNS shows what the key below does; that is the one legend people actually need while editing.
    resolve(lyr, row, col) {
      let at = lyr, code = store.keycode(lyr, row, col), transparent = false;
      while (code === KC_TRNS && at > 0) { at -= 1; code = store.keycode(at, row, col); transparent = true; }
      return { code, layer: at, transparent };
    },

    cellState(lyr, row, col) {
      const key = cellKey(lyr, row, col);
      if (rejected.has(key)) return "rejected";
      if (pending.has(key)) return "pending";
      return device[lyr]?.[row]?.[col] !== doc[lyr]?.[row]?.[col] ? "dirty" : "clean";
    },
    rejectionReason(lyr, row, col) { return rejected.get(cellKey(lyr, row, col)) || null; },
    dirtyCells() {
      const out = [];
      for (let l = 0; l < state.layers; l++) for (let r = 0; r < state.rows; r++) for (let c = 0; c < state.cols; c++) {
        if (device[l][r][c] !== doc[l][r][c]) out.push({ layer: l, row: r, col: c, keycode: doc[l][r][c] });
      }
      return out;
    },
    changes() { return store.dirtyCells(); },
    get pendingCount() { return pending.size; },
    get rejectedCount() { return rejected.size; },

    setLayer(next) {
      const wanted = Math.max(0, Math.min(state.layers - 1, next));
      if (wanted === layer) return false;
      layer = wanted;
      sel = new Set([...sel].filter((k) => parseCellKey(k).layer === layer));
      anchor = null;
      if (focusCell) { const { row, col } = parseCellKey(focusCell); focusCell = cellKey(layer, row, col); }
      store.notify("layer");
      return true;
    },

    isSelected(lyr, row, col) { return sel.has(cellKey(lyr, row, col)); },

    // mode: "replace" (click), "toggle" (ctrl+click), "range" (shift+click)
    select(lyr, row, col, mode = "replace") {
      // Selecting a cell on another layer means you are looking at that layer.
      if (lyr !== layer) { layer = lyr; sel = new Set(); anchor = null; }
      const key = cellKey(lyr, row, col);
      if (mode === "toggle") {
        sel.has(key) ? sel.delete(key) : sel.add(key);
        anchor = sel.size ? key : null;
      } else if (mode === "range" && anchor && parseCellKey(anchor).layer === lyr) {
        const from = parseCellKey(anchor);
        sel = new Set();
        for (const cell of store.rangeCells(from, { layer: lyr, row, col })) sel.add(cellKey(cell.layer, cell.row, cell.col));
      } else {
        sel = new Set([key]);
        anchor = key;
      }
      focusCell = key;
      store.notify("selection");
    },
    setSelection(cells) {
      sel = new Set(cells.map((c) => cellKey(c.layer, c.row, c.col)));
      anchor = sel.size ? [...sel].pop() : null;
      focusCell = anchor;
      store.notify("selection");
    },
    rangeCells(a, b) {
      const l = a.layer;
      const [r1, r2] = [Math.min(a.row, b.row), Math.max(a.row, b.row)];
      const [c1, c2] = [Math.min(a.col, b.col), Math.max(a.col, b.col)];
      const out = [];
      for (let r = r1; r <= r2; r++) for (let c = c1; c <= c2; c++) if (store.hasKey(r, c)) out.push({ layer: l, row: r, col: c });
      return out;
    },
    clearSelection() {
      if (!sel.size) return false;
      sel = new Set(); anchor = null;
      store.notify("selection");
      return true;
    },
    // Ctrl+A twice: the layer, then the whole board.
    selectAll() {
      const layerCells = store.rangeCells({ layer, row: 0, col: 0 }, { layer, row: state.rows - 1, col: state.cols - 1 });
      const allLayers = sel.size > 0 && [...sel].every((k) => parseCellKey(k).layer === layer)
        && layerCells.every((c) => sel.has(cellKey(c.layer, c.row, c.col)));
      if (!allLayers) { store.setSelection(layerCells); return "layer"; }
      const whole = [];
      for (let l = 0; l < state.layers; l++) whole.push(...store.rangeCells({ layer: l, row: 0, col: 0 }, { layer: l, row: state.rows - 1, col: state.cols - 1 }));
      store.setSelection(whole);
      return "board";
    },

    // Arrow keys step through positions that exist, so a split board's gaps do not swallow the focus.
    move(dr, dc, extend = false) {
      const from = focusCell ? parseCellKey(focusCell) : { layer, row: 0, col: 0 };
      let row = from.row, col = from.col;
      for (let step = 0; step < Math.max(state.rows, state.cols); step++) {
        row = Math.max(0, Math.min(state.rows - 1, row + dr));
        col = Math.max(0, Math.min(state.cols - 1, col + dc));
        if (store.hasKey(row, col) || (row === from.row && col === from.col)) break;
      }
      const target = { layer: from.layer, row, col };
      focusCell = cellKey(target.layer, target.row, target.col);
      if (extend && anchor) {
        const a = parseCellKey(anchor);
        sel = new Set(store.rangeCells(a, target).map((c) => cellKey(c.layer, c.row, c.col)));
      } else {
        sel = new Set([cellKey(target.layer, target.row, target.col)]);
        anchor = cellKey(target.layer, target.row, target.col);
      }
      store.notify("selection");
      return target;
    },
    focus(lyr, row, col) { focusCell = cellKey(lyr, row, col); },

    setPendingKeycode(kc) { pendingKeycode = kc; store.notify("tray"); },

    // -----------------------------------------------------------------------------------------------------
    // edits. `coalesce` is the key document.js uses too: repeated nudges inside 800 ms become one undo step.
    setKeycodes(cells, { coalesce = null } = {}) {
      if (!cells.length) return 0;
      const before = JSON.stringify(doc);
      let changed = 0;
      for (const { layer: l, row, col, keycode } of cells) {
        if (doc[l]?.[row]?.[col] === keycode) continue;
        doc[l][row][col] = keycode & 0xffff;
        rejected.delete(cellKey(l, row, col));
        changed++;
      }
      if (!changed) return 0;
      store.commit(before, coalesce);
      store.notify("doc");
      return changed;
    },
    setKeycode(lyr, row, col, keycode, opts) { return store.setKeycodes([{ layer: lyr, row, col, keycode }], opts); },
    applyKeycode(keycode) {
      const cells = sel.size ? store.selection : (focusCell ? [parseCellKey(focusCell)] : []);
      if (!cells.length) return 0;
      return store.setKeycodes(cells.map((c) => ({ ...c, keycode })), { coalesce: `assign:${keycode}` });
    },
    clearSelected() {
      const cells = sel.size ? store.selection : (focusCell ? [parseCellKey(focusCell)] : []);
      if (!cells.length) return 0;
      return store.setKeycodes(cells.map((c) => ({ ...c, keycode: KC_NO })), { coalesce: "clear" });
    },

    copy(cut = false) {
      const cells = store.selection;
      if (!cells.length) return 0;
      const r0 = Math.min(...cells.map((c) => c.row)), c0 = Math.min(...cells.map((c) => c.col));
      clipboard = cells.map((c) => ({ dr: c.row - r0, dc: c.col - c0, layer: c.layer, keycode: store.keycode(c.layer, c.row, c.col) }));
      if (cut) store.clearSelected();
      store.notify("clipboard");
      return clipboard.length;
    },
    cut() { return store.copy(true); },
    paste() {
      if (!clipboard || !clipboard.length) return 0;
      const target = focusCell ? parseCellKey(focusCell) : (store.selection[0] || { layer, row: 0, col: 0 });
      const outs = [];
      for (const piece of clipboard) {
        const row = target.row + piece.dr, col = target.col + piece.dc;
        if (row >= state.rows || col >= state.cols) continue;
        outs.push({ layer: target.layer, row, col, keycode: piece.keycode });
      }
      if (!outs.length) return 0;
      const n = store.setKeycodes(outs, { coalesce: "paste" });
      store.setSelection(outs);
      return n;
    },
    // Mod+D fills the selection with the anchor's keycode: the usual "this key everywhere" edit.
    duplicate() {
      const at = anchor ? parseCellKey(anchor) : (focusCell ? parseCellKey(focusCell) : null);
      if (!at) return 0;
      const keycode = store.keycode(at.layer, at.row, at.col);
      const cells = (sel.size ? store.selection : [at]).filter((c) => !(c.layer === at.layer && c.row === at.row && c.col === at.col));
      if (!cells.length) return 0;
      return store.setKeycodes(cells.map((c) => ({ ...c, keycode })), { coalesce: "duplicate" });
    },

    commit(before, coalesce) {
      const after = JSON.stringify(doc);
      const t = now();
      if (coalesce && lastCommit.key === coalesce && t - lastCommit.t < coalesceMs && undo.length) {
        undo[undo.length - 1].after = after;
      } else {
        undo.push({ before, after });
        if (undo.length > 200) undo.shift();
      }
      redo.length = 0;
      lastCommit = { key: coalesce, t };
    },
    undo() {
      const step = undo.pop();
      if (!step) return false;
      redo.push(step);
      doc = JSON.parse(step.before);
      lastCommit = { key: null, t: 0 };
      pending.clear();
      store.afterHistory();
      return true;
    },
    redo() {
      const step = redo.pop();
      if (!step) return false;
      undo.push(step);
      doc = JSON.parse(step.after);
      lastCommit = { key: null, t: 0 };
      pending.clear();
      store.afterHistory();
      return true;
    },
    afterHistory() {
      if (sel.size && ![...sel].some((k) => parseCellKey(k).layer === layer)) sel = new Set();
      store.notify("history");
    },

    // Pull the device's values back over the document; the edit history is kept so this is undoable.
    revert() {
      const before = JSON.stringify(doc);
      doc = clone(device);
      rejected.clear();
      pending.clear();
      store.commit(before, null);
      store.notify("doc");
    },

    // One request for every dirty cell. The device copy only moves for cells the keyboard accepted, so a
    // rejected cell stays dirty and visible instead of pretending it worked.
    async push() {
      const changes = store.changes();
      if (!changes.length) return { ok: true, applied: 0, rejected: [] };
      if (!api) throw new Error("no api");
      for (const c of changes) { pending.add(cellKey(c.layer, c.row, c.col)); rejected.delete(cellKey(c.layer, c.row, c.col)); }
      store.notify("pending");
      let res;
      try {
        res = await api.pushKeymap(changes);
      } catch (e) {
        res = { ok: false, applied: 0, rejected: [], error: e.message };
      }
      const failed = new Map((res.rejected || []).map((r) => [cellKey(r.layer, r.row, r.col), r.reason || "rejected"]));
      for (const c of changes) {
        pending.delete(cellKey(c.layer, c.row, c.col));
        const why = failed.get(cellKey(c.layer, c.row, c.col));
        if (why) rejected.set(cellKey(c.layer, c.row, c.col), why);
        else if (!res.error) device[c.layer][c.row][c.col] = c.keycode;
      }
      store._lastError = res.error || null;
      store.notify("device");
      return res;
    },

    notify(reason) { for (const fn of listeners) fn(reason, store); },
  };
  return store;
}
