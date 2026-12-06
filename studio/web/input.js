"use strict";
// =====================================================================================================================
// clipboard: elements travel as JSON on the system clipboard (works across tabs and reloads); pasting an
// image from another app adds it as an image, pasting plain text adds a Text element
const isTyping = (t) => (t.isContentEditable || /INPUT|TEXTAREA|SELECT/.test(t.tagName)) && t.type !== "checkbox" && t.type !== "range";
const clipJson = (els) => JSON.stringify({ lcdStudio: 1, elements: els.map(clone) });

function copySel(cut = false, clipboardData = null) {
  const els = selEls(); if (!els.length) return false;
  if (cut && els.some((e) => e.locked)) { warnLocked(); return false; }
  S.clipboard = els.map(clone);
  if (clipboardData) clipboardData.setData("text/plain", clipJson(els));
  else navigator.clipboard?.writeText(clipJson(els)).catch(() => {});
  if (cut) deleteSel();
  status(`${cut ? "Cut" : "Copied"} ${els.length > 1 ? `${els.length} elements` : elName(els[0])}`, "ok");
  return true;
}

// at: screen pixel to center the pasted element(s) on (context menu), else offset so they don't hide their source
function pasteElements(els, side = S.side, at = null) {
  const list = S.doc.screens[side].elements, groups = new Map(), added = [];
  for (const src of els) {
    if (!src || !TYPES[src.type]) continue;
    if (src.type === "image" && !S.images[src.asset]) { status("That image isn't in this studio's library; drop the file in instead", "err"); continue; }
    const el = { ...clone(src), id: uid() };
    if (el.group) { if (!groups.has(el.group)) groups.set(el.group, "g" + uid()); el.group = groups.get(el.group); }
    clampEl(el); added.push(el);
  }
  if (!added.length) return;
  const scr = S.doc.screens[side], boxes = added.map((el) => drawEl(new Raster([0, 0, 0]), el, scr).box);
  if (at) {
    const u = unionBox(boxes), dx = Math.round(at.x - (u.x + u.w / 2)), dy = Math.round(at.y - (u.y + u.h / 2));
    for (const el of added) { el.x += dx; el.y += dy; clampEl(el); }
  } else {
    for (let i = 0; i < 20 && added.every((el) => list.some((o) => o.type === el.type && o.x === el.x && o.y === el.y)); i++) for (const el of added) { el.x += 6; el.y += 6; clampEl(el); }
  }
  list.push(...added); commit(); selectMany(side, added.map((e) => e.id));
  status(`Pasted ${added.length > 1 ? `${added.length} elements` : elName(added[0])}`, "ok");
}

document.addEventListener("copy", (e) => { if (!isTyping(e.target) && !$("dialog[open]") && copySel(false, e.clipboardData)) e.preventDefault(); });
document.addEventListener("cut", (e) => { if (!isTyping(e.target) && !$("dialog[open]") && copySel(true, e.clipboardData)) e.preventDefault(); });
document.addEventListener("paste", (e) => {
  if (isTyping(e.target) || $("dialog[open]")) return;
  const files = [...e.clipboardData.files].filter((f) => f.type.startsWith("image/"));
  e.preventDefault();
  if (files.length) { addImages(files.map((f, i) => (f.name && f.name !== "image.png" ? f : new File([f], `pasted-${i + 1}.png`, { type: f.type })))); return; }
  const text = e.clipboardData.getData("text/plain");
  try { const d = JSON.parse(text); if (d && d.lcdStudio === 1) { pasteElements(d.elements); return; } } catch {}
  if (text.trim()) { addElement("text", S.side, { text: cps(text.trim().split("\n")[0], MAX_TEXT) }); return; }
  if (S.clipboard) pasteElements(S.clipboard);
});

// right-click menu on the screens
function closeMenu() { $("#ctxMenu")?.remove(); }
function openMenu(ev, side, at) {
  closeMenu();
  const el = getEl(S.sel), other = side === "left" ? "right" : "left";
  const item = (label, keys, fn, disabled = false) => h("button", { disabled, onclick: () => { closeMenu(); fn(); } }, h("span", {}, label), h("span", { class: "k" }, keys));
  const m = h("div", { id: "ctxMenu", class: "ctx", oncontextmenu: (e) => e.preventDefault() },
    el ? [
      item("Cut", "Ctrl+X", () => copySel(true)),
      item("Copy", "Ctrl+C", () => copySel()),
    ] : null,
    item("Paste here", "Ctrl+V", () => pasteElements(S.clipboard, side, at), !S.clipboard),
    el ? [
      h("hr"),
      item(el.locked ? "Unlock" : "Lock", "", () => setLock(!el.locked)),
      item("Duplicate", "Ctrl+D", () => duplicateSel()),
      item(`Copy to ${other} screen`, "", () => duplicateSel(other)),
      item("Draw on top", "]", () => moveOrder(1)),
      item("Draw behind", "[", () => moveOrder(-1)),
      h("hr"),
      item("Delete", "Del", deleteSel),
    ] : null);
  document.body.append(m);
  const r = m.getBoundingClientRect();
  m.style.left = Math.min(ev.clientX, innerWidth - r.width - 8) + "px";
  m.style.top = Math.min(ev.clientY, innerHeight - r.height - 8) + "px";
}
document.addEventListener("pointerdown", (e) => { if (!e.target.closest("#ctxMenu, #fileBtn")) closeMenu(); });
window.addEventListener("blur", closeMenu);

// =====================================================================================================================
// keyboard shortcuts
document.addEventListener("keydown", (e) => {
  if (document.body.dataset.mode === "kb") return;  // the keymap pane owns the keyboard there
  const typing = isTyping(e.target);
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key === "Enter" && !$("dialog[open]")) { e.preventDefault(); doBuild(); return; }
  if (typing || $("dialog[open]")) return;
  if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
  if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); redo(); return; }
  if (mod && e.key.toLowerCase() === "d") { e.preventDefault(); duplicateSel(); return; }
  if (e.key === "Escape") { closeMenu(); select(null); return; }
  if (mod && e.key.toLowerCase() === "a") { e.preventDefault(); selectMany(S.side, S.doc.screens[S.side].elements.map((x) => x.id)); return; }
  if (!S.sel) return;
  if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); deleteSel(); return; }
  if (e.key === "[") { moveOrder(-1); return; }
  if (e.key === "]") { moveOrder(1); return; }
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
  if (d) {
    e.preventDefault(); const els = unlocked(), k = e.shiftKey ? (S.grid.on ? S.grid.size : 10) : 1;
    if (!els.length) return warnLocked();
    if (e.altKey) { const rs = els.filter((x) => RESIZABLE.has(x.type)); for (const x of rs) { x.w += d[0] * k; x.h += d[1] * k; clampEl(x); } if (rs.length) { commit(S.sel.id + "resize"); renderAll(); } return; }
    for (const x of els) { x.x += d[0] * k; x.y += d[1] * k; clampEl(x); }
    commit(S.sel.id + "nudge"); renderScreens(); syncInspectorXY();
  }
});

// grid + PNG export
function saveGrid() { try { localStorage.setItem("lcdGrid", JSON.stringify(S.grid)); } catch {} }
function exportPng() {
  const sc = 4, pad = 28, gap = 56, bez = 10, label = 30, cw = W * sc + 2 * bez;
  const c = document.createElement("canvas"); c.width = pad * 2 + gap + 2 * cw; c.height = pad * 2 + label + H * sc + 2 * bez;
  const ctx = c.getContext("2d");
  ctx.fillStyle = "#0c0e14"; ctx.fillRect(0, 0, c.width, c.height);
  ctx.imageSmoothingEnabled = false; ctx.font = "600 15px system-ui, sans-serif"; ctx.textAlign = "center";
  SIDES.forEach((side, i) => {
    const x = pad + i * (cw + gap), y = pad + label;
    ctx.fillStyle = "#8b93a7"; ctx.fillText(side.toUpperCase(), x + cw / 2, pad + 12);
    ctx.fillStyle = "#05060a"; ctx.strokeStyle = "#232836"; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.roundRect(x, y, cw, H * sc + 2 * bez, 12); ctx.fill(); ctx.stroke();
    ctx.drawImage($(`.stage[data-side="${side}"] .lcd`), x + bez, y + bez, W * sc, H * sc);
  });
  c.toBlob((blob) => { const a = h("a", { href: URL.createObjectURL(blob), download: "lily58-lcd-mockup.png" }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000); status("Saved lily58-lcd-mockup.png", "ok"); });
}

