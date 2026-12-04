"use strict";
// =====================================================================================================================
// renderer: an exact software model of the generated firmware drawing one frame after a "force" redraw
function sanitize(font, s) { let out = ""; for (const c of String(s)) out += font.glyphs[c] ? c : (font.glyphs["?"] ? "?" : ""); return out; }
function textWidth(font, s) { let w = 0; for (const c of s) w += font.glyphs[c].w; return w; }

class Raster {
  constructor(bgHsv) { this.px = new Uint8ClampedArray(W * H * 4); this.fill(0, 0, W, H, bgHsv); }
  fillRgb(x, y, w, hh, rgb) {
    for (let j = Math.max(0, y); j < Math.min(H, y + hh); j++)
      for (let i = Math.max(0, x); i < Math.min(W, x + w); i++) { const o = (j * W + i) * 4; this.px[o] = rgb[0]; this.px[o + 1] = rgb[1]; this.px[o + 2] = rgb[2]; this.px[o + 3] = 255; }
  }
  fill(x, y, w, hh, hsv) { if (w > 0 && hh > 0) this.fillRgb(x, y, w, hh, hsvToRgb(hsv)); }
  pixels(list, hsv) { const c = hsvToRgb(hsv); for (const [x, y] of list) this.fillRgb(x, y, 1, 1, c); }
  line(x0, y0, x1, y1, hsv) { this.pixels(linePixels(x0, y0, x1, y1), hsv); }
  outline(x, y, w, hh, hsv) { const c = hsvToRgb(hsv); this.fillRgb(x, y, w, 1, c); this.fillRgb(x, y + hh - 1, w, 1, c); this.fillRgb(x, y, 1, hh, c); this.fillRgb(x + w - 1, y, 1, hh, c); }
  // text_at() from the generated C; returns the drawn box or null
  text(ax, y, align, font, s, fg, bg) {
    const w = s ? textWidth(font, s) : 0;
    if (w <= 0 || w > W) return null;
    let x = align === 0 ? ax : align === 1 ? ax - Math.trunc(w / 2) : ax - w;
    if (x + w > W) x = W - w;
    if (x < 0) x = 0;
    const pal = palette(fg, bg, 1 << font.bpp);
    let cx = x;
    for (const c of s) {
      const g = font.glyphs[c];
      for (let j = 0; j < font.lineHeight; j++) {
        const row = g.rows[j];
        for (let i = 0; i < g.w; i++) {
          const px = cx + i, py = y + j;
          if (px < 0 || px >= W || py < 0 || py >= H) continue;
          const rgb = pal[row.charCodeAt(i) - 48], o = (py * W + px) * 4;
          this.px[o] = rgb[0]; this.px[o + 1] = rgb[1]; this.px[o + 2] = rgb[2]; this.px[o + 3] = 255;
        }
      }
      cx += g.w;
    }
    return { x, y, w, h: font.lineHeight };
  }
  blit(x, y, data, w, hh) {
    for (let j = 0; j < hh; j++) for (let i = 0; i < w; i++) {
      const s = (j * w + i) * 4, px = x + i, py = y + j;
      if (px < 0 || px >= W || py < 0 || py >= H) continue;
      const o = (py * W + px) * 4;
      // RGB565 quantize like the panel
      const r5 = data[s] >> 3, g6 = data[s + 1] >> 2, b5 = data[s + 2] >> 3;
      this.px[o] = (r5 << 3) | (r5 >> 2); this.px[o + 1] = (g6 << 2) | (g6 >> 4); this.px[o + 2] = (b5 << 3) | (b5 >> 2); this.px[o + 3] = 255;
    }
  }
}

function modeLines(name, lines) {
  const chars = [...name]; const out = [""]; let cap = true;
  for (const ch of chars) {
    if (ch === "_") { if (out.length < lines) out.push(""); else out[out.length - 1] += " "; cap = true; }
    else { let c = ch; if (cap && c >= "a" && c <= "z") c = c.toUpperCase(); if (!cap && c >= "A" && c <= "Z") c = c.toLowerCase(); out[out.length - 1] += c; cap = false; }
  }
  return out;
}

const imgCache = {};   // asset id -> {img, ready}
const frameCache = {}; // id|w|h|bg -> ImageData pixels
const coverCache = new WeakMap();
function coverPixels(image, w, h) {
  let frames = coverCache.get(image);
  if (!frames) { frames = new Map(); coverCache.set(image, frames); }
  const key = `${w}x${h}`;
  if (!frames.has(key)) {
    const canvas = document.createElement("canvas"); canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext("2d"); ctx.drawImage(image, 0, 0, w, h);
    if (frames.size >= 16) frames.delete(frames.keys().next().value);
    frames.set(key, ctx.getImageData(0, 0, w, h).data);
  }
  return frames.get(key);
}
function assetImg(id) {
  if (!imgCache[id]) {
    const img = new Image();
    imgCache[id] = { img, ready: false };
    img.onload = () => { imgCache[id].ready = true; renderScreens(); };
    img.src = `/api/images/${id}`;
  }
  return imgCache[id];
}
function processedUrl(el, bgHex) { // server-rendered pixels (exact firmware output) when quality options are on
  if (!((el.smooth && (el.sharpen > 0 || el.linear)) || el.dither)) return null;
  return "/api/image-preview?" + new URLSearchParams({ asset: el.asset, w: el.w, h: el.h, rot: el.rot || 0, flipH: el.flipH ? 1 : 0, flipV: el.flipV ? 1 : 0,
    smooth: el.smooth ? 1 : 0, ps: clampI(el.pixelScale, 1, 4, 1), sharpen: el.sharpen || 0, linear: el.linear ? 1 : 0, dither: el.dither ? 1 : 0, bg: bgHex, fmt: S.doc.format || "pal256" });
}
const urlImgs = {};
function urlPixels(url, w, h, onReady) {
  let u = urlImgs[url];
  if (!u) {
    const img = new Image(); u = urlImgs[url] = { img, px: null };
    img.onload = () => { const c = document.createElement("canvas"); c.width = w; c.height = h; const x = c.getContext("2d");
      x.imageSmoothingEnabled = false; x.drawImage(img, 0, 0, w, h); u.px = x.getImageData(0, 0, w, h).data; onReady(); };
    img.src = url;
    const keys = Object.keys(urlImgs); if (keys.length > 40) delete urlImgs[keys[0]];
  }
  return u.px;
}
function framePixels(el, bgHex) {
  const url = processedUrl(el, bgHex);
  if (url) { const px = urlPixels(url, el.w, el.h, renderScreens); if (px) return px; }
  const ps = clampI(el.pixelScale, 1, 4, 1);
  const key = `${el.asset}|${el.w}|${el.h}|${el.rot}|${el.flipH}|${el.flipV}|${el.smooth}|${ps}|${bgHex}`;
  if (frameCache[key]) return frameCache[key];
  const a = assetImg(el.asset);
  if (!a.ready) return null;
  const c = document.createElement("canvas"); c.width = el.w; c.height = el.h;
  const ctx = c.getContext("2d");
  ctx.fillStyle = bgHex; ctx.fillRect(0, 0, el.w, el.h);
  if (ps > 1) {
    const pw = Math.max(1, Math.floor(el.w / ps)), ph = Math.max(1, Math.floor(el.h / ps));
    const tc = document.createElement("canvas"); tc.width = pw; tc.height = ph;
    const tctx = tc.getContext("2d");
    tctx.imageSmoothingEnabled = el.smooth; tctx.imageSmoothingQuality = "high";
    drawTransformed(tctx, a.img, { ...el, w: pw, h: ph }, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(tc, 0, 0, el.w, el.h);
  } else {
    ctx.imageSmoothingEnabled = el.smooth; ctx.imageSmoothingQuality = "high";
    drawTransformed(ctx, a.img, el, 0, 0);
  }
  if (Object.keys(frameCache).length > 40) for (const k in frameCache) delete frameCache[k];
  return (frameCache[key] = ctx.getImageData(0, 0, el.w, el.h).data);
}

// mirrors codegen._conditions
function visible(el) {
  if (el.hidden) return false;
  if (Array.isArray(el.layers) && el.layers.length && !el.layers.includes(S.sim.layer)) return false;
  const w = el.when || {}, sim = S.sim;
  if (w.activity === "active" && !(sim.idle < clampI(w.activitySecs, 1, 3600, 5))) return false;
  if (w.activity === "idle" && !(sim.idle >= clampI(w.activitySecs, 1, 3600, 5))) return false;
  if (sim.wpm < clampI(w.wpmMin, 0, 255, 0) || sim.wpm > clampI(w.wpmMax, 0, 255, 255)) return false;
  for (const [k, v] of [["caps", sim.caps], ["capsWord", sim.capsword], ["host", sim.host]]) {
    if (w[k] === "on" && !v) return false;
    if (w[k] === "off" && v) return false;
  }
  if (MUSIC_WHEN[w.music] && !MUSIC_WHEN[w.music](musicState())) return false;
  if (Array.isArray(w.mods) && w.mods.length && !w.mods.some((m) => sim[m])) return false;
  if (w.blink && Math.floor(simNow() / clampI(w.blinkMs, 100, 10000, 500)) % 2 !== 0) return false;
  const cn = clampI(w.cycleN, 0, 8, 0);
  if (cn >= 2 && Math.floor(simNow() / (clampI(w.cycleSecs, 1, 3600, 10) * 1000)) % cn !== clampI(w.cycleIdx, 0, cn - 1, 0)) return false;
  return true;
}
const hasWhen = (el) => { const w = el.when || {}; return (w.activity && w.activity !== "any") || w.wpmMin > 0 || (w.wpmMax != null && w.wpmMax < 255) ||
  ["caps", "capsWord", "host", "music"].some((k) => w[k] && w[k] !== "any") || (Array.isArray(w.mods) && w.mods.length > 0) || !!w.blink || clampI(w.cycleN, 0, 8, 0) >= 2; };

// draws one element; returns {box: selection box, drawn: true if pixels drawn, notes:[...]}
function drawEl(R, el, scr) {
  const bg = hsvOf(scr.bg);
  const notes = [];
  if (TEXTLIKE.has(el.type) || el.type === "layer") var font = fontOf(el.font);
  const al = ALIGNS[el.align] ?? 1;
  const san = (s, n = MAX_TEXT) => { const raw = cps(s, n); const out = sanitize(font, raw); if (out !== raw) notes.push("some characters aren't in this font (shown as ?)"); return out; };
  const anchorBox = (y, hh) => { const w = 24; const x = al === 0 ? el.x : al === 1 ? el.x - w / 2 : el.x - w; return { x: Math.max(0, Math.min(W - w, x)), y, w, h: hh, ghost: true }; };
  const textEl = (s, color, y = el.y) => {
    const b = R.text(el.x, y, al, font, s, hsvOf(color), bg);
    if (!b && s && textWidth(font, s) > W) notes.push("text is wider than the screen and won't be drawn");
    return b;
  };
  const asciiOnly = (t) => [...String(t).split(/\s+/).filter(Boolean).join(" ")].map((c) => (c >= " " && c <= "~" ? c : "?")).join("");
  const marqueeEl = (text) => { // aligns within [el.x, el.x + el.width] when it fits, scrolls from el.x when wider
    const fits = !text || textWidth(font, text) <= el.width;
    const win = marqueeWindow(font, text, el.width, marqueeStep(el.speed));
    const tx = !fits || al === 0 ? el.x : al === 1 ? el.x + Math.trunc(el.width / 2) : el.x + el.width;
    R.text(tx, el.y, fits ? al : 0, font, win, hsvOf(el.color), bg);
    return { box: { x: el.x, y: el.y, w: el.width, h: font.lineHeight }, notes };
  };
  switch (el.type) {
    case "text": {
      if (el.marquee) return marqueeEl(san(el.text));
      const b = textEl(san(el.text), el.color); return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "ptext": {
      const raw = S.sim.host && S.sim.slots[el.slot] ? asciiOnly(S.sim.slots[el.slot]).slice(0, 28) : san(el.placeholder ?? "--");
      if (el.marquee) return marqueeEl(raw);
      const b = textEl(raw, el.color); return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "encoder": {
      const d = S.sim.encDir, label = san(d === 1 ? el.cw ?? "+" : d === 2 ? el.ccw ?? "-" : el.idle ?? "");
      const b = textEl(label, d ? el.color : el.idleColor || "#505050"); return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "keymap": {
      const g = keymapGeometry(el.pitch, el.gap, el.scope, el.knobs), idle = hsvOf(el.idle), hot = hsvOf(el.hot), now = simNow();
      const os = legendOs(S.sim.os), lc = hsvOf(el.legendColor || "#ffffff");
      g.rects.forEach(([rx, ry, rw, rh], j) => {
        const i = g.keys[j];
        const since = S.sim.keyUp[i] == null ? Infinity : Math.floor((now - S.sim.keyUp[i]) / 100);
        const lv = S.sim.down.has(i) || S.sim.hold && HELD_KEYS.includes(i) ? 255 : el.mode === "heat" ? Math.max(0, 255 - el.decay * since) : 0;
        R.fill(el.x + rx, el.y + ry, rw, rh, [hot[0], mixU8(idle[1], hot[1], lv), mixU8(idle[2], hot[2], lv)]);
        if (el.legends && S.meta.legends) legendDraw(R, el.x + rx, el.y + ry, rw, rh, legendStateKc(keyCodeAt(i), S.sim.shift, S.sim.num), os, lc, el.legendSize);
      });
      if (el.legends && !S.meta.keymapLayers?.layers?.length) notes.push("no keymap to preview legends with (back up the Vial keymap)");
      return { box: { x: el.x, y: el.y, w: g.w, h: g.h }, notes };
    }
    case "ring": {
      const [start, sweep] = SHAPES[el.shape] || SHAPES.gauge, px = ringPixels(el.w, el.thickness, start, sweep).map(([x, y]) => [el.x + x, el.y + y]);
      const mx = srcMax(el), v = Math.max(0, Math.min(srcVal(el.source), mx)), want = Math.trunc((px.length * v) / mx);
      R.pixels(px, hsvOf(el.track)); R.pixels(px.slice(0, want), hsvOf(el.color));
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "aclock": {
      const g = aclockGeometry(el.x, el.y, el.w), tick = hsvOf(el.tickColor);
      R.pixels(g.face, tick);
      for (const t of g.ticks) R.line(t[0], t[1], t[2], t[3], tick);
      if (S.sim.host) {
        const now = new Date(), h = now.getHours(), m = now.getMinutes(), sec = el.seconds ? now.getSeconds() : 0;
        const ah = (h % 12) * 30 + Math.trunc(m / 2), am = m * 6 + Math.trunc(sec / 10), as = sec * 6;
        let e = polar(g.cx, g.cy, g.hour, ah); R.line(g.cx, g.cy, e[0], e[1], hsvOf(el.color));
        e = polar(g.cx, g.cy, g.min, am); R.line(g.cx, g.cy, e[0], e[1], hsvOf(el.color));
        if (el.seconds) { e = polar(g.cx, g.cy, g.sec, as); R.line(g.cx, g.cy, e[0], e[1], hsvOf(el.secColor)); }
      }
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "value": {
      const tpl = cps(el.template ?? "{}", MAX_TEXT); const i = tpl.indexOf("{}");
      const pre = san(i < 0 ? tpl : tpl.slice(0, i)), post = san(i < 0 ? "" : tpl.slice(i + 2));
      if (el.source === "lastkey") {
        const os = legendOs(S.sim.os), s = S.sim.lastKc && S.meta.legends ? legendQpText(legendLast(S.sim.lastKc, S.sim.lastMods, os), font) : "";
        const b = textEl(pre + s + post, el.color); return { box: b || anchorBox(el.y, font.lineHeight), notes };
      }
      let v = srcVal(el.source); if (el.percent) v = Math.trunc((v * 100) / srcMax(el));
      const b = textEl(pre + v + post, el.color); return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "layername": {
      const names = (el.names || []).slice(0, MAX_LAYERS).map((n) => san(n));
      const s = S.sim.layer < names.length ? names[S.sim.layer] : "";
      const b = textEl(s, el.color);
      const widest = Math.max(24, ...names.map((n) => (n ? textWidth(font, n) : 0)).filter((w) => w <= W));
      const x = al === 0 ? el.x : al === 1 ? el.x - Math.trunc(widest / 2) : el.x - widest;
      return { box: { x: Math.max(0, Math.min(W - widest, x)), y: el.y, w: Math.min(W, widest), h: font.lineHeight }, notes };
    }
    case "lock": {
      if (el.lock === "music") {
        const m = musicState(), k = ["labelOff", "label", "labelPaused"][m];
        const b = textEl(san(el[k] || MUSIC_LABELS[k]), [el.offColor || "#505050", el.color, el.pausedColor || "#f59e0b"][m]);
        return { box: b || anchorBox(el.y, font.lineHeight), notes };
      }
      const on = !!S.sim[el.lock], label = san(el.label ?? LOCK_LABEL[el.lock] ?? "CAP"), off = el.labelOff ? san(el.labelOff) : label;
      const b = textEl(on ? label : off, on ? el.color : el.offColor || "#505050");
      return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "clock": {
      let when = S.sim.host ? new Date() : null;
      if (el.clockSrc === "uptime") { // HH/mm/ss/D count up from power-on (see the C: hour = up/3600 % 100 ...)
        const up = Math.floor(simNow() / 1000); when = new Date();
        when.getHours = () => Math.floor(up / 3600) % 100; when.getMinutes = () => Math.floor(up / 60) % 60;
        when.getSeconds = () => up % 60; when.getDate = () => Math.floor(up / 86400) % 100;
      }
      const b = textEl(clockText(cps(el.format ?? "HH:mm", MAX_TEXT), font, when), el.color);
      return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "os": {
      const names = { ...OS_DEFAULT, ...(el.names || {}) };
      const b = textEl(san(names[S.sim.os] ?? ""), el.color); return { box: b || anchorBox(el.y, font.lineHeight), notes };
    }
    case "rgbmode": {
      const lines = modeLines(S.sim.mode, el.lines); let box = null;
      for (let i = 0; i < el.lines; i++) {
        const b = R.text(el.x, el.y + i * el.gap, al, font, i < lines.length ? sanitize(font, lines[i]) : "", hsvOf(el.color), bg);
        if (b) box = box ? union(box, b) : b;
      }
      const full = { x: 0, y: el.y, w: W, h: (el.lines - 1) * el.gap + font.lineHeight };
      return { box: box ? { ...full, x: box.x, w: box.w } : anchorBox(el.y, full.h), notes };
    }
    case "layer": {
      const lh = font.lineHeight, col = hsvOf(el.color), tc = hsvOf(el.textColor), atc = hsvOf(el.activeTextColor);
      const hh = lh + (el.style === "underline" ? 2 : 0);
      if (el.mode === "current") { // one cell showing the active layer's label (labels may overflow the cell)
        const i = S.sim.layer, mid = el.x + Math.trunc(el.cellW / 2);
        const label = cps(sanitize(font, el.labels?.[i] ? String(el.labels[i]) : String(i + 1)), 8);
        let b;
        if (el.style === "box") { R.fill(el.x, el.y, el.cellW, lh, col); b = R.text(mid, el.y, 1, font, label, atc, col); }
        else if (el.style === "glyph") b = R.text(mid, el.y, 1, font, label, atc, col);
        else if (el.style === "underline") { b = R.text(mid, el.y, 1, font, label, col, bg); R.fill(el.x, el.y + lh, el.cellW, 2, col); }
        else b = R.text(mid, el.y, 1, font, label, col, bg);
        const cell = { x: el.x, y: el.y, w: el.cellW, h: hh };
        return { box: b ? union(cell, b) : cell, notes };
      }
      for (let i = 0; i < el.count; i++) {
        const cx = el.x + i * el.step, mid = cx + Math.trunc(el.cellW / 2);
        const label = cps(sanitize(font, el.labels?.[i] ? String(el.labels[i]) : String(i + 1)), 8);
        const on = S.sim.layer === i;
        if (on) {
          if (el.style === "box") { R.fill(cx, el.y, el.cellW, lh, col); R.text(mid, el.y, 1, font, label, atc, col); }
          else if (el.style === "glyph") R.text(mid, el.y, 1, font, label, atc, col);
          else if (el.style === "underline") { R.text(mid, el.y, 1, font, label, col, bg); R.fill(cx, el.y + lh, el.cellW, 2, col); }
          else R.text(mid, el.y, 1, font, label, col, bg);
        } else {
          if (el.style === "box") R.fill(cx, el.y, el.cellW, lh, bg);
          if (el.style === "underline") R.fill(cx, el.y + lh, el.cellW, 2, bg);
          R.text(mid, el.y, 1, font, label, tc, bg);
        }
      }
      return { box: { x: el.x, y: el.y, w: layerExtent(el), h: hh }, notes };
    }
    case "bar": {
      const mx = srcMax(el), v = Math.min(srcVal(el.source), mx), col = hsvOf(el.color);
      R.fill(el.x, el.y, el.w, el.h, bg);
      if (el.direction === "up") { const fh = Math.trunc((el.h * v) / mx); R.fill(el.x, el.y + el.h - fh, el.w, fh, col); }
      else R.fill(el.x, el.y, Math.trunc((el.w * v) / mx), el.h, col);
      if (el.outline) R.outline(el.x, el.y, el.w, el.h, col);
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "graph": {
      const mx = srcMax(el), col = hsvOf(el.color), g = S.graphs[el.id];
      R.fill(el.x, el.y, el.w, el.h, bg);
      for (let c = 0; c < el.w; c++) {
        let v = g ? g.vals[c] : Math.round(srcVal(el.source) * (0.55 + 0.45 * Math.sin(c / 6)));
        if (v == null) continue;
        v = Math.min(v, mx);
        const bh = Math.trunc((el.h * v) / mx);
        R.fill(el.x + c, el.y + el.h - bh, 1, bh, col);
      }
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "rect": {
      const col = hsvOf(el.color);
      if (el.filled) R.fill(el.x, el.y, el.w, el.h, col); else R.outline(el.x, el.y, el.w, el.h, col);
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "cover": {
      const bdr = hsvOf(el.border || "#232a38"), sc = clampI(el.scale, 1, 4, 2);
      const pw = Math.max(1, Math.floor(el.w / sc)), ph = Math.max(1, Math.floor(el.h / sc));
      if (S.sim.host && (S.sim.playing || S.sim.paused)) {
        if (S.npCover && S.npCover.complete && S.npCover.naturalWidth > 0) {
          const url = `/api/cover-preview?w=${pw}&h=${ph}&sharpen=${el.sharpen || 0}&linear=${el.linear ? 1 : 0}&dither=${el.dither ? 1 : 0}&v=${S.npCoverGen || 0}`;
          const d = urlPixels(url, pw, ph, scheduleRenderScreens) || coverPixels(S.npCover, pw, ph);
          for (let py = 0; py < ph; py++) for (let px = 0; px < pw; px++) {
            const i = (py * pw + px) * 4;
            R.fillRgb(el.x + px * sc, el.y + py * sc, sc, sc, [d[i], d[i + 1], d[i + 2]]);
          }
        } else {
          for (let py = 0; py < ph; py++) for (let px = 0; px < pw; px++) {
            const r = Math.round(30 + (px / pw) * 180), g = Math.round(60 + (py / ph) * 120), b = 180;
            const d = Math.hypot(px - pw / 2, py - ph / 2);
            const v = d < pw * 0.14 ? 20 : d < pw * 0.34 ? 40 : 255;
            R.fillRgb(el.x + px * sc, el.y + py * sc, sc, sc, v === 255 ? [r, g, b] : [v, v, v]);
          }
        }
      } else {
        R.fill(el.x, el.y, el.w, el.h, bg);
      }
      R.outline(el.x, el.y, el.w, el.h, bdr);
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes };
    }
    case "image": {
      const info = S.images[el.asset];
      if (!info) { notes.push("image file missing"); return { box: { x: el.x, y: el.y, w: el.w || 20, h: el.h || 20 }, notes }; }
      const slides = [el.asset, ...(Array.isArray(el.slides) ? el.slides.filter((a) => a !== el.asset && S.images[a]) : [])].slice(0, 8);
      const cur = slides.length > 1 ? { ...el, asset: slides[slideIndex({ ...el, slides })] } : el;
      const px = framePixels(cur, scr.bg);
      if (px) R.blit(el.x, el.y, px, el.w, el.h);
      return { box: { x: el.x, y: el.y, w: el.w, h: el.h }, notes, anim: S.images[cur.asset].frames > 1, animEl: cur };
    }
  }
  return { box: { x: 0, y: 0, w: 1, h: 1 }, notes };
}
const union = (a, b) => { const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y); return { x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y }; };
const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

