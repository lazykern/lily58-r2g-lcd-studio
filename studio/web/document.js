"use strict";
// =====================================================================================================================
// document ops
function getEl(ref) { if (!ref) return null; return S.doc.screens[ref.side].elements.find((e) => e.id === ref.id) || null; }
// Selection = primary element (S.sel, what the inspector edits) + S.extra (more ids on the same screen). Elements sharing
// a `group` always select together; `locked` elements can be selected but not moved, resized or deleted.
const selIds = () => (S.sel ? [S.sel.id, ...S.extra] : []);
const selEls = () => (S.sel ? selIds().map((id) => getEl({ side: S.sel.side, id })).filter(Boolean) : []);
const isSelected = (side, id) => !!S.sel && S.sel.side === side && (S.sel.id === id || S.extra.includes(id));
function groupIds(side, id) {
  const el = getEl({ side, id });
  return el && el.group ? S.doc.screens[side].elements.filter((e) => e.group === el.group).map((e) => e.id) : [id];
}
function select(ref, { toggle = false } = {}) {
  if (!ref) { S.sel = null; S.extra = []; renderAll(); return; }
  S.side = ref.side;
  if (toggle && S.sel && S.sel.side === ref.side) {
    const ids = selIds(), gids = groupIds(ref.side, ref.id);
    const next = gids.every((g) => ids.includes(g)) ? ids.filter((i) => !gids.includes(i)) : [...new Set([...ids, ...gids])];
    S.sel = next.length ? { side: ref.side, id: next[next.length - 1] } : null;
    S.extra = next.filter((i) => S.sel && i !== S.sel.id);
  } else {
    S.sel = ref; S.extra = groupIds(ref.side, ref.id).filter((i) => i !== ref.id);
  }
  renderAll();
}
function selectMany(side, ids) {
  const all = [...new Set(ids.flatMap((i) => groupIds(side, i)))];
  S.side = side; S.sel = all.length ? { side, id: all[all.length - 1] } : null; S.extra = all.slice(0, -1);
  renderAll();
}
const unlocked = () => selEls().filter((e) => !e.locked);
function warnLocked() { status("Locked: unlock it first (Lock button in the inspector or the right-click menu)", "err"); }

function commit(key = null) {
  const snapStr = JSON.stringify(S.doc);
  const now = Date.now();
  if (key && S.lastCommit.key === key && now - S.lastCommit.t < 800 && S.undo.length) S.undo[S.undo.length - 1].after = snapStr;
  else S.undo.push({ before: S.current, after: snapStr });
  if (S.undo.length > 200) S.undo.shift();
  S.redo = []; S.current = snapStr; S.lastCommit = { key, t: now };
  scheduleSave(); updateUndoButtons();
}
function undo() { const u = S.undo.pop(); if (!u) return; S.redo.push(u); S.doc = JSON.parse(u.before); S.current = u.before; afterHistory(); }
function redo() { const u = S.redo.pop(); if (!u) return; S.undo.push(u); S.doc = JSON.parse(u.after); S.current = u.after; afterHistory(); }
function afterHistory() { if (S.sel && !getEl(S.sel)) S.sel = null; S.extra = S.sel ? S.extra.filter((i) => getEl({ side: S.sel.side, id: i })) : []; S.lastCommit = { key: null, t: 0 }; scheduleSave(); renderAll(); }
function updateUndoButtons() { $("#undoBtn").disabled = !S.undo.length; $("#redoBtn").disabled = !S.redo.length; }

let saveTimer = null;
function scheduleSave() { clearTimeout(saveTimer); saveTimer = setTimeout(saveNow, 500); }
async function saveNow() {
  clearTimeout(saveTimer);
  try { const r = await api("PUT", "/api/layout", S.doc); S.layoutHashes = { hash: r.hash, content: r.content }; renderLiveBadge(); }
  catch (e) { status("Autosave failed: " + e.message, "err"); }
}

async function pingFw(quiet = true) {
  try { const r = await api("POST", "/api/live", { action: "ping" }); S.fw = { hash: r.hash, content: r.content, hasBundle: !!r.hasBundle }; }
  catch (e) { S.fw = null; if (!quiet) status(e.message, "err"); }
  renderLiveBadge();
}
function renderLiveBadge() {
  const L = S.layoutHashes, F = S.fw;
  const [cls, txt, tip] =
    !F ? ["", "Live ?", "Keyboard not checked, not connected, or its firmware has no live support. Click to check."]
    : !L?.hash ? ["", "Live ?", "This layout can't be checked (it doesn't validate yet)."]
    : L.hash !== F.hash ? ["flash", "▲ Flash", "Elements were added, removed or reordered since the flashed build. Push live can't apply this: Build & Flash."]
    : !F.content ? ["", "Live ~", "The flashed firmware predates change tracking. Push live applies positions, sizes, colors, fonts, align, visibility, background, dim and sleep only; Build & Flash once for an exact check."]
    : L.content !== F.content ? ["flash", "▲ Flash", "Some edits (text, formats, conditions, images, gauges/clocks geometry…) are compiled into the firmware. Push live won't apply them: Build & Flash."]
    : ["live", "● Live", "Everything changed since the flash can be applied with Push live."];
  const b = $("#liveBadge"); b.className = cls; b.textContent = txt; b.title = tip;
}

function addElement(type, side = S.side, extra = {}) {
  const el = { id: uid(), type, ...TYPES[type].make(), ...extra };
  const els = S.doc.screens[side].elements;
  clampEl(el);
  els.push(el);
  placeInGap(el, side);
  commit(); select({ side, id: el.id });
}

// put a new element into the biggest empty vertical band
function placeInGap(el, side) {
  const tmp = new Raster([0, 0, 0]);
  const scr = S.doc.screens[side];
  const me = drawEl(tmp, el, scr).box;
  const spans = [];
  for (const o of scr.elements) { if (o === el || !visible(o)) continue; const b = drawEl(tmp, o, scr).box; spans.push([b.y, b.y + b.h]); }
  spans.sort((a, b) => a[0] - b[0]);
  let cur = 0, best = [0, H], bl = -1;
  for (const [a, b] of [...spans, [H, H]]) { if (a - cur > bl) { bl = a - cur; best = [cur, a]; } cur = Math.max(cur, b); }
  el.y += Math.round(best[0] + (best[1] - best[0] - me.h) / 2) - me.y;
  clampEl(el);
}

function deleteSel() {
  const els = selEls(); if (!els.length) return;
  const del = els.filter((e) => !e.locked);
  if (!del.length) return warnLocked();
  const list = S.doc.screens[S.sel.side].elements, first = list.indexOf(del[0]);
  S.doc.screens[S.sel.side].elements = list.filter((e) => !del.includes(e));
  const left = S.doc.screens[S.sel.side].elements, side = S.sel.side;
  S.sel = left.length ? { side, id: left[Math.min(first, left.length - 1)].id } : null; S.extra = [];
  commit(); renderAll();
  if (del.length < els.length) status(`${els.length - del.length} locked element(s) were kept`, "err");
}
function duplicateSel(toSide) {
  const els = selEls(); if (!els.length) return;
  const side = toSide || S.sel.side, list = S.doc.screens[side].elements, groups = new Map(), copies = [];
  for (const el of els) {
    const copy = { ...clone(el), id: uid() };
    if (el.group) { if (!groups.has(el.group)) groups.set(el.group, "g" + uid()); copy.group = groups.get(el.group); }
    if (!toSide) { copy.x += 6; copy.y += 6; }
    clampEl(copy); copies.push(copy);
  }
  if (toSide) list.push(...copies); else list.splice(list.indexOf(els.at(-1)) + 1, 0, ...copies);
  commit(); selectMany(side, copies.map((c) => c.id));
}
function moveOrder(delta) {
  const list = S.doc.screens[S.sel?.side]?.elements; if (!list) return;
  const ids = new Set(selIds()), idx = list.map((e, i) => (ids.has(e.id) ? i : -1)).filter((i) => i >= 0);
  if (!idx.length) return;
  for (const i of delta > 0 ? [...idx].reverse() : idx) { // move each selected element one step, without jumping over another selected one
    const j = i + delta;
    if (j < 0 || j >= list.length || ids.has(list[j].id)) continue;
    [list[i], list[j]] = [list[j], list[i]];
  }
  commit(); renderAll();
}
function boxOf(side, id) { return S.bboxes[side].find((x) => x.id === id)?.box; }
const unionBox = (boxes) => boxes.reduce((u, b) => (u ? union(u, b) : { ...b }), null);
function alignSel(how) {
  const els = unlocked(); if (!els.length) return warnLocked();
  const side = S.sel.side;
  const ref = els.length > 1 && S.alignTo === "first" ? (boxOf(side, S.sel.id) || { x: 0, y: 0, w: W, h: H })
    : els.length > 1 && S.alignTo === "selection" ? unionBox(els.map((e) => boxOf(side, e.id)).filter(Boolean))
    : { x: 0, y: 0, w: W, h: H };
  if (how === "gap" && els.length === 1) {
    const el = els[0], b = boxOf(side, el.id); if (!b) return;
    el.x += Math.round((W - b.w) / 2) - b.x; placeInGap(el, side); commit(); renderAll(); return;
  }
  for (const el of els) {
    const b = boxOf(side, el.id); if (!b) continue;
    let dx = 0, dy = 0;
    if (how === "left") dx = ref.x - b.x;
    if (how === "hcenter" || how === "center") dx = Math.round(ref.x + (ref.w - b.w) / 2) - b.x;
    if (how === "right") dx = ref.x + ref.w - b.w - b.x;
    if (how === "top") dy = ref.y - b.y;
    if (how === "vcenter" || how === "center") dy = Math.round(ref.y + (ref.h - b.h) / 2) - b.y;
    if (how === "bottom") dy = ref.y + ref.h - b.h - b.y;
    el.x += dx; el.y += dy; clampEl(el);
  }
  commit(); renderAll();
}
// spread 3+ elements so the gaps between them are equal (first and last stay put)
function distribute(axis) {
  const els = unlocked(), side = S.sel.side; if (els.length < 3) return;
  const horiz = axis === "h", boxes = els.map((e) => ({ e, b: boxOf(side, e.id) })).filter((o) => o.b).sort((a, c) => (horiz ? a.b.x - c.b.x : a.b.y - c.b.y));
  const first = boxes[0].b, last = boxes.at(-1).b, total = horiz ? last.x + last.w - first.x : last.y + last.h - first.y;
  const gap = (total - boxes.reduce((n, o) => n + (horiz ? o.b.w : o.b.h), 0)) / (boxes.length - 1);
  let pos = horiz ? first.x : first.y;
  for (const { e, b } of boxes) {
    const d = Math.round(pos) - (horiz ? b.x : b.y);
    if (horiz) e.x += d; else e.y += d;
    clampEl(e); pos += (horiz ? b.w : b.h) + gap;
  }
  commit(); renderAll();
}
function stackWithGap(axis, gap) {
  const els = unlocked(), side = S.sel.side; if (els.length < 2) return;
  const horiz = axis === "h", g = Math.max(0, Math.round(+gap || 0));
  const boxes = els.map((e) => ({ e, b: boxOf(side, e.id) })).filter((o) => o.b).sort((a, c) => (horiz ? a.b.x - c.b.x : a.b.y - c.b.y));
  if (boxes.length < 2) return;
  let pos = horiz ? boxes[0].b.x : boxes[0].b.y;
  for (const { e, b } of boxes) {
    const d = pos - (horiz ? b.x : b.y);
    if (horiz) e.x += d; else e.y += d;
    clampEl(e);
    pos += (horiz ? b.w : b.h) + g;
  }
  commit(); renderAll();
}
function setLock(on) { const els = selEls(); if (!els.length) return; for (const e of els) e.locked = on || undefined; commit(); renderAll(); }
function groupSel() {
  const els = selEls(); if (els.length < 2) return;
  const g = "g" + uid(); for (const e of els) e.group = g;
  commit(); renderAll(); status(`Grouped ${els.length} elements (click one to select all; Ungroup in the inspector)`, "ok");
}
function ungroupSel() { for (const e of selEls()) delete e.group; S.extra = S.extra.slice(); commit(); renderAll(); }

// =====================================================================================================================
// images
// put a stored image on a screen: big images fit the screen; small pixel art gets the largest integer scale under ~2/3 of the width
function placeImageAsset(info, side, name, at = null) {
  S.images[info.id] = info;
  let scale = 1;
  if (info.w > W || info.h > H) scale = Math.floor(Math.min(W / info.w, H / info.h) * 1000) / 1000;
  else if (info.w <= 48 && info.h <= 48) scale = Math.max(1, Math.min(Math.floor(90 / info.w), Math.floor(160 / info.h)));
  const el = { id: uid(), type: "image", asset: info.id, scale, x: 0, y: 0, name };
  clampEl(el);
  el.x = Math.round((W - el.w) / 2);
  S.doc.screens[side].elements.push(el);
  if (at) { el.x = Math.round(at.x - el.w / 2); el.y = Math.round(at.y - el.h / 2); clampEl(el); } else placeInGap(el, side);
  commit(); select({ side, id: el.id });
  return el;
}
async function addImages(files, side = S.side, at = null) {
  for (const file of files) {
    try {
      status(`Uploading ${file.name}…`, "busy");
      const dataUrl = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = rej; r.readAsDataURL(file); });
      const info = await api("POST", "/api/images", { dataUrl });
      placeImageAsset(info, side, file.name.replace(/\.[^.]+$/, ""), at);
      status(`Added ${file.name} (${info.original ? `${info.original.join("×")} → ` : ""}${info.w}×${info.h}${info.frames > 1 ? `, ${info.frames} frames` : ""})`, "ok");
    } catch (e) { status(`${file.name}: ${e.message}`, "err"); }
  }
}

