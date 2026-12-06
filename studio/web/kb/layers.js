// Layer bar. Vial has ten anonymous layers and never let anyone name one (three feature requests closed as
// "no"); names are host-side, live in localStorage and never touch the keyboard. The counts come from the
// document, so the bar also tells you which layers are actually populated.

import { h, readLocal, writeLocal } from "./dom.js";
import { KC_NO, KC_TRNS } from "./store.js";

const NAMES_KEY = "kbLayerNames";

// Pure: what the bar shows. `assigned` counts keys that do something on this layer (not KC_NO, not KC_TRNS).
export function layerView(store, names = {}) {
  const out = [];
  for (let l = 0; l < store.layers; l++) {
    let assigned = 0, total = 0;
    for (let r = 0; r < store.rows; r++) for (let c = 0; c < store.cols; c++) {
      if (!store.hasKey(r, c)) continue;
      total++;
      const code = store.keycode(l, r, c);
      if (code !== KC_NO && code !== KC_TRNS) assigned++;
    }
    out.push({
      index: l,
      name: names[l] || "",
      label: names[l] || `Layer ${l}`,
      assigned, total,
      current: l === store.layer,
    });
  }
  return out;
}

export function mountLayers(root, { store }) {
  let names = readLocal(NAMES_KEY, {});
  let renaming = null;
  root.classList.add("kbl");
  root.setAttribute("role", "tablist");
  root.setAttribute("aria-label", "Layers");
  // Layer tabs sit above the grid and are reachable with Tab, so the arrow-key model of the grid stays intact.
  const save = () => writeLocal(NAMES_KEY, names);

  function render() {
    // The tabs are rebuilt from state, so a re-render must not drop the keyboard user's focus.
    const focusedLayer = root.contains(document.activeElement) ? document.activeElement.closest("[data-layer]")?.dataset.layer : null;
    root.innerHTML = "";
    for (const view of layerView(store, names)) {
      const selected = view.current;
      const tab = h("div", { class: `kbl-tab${selected ? " on" : ""}`, "data-layer": view.index },
        h("button", {
          type: "button", role: "tab", class: "kbl-pick",
          "aria-selected": selected ? "true" : "false",
          "aria-label": `${view.label}, ${view.assigned} of ${view.total} keys defined`,
          "data-layer": view.index,
          onclick: () => store.setLayer(view.index),
        }, h("span", { class: "kbl-name" }, view.label), h("span", { class: "kbl-count" }, `${view.assigned}/${view.total}`)),
        h("button", {
          type: "button", class: "kbl-rename", title: `Rename ${view.label}`, "aria-label": `Rename ${view.label}`,
          onclick: () => { renaming = view.index; render(); },
        }, "\u270e"));
      if (renaming === view.index) {
        const input = h("input", {
          type: "text", class: "kbl-input", value: view.name, "aria-label": `Layer ${view.index} name`, maxlength: "24",
          onkeydown: (ev) => {
            if (ev.key === "Enter") { ev.preventDefault(); commit(input.value); }
            else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); renaming = null; render(); }
          },
          onblur: () => { if (renaming === view.index) commit(input.value); },
        });
        tab.replaceChildren(input);
        queueMicrotask(() => { input.focus(); input.select(); });
      }
      root.append(tab);
    }
    if (focusedLayer != null) root.querySelector(`.kbl-pick[data-layer="${focusedLayer}"]`)?.focus();
  }

  function commit(value) {
    const text = String(value || "").trim().slice(0, 24);
    if (renaming == null) return;
    if (text) names[renaming] = text; else delete names[renaming];
    renaming = null;
    save();
    render();
  }

  render();
  const unsubscribe = store.subscribe((reason) => { if (reason !== "tray") render(); });
  return {
    element: root,
    getNames: () => ({ ...names }),
    setNames(next) { names = { ...next }; save(); render(); },
    refresh: render,
    destroy: unsubscribe,
  };
}
