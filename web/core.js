"use strict";
// =====================================================================================================================
// constants & tiny helpers
const W = 135, H = 240, SIDES = ["left", "right"], MAX_LAYERS = 16, MAX_TEXT = 40, SNAP = 5; // screen px at 2× zoom
// snapping reach in screen px, constant on your screen: 5 at 2×, 3 at 3-4×, 2 at 5×
const snapPx = () => Math.max(1, Math.round((SNAP * 2) / (S.zoom || 2)));
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const h = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) e.append(kid.nodeType ? kid : String(kid));
  return e;
};
// same rules as codegen._int/_num (null/garbage -> default, round half up)
const clampI = (v, lo, hi, d) => { v = v == null || v === "" ? NaN : Math.round(Number(v)); if (!Number.isFinite(v)) v = d; return Math.max(lo, Math.min(hi, v)); };
const clampN = (v, lo, hi, d) => { v = v == null || v === "" ? NaN : Number(v); if (!Number.isFinite(v)) v = d; return Math.max(lo, Math.min(hi, v)); };
const cps = (s, n) => Array.from(String(s ?? "")).slice(0, n).join("");
const uid = () => "e" + Math.random().toString(36).slice(2, 9);
const clone = (o) => JSON.parse(JSON.stringify(o));
const u8 = (v) => ((v % 256) + 256) % 256;

async function api(method, path, body) {
  const opt = { method, headers: { "X-Studio": "1" } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error((data && (data.error || data.log)) || r.statusText); e.data = data; throw e; }
  return data;
}

function status(msg, cls = "") { const s = $("#status"); s.className = cls; s.innerHTML = ""; if (cls === "busy") s.append(h("span", { class: "spin" }), " "); s.append(msg); s.title = msg; }

// =====================================================================================================================
// color math -- mirrors QMK so preview pixels match the panel
// '#rrggbb' -> QMK HSV888 exactly like codegen.qmk_hsv (python colorsys.rgb_to_hsv, then int(x*255))
function hexToHsv(hex) {
  const r = parseInt(hex.slice(1, 3), 16) / 255, g = parseInt(hex.slice(3, 5), 16) / 255, b = parseInt(hex.slice(5, 7), 16) / 255;
  const maxc = Math.max(r, g, b), minc = Math.min(r, g, b), v = maxc;
  if (minc === maxc) return [0, 0, Math.trunc(v * 255)];
  const s = (maxc - minc) / maxc;
  const rc = (maxc - r) / (maxc - minc), gc = (maxc - g) / (maxc - minc), bc = (maxc - b) / (maxc - minc);
  let hh = r === maxc ? bc - gc : g === maxc ? 2 + rc - bc : 4 + gc - rc;
  hh = (hh / 6) % 1; if (hh < 0) hh += 1; // python's float modulo
  return [Math.trunc(hh * 255), Math.trunc(s * 255), Math.trunc(v * 255)];
}
// quantum/color.c hsv_to_rgb_impl (no CIE), then RGB565 like qp_tft_panel
function hsvToRgb([hh, s, v]) {
  let rgb;
  if (s === 0) rgb = [v, v, v];
  else {
    const region = Math.trunc((hh * 6) / 255), rem = u8((hh * 2 - region * 85) * 3);
    const p = (v * (255 - s)) >> 8, q = (v * (255 - ((s * rem) >> 8))) >> 8, t = (v * (255 - ((s * (255 - rem)) >> 8))) >> 8;
    rgb = region === 0 || region === 6 ? [v, t, p] : region === 1 ? [q, v, p] : region === 2 ? [p, v, t] : region === 3 ? [p, q, v] : region === 4 ? [t, p, v] : [v, p, q];
  }
  const r5 = rgb[0] >> 3, g6 = rgb[1] >> 2, b5 = rgb[2] >> 3;
  return [(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)];
}
// qp_internal_interpolate_palette: fg/bg blend in HSV for anti-aliased fonts
const palCache = new Map();
function palette(fg, bg, steps) {
  const key = fg.join() + "|" + bg.join() + "|" + steps;
  if (palCache.has(key)) return palCache.get(key);
  let hf = fg[0], hb = bg[0];
  if (hf - hb >= 128) hb += 256; else if (hf - hb <= -128) hb -= 256;
  const out = [];
  for (let i = 0; i < steps; i++) {
    out.push(hsvToRgb([
      u8(Math.trunc(((hf - hb) * i) / (steps - 1)) + hb),
      u8(Math.trunc(((fg[1] - bg[1]) * i) / (steps - 1)) + bg[1]),
      u8(Math.trunc(((fg[2] - bg[2]) * i) / (steps - 1)) + bg[2]),
    ]));
  }
  if (palCache.size > 500) palCache.clear();
  palCache.set(key, out);
  return out;
}
const cssRgb = (rgb) => `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;

