"use strict";
// =====================================================================================================================
// screens (DOM)
function buildScreens() {
  const root = $("#screens"); root.innerHTML = "";
  for (const side of SIDES) {
    const stage = h("div", { class: "stage", "data-side": side },
      h("canvas", { class: "lcd", width: W, height: H }),
      h("div", { class: "anims" }),
      h("canvas", { class: "ov" }));
    const bgIn = h("input", { type: "color", title: "Screen background", oninput: (e) => { S.doc.screens[side].bg = e.target.value; commit("bg" + side); renderAll(); } });
    root.append(h("div", { class: "screen", "data-side": side },
      h("div", { class: "head" }, h("b", {}, side.toUpperCase()), h("span", {}, "bg"), bgIn),
      h("div", { class: "bezel" }, stage)));
    setupStage(stage, side);
  }
  fitZoom();
}
// the overlay extends OV_M css px past the screen so off-screen parts of images and their handles stay reachable
const OV_M = 48;
// "auto": largest integer zoom where both screens fit the center column (2..5)
function fitZoom() {
  let z = +S.zoomPref;
  if (S.zoomPref === "auto") {
    const avail = $("#center").clientWidth - 36 - 24 - 56 - 2 * 24; // center padding, screens padding, gap, bezels
    z = Math.max(2, Math.min(5, Math.floor(avail / (2 * W))));
  }
  if (z !== S.zoom || !$(".stage")?.style.width) { S.zoom = z; applyZoom(); }
}
function applyZoom() {
  for (const st of $$(".stage")) {
    st.style.width = W * S.zoom + "px"; st.style.height = H * S.zoom + "px";
    const ov = $(".ov", st), cw = W * S.zoom + 2 * OV_M, ch = H * S.zoom + 2 * OV_M;
    ov.width = cw * devicePixelRatio; ov.height = ch * devicePixelRatio;
    Object.assign(ov.style, { width: cw + "px", height: ch + "px", left: -OV_M + "px", top: -OV_M + "px" });
  }
  renderScreens();
}

const RESIZABLE = new Set(["image", "rect", "bar", "graph", "ring", "aclock", "cover"]);
const HANDLES = { nw: [0, 0], n: [0.5, 0], ne: [1, 0], e: [1, 0.5], se: [1, 1], s: [0.5, 1], sw: [0, 1], w: [0, 0.5] };
const HANDLE_CURSOR = { nw: "nwse-resize", se: "nwse-resize", ne: "nesw-resize", sw: "nesw-resize", n: "ns-resize", s: "ns-resize", e: "ew-resize", w: "ew-resize" };
// handle centers in overlay css px, pinned inside the overlay so huge images stay resizable
function handlePositions(side) {
  const el = S.sel && S.sel.side === side && !S.extra.length ? getEl(S.sel) : null;
  if (!el || el.locked || !RESIZABLE.has(el.type) || !visible(el)) return [];
  const z = S.zoom, maxX = W * z + 2 * OV_M - 5, maxY = H * z + 2 * OV_M - 5;
  return Object.entries(HANDLES).map(([k, [fx, fy]]) => ({
    k, x: Math.max(5, Math.min(maxX, OV_M + (el.x + fx * el.w) * z)), y: Math.max(5, Math.min(maxY, OV_M + (el.y + fy * el.h) * z)),
  }));
}

function renderScreens() {
  if (!S.doc) return;
  for (const side of SIDES) {
    const scr = S.doc.screens[side];
    const R = new Raster(hsvOf(scr.bg));
    const boxes = [];
    const anims = [];
    for (const el of scr.elements) {
      if (!visible(el)) continue;
      const r = drawEl(R, el, scr);
      boxes.push({ id: el.id, ...r });
      if (r.anim) anims.push(r.animEl || el);
    }
    S.bboxes[side] = boxes;
    const stage = $(`.stage[data-side="${side}"]`);
    $(".lcd", stage).getContext("2d").putImageData(new ImageData(R.px, W, H), 0, 0);
    // animated images: real panel repaints them on top every frame; show them animating
    const holder = $(".anims", stage);
    const want = anims.map((el) => `${el.id}|${el.asset}|${el.x}|${el.y}|${el.w}|${el.h}|${el.rot}|${el.flipH}|${el.flipV}|${el.smooth}|${scr.bg}|${S.zoom}|${processedUrl(el, scr.bg)}`).join(";");
    if (holder.dataset.key !== want) {
      holder.dataset.key = want; holder.innerHTML = "";
      for (const el of anims) {
        // same transform as drawTransformed: CSS applies scale (flip) first, then rotate
        const z = S.zoom, [ow, oh] = el.rot % 180 ? [el.h, el.w] : [el.w, el.h], url = processedUrl(el, scr.bg);
        if (url) { // already flipped/rotated/scaled by the server, exactly as built
          holder.append(h("div", { style: `position:absolute;left:${el.x * z}px;top:${el.y * z}px;width:${el.w * z}px;height:${el.h * z}px;overflow:hidden` },
            h("img", { src: url, style: `left:0;top:0;width:${el.w * z}px;height:${el.h * z}px;image-rendering:pixelated` })));
          continue;
        }
        holder.append(h("div", { style: `position:absolute;left:${el.x * z}px;top:${el.y * z}px;width:${el.w * z}px;height:${el.h * z}px;background:${scr.bg};overflow:hidden` },
          h("img", { src: `/api/images/${el.asset}`, style: `left:${((el.w - ow) / 2) * z}px;top:${((el.h - oh) / 2) * z}px;width:${ow * z}px;height:${oh * z}px;image-rendering:${el.smooth ? "auto" : "pixelated"};transform:rotate(${el.rot}deg) scale(${el.flipH ? -1 : 1},${el.flipV ? -1 : 1})` })));
      }
    }
    $(`.screen[data-side="${side}"] .head input`).value = scr.bg;
    $(`.screen[data-side="${side}"]`).classList.toggle("active", S.side === side);
    drawOverlay(side);
  }
}

function drawOverlay(side) {
  const ov = $(`.stage[data-side="${side}"] .ov`), ctx = ov.getContext("2d");
  const dpr = devicePixelRatio, z = S.zoom * dpr, m = OV_M * dpr;
  ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, ov.width, ov.height);
  // ghost of the selected image's off-screen part (cropped away at build time)
  const sel = S.sel && S.sel.side === side ? getEl(S.sel) : null;
  if (sel && sel.type === "image" && visible(sel) && assetImg(sel.asset).ready) {
    ctx.save();
    ctx.beginPath(); ctx.rect(0, 0, ov.width, ov.height); ctx.rect(m, m, W * z, H * z); ctx.clip("evenodd");
    ctx.globalAlpha = 0.28; ctx.imageSmoothingEnabled = sel.smooth;
    ctx.translate(m, m); drawTransformed(ctx, assetImg(sel.asset).img, sel, sel.x, sel.y, z);
    ctx.restore();
  }
  ctx.translate(m, m);
  ctx.lineWidth = Math.max(1, dpr);
  if (S.grid.on) { // faint grid lines every S.grid.size screen pixels
    ctx.strokeStyle = "#ffffff14";
    ctx.beginPath();
    for (let x = S.grid.size; x < W; x += S.grid.size) { ctx.moveTo(x * z + 0.5, 0); ctx.lineTo(x * z + 0.5, H * z); }
    for (let y = S.grid.size; y < H; y += S.grid.size) { ctx.moveTo(0, y * z + 0.5); ctx.lineTo(W * z, y * z + 0.5); }
    ctx.stroke();
  }
  const multi = S.extra.length > 0;
  for (const b of S.bboxes[side]) {
    const isSel = isSelected(side, b.id);
    const isHover = S.hover && S.hover.side === side && S.hover.id === b.id;
    if (!isSel && !isHover && !b.box.ghost) continue;
    ctx.setLineDash(isSel && !(multi && b.id !== S.sel.id) ? [] : [4 * devicePixelRatio, 3 * devicePixelRatio]);
    ctx.strokeStyle = isSel ? "#5eb0ff" : b.box.ghost ? "#5eb0ff55" : "#5eb0ffaa";
    ctx.strokeRect(b.box.x * z + 0.5, b.box.y * z + 0.5, b.box.w * z - 1, b.box.h * z - 1);
    if (getEl({ side, id: b.id })?.locked && (isSel || isHover)) { // small padlock marker in the corner
      ctx.setLineDash([]); ctx.fillStyle = "#facc15"; ctx.fillRect((b.box.x + b.box.w) * z - 7 * dpr, b.box.y * z, 7 * dpr, 7 * dpr);
    }
  }
  if (S.band && S.band.side === side) { // rubber band
    const r = S.band, x = Math.min(r.x0, r.x1) * z, y = Math.min(r.y0, r.y1) * z;
    ctx.setLineDash([3 * dpr, 3 * dpr]); ctx.fillStyle = "#5eb0ff22"; ctx.strokeStyle = "#5eb0ff";
    ctx.fillRect(x, y, Math.abs(r.x1 - r.x0) * z, Math.abs(r.y1 - r.y0) * z); ctx.strokeRect(x + 0.5, y + 0.5, Math.abs(r.x1 - r.x0) * z, Math.abs(r.y1 - r.y0) * z);
  }
  ctx.setLineDash([]);
  if (S.xferGhost && S.xferGhost.side === side) { // where dragged elements from the other screen will land
    ctx.setLineDash([4 * dpr, 3 * dpr]); ctx.strokeStyle = "#22d3ee"; ctx.fillStyle = "#22d3ee22";
    for (const b of S.xferGhost.boxes) { ctx.fillRect(b.x * z, b.y * z, b.w * z, b.h * z); ctx.strokeRect(b.x * z + 0.5, b.y * z + 0.5, b.w * z - 1, b.h * z - 1); }
    ctx.setLineDash([]);
  }
  for (const g of S.guides[side]) {
    if (g.gap) {
      ctx.strokeStyle = "#f472b6"; ctx.fillStyle = "#f472b6";
      ctx.beginPath();
      if (g.axis === "x") { ctx.moveTo(g.x1 * z, g.y * z); ctx.lineTo(g.x2 * z, g.y * z); }
      else { ctx.moveTo(g.x * z, g.y1 * z); ctx.lineTo(g.x * z, g.y2 * z); }
      ctx.stroke();
      const tx = g.axis === "x" ? ((g.x1 + g.x2) / 2) * z : g.x * z + 10;
      const ty = g.axis === "x" ? g.y * z - 5 : ((g.y1 + g.y2) / 2) * z + 3;
      ctx.font = "bold 10px monospace"; ctx.textAlign = "center";
      ctx.fillText(`${g.gap}px`, tx, ty);
      continue;
    }
    ctx.strokeStyle = g.x ? "#22d3ee" : g.c ? "#f472b6" : "#facc15";
    ctx.setLineDash(g.x ? [5, 3] : g.c ? [3, 2] : []);
    ctx.beginPath();
    if (g.axis === "x") { ctx.moveTo(g.v * z, 0); ctx.lineTo(g.v * z, H * z); } else { ctx.moveTo(0, g.v * z); ctx.lineTo(W * z, g.v * z); }
    ctx.stroke();
  }
  ctx.setLineDash([]);
  if (S.grid.rulers && S.cursor && S.cursor.side !== side) { // where the pointer is on the other screen, for lining up both halves
    ctx.strokeStyle = "#22d3ee55"; ctx.setLineDash([2 * dpr, 3 * dpr]); ctx.beginPath();
    ctx.moveTo(S.cursor.x * z + 0.5, 0); ctx.lineTo(S.cursor.x * z + 0.5, H * z); ctx.moveTo(0, S.cursor.y * z + 0.5); ctx.lineTo(W * z, S.cursor.y * z + 0.5);
    ctx.stroke(); ctx.setLineDash([]);
  }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  if (S.grid.rulers) drawRulers(ctx, side, dpr, z, m);
  for (const hd of handlePositions(side)) {
    ctx.fillStyle = "#0c0e14"; ctx.strokeStyle = "#5eb0ff";
    ctx.fillRect((hd.x - 4) * dpr, (hd.y - 4) * dpr, 8 * dpr, 8 * dpr); ctx.strokeRect((hd.x - 4) * dpr + 0.5, (hd.y - 4) * dpr + 0.5, 8 * dpr - 1, 8 * dpr - 1);
  }
}

// pixel rulers just outside the bezel, so the frame still wraps only the screen: ticks every 5/10/50 px, the selection's
// extent, and the pointer position (red here, cyan when it is on the other screen); x/y readout in the top-left corner
const RULER = 10, RULER_OFF = 13; // bezel padding + border + gap
function drawRulers(ctx, side, dpr, z, m) {
  const t = RULER * dpr, e = m - RULER_OFF * dpr, top = e - t, left = e - t;
  ctx.fillStyle = "#0b0d12"; ctx.fillRect(m, top, W * z, t); ctx.fillRect(left, m, t, H * z);
  const sel = S.sel && S.sel.side === side ? selIds().map((id) => boxOf(side, id)).filter(Boolean) : [];
  if (sel.length) {
    const u = unionBox(sel); ctx.fillStyle = "#5eb0ff44";
    ctx.fillRect(m + u.x * z, top, u.w * z, t); ctx.fillRect(left, m + u.y * z, t, u.h * z);
  }
  ctx.strokeStyle = "#6b7385"; ctx.lineWidth = dpr; ctx.beginPath();
  for (let v = 0; v <= Math.max(W, H); v += 5) {
    const len = (v % 50 === 0 ? 10 : v % 10 === 0 ? 5 : 2) * dpr;
    if (v <= W) { const x = Math.round(m + v * z) + 0.5; ctx.moveTo(x, e); ctx.lineTo(x, e - len); }
    if (v <= H) { const y = Math.round(m + v * z) + 0.5; ctx.moveTo(e, y); ctx.lineTo(e - len, y); }
  }
  ctx.stroke();
  ctx.fillStyle = "#9aa3b5"; ctx.font = `${7 * dpr}px monospace`; ctx.textBaseline = "top"; ctx.textAlign = "left";
  for (let v = 50; v <= Math.max(W, H); v += 50) {
    if (v < W) ctx.fillText(String(v), m + v * z + 2 * dpr, top + dpr);
    if (v < H) { ctx.save(); ctx.translate(left + dpr, m + v * z + 2 * dpr); ctx.rotate(Math.PI / 2); ctx.fillText(String(v), 0, -7 * dpr); ctx.restore(); }
  }
  if (S.cursor) {
    ctx.strokeStyle = S.cursor.side === side ? "#ff4d45" : "#22d3ee"; ctx.beginPath();
    const x = Math.round(m + (S.cursor.x + 0.5) * z) + 0.5, y = Math.round(m + (S.cursor.y + 0.5) * z) + 0.5;
    ctx.moveTo(x, top); ctx.lineTo(x, e); ctx.moveTo(left, y); ctx.lineTo(e, y); ctx.stroke();
    if (S.cursor.side === side) {
      ctx.fillStyle = "#c9cfdb"; ctx.font = `${9 * dpr}px monospace`; ctx.textAlign = "left"; ctx.textBaseline = "bottom";
      ctx.fillText(`${S.cursor.x},${S.cursor.y}`, left, top - 2 * dpr);
    }
  }
}
function setCursor(c) {
  if (JSON.stringify(c) === JSON.stringify(S.cursor)) return;
  S.cursor = c; if (S.grid.rulers) SIDES.forEach(drawOverlay);
}
const otherSide = (side) => (side === "left" ? "right" : "left");
// rows of the other screen (both halves sit side by side). Passive by default: a cyan guide when an edge or centre lines
// up exactly; with Ctrl/⌘ held they also pull like normal snap targets (still below anything on this screen)
function crossRows(side) {
  const ys = [];
  for (const b of S.bboxes[otherSide(side)]) {
    if (b.box.ghost) continue;
    ys.push({ v: b.box.y, x: true }, { v: b.box.y + b.box.h, x: true }, { v: b.box.y + Math.trunc(b.box.h / 2), c: true, x: true });
  }
  return ys;
}
function crossMatches(side, box, onlyY = null) {
  const ys = onlyY !== null ? [onlyY] : [box.y, box.y + box.h, box.y + Math.trunc(box.h / 2)];
  const hit = crossRows(side).find((c) => ys.includes(c.v));
  return hit ? [{ axis: "y", v: hit.v, x: true }] : [];
}
function setGuides(side, guides) {
  S.guides[side] = guides;
  S.guides[otherSide(side)] = guides.filter((g) => g.x && g.axis === "y").map((g) => ({ axis: "y", v: g.v, x: true }));
}

// new box for a resize drag; corners keep aspect when `keep` (images by default, Shift toggles)
function resizeBox(o, k, dx, dy, keep) {
  let l = o.x, t = o.y, r = o.x + o.w, b = o.y + o.h;
  if (k.includes("w")) l = Math.min(r - 1, l + dx);
  if (k.includes("e")) r = Math.max(l + 1, r + dx);
  if (k.includes("n")) t = Math.min(b - 1, t + dy);
  if (k.includes("s")) b = Math.max(t + 1, b + dy);
  if (keep && k.length === 2) {
    let w = r - l, hh = b - t;
    if (Math.abs(w / o.w) >= Math.abs(hh / o.h)) hh = Math.max(1, Math.round((w * o.h) / o.w)); else w = Math.max(1, Math.round((hh * o.w) / o.h));
    if (k.includes("w")) l = r - w; else r = l + w;
    if (k.includes("n")) t = b - hh; else b = t + hh;
  }
  return { x: l, y: t, w: r - l, h: b - t };
}

function hitTest(side, x, y) {
  const list = S.bboxes[side];
  // prefer the selected element when overlapping (easy to keep dragging it), otherwise topmost
  if (S.sel && S.sel.side === side) {
    const s = list.find((b) => b.id === S.sel.id);
    if (s && x >= s.box.x && x < s.box.x + s.box.w && y >= s.box.y && y < s.box.y + s.box.h) return s.id;
  }
  for (let i = list.length - 1; i >= 0; i--) { const b = list[i].box; if (x >= b.x && x < b.x + b.w && y >= b.y && y < b.y + b.h) return list[i].id; }
  return null;
}

function setupStage(stage, side) {
  const ov = $(".ov", stage);
  const css = (e) => { const r = ov.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  const pt = (e) => { const c = css(e); return { x: (c.x - OV_M) / S.zoom, y: (c.y - OV_M) / S.zoom }; };
  const handleAt = (e) => { const c = css(e); return handlePositions(side).find((hd) => Math.abs(hd.x - c.x) <= 6 && Math.abs(hd.y - c.y) <= 6)?.k; };
  ov.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const p = pt(e), id = hitTest(side, p.x, p.y);
    S.side = side; select(id ? { side, id } : null);
    openMenu(e, side, { x: Math.round(p.x), y: Math.round(p.y) });
  });
  ov.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const p = pt(e);
    const hk = handleAt(e);
    if (hk) {
      const el = getEl(S.sel);
      S.drag = { side, id: el.id, start: p, resize: hk, orig: { x: el.x, y: el.y, w: el.w, h: el.h }, moved: false };
      ov.setPointerCapture(e.pointerId); return;
    }
    const id = hitTest(side, p.x, p.y);
    S.side = side;
    if (!id) { // empty space: start a rubber band (shift adds to the selection)
      S.band = { side, x0: p.x, y0: p.y, x1: p.x, y1: p.y, add: e.shiftKey || e.ctrlKey, base: e.shiftKey || e.ctrlKey ? selIds() : [], moved: false };
      if (!S.band.add) select(null);
      ov.setPointerCapture(e.pointerId); return;
    }
    if (e.shiftKey || e.ctrlKey) { select({ side, id }, { toggle: true }); return; }
    if (!isSelected(side, id)) select({ side, id });
    else if (S.sel.id !== id) { const ids = selIds(); S.sel = { side, id }; S.extra = ids.filter((i) => i !== id); renderAll(); }
    const items = selEls().filter((e2) => !e2.locked).map((e2) => ({ id: e2.id, orig: { x: e2.x, y: e2.y }, box: { ...boxOf(side, e2.id) }, image: e2.type === "image" }));
    if (!items.length) { if (S.sel && getEl(S.sel)?.locked) status("Locked element: unlock it to move it", ""); return; }
    S.drag = { side, id, items, start: p, moved: false, box: unionBox(items.map((i) => i.box)) };
    ov.setPointerCapture(e.pointerId);
  });
  ov.addEventListener("pointermove", (e) => {
    const p = pt(e);
    setCursor(p.x >= 0 && p.y >= 0 && p.x < W && p.y < H ? { side, x: Math.floor(p.x), y: Math.floor(p.y) } : null);
    if (S.band && S.band.side === side) {
      const b = S.band; b.x1 = p.x; b.y1 = p.y; b.moved = true;
      const r = { x: Math.min(b.x0, b.x1), y: Math.min(b.y0, b.y1), w: Math.abs(b.x1 - b.x0), h: Math.abs(b.y1 - b.y0) };
      const hit = S.bboxes[side].filter((bb) => !bb.box.ghost && overlaps(bb.box, r)).map((bb) => bb.id);
      const ids = [...new Set([...b.base, ...hit])];
      if (JSON.stringify(ids) !== JSON.stringify(selIds())) selectMany(side, ids); else drawOverlay(side);
      return;
    }
    if (!S.drag) {
      const id = hitTest(side, p.x, p.y); const hv = id ? { side, id } : null;
      if (JSON.stringify(hv) !== JSON.stringify(S.hover)) { S.hover = hv; drawOverlay(side); }
      const hk = handleAt(e);
      ov.style.cursor = hk ? HANDLE_CURSOR[hk] : id ? "move" : "default"; return;
    }
    const d = S.drag; let dx = Math.round(p.x - d.start.x), dy = Math.round(p.y - d.start.y);
    if (d.resize) {
      const el = getEl({ side, id: d.id });
      const sqDef = el.type === "image" || el.type === "cover" || el.type === "ring" || el.type === "aclock";
      const keep = (el.lockAspect !== undefined ? !!el.lockAspect : sqDef) !== e.shiftKey;
      let nb = resizeBox(d.orig, d.resize, dx, dy, keep);
      setGuides(side, []);
      if (!e.altKey && !(keep && d.resize.length === 2)) { // snap the moving edges
        const s = snapEdges(side, d.id, nb, d.resize, e.ctrlKey || e.metaKey);
        nb = resizeBox(d.orig, d.resize, dx + s.dx, dy + s.dy, false); setGuides(side, s.guides);
      }
      if (el.type !== "image") { // live widgets stay fully on screen
        const l = Math.max(0, nb.x), t = Math.max(0, nb.y);
        nb = { x: l, y: t, w: Math.min(W, nb.x + nb.w) - l, h: Math.min(H, nb.y + nb.h) - t };
      }
      Object.assign(el, nb); clampEl(el); d.moved = true;
      scheduleRenderScreens(); syncInspectorXY(); return;
    }
    const over = !d.resize && pointOn(otherSide(side), e);
    if (over) { // dragging onto the other screen: preview there, move on release
      d.xfer = { side: otherSide(side), dx: Math.round(over.x - d.start.x), dy: Math.round(over.y - d.start.y) };
      S.xferGhost = { side: d.xfer.side, boxes: d.items.map((it) => ({ ...it.box, x: it.box.x + d.xfer.dx, y: it.box.y + d.xfer.dy })) };
      for (const it of d.items) { const el = getEl({ side, id: it.id }); el.x = it.orig.x; el.y = it.orig.y; }
      setGuides(side, []); setCursor({ side: d.xfer.side, x: Math.floor(over.x), y: Math.floor(over.y) }); renderScreens(); return;
    }
    if (d.xfer) { d.xfer = null; S.xferGhost = null; }
    if (e.shiftKey) { if (Math.abs(dx) > Math.abs(dy)) dy = 0; else dx = 0; }
    setGuides(side, []);
    if (!e.altKey) { const s = snap(side, d.items.map((i) => i.id), { ...d.box, x: d.box.x + dx, y: d.box.y + dy }, e.ctrlKey || e.metaKey); dx += s.dx; dy += s.dy; setGuides(side, s.guides); }
    // keep every moved element on screen as a rigid body (images only need 1px visible)
    let lx = -1e9, hx = 1e9, ly = -1e9, hy = 1e9;
    for (const it of d.items) {
      const b = it.box;
      lx = Math.max(lx, it.image ? 1 - b.w - b.x : -b.x); hx = Math.min(hx, it.image ? W - 1 - b.x : W - (b.x + b.w));
      ly = Math.max(ly, it.image ? 1 - b.h - b.y : -b.y); hy = Math.min(hy, it.image ? H - 1 - b.y : H - (b.y + b.h));
    }
    if (lx <= hx) dx = Math.max(lx, Math.min(hx, dx));
    if (ly <= hy) dy = Math.max(ly, Math.min(hy, dy));
    if (dx || dy) d.moved = true;
    for (const it of d.items) { const el = getEl({ side, id: it.id }); el.x = it.orig.x + dx; el.y = it.orig.y + dy; clampEl(el); }
    scheduleRenderScreens(); syncInspectorXY();
  });
  const end = () => {
    if (S.band) { const moved = S.band.moved; S.band = null; if (!moved && !S.sel) renderAll(); else renderAll(); return; }
    if (!S.drag) return;
    const d = S.drag, moved = d.moved; S.drag = null; S.xferGhost = null; setGuides(side, []);
    if (d.xfer) { moveToScreen(side, d); return; }
    if (moved) commit(); renderAll();
  };
  ov.addEventListener("pointerup", end); ov.addEventListener("pointercancel", end);
  ov.addEventListener("pointerleave", () => { setCursor(null); if (S.hover) { S.hover = null; drawOverlay(side); } });
  ov.addEventListener("dblclick", () => { const inp = $("#inspector [data-primary]"); if (inp) { inp.focus(); inp.select?.(); } });
  // drag & drop image files
  stage.addEventListener("dragover", (e) => { e.preventDefault(); stage.classList.add("drop"); });
  stage.addEventListener("dragleave", () => stage.classList.remove("drop"));
  stage.addEventListener("drop", (e) => {
    e.preventDefault(); stage.classList.remove("drop");
    const p = pt(e); S.side = side;
    addImages([...e.dataTransfer.files].filter((f) => f.type.startsWith("image/")), side, p);
  });
}

// snap the edges a resize handle moves to screen edges/center and other elements' edges/centers
function snapEdges(side, id, box, k, cross = false) {
  const xs = [0, Math.trunc(W / 2), W], ys = [0, H / 2, H];
  for (const b of S.bboxes[side]) {
    if (b.id === id || b.box.ghost) continue;
    xs.push(b.box.x, b.box.x + Math.trunc(b.box.w / 2), b.box.x + b.box.w);
    ys.push(b.box.y, b.box.y + Math.trunc(b.box.h / 2), b.box.y + b.box.h);
  }
  const ex = k.includes("w") ? box.x : k.includes("e") ? box.x + box.w : null, ey = k.includes("n") ? box.y : k.includes("s") ? box.y + box.h : null;
  if (S.grid.on) { const g = S.grid.size; if (ex !== null) xs.push(Math.round(ex / g) * g); if (ey !== null) ys.push(Math.round(ey / g) * g); }
  const near = (cands, v) => { let r = null; for (const c of cands) { const d = c - v; if (Math.abs(d) <= snapPx() && (!r || Math.abs(d) < Math.abs(r.d))) r = { d, v: c }; } return r; };
  const sx = ex !== null ? near(xs, ex) : null;
  let sy = ey !== null ? near(ys, ey) : null;
  let viaCross = false;
  if (!sy && ey !== null && cross) { sy = near(crossRows(side).map((c) => c.v), ey); viaCross = !!sy; }
  const guides = []; if (sx) guides.push({ axis: "x", v: sx.v }); if (sy) guides.push({ axis: "y", v: sy.v, x: viaCross });
  if (!sy && ey !== null) guides.push(...crossMatches(side, box, ey));
  return { dx: sx ? Math.round(sx.d) : 0, dy: sy ? Math.round(sy.d) : 0, guides };
}

// pointer position in the other screen's pixels, or null when the pointer isn't over that screen
function pointOn(target, e) {
  const r = $(`.stage[data-side="${target}"] .ov`).getBoundingClientRect();
  const x = (e.clientX - r.left - OV_M) / S.zoom, y = (e.clientY - r.top - OV_M) / S.zoom;
  return x >= 0 && y >= 0 && x < W && y < H ? { x, y } : null;
}
// drop the dragged elements on the other screen at the previewed offset (one undo step; ids stay unless taken there)
function moveToScreen(from, d) {
  const to = d.xfer.side, src = S.doc.screens[from].elements, dest = S.doc.screens[to].elements;
  const taken = new Set(dest.map((e) => e.id)), moved = [];
  for (const it of d.items) {
    const el = getEl({ side: from, id: it.id }); if (!el) continue;
    src.splice(src.indexOf(el), 1);
    el.x = it.orig.x + d.xfer.dx; el.y = it.orig.y + d.xfer.dy;
    if (taken.has(el.id)) el.id = uid();
    clampEl(el); dest.push(el); moved.push(el.id);
  }
  S.side = to; selectMany(to, moved); commit(); renderAll();
  status(`Moved ${moved.length} element(s) to the ${to} screen (Ctrl+Z to undo)`, "ok");
}

// equal spacing: in the column (axis "y") or row (axis "x") the box sits in, the gaps that already exist between
// neighbours are snap targets next to the nearest neighbour, and so is the midpoint between the neighbours on each side
function eqGap(others, box, axis) {
  const [p, s, q, t] = axis === "y" ? ["y", "h", "x", "w"] : ["x", "w", "y", "h"];
  const line = others.filter((o) => Math.min(box[q] + box[t], o[q] + o[t]) > Math.max(box[q], o[q])).sort((a, b) => a[p] - b[p]);
  const gaps = [];
  for (let i = 1; i < line.length; i++) { const g = line[i][p] - (line[i - 1][p] + line[i - 1][s]); if (g > 0) gaps.push({ g, a: line[i - 1], b: line[i] }); }
  const mid = box[p] + box[s] / 2;
  const before = line.filter((o) => o[p] + o[s] / 2 < mid).pop(), after = line.find((o) => o[p] + o[s] / 2 >= mid);
  const cands = [];
  for (const G of gaps) {
    if (before) cands.push({ v: before[p] + before[s] + G.g, ref: G });
    if (after) cands.push({ v: after[p] - G.g - box[s], ref: G });
  }
  if (before && after) {
    const room = after[p] - (before[p] + before[s]) - box[s];
    if (room > 0 && room % 2 === 0) cands.push({ v: before[p] + before[s] + room / 2, ref: null });
  }
  let r = null;
  for (const c of cands) { const d = c.v - box[p]; if (Math.abs(d) <= snapPx() && (!r || Math.abs(d) < Math.abs(r.d))) r = { d, ref: c.ref }; }
  if (!r) return null;
  const badge = (a, b) => {
    const o = (Math.max(a[q], b[q]) + Math.min(a[q] + a[t], b[q] + b[t])) / 2, cross = Math.round(o > 0 ? o : a[q] + a[t] / 2);
    return axis === "y" ? { axis: "y", x: cross, y1: a.y + a.h, y2: b.y, gap: b.y - (a.y + a.h) } : { axis: "x", x1: a.x + a.w, x2: b.x, y: cross, gap: b.x - (a.x + a.w) };
  };
  return { d: r.d, guides: r.ref ? [badge(r.ref.a, r.ref.b)] : [] };
}

// snap the moving box to screen edges/center and other elements' edges/centers + Canva-style spacing badges
function snap(side, ids, box, cross = false) {
  ids = Array.isArray(ids) ? ids : [ids];
  // 67 = the firmware's center anchor (135/2 truncated), so centered text snaps exactly to it
  const xs = [{ v: 0 }, { v: Math.trunc(W / 2), c: true }, { v: W }], ys = [{ v: 0 }, { v: H / 2, c: true }, { v: H }];
  const others = [];
  for (const b of S.bboxes[side]) {
    if (ids.includes(b.id) || b.box.ghost) continue;
    others.push(b.box);
    xs.push({ v: b.box.x }, { v: b.box.x + b.box.w }, { v: b.box.x + Math.trunc(b.box.w / 2), c: true });
    ys.push({ v: b.box.y }, { v: b.box.y + b.box.h }, { v: b.box.y + Math.trunc(b.box.h / 2), c: true });
  }
  // center lines snap the element's center; edge lines snap its left/right (top/bottom) edges
  const best = (cands, lo, size) => {
    let r = null;
    for (const c of cands) for (const e of c.c ? [lo + Math.trunc(size / 2)] : [lo, lo + size]) {
      const d = c.v - e; if (Math.abs(d) <= snapPx() && (!r || Math.abs(d) < Math.abs(r.d))) r = { d, v: c.v, c: !!c.c, x: !!c.x };
    }
    return r && { d: Math.round(r.d), v: r.v, c: r.c, x: r.x };
  };
  if (S.grid.on) { // nearest grid lines to the box edges
    const g = S.grid.size, near = (v) => ({ v: Math.round(v / g) * g });
    xs.push(near(box.x), near(box.x + box.w)); ys.push(near(box.y), near(box.y + box.h));
  }
  const sx = best(xs, box.x, box.w), sy = best(ys, box.y, box.h) || (cross ? best(crossRows(side), box.y, box.h) : null);
  const ex = sx ? null : eqGap(others, box, "x"), ey = sy ? null : eqGap(others, box, "y");
  const dx = sx ? sx.d : ex ? ex.d : 0, dy = sy ? sy.d : ey ? ey.d : 0;
  const guides = [...(ex ? ex.guides : []), ...(ey ? ey.guides : [])];
  if (sx) guides.push({ axis: "x", v: sx.v, c: sx.c });
  if (sy) guides.push({ axis: "y", v: sy.v, c: sy.c, x: sy.x });
  else if (!ey) guides.push(...crossMatches(side, { ...box, y: box.y + dy }));
  // nearest spacing indicators to aligned neighbors
  const mb = { x: box.x + dx, y: box.y + dy, w: box.w, h: box.h };
  let bestH = null, bestV = null;
  for (const ob of others) {
    if (Math.min(mb.y + mb.h, ob.y + ob.h) > Math.max(mb.y, ob.y)) {
      const g = ob.x >= mb.x + mb.w ? ob.x - (mb.x + mb.w) : mb.x >= ob.x + ob.w ? mb.x - (ob.x + ob.w) : -1;
      if (g > 0 && (!bestH || g < bestH.gap)) {
        const y = Math.round((Math.max(mb.y, ob.y) + Math.min(mb.y + mb.h, ob.y + ob.h)) / 2);
        bestH = ob.x >= mb.x + mb.w ? { axis: "x", x1: mb.x + mb.w, x2: ob.x, y, gap: g } : { axis: "x", x1: ob.x + ob.w, x2: mb.x, y, gap: g };
      }
    }
    if (Math.min(mb.x + mb.w, ob.x + ob.w) > Math.max(mb.x, ob.x)) {
      const g = ob.y >= mb.y + mb.h ? ob.y - (mb.y + mb.h) : mb.y >= ob.y + ob.h ? mb.y - (ob.y + ob.h) : -1;
      if (g > 0 && (!bestV || g < bestV.gap)) {
        const x = Math.round((Math.max(mb.x, ob.x) + Math.min(mb.x + mb.w, ob.x + ob.w)) / 2);
        bestV = ob.y >= mb.y + mb.h ? { axis: "y", x, y1: mb.y + mb.h, y2: ob.y, gap: g } : { axis: "y", x, y1: ob.y + ob.h, y2: mb.y, gap: g };
      }
    }
  }
  if (bestH) guides.push(bestH);
  if (bestV) guides.push(bestV);
  return { dx, dy, guides };
}

