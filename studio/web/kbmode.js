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

async function ensureKeymap() {
  const root = $("#kbRoot");
  if (!root || M.mounted) return;
  M.mounted = true;
  root.innerHTML = '<p class="kb-loading">Loading the keymap…</p>';
  try {
    const [{ mountKb }, catalog] = await Promise.all([
      import(KB_PANE),
      fetch("/api/kb/catalog").then((r) => (r.ok ? r.json() : null)).catch(() => null),
    ]);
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
