// The generated shortcut sheet, replacing the prose paragraph that used to live in index.html. Same registry
// as the key handler, so the sheet cannot promise a binding that does not exist or miss one that does.

import { h } from "./dom.js";
import { groupCommands } from "./palette.js";
import { formatKeys } from "./shortcuts.js";

const SCOPE_NOTE = {
  global: "Anywhere in the keymap pane",
  editor: "Keymap pane",
  grid: "Grid focused",
};

export function buildHelpSheet(registry, { isMac = false } = {}) {
  const rows = registry
    .filter((entry) => typeof entry.run === "function")
    .map((entry) => ({
      id: entry.id,
      label: entry.label,
      group: entry.group || "Other",
      scope: entry.when,
      scopeNote: SCOPE_NOTE[entry.when] || entry.when,
      keys: formatKeys(entry, { isMac }),
      keysArray: formatKeys(entry, { isMac }).split(" / "),
    }));
  return groupCommands(rows);
}

export function mountHelp({ registry, isMac = false }) {
  const dialog = h("dialog", { class: "kbh", "aria-labelledby": "kbh-title" });
  const body = h("div", { class: "kbh-body" });
  const closeBtn = h("button", { type: "button", class: "kbh-close", onclick: () => dialog.close() }, "Close");
  dialog.append(
    h("h2", { class: "kbh-title", id: "kbh-title" }, "Keyboard shortcuts"),
    h("p", { class: "kbh-note" }, "Single-key shortcuts only fire while a key in the grid has focus, so typing in a field never changes layers."),
    body,
    h("div", { class: "kbh-foot" }, closeBtn),
  );

  function render() {
    body.innerHTML = "";
    for (const { group, items } of buildHelpSheet(registry, { isMac })) {
      const tbody = h("tbody", {});
      for (const row of items) {
        tbody.append(h("tr", {},
          h("td", {}, row.label),
          h("td", {}, ...(row.keysArray.length ? row.keysArray.map((k, i) => [i ? " / " : "", h("kbd", {}, k)]) : [h("em", {}, "no binding")])),
          h("td", { class: "kbh-scope" }, row.scopeNote)));
      }
      body.append(h("table", { class: "kbh-table" },
        h("caption", {}, group),
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Action"), h("th", { scope: "col" }, "Keys"), h("th", { scope: "col" }, "Where"))),
        tbody));
    }
  }

  render();
  dialog.addEventListener("cancel", (ev) => { ev.preventDefault(); dialog.close(); });
  return {
    element: dialog,
    render,
    open() { render(); if (!dialog.open) dialog.showModal(); closeBtn.focus(); },
    close() { if (dialog.open) dialog.close(); },
    isOpen: () => dialog.open,
  };
}
