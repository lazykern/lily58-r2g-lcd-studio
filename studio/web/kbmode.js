"use strict";
// =====================================================================================================================
// Mode switch: the LCD editor and the keymap editor share one page and one device
// connection. The LCD editor is classic scripts with global state; the keymap pane is an
// ES module, so this file is the single module the page loads and the only place that
// knows about both. The pane is mounted lazily: nobody pays for it unless they open it.
const KB_PANE = "/web/kb/index.js";
const M = { mode: "lcd", pane: null, client: null, mounted: false };

function setMode(mode) {
  M.mode = mode;
  document.body.dataset.mode = mode;
  const lcd = $("#lcdMain"), kb = $("#kbMain");
  if (lcd) lcd.hidden = mode !== "lcd";
  if (kb) kb.hidden = mode !== "kb";
  for (const [id, on] of [["modeLcd", mode === "lcd"], ["modeKb", mode === "kb"]]) {
    const b = document.getElementById(id);
    if (b) { b.setAttribute("aria-selected", String(on)); b.tabIndex = on ? 0 : -1; }
  }
  try { localStorage.setItem("studioMode", mode); } catch {}
  if (mode === "kb") ensureKeymap();
  else if (window.KB?.store) window.KB.store.blur?.();
}

// The catalogue names keycodes for the tray and for exports. A connected keyboard answers it directly;
// otherwise the preview carries the same catalogue built from the checked-in definition.
async function loadCatalog() {
  for (const url of ["/api/kb/catalog", "/api/kb/preview"]) {
    try {
      const r = await fetch(url);
      if (!r.ok) continue;
      const data = await r.json();
      const cat = url.endsWith("preview") ? data.catalog : data;
      if (cat && Array.isArray(cat.groups) && cat.groups.length) return cat;
    } catch {}
  }
  return null;
}

async function ensureKeymap() {
  const root = $("#kbRoot");
  if (!root || M.mounted) return;
  M.mounted = true;
  root.innerHTML = '<p class="kb-loading">Loading the keymap…</p>';
  try {
    const [{ mountKb }, catalog] = await Promise.all([import(KB_PANE), loadCatalog()]);
    const pane = mountKb(root, catalog ? { catalog } : {});
    M.pane = pane;
    window.KB = pane;
  } catch (exc) {
    M.mounted = false;
    root.innerHTML = "";
    const p = document.createElement("p");
    p.className = "kb-error";
    p.textContent = `The keymap editor did not load: ${exc.message}`;
    root.append(p);
  }
}

function wire() {
  $("#modeLcd")?.addEventListener("click", () => setMode("lcd"));
  $("#modeKb")?.addEventListener("click", () => setMode("kb"));
  let start = "lcd";
  try { start = localStorage.getItem("studioMode") === "kb" ? "kb" : "lcd"; } catch {}
  setMode(start);
}

const $ = (s) => document.querySelector(s);
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
else wire();
