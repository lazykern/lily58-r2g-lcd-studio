// The tab strip beside the keymap grid: which tabs exist, which ones this keyboard can have, and the one place
// the four new panels talk to the server.
//
// Vial's order is the order here — Keymap, Macros, Lighting, Settings, then the four dynamic-entry editors — with
// Vial's Layout tab deliberately collapsed into the grid, because our grid already applies layout options live.
// A tab whose capability is missing is not rendered, and `tabModel` still returns it with the sentence that says
// why: selecting it (from the palette, or after a reconnect changes the capabilities) shows that sentence
// instead of an empty panel, and the palette command carries it as its description.
//
// Everything device-facing goes through `createTabsApi`, which is the same policy api.js already follows for
// `/api/kb/state` and `/api/kb/keymap`: try the endpoint, and if it is not there yet fall back to a mock payload
// of the same shape and say so in `.mode`. That is what lets this wave ship before WS4/WS5 have the macro,
// lighting and dynamic *read* endpoints; the write endpoints that do exist (settings, dynamic) are used live.
//
// The endpoint shapes this client expects, so WS4/WS5 can land them:
//   GET  /api/kb/macros                     -> {count, capacity, protocol, slots:[{actions:[tag…]}]}
//   POST /api/kb/macros  {slots, protocol}  -> {ok, applied, rejected:[{index, reason}]}
//   GET  /api/kb/catalog                    -> {…, settings:{supported, tabs:[…], defaults?}}
//   POST /api/kb/settings {changes:[{qsid, value}]}
//   GET  /api/kb/lighting                   -> {lighting, protocol, served:[{id,name}], supported:[id], current, maxBrightness}
//   POST /api/kb/lighting {kind, fields, hsv, mode, speed, persist} -> {ok, persisted, rejected}
//   GET  /api/kb/dynamic?kind=tap_dance     -> {kind, count, entries:[[…]]}
//   POST /api/kb/dynamic {kind, index, entry}

import { h, readLocal, writeLocal } from "./dom.js";
import { mountTray } from "./tray.js";
import { mountDynamic, mockDynamic } from "./dynamic.js";
import { mountKnobs } from "./knobs.js";
import { mountOptions } from "./options.js";
import { mountLighting, mockLighting } from "./lighting.js";
import { mockMacros, mountMacros } from "./macros.js";
import { mockSettings, mountSettings } from "./settings.js";

// Vial's tab order, with two additions at the front: a knob has no matrix position, so it cannot live in the
// keycap grid and needs its own editor, and layout options get a panel because a shifted key is easier to trust
// when you can see the option that moves it.
export const TAB_ORDER = ["keymap", "knobs", "layout", "macros", "lighting", "settings", "tap_dance", "combo",
  "key_override", "alt_repeat"];

export const TAB_LABEL = {
  keymap: "Keymap", knobs: "Knobs", layout: "Layout",
  macros: "Macros", lighting: "Lighting", settings: "Settings",
  tap_dance: "Tap Dance", combo: "Combos", key_override: "Key Overrides", alt_repeat: "Alt Repeat",
};

export const DYNAMIC_TABS = ["tap_dance", "combo", "key_override", "alt_repeat"];

// The Vial protocol versions each feature arrived in (studio/vial/upstream/protocol/constants.py).
export const VIAL_PROTOCOL_DYNAMIC = 4;
export const VIAL_PROTOCOL_KEY_OVERRIDE = 5;

const LIGHTING_KINDS = ["backlight", "rgblight", "vialrgb"];

// The slot counts each dynamic kind needs before its tab means anything. A kind the caller has no count for is
// assumed present: `capabilities.dynamic` is the firmware's own answer, and the exact count is the panel's
// business (`FE 0D` reports four bytes).
const NO_SLOTS = {
  tap_dance: "the firmware reports no tap-dance slots",
  combo: "the firmware reports no combo slots",
  key_override: "the firmware reports no key-override slots",
  alt_repeat: "the firmware reports no alt-repeat slots",
};

export function tabModel(state, { counts = {} } = {}) {
  const caps = state?.capabilities || {};
  const vial = Number(state?.protocol?.vial ?? 0);
  const lighting = typeof caps.lighting === "string" ? caps.lighting : "";
  const dynamicReason = caps.dynamic ? "" : `dynamic entries need Vial protocol ${VIAL_PROTOCOL_DYNAMIC} or newer`;

  return TAB_ORDER.map((id) => {
    let reason = "";
    if (id === "keymap") {
      reason = caps.keymap ? "" : "this firmware does not answer the VIA keymap commands";
    } else if (id === "knobs") {
      reason = state?.encoders ? "" : "this keyboard has no encoders";
    } else if (id === "layout") {
      reason = (state?.geometry?.options || []).length ? "" : "this keyboard's vial.json declares no layout options";
    } else if (id === "macros") {
      reason = caps.macros ? "" : "the firmware reports no macro slots (MACRO_COUNT is 0)";
    } else if (id === "lighting") {
      reason = LIGHTING_KINDS.includes(lighting) ? "" : "this keyboard's vial.json reports no lighting";
    } else if (id === "settings") {
      reason = caps.settings ? "" : `the firmware reports no QMK settings (needs Vial protocol ${VIAL_PROTOCOL_DYNAMIC} or newer)`;
    } else if (id === "key_override") {
      reason = !caps.dynamic ? dynamicReason
        : vial && vial < VIAL_PROTOCOL_KEY_OVERRIDE ? `key overrides need Vial protocol ${VIAL_PROTOCOL_KEY_OVERRIDE} or newer`
          : counts.key_override === 0 ? NO_SLOTS.key_override : "";
    } else if (DYNAMIC_TABS.includes(id)) {
      reason = !caps.dynamic ? dynamicReason : counts[id] === 0 ? NO_SLOTS[id] : "";
    }
    return { id, label: TAB_LABEL[id], hidden: reason !== "", reason };
  });
}

export const visibleTabs = (model) => (model || []).filter((tab) => !tab.hidden).map((tab) => tab.id);

export function tabById(model, id) {
  return (model || []).find((tab) => tab.id === id) || null;
}

export function defaultTab(model) {
  const shown = visibleTabs(model);
  return shown.includes("keymap") ? "keymap" : shown[0] || null;
}

// ---------------------------------------------------------------------------------------------------------------
// the client

export function createTabsApi({
  base = "", fetchImpl = null, header = "1", mock = null, protocol = 6, lighting = "vialrgb",
} = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const data = {
    macros: mockMacros({ protocol }),
    settings: mockSettings(),
    lighting: mockLighting({ lighting, protocol }),
    dynamic: Object.fromEntries(DYNAMIC_TABS.map((kind) => [kind, mockDynamic({ kind })])),
  };
  Object.assign(data, mock || {});

  async function request(path, { method = "GET", body = null } = {}) {
    if (!doFetch) throw new Error("no fetch in this environment");
    const init = { method, headers: { "X-Studio": header, Accept: "application/json" } };
    if (body !== null) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const reply = await doFetch(`${base}${path}`, init);
    const payload = await reply.json().catch(() => null);
    if (!reply.ok || !payload) throw new Error(`${method} ${path} -> ${reply.status}${payload?.error ? `: ${payload.error}` : ""}`);
    return payload;
  }

  async function read(path, fallback) {
    if (api.mode === "mock" && !doFetch) { api.lastError = "no fetch in this environment"; return fallback(); }
    try {
      const payload = await request(path);
      api.mode = "live";
      api.lastError = null;
      return payload;
    } catch (exc) {
      api.mode = "mock";
      api.lastError = exc.message;
      return fallback();
    }
  }

  // A write while the read side is mocked has to be mocked too, or the panel would report a failure that is
  // really an unimplemented endpoint and the review would be noise.
  async function write(path, body, apply) {
    if (api.mode !== "live" || !doFetch) {
      apply?.();
      return { ok: true, applied: 1, skipped: 0, rejected: [], mock: true };
    }
    try {
      return await request(path, { method: "POST", body });
    } catch (exc) {
      return { ok: false, applied: 0, rejected: [], error: exc.message };
    }
  }

  const api = {
    mode: "mock",
    lastError: null,
    data,

    async loadMacros() {
      const payload = await read("/api/kb/macros", () => data.macros);
      data.macros = { ...payload, protocol: payload.protocol ?? protocol };
      return data.macros;
    },
    async saveMacros({ slots, protocol: wire = protocol }) {
      return write("/api/kb/macros", { slots, protocol: wire }, () => { data.macros = { ...data.macros, slots }; });
    },
    async loadSettings() {
      const payload = await read("/api/kb/catalog", () => ({ settings: data.settings }));
      data.settings = payload.settings || data.settings;
      return data.settings;
    },
    async saveSettings(changes) {
      if (!changes.length) return { ok: true, applied: 0, rejected: [] };
      return write("/api/kb/settings", { changes }, () => {
        // Mirror the write into the mock catalogue so a reload does not undo it.
        for (const { qsid, value } of changes) {
          for (const tab of data.settings.tabs || []) {
            for (const field of tab.fields || []) {
              if (field.qsid !== qsid) continue;
              if (field.type === "int") field.value = value;
              else field.value = (((value ?? 0) >> (field.bit || 0)) & 1) === 1;
            }
          }
        }
      });
    },
    async loadLighting() {
      const payload = await read("/api/kb/lighting", () => data.lighting);
      data.lighting = { ...data.lighting, ...payload };
      return data.lighting;
    },
    async saveLighting(payload) {
      return write("/api/kb/lighting", payload, () => {
        data.lighting = {
          ...data.lighting,
          current: {
            ...data.lighting.current,
            on: payload.on,
            hsv: payload.hsv || data.lighting.current?.hsv,
            mode: payload.mode ?? data.lighting.current?.mode,
            speed: payload.speed ?? data.lighting.current?.speed,
            brightness: payload.fields?.brightness ?? data.lighting.current?.brightness,
            effect: payload.fields?.effect ?? data.lighting.current?.effect,
          },
          persisted: !!payload.persist,
        };
      });
    },
    async loadDynamic(kind) {
      const payload = await read(`/api/kb/dynamic?kind=${encodeURIComponent(kind)}`, () => data.dynamic[kind]);
      data.dynamic[kind] = { ...data.dynamic[kind], ...payload, kind };
      return data.dynamic[kind];
    },
    async saveDynamic(kind, index, entry) {
      return write("/api/kb/dynamic", { kind, index, entry }, () => {
        const slots = (data.dynamic[kind].entries || []).slice();
        slots[index] = entry;
        data.dynamic[kind] = { ...data.dynamic[kind], entries: slots };
      });
    },
  };
  return api;
}

// ---------------------------------------------------------------------------------------------------------------
// the keycode picker. The grid's tray is the picker — one search, one set of pins and recents — but its own
// job is "assign to the grid selection", which is not what a macro action or a tap dance field wants. So it is
// mounted against a store shim whose only method that matters is the one the tray calls when you pick.

export function mountKeycodePicker({ catalog, mountTo = null }) {
  let dialog = null;
  let trayRoot = null;
  let settle = () => {};

  // Built on first use: the pane opens on the keymap, and a second tray with a hundred listbox rows is not
  // something to pay for before somebody asks for a keycode.
  function build() {
    if (dialog) return;
    dialog = h("dialog", { class: "kbpick", "aria-label": "Pick a keycode" });
    trayRoot = h("div", { class: "kbpick-tray" });
    const closeBtn = h("button", { type: "button", class: "kb-btn", onclick: () => settle(null) }, "Cancel");
    dialog.append(trayRoot, h("div", { class: "kbpick-foot" }, closeBtn));
    dialog.addEventListener("cancel", (ev) => { ev.preventDefault(); settle(null); });
    // Inside the pane, not on document.body: the dialog is styled with the pane's own custom properties, which a
    // body-level dialog would not inherit (and a dialog with an unresolved var() paints no background at all).
    (mountTo || document.body).append(dialog);
    mountTray(trayRoot, {
      store: { setPendingKeycode() {}, applyKeycode() { return 0; }, subscribe() { return () => {}; } },
      catalog,
      onPick: (entry) => settle({ id: entry.id, code: entry.code }),
    });
  }

  function open() {
    build();
    return new Promise((resolve) => {
      settle = (result) => {
        settle = () => {};
        if (dialog.open) dialog.close();
        resolve(result);
      };
      if (!dialog.open) dialog.showModal();
      const search = trayRoot.querySelector(".kbt-search");
      if (search) { search.value = ""; search.focus(); }
    });
  }

  return {
    open,
    close: () => settle(null),
    get isOpen() { return !!dialog?.open; },
    destroy() { dialog?.remove(); dialog = null; },
  };
}

// ---------------------------------------------------------------------------------------------------------------
// the strip

export function mountTabs({ bar, host, state, catalog, api, labelOf, codeOf, onStatus = null, onShow = null, onLayoutChange = null, tabShortcuts = {} }) {
  // Slot counts: capabilities only say "dynamic entries exist". If the caller knows the counts (state.dynamic,
  // catalog.dynamic or an earlier GET /api/kb/dynamic) they gate the four kinds; otherwise all four show.
  const counts = state?.dynamic?.counts || catalog?.dynamic?.counts || {};
  let model = tabModel(state, { counts });
  let current = defaultTab(model) || "keymap";
  const records = new Map(); // tab id -> {div, panel}; the panel itself is mounted on first activation
  const panelHost = h("div", { class: "kb-panels" });
  host.append(panelHost);
  bar.classList.add("kbtabs");
  bar.setAttribute("role", "tablist");
  bar.setAttribute("aria-label", "Keymap editor tabs");
  bar.setAttribute("aria-orientation", "horizontal");

  const picker = mountKeycodePicker({ catalog, mountTo: bar.closest(".kb") || bar.parentElement || null });

  const panelCtx = {
    state, catalog, api, labelOf, codeOf,
    dom: { h, readLocal, writeLocal },
    protocol: Number(state?.protocol?.vial ?? 6),
    lighting: state?.capabilities?.lighting || "",
    pickKeycode: () => picker.open(),
    onStatus,
  };

  // Every available tab gets its panel element up front, empty and hidden. `aria-controls` on a tab has to name
  // something that exists, and an id that only appears the first time you visit the tab is not that.
  function record(id) {
    if (records.has(id)) return records.get(id);
    const div = h("div", {
      class: "kb-panel", role: "tabpanel", id: `kb-panel-${id}`, "aria-labelledby": `kb-tab-${id}`,
      tabindex: "-1", hidden: true,
    });
    const entry = { div, panel: null };
    records.set(id, entry);
    panelHost.append(div);
    return entry;
  }

  function mountPanel(id) {
    const entry = record(id);
    if (entry.panel) return entry;
    // The knob and layout panels take their callbacks as one `on` object; the rest of the pane passes them flat.
    if (id === "knobs" || id === "layout") {
      const mount = id === "knobs" ? mountKnobs : mountOptions;
      entry.panel = mount({
        root: entry.div, store: panelCtx.store || null, state, api,
        on: {
          labelOf, status: onStatus, pickKeycode: () => picker.open(),
          changed: typeof onLayoutChange === "function" ? onLayoutChange : null,
        },
      });
    }
    else if (id === "macros") entry.panel = mountMacros(entry.div, panelCtx);
    else if (id === "lighting") entry.panel = mountLighting(entry.div, panelCtx);
    else if (id === "settings") entry.panel = mountSettings(entry.div, panelCtx);
    else if (DYNAMIC_TABS.includes(id)) entry.panel = mountDynamic(entry.div, panelCtx, id);
    return entry;
  }

  for (const id of visibleTabs(model)) if (id !== "keymap") record(id);

  function renderBar() {
    // Only the selected tab is a tab stop, so a rebuild gives focus back to that one -- restoring the previously
    // focused tab would leave the roving tabindex pointing at a tab that is no longer selected.
    const hadFocus = bar.contains(document.activeElement);
    bar.innerHTML = "";
    for (const tab of model) {
      if (tab.hidden) continue; // hidden with the reason kept in the model: the palette can still explain it
      const selected = tab.id === current;
      const button = h("button", {
        type: "button", role: "tab", class: `kbtab${selected ? " on" : ""}`, id: `kb-tab-${tab.id}`,
        "data-tab": tab.id, "aria-selected": selected ? "true" : "false",
        "aria-controls": `kb-panel-${tab.id}`, tabindex: selected ? "0" : "-1",
        onclick: () => select(tab.id),
        onkeydown: (ev) => onTabKey(ev, tab.id),
      }, TAB_LABEL[tab.id]);
      // Tooltip and aria-keyshortcuts come from the one registry, like every other button in the pane.
      const hint = tabShortcuts[tab.id];
      if (hint) {
        button.title = `${hint.label} (${hint.keys})`;
        if (hint.aria) button.setAttribute("aria-keyshortcuts", hint.aria);
      }
      bar.append(button);
    }
    if (hadFocus) bar.querySelector(`[data-tab="${current}"]`)?.focus();
  }

  // Arrow keys move between the tabs that are on screen, wrapping at both ends; Home and End jump to the ends.
  // Activation follows focus, so one press opens the tab -- but focus stays on the strip, or the second press
  // would land somewhere inside the first panel and nobody could arrow past it.
  function onTabKey(ev, id) {
    const order = visibleTabs(model);
    const at = order.indexOf(id);
    const move = { ArrowRight: 1, ArrowLeft: -1, Home: -order.length, End: order.length }[ev.key];
    if (move == null) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(id); }
      return;
    }
    ev.preventDefault();
    select(order[(at + move + order.length) % order.length], { focusPanel: false });
  }

  function hideAll(except) {
    for (const [id, entry] of records) entry.div.hidden = id !== except;
    panelHost.querySelector(".kb-reason")?.remove();
  }

  function showReason(tab, focusPanel = true) {
    // "Hidden" and "silent" are different things: an unavailable tab says why in one line instead of showing an
    // empty panel, and the palette command carries the same sentence.
    hideAll(null);
    const line = h("div", { class: "kb-panel kb-reason", role: "tabpanel", tabindex: "-1" },
      h("p", {}, h("b", {}, `${TAB_LABEL[tab.id]}: `), tab.reason));
    panelHost.append(line);
    if (focusPanel) line.focus();
  }

  async function select(id, { focusPanel = true } = {}) {
    const tab = tabById(model, id);
    if (!tab) { onStatus?.(`There is no ${id} tab`, "err"); return false; }
    current = id;
    renderBar();
    if (tab.hidden) {
      showReason(tab, focusPanel);
      onStatus?.(`${TAB_LABEL[id]}: ${tab.reason}`, "err");
      onShow?.(id);
      return false;
    }
    if (id === "keymap") {
      hideAll(null);
      onShow?.(id);
      onStatus?.("Keymap");
      return true;
    }
    const entry = mountPanel(id);
    if (!entry?.panel) return false;
    hideAll(id);
    onShow?.(id);
    await entry.panel.load?.();
    if (focusPanel) entry.panel.focus?.();
    onStatus?.(`${TAB_LABEL[id]}${entry.panel.dirty ? " (unsaved changes)" : ""}`);
    return true;
  }

  // The strip is drawn before anything is selected: the pane opens on the keymap view, which index.js owns.
  renderBar();

  return {
    element: bar,
    panelHost,
    picker,
    get model() { return model; },
    get current() { return current; },
    // A reconnect can change what the firmware supports; the strip follows, and a tab that went away cannot stay
    // selected.
    setCapabilities(next) {
      model = tabModel(next, { counts: next?.dynamic?.counts || counts });
      for (const id of visibleTabs(model)) if (id !== "keymap") record(id);
      if (tabById(model, current)?.hidden) current = defaultTab(model) || "keymap";
      renderBar();
    },
    showTab: (id) => select(id),
    async saveCurrent() {
      const panel = records.get(current)?.panel;
      if (!panel?.save) { onStatus?.("Nothing on this tab to save"); return false; }
      return panel.save();
    },
    resetCurrent() {
      const panel = records.get(current)?.panel;
      if (!panel?.reset) { onStatus?.("Nothing on this tab to reset"); return false; }
      return panel.reset();
    },
    // The panel currently on screen, for the registry's own verbs.
    active() { return records.get(current)?.panel || null; },
    focusCurrent() {
      if (current === "keymap") return false;
      records.get(current)?.panel?.focus?.();
      return true;
    },
    focusBar() { (bar.querySelector('[aria-selected="true"]') || bar).focus(); },
    destroy() {
      for (const [, entry] of records) entry.panel?.destroy?.();
      picker.destroy();
      panelHost.remove();
    },
  };
}
