// Command palette and the shortcut sheet are both *generated* from shortcuts.js: adding a binding there
// gives you a palette entry, a help row, a tooltip and an aria-keyshortcuts attribute for free, which is the
// only way to keep four presentations of the same table from drifting. The test changes the registry and
// checks that both lists change with it.

import { h, readLocal, writeLocal } from "./dom.js";
import { scoreText } from "./search.js";
import { formatKeys } from "./shortcuts.js";

const ORDER = ["Navigation", "Selection", "Edit", "Layers", "File", "Device"];

// Pure: every registry entry that does something is a command. Entries with no keybinding still belong in
// the palette -- that is the point of a palette -- so `keys` is what decides what is shown, not what is listed.
export function buildCommands(registry) {
  return registry
    .filter((entry) => typeof entry.run === "function")
    .map((entry) => ({ id: entry.id, label: entry.label, group: entry.group || "Other", entry }));
}

export function groupCommands(commands) {
  const byGroup = new Map();
  for (const cmd of commands) {
    if (!byGroup.has(cmd.group)) byGroup.set(cmd.group, []);
    byGroup.get(cmd.group).push(cmd);
  }
  const rank = (g) => (ORDER.indexOf(g) < 0 ? ORDER.length : ORDER.indexOf(g));
  return [...byGroup.entries()]
    .sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
    .map(([group, items]) => ({ group, items }));
}

export function filterCommands(commands, query) {
  if (!query) return commands;
  const scored = [];
  commands.forEach((cmd, order) => {
    const best = [scoreText(query, cmd.label), scoreText(query, cmd.id), scoreText(query, cmd.group)]
      .filter((s) => s != null).sort((a, b) => b - a)[0];
    if (best == null) return;
    scored.push({ cmd, order, score: best });
  });
  scored.sort((a, b) => b.score - a.score || a.order - b.order);
  return scored.map((s) => s.cmd);
}

export function mountPalette({ registry, isMac = false, onRun }) {
  let query = "";
  let active = 0;
  const dialog = h("dialog", { class: "kbp", "aria-label": "Command palette" });
  const input = h("input", {
    type: "text", class: "kbp-input", placeholder: "Type a command", autocomplete: "off", spellcheck: "false",
    role: "combobox", "aria-expanded": "true", "aria-controls": "kbp-list", "aria-autocomplete": "list",
    "aria-label": "Command",
  });
  const list = h("div", { class: "kbp-list", id: "kbp-list", role: "listbox", "aria-label": "Commands" });
  const empty = h("div", { class: "kbp-empty" }, "No matching command");
  dialog.append(input, list);
  const recentKey = "kbPaletteRecents";
  let recents = readLocal(recentKey, []);
  let items = [];

  function render() {
    const all = buildCommands(registry);
    // Recents first when there is no query, so the five commands you actually use are one keystroke away.
    const sorted = query ? filterCommands(all, query) : [
      ...all.filter((c) => recents.includes(c.id)).sort((a, b) => recents.indexOf(a.id) - recents.indexOf(b.id)),
      ...all.filter((c) => !recents.includes(c.id)),
    ];
    // Grouping happens before indexing, so `run(active)` and the visual order cannot disagree.
    const groups = groupCommands(sorted);
    items = groups.flatMap((g) => g.items);
    if (active >= items.length) active = Math.max(0, items.length - 1);
    list.innerHTML = "";
    let index = 0;
    for (const { group, items: groupItems } of groups) {
      list.append(h("div", { class: "kbp-group", role: "presentation" }, group));
      for (const cmd of groupItems) {
        const at = index++;
        const keys = formatKeys(cmd.entry, { isMac });
        list.append(h("div", {
          role: "option", id: `kbp-opt-${cmd.id}`, class: `kbp-opt${at === active ? " on" : ""}`,
          "aria-selected": at === active ? "true" : "false", "data-at": at,
          onclick: () => run(at),
        }, h("span", { class: "kbp-label" }, cmd.label), h("span", { class: "kbp-keys" }, keys)));
      }
    }
    list.append(...(items.length ? [] : [empty]));
    input.setAttribute("aria-activedescendant", items.length ? `kbp-opt-${items[active].id}` : "");
    input.setAttribute("aria-expanded", items.length ? "true" : "false");
    list.querySelector(".on")?.scrollIntoView({ block: "nearest" });
  }

  function run(at) {
    const cmd = items[at];
    if (!cmd) return;
    close();
    recents = [cmd.id, ...recents.filter((id) => id !== cmd.id)].slice(0, 6);
    writeLocal(recentKey, recents);
    onRun?.(cmd.entry);
  }

  function open() {
    query = "";
    active = 0;
    input.value = "";
    render();
    if (!dialog.open) dialog.showModal();
    input.focus();
  }
  function close() { if (dialog.open) dialog.close(); }

  input.addEventListener("input", () => { query = input.value.trim(); active = 0; render(); });
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (!items.length) return;
      active = (active + (ev.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
      render();
    } else if (ev.key === "Enter") { ev.preventDefault(); run(active); }
    else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); close(); }
    else if (ev.key === "Home") { ev.preventDefault(); active = 0; render(); }
    else if (ev.key === "End") { ev.preventDefault(); active = Math.max(0, items.length - 1); render(); }
  });
  dialog.addEventListener("cancel", (ev) => { ev.preventDefault(); close(); });

  return { element: dialog, open, close, isOpen: () => dialog.open, render, get items() { return items; } };
}
