"use strict";
// =====================================================================================================================
// pixel editor: draw sprites / animation frames, saved as an image (animated PNG) the layout can use
const PIX_PALETTE = ["#000000", "#1d2b53", "#7e2553", "#008751", "#ab5236", "#5f574f", "#c2c3c7", "#fff1e8", "#ff004d", "#ffa300", "#ffec27", "#00e436", "#29adff", "#83769c", "#ff77a8", "#ffccaa",
  "#ffffff", "#9ca3af", "#374151", "#ef4444", "#22c55e", "#3b82f6", "#a855f7", "#14b8a6"];
const PIX_TOOLS = [["pencil", "✎ Pencil", "B"], ["eraser", "⌫ Eraser", "E"], ["fill", "▨ Fill", "G"], ["picker", "⌖ Pick", "I"], ["line", "╱ Line", "L"], ["rect", "▭ Rect", "R"]];
const P = { w: 32, h: 32, frames: [], delays: [], cur: 0, tool: "pencil", color: "#38bdf8", undo: [], redo: [], drag: null, timer: null, target: null, hover: null };
const parseHex = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const pixCtx = (i = P.cur) => P.frames[i].getContext("2d", { willReadFrequently: true });
function pixNewFrame() { const c = document.createElement("canvas"); c.width = P.w; c.height = P.h; return c; }
function pixSnap(frame = null) {
  if (frame !== null) return { frame, cur: P.cur, image: pixCtx(frame).getImageData(0, 0, P.w, P.h) };
  return { w: P.w, h: P.h, cur: P.cur, delays: [...P.delays], frames: P.frames.map((c, i) => pixCtx(i).getImageData(0, 0, P.w, P.h)) };
}
function pixRestore(sn) {
  if (sn.image) {
    P.cur = sn.cur;
    pixCtx(sn.frame).putImageData(sn.image, 0, 0);
  } else {
    P.w = sn.w; P.h = sn.h; P.cur = sn.cur; P.delays = [...sn.delays];
    P.frames = sn.frames.map((d) => { const c = pixNewFrame(); c.getContext("2d").putImageData(d, 0, 0); return c; });
  }
  pixSync();
}
function pixPush(frame = null) {
  P.undo.push(pixSnap(frame)); P.redo = [];
  const bytes = (s) => s.image ? s.image.data.byteLength : s.frames.reduce((n, d) => n + d.data.byteLength, 0);
  let total = P.undo.reduce((n, s) => n + bytes(s), 0);
  while (P.undo.length > 2 && (total > 60e6 || P.undo.length > 80)) total -= bytes(P.undo.shift());
}
function pixUndo() { const sn = P.undo.pop(); if (!sn) return; P.redo.push(pixSnap(sn.image ? sn.frame : null)); pixRestore(sn); }
function pixRedo() { const sn = P.redo.pop(); if (!sn) return; P.undo.push(pixSnap(sn.image ? sn.frame : null)); pixRestore(sn); }
const pixZoom = () => Math.max(2, Math.min(48, Math.floor(Math.min(600 / P.w, 460 / P.h))));

function pixOpen({ w = 32, h = 32, frames = null, delays = null, target = null, label = "" } = {}) {
  clearTimeout(P.timer); P.timer = null;
  P.w = w; P.h = h; P.target = target; P.undo = []; P.redo = []; P.cur = 0; P.tool = "pencil";
  P.frames = frames && frames.length ? frames : [pixNewFrame()];
  P.delays = frames && frames.length ? delays : [120];
  $("#pixInfo").textContent = label ? `· editing ${label}` : "";
  $("#pixDlg").showModal(); pixSync(); $("#pixMsg").textContent = "";
}
function pixSync() { // refresh every part of the dialog
  $("#pixW").value = P.w; $("#pixH").value = P.h; $("#pixColor").value = P.color; $("#pixHex").textContent = P.color;
  const tools = $("#pixTools"); tools.innerHTML = "";
  for (const [id, label, key] of PIX_TOOLS) tools.append(h("button", { class: P.tool === id ? "on" : "", title: `${label.slice(2)} (${key})`, onclick: () => { P.tool = id; pixSync(); } }, label));
  const pal = $("#pixPal"); pal.innerHTML = "";
  for (const c of PIX_PALETTE) pal.append(h("button", { class: P.color === c ? "on" : "", style: `background:${c}`, title: c, onclick: () => { P.color = c; if (P.tool === "eraser" || P.tool === "picker") P.tool = "pencil"; pixSync(); } }));
  const fx = $("#pixFx"); fx.innerHTML = "";
  for (const [label, fn, tip] of [["⇋ Flip H", () => pixFlip(true), "Flip this frame horizontally"], ["⥮ Flip V", () => pixFlip(false), "Flip this frame vertically"],
    ["◀", () => pixShift(-1, 0), "Shift the drawing left"], ["▲", () => pixShift(0, -1), "Shift up"], ["▼", () => pixShift(0, 1), "Shift down"], ["▶", () => pixShift(1, 0), "Shift right"],
    ["Clear", () => { pixPush(P.cur); pixCtx().clearRect(0, 0, P.w, P.h); pixSync(); }, "Clear this frame"]])
    fx.append(h("button", { title: tip, onclick: fn }, label));
  // frames strip
  const strip = $("#pixFrames"); strip.innerHTML = "";
  P.frames.forEach((c, i) => {
    const t = pixNewFrame(); t.width = P.w; t.height = P.h; t.getContext("2d").drawImage(c, 0, 0);
    strip.append(h("div", { class: `fr${i === P.cur ? " on" : ""}`, tabindex: "0", role: "button", "aria-pressed": String(i === P.cur), onclick: () => { P.cur = i; pixSync(); }, onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); P.cur = i; pixSync(); } } }, t, `${i + 1} · ${P.delays[i]}ms`));
  });
  const bar = $("#pixBar"); bar.innerHTML = "";
  const btn = (label, tip, fn, cls = "") => h("button", { class: cls, title: tip, onclick: fn }, label);
  bar.append(
    btn("+ Blank", "New empty frame after this one", () => { pixPush(); P.frames.splice(P.cur + 1, 0, pixNewFrame()); P.delays.splice(P.cur + 1, 0, P.delays[P.cur]); P.cur++; pixSync(); }),
    btn("Duplicate", "Copy this frame", () => { pixPush(); const c = pixNewFrame(); c.getContext("2d").drawImage(P.frames[P.cur], 0, 0); P.frames.splice(P.cur + 1, 0, c); P.delays.splice(P.cur + 1, 0, P.delays[P.cur]); P.cur++; pixSync(); }),
    btn("Delete", "Delete this frame", () => { if (P.frames.length < 2) return; pixPush(); P.frames.splice(P.cur, 1); P.delays.splice(P.cur, 1); P.cur = Math.min(P.cur, P.frames.length - 1); pixSync(); }, "danger"),
    btn("◀ Move", "Move this frame earlier", () => { if (P.cur < 1) return; pixPush(); for (const a of [P.frames, P.delays]) [a[P.cur - 1], a[P.cur]] = [a[P.cur], a[P.cur - 1]]; P.cur--; pixSync(); }),
    btn("Move ▶", "Move this frame later", () => { if (P.cur >= P.frames.length - 1) return; pixPush(); for (const a of [P.frames, P.delays]) [a[P.cur + 1], a[P.cur]] = [a[P.cur], a[P.cur + 1]]; P.cur++; pixSync(); }),
    btn(P.timer ? "■ Stop" : "▶ Play", "Preview the animation", pixPlay, P.timer ? "on" : ""),
    h("label", { title: "How long this frame is shown" }, " frame ms ", h("input", { type: "number", min: 20, max: 60000, step: 10, value: P.delays[P.cur], style: "width:72px",
      onchange: (e) => { pixPush(); P.delays[P.cur] = Math.max(20, Math.min(60000, +e.target.value || 100)); pixSync(); } })),
    btn("all frames", "Use this frame's time for every frame", () => { pixPush(); P.delays = P.delays.map(() => P.delays[P.cur]); pixSync(); }));
  $("#pixMsg").textContent = `${P.w}×${P.h} · ${P.frames.length} frame${P.frames.length > 1 ? "s" : ""}`;
  pixRender();
}
function pixPlay() {
  if (P.timer) { clearTimeout(P.timer); P.timer = null; pixSync(); return; }
  const step = () => {
    const strip = $("#pixFrames");
    strip.children[P.cur]?.classList.remove("on");
    strip.children[P.cur]?.setAttribute("aria-pressed", "false");
    P.cur = (P.cur + 1) % P.frames.length;
    strip.children[P.cur]?.classList.add("on");
    strip.children[P.cur]?.setAttribute("aria-pressed", "true");
    $("#pixBar input").value = P.delays[P.cur];
    pixRender(); P.timer = setTimeout(step, P.delays[P.cur]);
  };
  if (P.frames.length < 2) return;
  P.timer = setTimeout(step, P.delays[P.cur]); pixSync();
}
function pixRender() {
  const cv = $("#pixCanvas"), z = pixZoom(); cv.width = P.w * z; cv.height = P.h * z;
  const ctx = cv.getContext("2d"); ctx.imageSmoothingEnabled = false;
  const cell = Math.max(4, z >> 1); // transparency checkerboard
  for (let y = 0; y < cv.height; y += cell) for (let x = 0; x < cv.width; x += cell) { ctx.fillStyle = ((x / cell + y / cell) & 1) ? "#2b2f3a" : "#20232c"; ctx.fillRect(x, y, cell, cell); }
  if ($("#pixOnion").checked && P.cur > 0 && !P.timer) { ctx.globalAlpha = 0.3; ctx.drawImage(P.frames[P.cur - 1], 0, 0, cv.width, cv.height); ctx.globalAlpha = 1; }
  ctx.drawImage(P.frames[P.cur], 0, 0, cv.width, cv.height);
  if (P.drag && P.drag.preview) { ctx.fillStyle = P.color; for (const [x, y] of P.drag.preview) ctx.fillRect(x * z, y * z, z, z); }
  if (z >= 6) { ctx.strokeStyle = "#ffffff12"; ctx.beginPath(); for (let x = 1; x < P.w; x++) { ctx.moveTo(x * z + 0.5, 0); ctx.lineTo(x * z + 0.5, cv.height); } for (let y = 1; y < P.h; y++) { ctx.moveTo(0, y * z + 0.5); ctx.lineTo(cv.width, y * z + 0.5); } ctx.stroke(); }
  if (P.hover) { ctx.strokeStyle = "#ffffffaa"; ctx.strokeRect(P.hover[0] * z + 0.5, P.hover[1] * z + 0.5, z - 1, z - 1); }
}
function pixSet(x, y, erase) { // one pixel (plus its mirror image)
  const ctx = pixCtx(), pts = [[x, y]]; if ($("#pixMirror").checked) pts.push([P.w - 1 - x, y]);
  for (const [px, py] of pts) {
    if (px < 0 || py < 0 || px >= P.w || py >= P.h) continue;
    if (erase) ctx.clearRect(px, py, 1, 1); else { ctx.clearRect(px, py, 1, 1); ctx.fillStyle = P.color; ctx.fillRect(px, py, 1, 1); }
  }
}
function pixFill(x, y) { // 4-neighbour flood fill on exact colour
  const ctx = pixCtx(), img = ctx.getImageData(0, 0, P.w, P.h), d = img.data, at = (px, py) => (py * P.w + px) * 4;
  const t = d.slice(at(x, y), at(x, y) + 4), [r, g, b] = parseHex(P.color);
  if (t[0] === r && t[1] === g && t[2] === b && t[3] === 255) return;
  const stack = [[x, y]];
  while (stack.length) {
    const [px, py] = stack.pop(); if (px < 0 || py < 0 || px >= P.w || py >= P.h) continue;
    const o = at(px, py); if (d[o] !== t[0] || d[o + 1] !== t[1] || d[o + 2] !== t[2] || d[o + 3] !== t[3]) continue;
    d[o] = r; d[o + 1] = g; d[o + 2] = b; d[o + 3] = 255;
    stack.push([px + 1, py], [px - 1, py], [px, py + 1], [px, py - 1]);
  }
  ctx.putImageData(img, 0, 0);
}
function pixShape(tool, a, b) { // pixel list of a line / rectangle between two points
  if (tool === "line") return linePixels(a[0], a[1], b[0], b[1]);
  const [x0, x1] = [Math.min(a[0], b[0]), Math.max(a[0], b[0])], [y0, y1] = [Math.min(a[1], b[1]), Math.max(a[1], b[1])], out = [];
  for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) if ($("#pixFilled").checked || x === x0 || x === x1 || y === y0 || y === y1) out.push([x, y]);
  return out;
}
function pixFlip(horizontal) {
  pixPush(P.cur); const c = pixNewFrame(), ctx = c.getContext("2d");
  ctx.translate(horizontal ? P.w : 0, horizontal ? 0 : P.h); ctx.scale(horizontal ? -1 : 1, horizontal ? 1 : -1); ctx.drawImage(P.frames[P.cur], 0, 0);
  P.frames[P.cur] = c; pixSync();
}
function pixShift(dx, dy) {
  pixPush(P.cur); const c = pixNewFrame(); c.getContext("2d").drawImage(P.frames[P.cur], dx, dy); P.frames[P.cur] = c; pixSync();
}
function pixResize() {
  const w = Math.max(1, Math.min(135, +$("#pixW").value || P.w)), hh = Math.max(1, Math.min(240, +$("#pixH").value || P.h));
  if (w === P.w && hh === P.h) return;
  pixPush(); const old = P.frames; P.w = w; P.h = hh;
  P.frames = old.map((o) => { const c = pixNewFrame(); c.getContext("2d").drawImage(o, 0, 0); return c; }); pixSync();
}
async function pixSave() {
  $("#pixSave").disabled = true; $("#pixMsg").textContent = "Saving…";
  try {
    const info = await api("POST", "/api/images/compose", { frames: P.frames.map((c) => c.toDataURL("image/png")), delays: P.delays });
    clearTimeout(P.timer); P.timer = null; $("#pixDlg").close();
    const t = P.target && getEl(P.target);
    if (t) { // replace the image of an existing element, keeping its width (and the aspect of the new drawing)
      S.images[info.id] = info; t.asset = info.id; delete t.slides;
      const [sw, sh] = srcDims(t); t.h = Math.max(1, Math.round((t.w * sh) / sw)); clampEl(t); commit(); renderAll();
      status(`Updated the image (${info.w}×${info.h}, ${info.frames} frame${info.frames > 1 ? "s" : ""})`, "ok");
    } else { placeImageAsset(info, S.side, "Pixel art"); status(`Added pixel art (${info.w}×${info.h}, ${info.frames} frame${info.frames > 1 ? "s" : ""})`, "ok"); }
  } catch (e) { $("#pixMsg").textContent = e.message; }
  finally { $("#pixSave").disabled = false; }
}
async function editImagePixels(ref) { // load an existing image's frames into the editor
  const el = getEl(ref); if (!el) return;
  try {
    const d = await api("GET", `/api/images/${el.asset}/frames`);
    const frames = await Promise.all(d.frames.map((u) => new Promise((res) => { const im = new Image(); im.onload = () => { const c = document.createElement("canvas"); c.width = d.w; c.height = d.h; c.getContext("2d").drawImage(im, 0, 0); res(c); }; im.src = u; })));
    pixOpen({ w: d.w, h: d.h, frames, delays: d.delays, target: ref, label: elName(el) });
  } catch (e) { status(e.message, "err"); }
}
function pixWire() {
  const cv = $("#pixCanvas"), cell = (e) => { const r = cv.getBoundingClientRect(), z = r.width / P.w; return [Math.max(0, Math.min(P.w - 1, Math.floor((e.clientX - r.left) / z))), Math.max(0, Math.min(P.h - 1, Math.floor((e.clientY - r.top) / z)))]; };
  cv.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || P.timer) return;
    const c = cell(e); cv.setPointerCapture(e.pointerId);
    if (P.tool === "picker") { const d = pixCtx().getImageData(c[0], c[1], 1, 1).data; if (d[3] === 0) P.tool = "eraser"; else { P.color = "#" + [d[0], d[1], d[2]].map((v) => v.toString(16).padStart(2, "0")).join(""); P.tool = "pencil"; } pixSync(); return; }
    pixPush(P.cur);
    if (P.tool === "fill") { pixFill(...c); pixSync(); return; }
    P.drag = { start: c, last: c, preview: P.tool === "line" || P.tool === "rect" ? pixShape(P.tool, c, c) : null };
    if (P.tool === "pencil" || P.tool === "eraser") pixSet(c[0], c[1], P.tool === "eraser");
    pixRender();
  });
  cv.addEventListener("pointermove", (e) => {
    const c = cell(e); P.hover = c;
    if (P.drag) {
      if (P.tool === "pencil" || P.tool === "eraser") { for (const [x, y] of linePixels(P.drag.last[0], P.drag.last[1], c[0], c[1])) pixSet(x, y, P.tool === "eraser"); P.drag.last = c; }
      else P.drag.preview = pixShape(P.tool, P.drag.start, c);
    }
    pixRender();
  });
  const end = () => {
    if (!P.drag) return;
    if (P.drag.preview) { for (const [x, y] of P.drag.preview) pixSet(x, y, false); }
    P.drag = null; pixSync();
  };
  cv.addEventListener("pointerup", end); cv.addEventListener("pointercancel", end); cv.addEventListener("pointerleave", () => { P.hover = null; pixRender(); });
  $("#pixColor").oninput = (e) => { P.color = e.target.value; if (P.tool === "eraser" || P.tool === "picker") P.tool = "pencil"; pixSync(); };
  $("#pixOnion").onchange = pixRender; $("#pixResize").onclick = pixResize; $("#pixSave").onclick = pixSave;
  $("#pixCancel").onclick = () => { clearTimeout(P.timer); P.timer = null; $("#pixDlg").close(); };
  $("#pixDlg").addEventListener("close", () => { clearTimeout(P.timer); P.timer = null; });
  $("#pixDlg").addEventListener("keydown", (e) => {
    if (/INPUT|TEXTAREA/.test(e.target.tagName) && e.target.type !== "checkbox") return;
    const k = e.key.toLowerCase();
    if ((e.ctrlKey || e.metaKey) && k === "z") { e.preventDefault(); e.shiftKey ? pixRedo() : pixUndo(); return; }
    if ((e.ctrlKey || e.metaKey) && k === "y") { e.preventDefault(); pixRedo(); return; }
    const t = PIX_TOOLS.find(([, , key]) => key.toLowerCase() === k); if (t && !e.ctrlKey) { P.tool = t[0]; pixSync(); return; }
    if (k === ",") { P.cur = Math.max(0, P.cur - 1); pixSync(); } if (k === ".") { P.cur = Math.min(P.frames.length - 1, P.cur + 1); pixSync(); }
  });
}

