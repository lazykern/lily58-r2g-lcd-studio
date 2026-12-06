// The keycode picker. Vial has ten tabs and no search field at all; this has the tabs, a fuzzy search that
// spans all of them, recents and pins that survive a reload, and a listbox that is fully keyboard driven.
// Ranking lives in search.js (pure, tested); this file only draws and handles keys.

import { h, readLocal, writeLocal } from "./dom.js";
import { rankEntries } from "./search.js";

export const RECENTS_MAX = 8;
const RECENTS_KEY = "kbRecents";
const PINS_KEY = "kbPins";

// Pure model: what the listbox should show for the current query and tab.
export function trayModel(catalog, { query = "", group = null, recents = [], pins = [] } = {}) {
  const pinSet = new Set(pins);
  if (query) {
    const hits = rankEntries(catalog.groups.flatMap((g) => g.entries.map((e) => ({ ...e, group: g.id }))), query, { recents, pins: pinSet });
    return { searching: true, sections: [{ group: { id: "results", title: `Results (${hits.length})` }, entries: hits.map((x) => x.entry) }] };
  }
  const active = catalog.groups.find((g) => g.id === group) || catalog.groups[0];
  const preferred = rankEntries(active.entries, "", { recents, pins: pinSet }).map((x) => x.entry);
  return { searching: false, group: active.id, sections: [{ group: active, entries: preferred }] };
}

export function mountTray(root, { store, catalog, onPick = null, onStatus = null }) {
  let query = "";
  let group = catalog.groups[0]?.id || null;
  let recents = readLocal(RECENTS_KEY, []);
  let pins = readLocal(PINS_KEY, []);
  let activeId = null;

  root.classList.add("kbt");
  root.innerHTML = "";
  const search = h("input", {
    type: "search", class: "kbt-search", placeholder: "Search keycodes", "aria-label": "Search keycodes",
    "aria-controls": "kbt-list", autocomplete: "off", spellcheck: "false",
  });
  const tabs = h("div", { class: "kbt-tabs", role: "tablist", "aria-label": "Keycode categories" });
  const list = h("div", { class: "kbt-list", id: "kbt-list", role: "listbox", "aria-label": "Keycodes", tabindex: "0" });
  const pinBtn = h("button", { class: "kbt-pin", type: "button", title: "Pin or unpin the highlighted keycode" }, "Pin");
  const count = h("span", { class: "kbt-count", "aria-live": "polite" });

  root.append(h("div", { class: "kbt-head" }, search, pinBtn), tabs, list, count);

  const refreshTabs = () => {
    tabs.innerHTML = "";
    const activeGroup = query ? null : group;
    for (const g of catalog.groups) {
      tabs.append(h("button", {
        type: "button", role: "tab", class: `kbt-tab${g.id === activeGroup ? " on" : ""}`,
        "aria-selected": g.id === activeGroup ? "true" : "false", "data-group": g.id,
        onclick: () => { query = ""; search.value = ""; group = g.id; render(); },
      }, g.title));
    }
    tabs.hidden = !!query;
  };

  const model = () => trayModel(catalog, { query, group, recents, pins });

  function render() {
    refreshTabs();
    const m = model();
    const entries = m.sections.flatMap((s) => s.entries);
    if (!entries.some((e) => e.id === activeId)) activeId = entries[0]?.id ?? null;
    list.innerHTML = "";
    if (!entries.length) {
      list.append(h("div", { class: "kbt-empty", role: "presentation" }, query ? `No keycode matches "${query}"` : "Nothing in this category"));
    }
    for (const section of m.sections) {
      if (m.sections.length > 1 || section.group.id === "results") list.append(h("div", { class: "kbt-group", role: "presentation" }, section.group.title));
      for (const entry of section.entries) {
        const id = `kbt-opt-${entry.id.replace(/[^\w-]/g, "_")}`;
        const pinned = pins.includes(entry.id);
        list.append(h("div", {
          id, role: "option", class: `kbt-opt${entry.hidden ? " hidden-kc" : ""}${pinned ? " pinned" : ""}`,
          "data-id": entry.id, "aria-selected": entry.id === activeId ? "true" : "false",
          "aria-disabled": entry.hidden ? "true" : "false",
          title: entry.title || entry.id, "aria-label": `${entry.label || entry.id}${entry.title ? `, ${entry.title}` : ""}${entry.hidden ? ", needs a firmware feature" : ""}`,
          onclick: () => pick(entry),
        }, h("span", { class: "kbt-label" }, entry.label || entry.id), h("span", { class: "kbt-id" }, entry.id), h("span", { class: "kbt-pinmark", "aria-hidden": "true" }, pinned ? "\u2605" : "")));
      }
    }
    list.setAttribute("aria-activedescendant", activeId ? `kbt-opt-${activeId.replace(/[^\w-]/g, "_")}` : "");
    count.textContent = query ? `${entries.length} match${entries.length === 1 ? "" : "es"}` : `${entries.length} keycodes`;
    pinBtn.textContent = pins.includes(activeId) ? "Unpin" : "Pin";
    pinBtn.disabled = !activeId;
    const active = list.querySelector('[aria-selected="true"]');
    if (active) active.scrollIntoView({ block: "nearest" });
  }

  function move(delta) {
    const opts = [...list.querySelectorAll('[role="option"]')];
    if (!opts.length) return;
    const at = Math.max(0, opts.findIndex((o) => o.dataset.id === activeId));
    const next = opts[Math.max(0, Math.min(opts.length - 1, at + delta))];
    activeId = next.dataset.id;
    render();
  }

  function pick(entry) {
    activeId = entry.id;
    if (entry.hidden) { onStatus?.(`${entry.id} needs a firmware feature this board does not report`, "err"); return; }
    recents = [entry.id, ...recents.filter((id) => id !== entry.id)].slice(0, RECENTS_MAX);
    writeLocal(RECENTS_KEY, recents);
    store.setPendingKeycode(entry.code);
    const applied = store.applyKeycode(entry.code);
    onStatus?.(applied ? `Assigned ${entry.label || entry.id} to ${applied} key${applied === 1 ? "" : "s"}` : "Select a key first", applied ? "ok" : "err");
    onPick?.(entry);
    render();
  }

  search.addEventListener("input", () => { query = search.value.trim(); render(); });
  search.addEventListener("keydown", (ev) => {
    const step = { ArrowDown: 1, ArrowUp: -1, PageDown: 8, PageUp: -8 }[ev.key];
    if (step) { ev.preventDefault(); move(step); return; }
    if (ev.key === "Home" || ev.key === "End") {
      ev.preventDefault();
      const opts = [...list.querySelectorAll('[role="option"]')];
      if (opts.length) { activeId = (ev.key === "Home" ? opts[0] : opts[opts.length - 1]).dataset.id; render(); }
      return;
    }
    if (ev.key === "Enter") {
      const entry = list.querySelector('[aria-selected="true"]');
      if (entry) { ev.preventDefault(); const found = findEntry(catalog, entry.dataset.id); if (found) pick(found); }
      return;
    }
    if (ev.key === "Escape") { ev.stopPropagation(); if (query) { query = ""; search.value = ""; render(); } else search.blur(); }
  });
  // The listbox itself is focusable so Ctrl+F can send you here and then you stay on the arrow keys.
  list.addEventListener("keydown", (ev) => {
    const step = { ArrowDown: 1, ArrowUp: -1, PageDown: 8, PageUp: -8 }[ev.key];
    if (step) { ev.preventDefault(); move(step); return; }
    if (ev.key === "Enter") {
      const entry = list.querySelector('[aria-selected="true"]');
      if (entry) { ev.preventDefault(); const found = findEntry(catalog, entry.dataset.id); if (found) pick(found); }
    }
  });
  pinBtn.addEventListener("click", () => {
    if (!activeId) return;
    pins = pins.includes(activeId) ? pins.filter((id) => id !== activeId) : [activeId, ...pins];
    writeLocal(PINS_KEY, pins);
    render();
  });

  render();
  const unsubscribe = store.subscribe((reason) => { if (reason === "tray") render(); });
  return {
    element: root,
    refresh: render,
    focusSearch() { search.focus(); search.select(); },
    pushRecents(id) { recents = [id, ...recents.filter((x) => x !== id)].slice(0, RECENTS_MAX); writeLocal(RECENTS_KEY, recents); render(); },
    get lists() { return { sections: model().sections }; },
    destroy: unsubscribe,
  };
}

export function findEntry(catalog, id) {
  for (const g of catalog.groups) for (const e of g.entries) if (e.id === id) return { ...e, group: g.id };
  return null;
}

// code -> {label, id}, for the grid legends and the status line.
export function codeIndex(catalog) {
  const map = new Map();
  for (const g of catalog.groups) for (const e of g.entries) if (!map.has(e.code)) map.set(e.code, { label: e.label, id: e.id, group: g.id });
  map.set(0x0001, { label: "TRNS", id: "KC_TRNS", group: "basic" });
  map.set(0x0000, { label: "None", id: "KC_NO", group: "basic" });
  return map;
}
