"use strict";
// =====================================================================================================================
// state
const S = {
  doc: null, fonts: {}, fontList: [], images: {}, presets: {}, meta: { rgbModes: [], backlightLevels: 10 },
  side: "left", sel: null, extra: [], band: null, grid: { on: false, size: 5, rulers: true }, cursor: null, alignTo: "selection", zoom: 3, clipboard: null,
  undo: [], redo: [], lastCommit: { key: null, t: 0 }, fw: null, layoutHashes: null,
  sim: { layer: 0, caps: false, num: true, scroll: false, wpm: 72, hue: 129, sat: 189, val: 200, speed: 128, bl: 6, os: "linux", mode: "CYCLE_LEFT_RIGHT", demo: false,
    capsword: false, shift: false, ctrl: false, alt: false, gui: false, idle: 0, cpu: 23, ram: 41, keys: 1234, peakwpm: 96, host: true,
    temp: 62, vol: 55, mediapos: 40, netdown: 320, netup: 45, micmute: false, playing: true, paused: false, encDir: 0, lastKc: 0x06, lastMods: 0x08,
    slots: ["Daft Punk - Harder, Better, Faster, Stronger", "main", "", ""], down: new Set(), keyUp: {}, hold: false },
  graphs: {}, bboxes: { left: [], right: [] }, drag: null, guides: { left: [], right: [] }, hover: null, xferGhost: null,
  building: false, lastBuild: null, simOpen: false, liveMusic: true, npCover: null, npCoverUrl: null, npAccent: "#ffc600",
};

// accent colour: the RGB lighting (default), one fixed colour, or one per layer (mirrors codegen._accent)
function accentHsv() {
  const a = S.doc && S.doc.accent;
  if (a && a.mode === "fixed") { const [hh, ss] = hexToHsv(/^#[0-9a-f]{6}$/i.test(a.fixed) ? a.fixed : "#38bdf8"); return [hh, ss, 255]; }
  if (a && a.mode === "cover") {
    if (S.sim.host && (S.sim.playing || S.sim.paused)) {
      const [hh, ss] = hexToHsv(S.npAccent || "#ffc600"); return [hh, ss, 255];
    }
    const [hh, ss] = hexToHsv(/^#[0-9a-f]{6}$/i.test(a.fixed) ? a.fixed : "#38bdf8"); return [hh, ss, 255];
  }
  if (a && a.mode === "layer") {
    const fixed = /^#[0-9a-f]{6}$/i.test(a.fixed) ? a.fixed : "#38bdf8", c = a.layers && /^#[0-9a-f]{6}$/i.test(a.layers[S.sim.layer]) ? a.layers[S.sim.layer] : fixed;
    const [hh, ss] = hexToHsv(c); return [hh, ss, 255];
  }
  return [S.sim.hue, S.sim.sat, 255];
}
const hsvOf = (spec) => (spec === "accent" ? accentHsv() : hexToHsv(spec || "#ffffff"));
const fontOf = (id) => S.fonts[id] || S.fonts.px18;

// =====================================================================================================================
// element types: defaults, inspector fields, clamping (mirrors codegen._normalize_element)
const SOURCES = { wpm: "WPM", peakwpm: "Peak WPM", keys: "Keys pressed", uptime: "Uptime (minutes)", hue: "RGB hue", sat: "RGB saturation", val: "RGB brightness",
  speed: "RGB speed", backlight: "LCD backlight", layer: "Layer number", cpu: "PC CPU % (companion)", ram: "PC RAM % (companion)", temp: "PC CPU temperature °C (companion)",
  vol: "PC volume % (companion)", mediapos: "Song progress % (companion)", netdown: "Network down KB/s (companion)", netup: "Network up KB/s (companion)" };
const MAXED = new Set(["wpm", "peakwpm", "keys", "netdown", "netup", "uptime"]); // sources whose 100% point is configurable
const HOST_SOURCES = new Set(["cpu", "ram", "temp", "vol", "mediapos", "netdown", "netup"]);
const HOST_LOCKS = new Set(["micmute", "playing", "paused", "music"]);
const PALETTE_PC = new Set(["ptext", "clock", "aclock", "cover"]);
function needsCompanion(el) {
  if (!el || el.hidden) return false;
  if (el.type === "ptext" || el.type === "aclock" || el.type === "cover") return true;
  if (el.type === "clock" && el.clockSrc !== "uptime") return true;
  if (el.type === "lock" && HOST_LOCKS.has(el.lock)) return true;
  if (["value", "ring", "bar", "graph"].includes(el.type) && HOST_SOURCES.has(el.source)) return true;
  if (el.when && ["host", "music"].some((k) => el.when[k] && el.when[k] !== "any")) return true;
  return false;
}
function companionElements() {
  const out = [];
  for (const side of SIDES) for (const el of S.doc.screens[side].elements) if (needsCompanion(el)) out.push({ side, el });
  return out;
}
async function refreshCompanionCheck(action = "check") {
  const cbox = $("#companionCheck");
  cbox.innerHTML = "";
  cbox.append(h("div", { class: "muted" }, action === "install" ? "Installing / restarting companion service…" : "Checking companion & keyboard…"));
  try {
    const r = action === "install" ? await api("POST", "/api/companion", { action: "install" }) : await api("GET", "/api/companion");
    cbox.innerHTML = "";
    cbox.append(h("div", { style: `color:${r.running ? "var(--ok)" : "var(--warn)"}` }, `Companion service: ${r.running ? "running" : "not running"}`));
    if (!r.connected) {
      cbox.append(h("div", { class: "muted" }, r.message || "Keyboard not connected."));
    } else {
      cbox.append(h("div", { style: `color:${r.firmware ? "var(--ok)" : "var(--warn)"}` },
        `Keyboard HID (0xFF60): connected · ${r.firmware ? "companion firmware active (0xAC)" : "stock firmware (Build & Flash to enable)"}`));
      if (r.live !== undefined) {
        cbox.append(h("div", { style: `color:${r.live ? "var(--ok)" : "var(--muted)"}` },
          `Live EEPROM/HID: ${r.live ? "supported" : "not active"}`));
      }
    }
  } catch (err) {
    cbox.innerHTML = "";
    cbox.append(h("div", { style: "color:var(--danger)" }, err.message));
  }
}
function openCompanionDlg() {
  const items = companionElements();
  const box = $("#companionStatus"); box.innerHTML = "";
  if (items.length) {
    box.append(h("b", { style: "color:var(--accent)" }, `${items.length} element(s) in your layout use the PC companion:`));
    box.append(h("div", { class: "muted" }, items.map(({ side, el }) => `${side[0].toUpperCase()}: ${elName(el)}`).join(" · ")));
  } else {
    box.append(h("b", { style: "color:var(--ok)" }, "Standalone layout — no PC companion needed right now."));
    box.append(h("div", { class: "muted" }, "Add a Clock, Analog clock, Companion text, or PC stat (CPU, RAM, Vol, Media, Net) to use live host data."));
  }
  $("#companionCheckBtn").onclick = () => refreshCompanionCheck("check");
  $("#companionInstallBtn").onclick = () => refreshCompanionCheck("install");
  $("#companionDlg").showModal();
  refreshCompanionCheck("check");
}
const srcMax = (el) => (MAXED.has(el.source) ? el.max || 150 : { hue: 255, sat: 255, val: 255, speed: 255, backlight: S.meta.backlightLevels, layer: MAX_LAYERS, cpu: 100, ram: 100, temp: 100, vol: 100, mediapos: 100 }[el.source]);
const srcVal = (src) => ({ wpm: S.sim.wpm, peakwpm: S.sim.peakwpm, keys: S.sim.keys, uptime: Math.floor(simNow() / 60000), hue: S.sim.hue, sat: S.sim.sat, val: S.sim.val,
  speed: S.sim.speed, backlight: S.sim.bl, layer: S.sim.layer + 1, cpu: S.sim.cpu, ram: S.sim.ram, temp: S.sim.temp, vol: S.sim.vol, mediapos: S.sim.mediapos,
  netdown: S.sim.netdown, netup: S.sim.netup }[src]);
// ms since the (simulated) keyboard booted: drives marquee, blink, page cycling, slideshows and the uptime clock
const HELD_KEYS = [7, 8, 20, 21, 33, 46]; // keys shown as held by the "Hold some keys" preview checkbox
const T0 = performance.now();
const simNow = () => performance.now() - T0 + (S.sim.uptimeOffset || 0);
// indicators (mirror codegen.LOCKS); modifiers / Caps Word come from the USB half, synced to the other
const LOCKS = { caps: "Caps Lock", num: "Num Lock", scroll: "Scroll Lock", capsword: "Caps Word", shift: "Shift held", ctrl: "Ctrl held", alt: "Alt held", gui: "GUI/Super held",
  micmute: "Mic muted (companion)", music: "Music: playing / paused / stopped (companion)", playing: "Music playing (companion)", paused: "Music paused (companion)" };
const LOCK_LABEL = { caps: "CAP", num: "NUM", scroll: "SCR", capsword: "WORD", shift: "SFT", ctrl: "CTL", alt: "ALT", gui: "GUI", micmute: "MUTE", playing: "PLAY", paused: "PAUSE", music: "PLAYING" };
const MUSIC_LABELS = { label: "PLAYING", labelPaused: "PAUSED", labelOff: "STOPPED" };
const musicState = () => (!S.sim.host ? 0 : S.sim.playing ? 1 : S.sim.paused ? 2 : 0);
const MUSIC_WHEN = { playing: (m) => m === 1, paused: (m) => m === 2, active: (m) => m > 0, stopped: (m) => m === 0 };
// clock (mirror codegen.CLOCK_TOKEN / CLOCK_C)
const CLOCK_TOKEN = /YYYY|YY|MMM|MM|M|DD|D|ddd|HH|H|hh|h|mm|ss|A|\[[^\]]*\]/g;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
// ---- geometry shared with codegen.py (integer maths; test_preview.py compares every function) -------------------------
function clampQuality(el) { el.sharpen = clampI(el.sharpen, 0, 200, 0); el.linear = !!el.linear; el.dither = !!el.dither; }
function keymapKeys(scope = "board", knobs = true) { // indices into S.keys (mirrors codegen.keymap_keys)
  const keys = S.keys || [], half = Math.floor((Math.max(...keys.map((k) => k[0])) + 1) / 2), knob = S.meta.knobMatrix || [];
  const side = scope === "left" || scope === "right";
  return keys.map((_, i) => i).filter((i) => (!side || (keys[i][0] < half) === (scope === "left"))
    && (knobs || !knob.some(([r, c]) => keys[i][0] === r && keys[i][1] === c)));
}
function keymapMaxPitch(scope = "board", knobs = true) {
  const idx = keymapKeys(scope, knobs), k = S.keys || [];
  if (!idx.length) return 8;
  const x0 = Math.min(...idx.map((i) => k[i][2])), units = Math.max(...idx.map((i) => k[i][2] + k[i][4])) - x0;
  return Math.max(4, Math.min(24, Math.trunc(W / units)));
}
function keymapGeometry(pitch, gap, scope = "board", knobs = true) { // key rectangles relative to the element (mirrors codegen.keymap_geometry)
  const idx = keymapKeys(scope, knobs), k = S.keys || [];
  const x0 = idx.length ? Math.min(...idx.map((i) => k[i][2])) : 0, y0 = idx.length ? Math.min(...idx.map((i) => k[i][3])) : 0;
  const rects = idx.map((i) => { const [, , kx, ky, kw, kh] = k[i]; return [Math.floor((kx - x0) * pitch + 0.5), Math.floor((ky - y0) * pitch + 0.5),
    Math.max(1, Math.floor(kw * pitch + 0.5) - gap), Math.max(1, Math.floor(kh * pitch + 0.5) - gap)]; });
  return { rects, keys: idx, w: rects.length ? Math.max(...rects.map((r) => r[0] + r[2])) : 1, h: rects.length ? Math.max(...rects.map((r) => r[1] + r[3])) : 1 };
}
const mixU8 = (a, b, lv) => { const d = (b - a) * lv; return a + (d >= 0 ? Math.floor(d / 255) : -Math.floor(-d / 255)); }; // C integer division
const SHAPES = { full: [0, 360], gauge: [-135, 270], half: [-90, 180] };
const ringCache = new Map();
function ringPixels(d, t, start, sweep) {
  const key = [d, t, start, sweep].join();
  if (ringCache.has(key)) return ringCache.get(key);
  const inner2 = 2 * t < d ? (d - 2 * t) ** 2 : -1, startU = Math.floor(start * 1e6 + 0.5), sweepU = Math.floor(sweep * 1e6 + 0.5), M = 360000000, out = [];
  for (let y = 0; y < d; y++) for (let x = 0; x < d; x++) {
    const cx = 2 * x + 1 - d, cy = 2 * y + 1 - d, d2 = cx * cx + cy * cy;
    if (d2 > d * d || d2 < inner2) continue;
    const ang = Math.floor(Math.atan2(cx, -cy) * (180 / Math.PI) * 1e6 + 0.5), rel = (((ang - startU) % M) + M) % M;
    if (rel < sweepU || sweepU >= M) out.push([rel, d2, y, x]);
  }
  out.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3]);
  const px = out.map((o) => [o[3], o[2]]);
  if (ringCache.size > 50) ringCache.clear();
  ringCache.set(key, px);
  return px;
}
const SIN_TABLE = Array.from({ length: 360 }, (_, a) => Math.floor(1000 * Math.sin(a * (Math.PI / 180)) + 0.5));
const divRound = (n, den) => (n >= 0 ? Math.floor((n + (den >> 1)) / den) : -Math.floor((-n + (den >> 1)) / den));
function polar(cx, cy, len, deg) {
  deg = ((deg % 360) + 360) % 360;
  return [cx + divRound(len * SIN_TABLE[deg], 1000), cy - divRound(len * SIN_TABLE[(deg + 90) % 360], 1000)];
}
function linePixels(x0, y0, x1, y1) { // integer Bresenham, same as line_px() in the generated C
  const dx = Math.abs(x1 - x0), sx = x0 < x1 ? 1 : -1, dy = -Math.abs(y1 - y0), sy = y0 < y1 ? 1 : -1, out = [];
  let err = dx + dy;
  for (;;) {
    out.push([x0, y0]);
    if (x0 === x1 && y0 === y1) return out;
    const e2 = 2 * err;
    if (e2 >= dy) { err += dy; x0 += sx; }
    if (e2 <= dx) { err += dx; y0 += sy; }
  }
}
function aclockGeometry(x, y, d) {
  const r = (d - 1) >> 1, cx = x + r, cy = y + r, ticks = [];
  for (let k = 0; k < 12; k++) {
    const ln = Math.max(1, k % 3 === 0 ? 4 : 2);
    ticks.push([...polar(cx, cy, r - 1, k * 30), ...polar(cx, cy, Math.max(0, r - 1 - ln), k * 30)]);
  }
  return { cx, cy, face: ringPixels(d, 1, 0, 360).map(([px, py]) => [x + px, y + py]), ticks,
    hour: Math.max(1, Math.floor((r * 5) / 10)), min: Math.max(1, Math.floor((r * 75) / 100)), sec: Math.max(1, Math.floor((r * 85) / 100)) };
}
// window of `s` (scrolled by `step` chars, looping with a 3-space gap) that fits `maxw` px: marquee_window() in the generated C
function marqueeWindow(font, s, maxw, step) {
  const chars = [...s];
  if (!chars.length || textWidth(font, s) <= maxw) return s;
  const cyc = chars.length + 3, off = step % cyc;
  let out = "";
  for (let k = 0; k < 47; k++) {
    const i = (off + k) % cyc, nxt = out + (i < chars.length ? chars[i] : " ");
    if (textWidth(font, nxt) > maxw) break;
    out = nxt;
  }
  return out;
}
const marqueeStep = (speed) => Math.floor(simNow() / Math.floor(1000 / speed));
const slideIndex = (el) => { // slideshow: sequential, or a hash of the period when shuffling (same maths as the C)
  const n = el.slides.length, period = Math.floor(simNow() / (clampI(el.slideSecs, 1, 3600, 10) * 1000));
  return el.shuffle ? ((Math.imul(period, 2654435761) >>> 0) >>> 12) % n : period % n;
};

function clockText(fmt, font, d) { // d = Date, or null for the "companion not connected" placeholder
  const p2 = (n) => String(n).padStart(2, "0"), hr = d && d.getHours(), h12 = d && (hr % 12 || 12);
  const val = d && { YYYY: String(d.getFullYear()).padStart(4, "0"), YY: p2(d.getFullYear() % 100), MMM: MONTHS[d.getMonth()], MM: p2(d.getMonth() + 1), M: String(d.getMonth() + 1),
    DD: p2(d.getDate()), D: String(d.getDate()), ddd: WDAYS[(d.getDay() + 6) % 7], HH: p2(hr), H: String(hr), hh: p2(h12), h: String(h12), mm: p2(d.getMinutes()), ss: p2(d.getSeconds()), A: hr < 12 ? "AM" : "PM" };
  const ph = { YYYY: "----", YY: "--", MMM: "---", MM: "--", M: "-", DD: "--", D: "-", ddd: "---", HH: "--", H: "-", hh: "--", h: "-", mm: "--", ss: "--", A: "--" };
  let out = "", pos = 0;
  for (const m of fmt.matchAll(CLOCK_TOKEN)) {
    out += sanitize(font, fmt.slice(pos, m.index));
    out += m[0].startsWith("[") ? sanitize(font, m[0].slice(1, -1)) : (d ? val : ph)[m[0]];
    pos = m.index + m[0].length;
  }
  return out + sanitize(font, fmt.slice(pos));
}
const ALIGNS = { left: 0, center: 1, right: 2 };
const OS_DEFAULT = { macos: "MacOS", ios: "Apple", windows: "Windows", linux: "Linux", unsure: "Unsure" };
const TEXTLIKE = new Set(["text", "value", "layername", "lock", "os", "rgbmode", "clock", "ptext", "encoder"]);
const DYNAMIC = new Set(["keymap", "value", "layername", "lock", "os", "rgbmode", "layer", "bar", "graph", "clock", "ptext", "encoder", "ring", "aclock"]);

const TYPES = {
  text: { label: "Text", ic: "T", make: () => ({ text: "Hello", font: "px24", align: "center", x: 67, y: 100, color: "#ffffff" }) },
  value: { label: "Value", ic: "#", make: () => ({ source: "wpm", template: "WPM:{}", percent: false, max: 150, font: "px18", align: "center", x: 67, y: 100, color: "#ffffff" }) },
  layer: { label: "Layer boxes", ic: "▦", make: () => ({ mode: "all", font: "px18", x: 2, y: 100, count: 4, cellW: 30, step: 33, style: "box", color: "accent", textColor: "#ffffff", activeTextColor: "#000000", labels: [] }) },
  layername: { label: "Layer name", ic: "L", make: () => ({ names: ["BASE", "LOWER", "RAISE", "ADJUST"], font: "px24", align: "center", x: 67, y: 100, color: "accent" }) },
  lock: { label: "Lock / modifier", ic: "⇪", make: () => ({ lock: "caps", label: "CAPS", labelOff: "", font: "px18", align: "center", x: 67, y: 100, color: "accent", offColor: "#505050" }) },
  ptext: { label: "Companion text", ic: "✎", make: () => ({ slot: 0, placeholder: "--", font: "px18", align: "center", x: 67, y: 100, color: "#ffffff", marquee: true, width: 125, speed: 4 }) },
  ring: { label: "Ring gauge", ic: "◯", make: () => ({ source: "wpm", max: 150, w: 60, h: 60, x: 37, y: 100, thickness: 6, shape: "gauge", color: "accent", track: "#232a38" }) },
  aclock: { label: "Analog clock", ic: "⌚", make: () => ({ w: 71, h: 71, x: 32, y: 100, color: "#ffffff", secColor: "#ff4040", tickColor: "#6b7280", seconds: true }) },
  keymap: { label: "Key map", ic: "⌨", make: () => ({ scope: S.side === "right" ? "right" : "left", pitch: 18, gap: 1, mode: "heat", decay: 16, idle: "#2a3040", hot: "accent", legends: true, legendColor: "#ffffff", x: 0, y: 100 }) },
  encoder: { label: "Knob feedback", ic: "↻", make: () => ({ cw: "VOL+", ccw: "VOL-", idle: "", hold: 800, font: "px24", align: "center", x: 67, y: 100, color: "accent", idleColor: "#505050" }) },
  clock: { label: "Clock / date", ic: "◷", make: () => ({ format: "HH:mm", font: "px24", align: "center", x: 67, y: 100, color: "#ffffff" }) },
  os: { label: "Host OS", ic: "⌘", make: () => ({ font: "px18", align: "center", x: 67, y: 100, color: "accent", names: {} }) },
  rgbmode: { label: "RGB effect", ic: "✦", make: () => ({ font: "px18", align: "center", x: 67, y: 100, lines: 2, gap: 20, color: "accent" }) },
  bar: { label: "Bar", ic: "▬", make: () => ({ source: "wpm", max: 150, x: 10, y: 100, w: 115, h: 12, color: "accent", outline: true, direction: "right" }) },
  graph: { label: "Graph", ic: "∿", make: () => ({ source: "wpm", max: 150, x: 0, y: 100, w: 135, h: 50, color: "accent", every: 1 }) },
  rect: { label: "Shape", ic: "□", make: () => ({ x: 10, y: 100, w: 115, h: 2, color: "#ffffff", filled: true }) },
  cover: { label: "Cover art", ic: "♫", make: () => ({ x: 22, y: 70, w: 90, h: 90, scale: 2, border: "#232a38", sharpen: 50, linear: true, dither: false }) },
  image: { label: "Image / GIF", ic: "▣", make: null },
};

function elName(el) {
  if (el.name) return el.name;
  const t = TYPES[el.type].label;
  if (el.type === "text") return `"${el.text}"`;
  if (el.type === "value") return `${t}: ${el.template || "{}"}`.replace("{}", `‹${el.source}›`);
  if (el.type === "lock") return LOCKS[el.lock] || "Lock";
  if (el.type === "clock") return `Clock ${el.format}`;
  if (el.type === "bar" || el.type === "graph") return `${t}: ${SOURCES[el.source]}`;
  if (el.type === "image") { const i = S.images[el.asset]; return i ? `Image ${i.w}×${i.h}${i.frames > 1 ? ` · ${i.frames}f` : ""}` : "Image (missing)"; }
  return t;
}

const IMG_MAX_W = W * 4, IMG_MAX_H = H * 4;
// source size after rotation (what "1×" means)
function srcDims(el) { const i = S.images[el.asset] || { w: 1, h: 1 }; return el.rot === 90 || el.rot === 270 ? [i.h, i.w] : [i.w, i.h]; }
const visibleRect = (el) => { const x0 = Math.max(0, el.x), y0 = Math.max(0, el.y); return { x: x0, y: y0, w: Math.min(W, el.x + el.w) - x0, h: Math.min(H, el.y + el.h) - y0 }; };
// draw an image element's transform (flip, then rotate clockwise -- same order as server.flatten_image)
function drawTransformed(ctx, img, el, x, y, z = 1) {
  const [ow, oh] = el.rot === 90 || el.rot === 270 ? [el.h, el.w] : [el.w, el.h];
  ctx.save();
  ctx.translate((x + el.w / 2) * z, (y + el.h / 2) * z);
  ctx.rotate((el.rot * Math.PI) / 180);
  ctx.scale(el.flipH ? -1 : 1, el.flipV ? -1 : 1);
  ctx.drawImage(img, (-ow / 2) * z, (-oh / 2) * z, ow * z, oh * z);
  ctx.restore();
}
function layerExtent(el) { return el.mode === "current" ? el.cellW : (el.count - 1) * el.step + el.cellW; }

function clampEl(el) {
  const f = el.font !== undefined ? fontOf(el.font) : null;
  if (f && !S.fonts[el.font]) el.font = "px18";
  const lh = f ? f.lineHeight : 0;
  if (TEXTLIKE.has(el.type)) { el.x = clampI(el.x, 0, W, 67); }
  if ((el.type === "text" || el.type === "ptext") && el.marquee) {
    el.x = Math.min(el.x, W - 8); el.width = Math.min(clampI(el.width, 8, W, W), W - el.x); el.speed = clampI(el.speed, 1, 20, 4);
  }
  switch (el.type) {
    case "text": case "value": case "layername": case "lock": case "os": case "clock": case "ptext":
      el.y = clampI(el.y, 0, H - lh, 0); break;
    case "encoder":
      el.hold = clampI(el.hold, 100, 10000, 800); el.y = clampI(el.y, 0, H - lh, 0); break;
    case "keymap": {
      if (!["board", "left", "right"].includes(el.scope)) el.scope = "board";
      el.knobs = el.knobs ?? true; el.knobs = !!el.knobs;
      const cap = keymapMaxPitch(el.scope, el.knobs);
      el.pitch = clampI(el.pitch, 4, cap, el.scope === "board" ? Math.min(8, cap) : cap); el.gap = clampI(el.gap, 0, Math.max(0, el.pitch >> 1), 1); el.decay = clampI(el.decay, 1, 255, 16);
      if (el.mode !== "press" && el.mode !== "heat") el.mode = "heat";
      el.legends = !!el.legends; el.legendSize = clampI(el.legendSize, 0, 3, 0);
      const g = keymapGeometry(el.pitch, el.gap, el.scope, el.knobs); el.w = g.w; el.h = g.h;
      el.x = clampI(el.x, 0, W - g.w, Math.floor((W - g.w) / 2)); el.y = clampI(el.y, 0, H - g.h, 0); break;
    }
    case "cover":
      el.w = clampI(el.w, 16, W, 90); el.h = clampI(el.h, 16, W, el.w);
      el.scale = clampI(el.scale, 1, 4, 2); clampQuality(el);
      el.x = clampI(el.x, 0, W - el.w, 0); el.y = clampI(el.y, 0, H - el.h, 0); break;
    case "ring": case "aclock": {
      const w0 = clampI(el.w, 8, W, 60), h0 = clampI(el.h, 8, W, w0);
      let d = Math.min(w0, h0);
      if (el.type === "aclock") d = Math.min(W, Math.max(15, d | 1)); // odd: the centre is a real pixel
      el.w = el.h = d; el.x = clampI(el.x, 0, W - d, 0); el.y = clampI(el.y, 0, H - d, 0);
      if (el.type === "ring") {
        el.thickness = clampI(el.thickness, 1, Math.max(1, Math.floor(d / 2)), Math.min(6, Math.max(1, Math.floor(d / 2))));
        el.max = clampI(el.max, 1, 100000, 150);
      }
      break;
    }
    case "rgbmode":
      el.lines = clampI(el.lines, 1, 3, 1);
      el.gap = clampI(el.gap, Math.floor(lh / 2), 80, lh + 2);
      el.y = clampI(el.y, 0, H - lh - (el.lines - 1) * el.gap, 0); break;
    case "layer": {
      el.count = clampI(el.count, 1, 9, 4);
      el.cellW = clampI(el.cellW, 4, W, 32);
      el.step = clampI(el.step, el.cellW, W, el.cellW + 1);
      if (layerExtent(el) > W) {
        el.step = Math.max(el.cellW, Math.floor((W - el.cellW) / Math.max(1, el.count - 1)));
        if (layerExtent(el) > W) el.count = Math.max(1, Math.floor((W - el.cellW) / el.step) + 1);
      }
      const hh = lh + (el.style === "underline" ? 2 : 0);
      el.x = clampI(el.x, 0, W - layerExtent(el), 0);
      el.y = clampI(el.y, 0, H - hh, 0); break;
    }
    case "bar": case "graph": case "rect":
      el.w = clampI(el.w, 1, W, 60); el.h = clampI(el.h, 1, H, 12);
      el.x = clampI(el.x, 0, W - el.w, 0); el.y = clampI(el.y, 0, H - el.h, 0);
      if (el.max !== undefined) el.max = clampI(el.max, 1, 100000, 150);
      if (el.every !== undefined) el.every = clampI(el.every, 1, 50, 1);
      break;
    case "image": { // mirrors codegen: may hang off-screen (≥1px visible); only the visible crop is built
      const info = S.images[el.asset];
      if (!info) break;
      el.rot = [0, 90, 180, 270].includes(el.rot) ? el.rot : 0;
      el.flipH = !!el.flipH; el.flipV = !!el.flipV; el.smooth = !!el.smooth;
      el.pixelScale = clampI(el.pixelScale, 1, 4, 1); clampQuality(el);
      const [sw, sh] = srcDims(el);
      if (el.w == null || el.h == null) { const s = clampN(el.scale, 0.05, 16, 1); el.w = Math.max(1, Math.floor(sw * s)); el.h = Math.max(1, Math.floor(sh * s)); }
      delete el.scale;
      el.w = clampI(el.w, 1, IMG_MAX_W, sw); el.h = clampI(el.h, 1, IMG_MAX_H, sh);
      el.x = clampI(el.x, 1 - el.w, W - 1, 0); el.y = clampI(el.y, 1 - el.h, H - 1, 0); break;
    }
  }
  return el;
}

