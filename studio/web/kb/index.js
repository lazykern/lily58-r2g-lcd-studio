// The keymap pane, assembled. This is the only file that knows about all the others: it loads state (live or
// from mock.js), builds the store, mounts the grid, tray, layer bar, palette and help sheet, and dispatches
// keys through the registry. It deliberately imports nothing from studio/web/*.js -- the LCD editor and this
// pane share a page but not globals, and either one must be able to load without the other.

import { createApi } from "./api.js";
import { h } from "./dom.js";
import { mountGrid } from "./grid.js";
import { mountHelp } from "./help.js";
import { mountLayers } from "./layers.js";
import { MOCK_CATALOG } from "./mock.js";
import { mountPalette } from "./palette.js";
import { REGISTRY, ariaKeyshortcuts, formatKeys, resolve } from "./shortcuts.js";
import { TAB_ORDER, createTabsApi, mountTabs } from "./tabs.js";
import { mountFileOps } from "./fileops.js";
import { HELD_CLASS, LAST_CLASS, mountMatrix } from "./matrix.js";
import { KC_NO, createStore } from "./store.js";
import { codeIndex, findEntry, mountTray } from "./tray.js";

export const isMacPlatform = (nav = globalThis.navigator) =>
  /mac|iphone|ipad|ipod/i.test(nav?.platform || nav?.userAgentData?.platform || nav?.userAgent || "");

const isTyping = (target, ev) => {
  if (!target || ev?.isComposing) return true;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") && !/^(checkbox|range|radio|color|file)$/.test(target.type || "");
};

const ENTRY = (id) => REGISTRY.find((e) => e.id === id);

export async function mountKb(root, { api = null, catalog = MOCK_CATALOG, isMac = isMacPlatform() } = {}) {
  const client = api || createApi();
  const state = await client.loadState();
  const store = createStore(state, { api: client });
  const codes = codeIndex(catalog);
  const labelOf = (code) => {
    const hit = codes.get(code);
    return hit ? hit.label : `0x${code.toString(16).padStart(4, "0")}`;
  };
  // The macros and dynamic-entry editors keep a keycode as both halves (id for `.vil` and the API, code for the
  // wire), so they need the reverse of `codeIndex`, and the catalogue is the only thing that knows it.
  const codeOf = (id) => {
    const hit = findEntry(catalog, id);
    return hit ? hit.code : null;
  };

  root.classList.add("kb");
  root.innerHTML = "";
  const statusEl = h("div", { class: "kb-status", role: "status", "aria-live": "polite" });
  const layerBar = h("div", { class: "kb-layers" });
  const gridWrap = h("div", { class: "kb-gridwrap" });
  const gridEl = h("div", { class: "kb-grid" });
  const side = h("div", { class: "kb-side" });
  const trayRoot = h("div", { class: "kb-tray" });
  const undoBtn = h("button", { type: "button", class: "kb-btn", onclick: () => run("edit.undo") }, "Undo");
  const redoBtn = h("button", { type: "button", class: "kb-btn", onclick: () => run("edit.redo") }, "Redo");
  const pushBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => ctx.push() }, "Push");
  const revertBtn = h("button", { type: "button", class: "kb-btn", onclick: () => ctx.revert() }, "Revert");
  const shortcutsBtn = h("button", { type: "button", class: "kb-btn", onclick: () => ctx.openHelp() }, "Shortcuts");
  const paletteBtn = h("button", { type: "button", class: "kb-btn", onclick: () => ctx.openPalette() }, "Commands");
  const head = h("header", { class: "kb-head" },
    h("div", { class: "kb-title" },
      h("b", {}, "Keymap"),
      h("span", { class: "kb-badge", "data-mode": client.mode }, client.mode)),
    undoBtn, redoBtn, h("span", { class: "kb-sep" }), pushBtn, revertBtn, h("span", { class: "kb-sep" }),
    shortcutsBtn, paletteBtn, statusEl);

  // The tab strip sits above the view it changes, like Vial's, and the keymap view is one of the views: the layer
  // bar and the grid belong to it, so switching to Macros hides them instead of leaving a dead grid behind.
  const tabBar = h("div", { class: "kbtabs" });
  const panelWrap = h("div", { class: "kb-views" });
  // Vial keeps `.vil` in a menu and the matrix tester on its own tab. We keep files beside the grid, because
  // saving is a keyboard-configuration task and not a separate mode, and the tester folds into the keymap view so
  // the highlight lands on the same keycaps you are editing.
  const fileBar = h("div", { class: "kbx-filebar" });
  const matrixRoot = h("div", { class: "kb-matrix" });
  const keymapView = h("div", {
    class: "kb-view", role: "tabpanel", id: "kb-panel-keymap", "aria-labelledby": "kb-tab-keymap", tabindex: "-1",
  }, layerBar, fileBar, h("div", { class: "kb-main" }, gridWrap, side), matrixRoot);
  panelWrap.hidden = true;
  root.append(head, tabBar, keymapView, panelWrap);
  gridWrap.append(gridEl);
  side.append(trayRoot);

  function status(msg, cls = "") { statusEl.className = `kb-status ${cls}`; statusEl.textContent = msg; }

  // ---- generated tooltips: every header button borrows its label and key hint from the registry ------------
  for (const [btn, id] of [[undoBtn, "edit.undo"], [redoBtn, "edit.redo"], [pushBtn, "kb.push"], [revertBtn, "kb.revert"],
    [shortcutsBtn, "help.open"], [paletteBtn, "palette.open"]]) {
    const entry = ENTRY(id);
    if (!entry) continue;
    btn.title = `${entry.label} (${formatKeys(entry, { isMac })})`;
    btn.setAttribute("aria-keyshortcuts", ariaKeyshortcuts(entry, { isMac }));
  }

  const grid = mountGrid(gridEl, { store, labelOf });
  // Every grid-scoped binding is a character or arrow key that only works here; publishing them on the grid
  // itself is what makes screen readers announce the shortcut when the grid takes focus.
  gridEl.setAttribute("aria-keyshortcuts", REGISTRY.filter((e) => e.when === "grid")
    .map((e) => ariaKeyshortcuts(e, { isMac })).join(" "));

  const layers = mountLayers(layerBar, { store });
  const tray = mountTray(trayRoot, {
    store, catalog, onStatus: (msg, cls) => status(msg, cls),
    onPick: (entry) => status(`Picked ${entry.label || entry.id}; Enter applies it to the selection`),
  });
  const palette = mountPalette({ registry: REGISTRY, isMac, onRun: (entry) => entry.run(ctx, null) });
  const help = mountHelp({ registry: REGISTRY, isMac });
  root.append(palette.element, help.element);

  const ctx = {
    store,
    layer: () => store.layer,
    setLayer(next) {
      if (store.setLayer(next)) status(`Layer ${store.layer + 1}${layers.getNames()[store.layer] ? ` - ${layers.getNames()[store.layer]}` : ""}`);
    },
    undo() { status(store.undo() ? "Undo" : "Nothing to undo"); },
    redo() { status(store.redo() ? "Redo" : "Nothing to redo"); },
    copy() { const n = store.copy(); status(n ? `Copied ${n} key${n === 1 ? "" : "s"}` : "Select a key first", n ? "ok" : ""); },
    cut() { const n = store.cut(); status(n ? `Cut ${n} key${n === 1 ? "" : "s"}` : "Select a key first", n ? "ok" : ""); },
    paste() { const n = store.paste(); status(n ? `Pasted ${n} key${n === 1 ? "" : "s"}` : "Nothing to paste", n ? "ok" : ""); },
    duplicate() { const n = store.duplicate(); status(n ? `Filled ${n} key${n === 1 ? "" : "s"}` : "Select more than one key first"); },
    selectAll() {
      const which = store.selectAll();
      status(which === "layer" ? `Selected layer ${store.layer + 1}` : "Selected the whole board");
    },
    applyPending() {
      if (store.pendingKeycode == null) { status("Pick a keycode in the tray first", "err"); return; }
      const n = store.applyKeycode(store.pendingKeycode);
      status(n ? `Applied to ${n} key${n === 1 ? "" : "s"}` : "Select a key first", n ? "ok" : "err");
    },
    clearSelection() {
      const n = store.clearSelected();
      status(n ? `Cleared ${n} key${n === 1 ? "" : "s"}` : "Select a key first");
    },
    move(dr, dc, extend) { store.move(dr, dc, extend); grid.focusRoving(); },
    focusSearch() { tray.focusSearch(); },
    openPalette() { palette.open(); },
    toggleMatrix() {
      const on = matrix?.toggle?.();
      status(on ? "Listening to the keyboard" : "Stopped listening", on ? "ok" : "");
      return on;
    },
    openHelp() { help.open(); },
    // Tabs: the strip itself handles arrows; these three are what the registry and the palette call.
    showTab(id) { return tabs.showTab(id); },
    saveTab() { return tabs.saveCurrent(); },
    resetTab() { return tabs.resetCurrent(); },
    macroAddAction() { return macroVerb("addAction", "action added"); },
    macroCopyAction() { return macroVerb("copyAction", "action copied"); },
    macroDeleteAction() { return macroVerb("deleteAction", "action deleted"); },
    macroMoveAction(delta) { return macroVerb(delta < 0 ? "moveActionUp" : "moveActionDown", "action moved"); },
    async settingDefaults() {
      if (tabs.current !== "settings") await tabs.showTab("settings");
      const panel = tabs.active();
      if (!panel || typeof panel.defaults !== "function") { status("The Settings tab is not available", "err"); return false; }
      const done = await panel.defaults();
      status(done ? "Wrote the firmware's default settings" : "Could not reset the settings", done ? "ok" : "err");
      return done;
    },
    // One Escape level per press: overlay, then selection, then nothing. Never two things at once.
    escapeOne() {
      if (palette.isOpen()) { palette.close(); return true; }
      if (help.isOpen()) { help.close(); return true; }
      if (tabs.picker.isOpen) { tabs.picker.close(); return true; }
      const openDialog = document.querySelector("dialog[open]");
      if (openDialog) { openDialog.close(); return true; }
      if (store.clearSelection()) { status("Selection cleared"); return true; }
      return false;
    },
    async push() {
      const n = store.changes().length;
      if (!n) { status("Nothing to push", ""); return; }
      const res = await store.push();
      if (res.error) { status(`Push failed: ${res.error}`, "err"); return; }
      status(res.rejected.length
        ? `Pushed ${res.applied}, ${res.rejected.length} rejected`
        : `Pushed ${res.applied} change${res.applied === 1 ? "" : "s"}`, res.rejected.length ? "err" : "ok");
    },
    revert() { store.revert(); status("Reverted to the keyboard state"); },
    // The .vil format needs vil.py (wave 9); until then this exports the document the server would write.
    save() {
      const doc = { uid: state.uid, layers: store.layers, rows: store.rows, cols: store.cols, layout_options: state.layout_options, keymap: store.doc };
      const blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
      const a = h("a", { href: URL.createObjectURL(blob), download: `keymap-${state.uid.slice(0, 8)}.json` });
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      status("Saved keymap JSON (a .vil export lands with vil.py)", "ok");
    },
    open() { status("Open needs the .vil loader (wave 9)", "err"); },
  };
  const run = (id) => { const entry = ENTRY(id); if (entry) entry.run(ctx, null); };

  // ---- keyboard ------------------------------------------------------------------------------------------
  function paneActive() {
    if (!root.isConnected) return false;
    const active = document.activeElement;
    return !active || active === document.body || root.contains(active);
  }
  function scopeNow() {
    const active = document.activeElement;
    return active && active.closest('[role="gridcell"]') && root.contains(active) ? "grid" : "editor";
  }
  function onKeydown(ev) {
    if (!paneActive()) return;
    if (ev.isComposing || ev.keyCode === 229) return; // IME composition is not a shortcut
    const entry = resolve(REGISTRY, ev, { scope: scopeNow(), isMac });
    if (!entry) return;
    // Typing in a field keeps the text field's own keys (undo, copy, Enter, arrows) and only lets the global
    // scope through, which is what makes Ctrl+K reachable from the keycode search box.
    if (isTyping(ev.target, ev) && entry.when !== "global") return;
    ev.preventDefault();
    ev.stopPropagation();
    entry.run(ctx, ev);
  }
  document.addEventListener("keydown", onKeydown);

  // ---- fit the board to the pane -------------------------------------------------------------------------
  const fit = () => {
    const width = gridWrap.clientWidth - 24;
    if (width <= 0) return;
    const unit = Math.max(24, Math.min(58, width / (state.geometry?.width || 14)));
    root.style.setProperty("--kb-unit-base", `${Math.floor(unit)}px`);
  };
  const ro = typeof ResizeObserver === "function" ? new ResizeObserver(fit) : null;
  ro?.observe(gridWrap);

  // ---- tabs beside the grid ------------------------------------------------------------------------------------
  const tabShortcuts = {};
  for (const id of TAB_ORDER) {
    const entry = ENTRY(`tab.${id}`);
    if (entry) tabShortcuts[id] = { label: entry.label, keys: formatKeys(entry, { isMac }), aria: ariaKeyshortcuts(entry, { isMac }) };
  }
  const tabs = mountTabs({
    bar: tabBar, host: panelWrap, state, catalog, labelOf, codeOf, tabShortcuts,
    api: createTabsApi({ protocol: Number(state.protocol?.vial ?? 6), lighting: state.capabilities?.lighting || "" }),
    onStatus: (msg, cls) => status(msg, cls),
    // A layout-option write changes where keys physically are, so the board is rebuilt from the bitfield the
    // firmware read back rather than left showing the old case.
    onLayoutChange({ value }) {
      if (!Number.isInteger(value)) return;
      state.layout_options = value;
      grid.rebuild();
    },
    onShow(id) {
      const keymap = id === "keymap";
      keymapView.hidden = !keymap;
      panelWrap.hidden = keymap;
      if (keymap) { fit(); grid.focusRoving(); }
    },
  });

  // One verb, one status line: the macro panel owns what "the selected action" means.
  async function macroVerb(method, done) {
    if (tabs.current !== "macros") await tabs.showTab("macros");
    const panel = tabs.active();
    if (!panel || typeof panel[method] !== "function") { status("The Macros tab is not available", "err"); return false; }
    const result = panel[method]();
    status(result ? `Macro: ${done}` : "Nothing selected in this macro", result ? "ok" : "err");
    return !!result;
  }

  function renderChrome() {
    const dirty = store.changes().length;
    pushBtn.textContent = dirty ? `Push ${dirty}` : "Push";
    pushBtn.disabled = dirty === 0;
    undoBtn.disabled = !store.canUndo;
    redoBtn.disabled = !store.canRedo;
    revertBtn.disabled = dirty === 0;
    root.dataset.dirty = String(dirty);
    root.dataset.mode = client.mode;
    head.querySelector(".kb-badge").dataset.mode = client.mode;
  }
  const unsubscribe = store.subscribe(() => renderChrome());
  renderChrome();
  fit();
  status(client.mode === "live" ? `Connected: ${state.half} half, ${store.layers} layers`
    : client.mode === "preview"
      ? `Preview: the layout from vial.json${state.keymapFrom ? `, keycodes from ${state.keymapFrom}` : ""}, ${store.layers} layers.${client.connectError ? ` No keyboard: ${client.connectError}` : " Plug in to edit."}`
      : `Mock mode: ${client.lastError || "no server"}`);

  // ---- files: save/load .vil, PNG, cheat sheet --------------------------------------------------------------
  // The exports need the catalogue to print KC_LSFT instead of 0x12: without it they still work, in hex.
  const fileOps = mountFileOps({
    root: fileBar, api: client, store, state, on: { status },
    catalog: state.catalog || null, codeOf, idOf: (code) => grid.idOf?.(code) || null,
  });

  // ---- matrix: the tester and the highlight on the grid -----------------------------------------------------
  // Not auto-started: the server caps concurrent streams, so a page load should not consume one. `Listen` opens it,
  // and while it is open one painter per animation frame marks held keys and flashes the newest strike.
  let matrix = null;
  try {
    matrix = mountMatrix({ root: matrixRoot, api: client, store, state, on: status });
    const paintMarks = () => {
      if (!matrix) return;
      const view = matrix.marks();
      for (const el of gridEl.querySelectorAll("[data-cell]")) {
        const id = el.dataset.cell;
        el.classList.toggle(HELD_CLASS, view.ids?.includes(id) ?? view.cells?.some((c) => c.id === id && c.state === "held"));
        el.classList.toggle(LAST_CLASS, view.lastMark?.id === id || view.last === id);
      }
    };
    const originalPaint = matrix.paint?.bind(matrix);
    if (originalPaint) {
      matrix.paint = (...args) => { const out = originalPaint(...args); paintMarks(); return out; };
    }
  } catch (exc) {
    matrixRoot.append(h("p", { class: "kb-note" }, `The matrix tester did not load: ${exc.message}`));
  }

  const api2 = {
    root, store, grid, tray, layers, palette, help, tabs, ctx, client, run, fileOps, matrix,
    destroy() {
      document.removeEventListener("keydown", onKeydown);
      unsubscribe();
      ro?.disconnect();
      matrix?.destroy?.();
      fileOps?.destroy?.();
      grid.destroy();
      tray.destroy();
      layers.destroy();
      tabs.destroy();
    },
  };
  globalThis.KB = api2;
  return api2;
}

export { REGISTRY, KC_NO, findEntry };
