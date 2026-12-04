// key legends in the preview: mirrors legends.py label()/last_key() and the firmware's legend_draw() (data from /api/meta)
const LG = () => S.meta.legends;
const legendOs = (variant) => (variant === "macos" || variant === "ios" ? "mac" : variant === "windows" ? "win" : "linux");
const lgCodes = (s) => [...s].map((c) => c.charCodeAt(0));
const lgNum = (p, n) => lgCodes((p + n).slice(0, 4));
function lgBase(kc, os) { const L = LG(); return L.os[os][kc] || L.basic[kc] || [[], []]; }
function lgPrefix(m4, os) { const p = LG().prefix[os]; return [[0, 0], [2, 1], [1, 2], [3, 3]].filter(([b]) => m4 & (1 << b)).map(([, i]) => p[i]); }
function legendLabel(kc, os) { // -> [full codes, tiny codes]
  const L = LG();
  if (kc < 0x100) return lgBase(kc, os);
  if (kc <= 0x1fff) {
    const m = (kc >> 8) & 0x0f, b = kc & 0xff;
    if (m === 0x02 && L.shifted[b]) return [[L.shifted[b]], [L.shifted[b]]];
    const [f, t] = lgBase(b, os);
    return [[...lgPrefix(m, os), ...f].slice(0, 4), t];
  }
  if (kc <= 0x4fff) return lgBase(kc & 0xff, os);
  if (kc <= 0x51ff) return [lgNum("LM", (kc >> 5) & 0x0f), [L.layer]];
  if (kc >= 0x52a0 && kc <= 0x52bf) { const p = lgPrefix(kc & 0x0f, os); return [p.slice(0, 4), p.slice(0, 1)]; }
  for (const [s, n] of L.layerKeys) if (kc >= s && kc <= s + 0x1f) return [lgNum(n, kc & 0x1f), [L.layer]];
  if (kc >= 0x5700 && kc <= 0x57ff) return [lgNum("TD", kc & 0xff), lgCodes("T")];
  if (kc >= 0x7700 && kc <= 0x777f) return [lgNum("M", kc & 0x7f), lgCodes("M")];
  if (kc >= 0x7800 && kc <= 0x78ff) return [lgCodes("RGB"), lgCodes("*")];
  if (L.named[kc]) return L.named[kc];
  if (kc >= 0x7e02 && kc <= 0x7e3f) return [lgNum("KB", kc - 0x7e00), lgCodes("K")];
  if (kc >= 0x7e40 && kc <= 0x7e7f) return [lgNum("U", kc - 0x7e40), lgCodes("U")];
  return [[], []];
}
function legendStateKc(kc, shift, num) { // mirrors legends.state_kc()
  const L = LG();
  if (!num && kc >= 0x59 && kc <= 0x63) return L.kpNav[kc - 0x59];
  if (shift && kc < 0x100 && L.shifted[kc]) return 0x0200 | kc;
  return kc;
}
function legendLast(kc, mods8, os) {
  if (kc >= 0xe0 && kc <= 0xe7) return legendLabel(kc, os)[0];
  const m4 = (mods8 | (mods8 >> 4)) & 0x0f, L = LG();
  if (m4 === 0x02 && kc < 0x100 && L.shifted[kc]) return [L.shifted[kc]];
  return [...lgPrefix(m4, os), ...legendLabel(kc, os)[0]];
}
const lgGlyph = (c) => LG().glyphs[c] || LG().glyphs[63];
const legendWidth = (cs) => (cs.length ? cs.reduce((w, c) => w + lgGlyph(c)[0].length + 1, 0) - 1 : 0);
function legendDraw(R, x, y, w, h, kc, os, hsv, sz = 0) { // mirrors the firmware's legend_draw()
  const [full, tiny] = legendLabel(kc, os);
  let cs = full, lw = legendWidth(full), sc;
  if (!cs.length) return;
  if (!sz) {
    if (lw > w - 2) { if (!tiny.length || !tiny[0]) return; cs = tiny.slice(0, 1); lw = legendWidth(cs); if (lw > w) return; }
    sc = lw * 2 <= w - 2 && h >= 12 ? 2 : 1;
  } else {
    for (sc = sz; sc && (lw * sc > w - 2 || 5 * sc > h); sc--);
    if (!sc) {
      if (!tiny.length || !tiny[0]) return;
      cs = tiny.slice(0, 1); lw = legendWidth(cs);
      for (sc = sz; sc && (lw * sc > w || 5 * sc > h); sc--);
      if (!sc) return;
    }
  }
  let gx = x + Math.trunc((w - lw * sc) / 2); const gy = y + Math.trunc((h - 5 * sc) / 2);
  for (const c of cs) {
    const rows = lgGlyph(c);
    rows.forEach((r, ri) => { for (let ci = 0; ci < r.length; ci++) if (r[ci] === "#") R.fill(gx + ci * sc, gy + ri * sc, sc, sc, hsv); });
    gx += (rows[0].length + 1) * sc;
  }
}
function legendQpText(cs, font) { // icon glyph if the font has it, else its word (modifier words joined with "+")
  const L = LG(); let out = "";
  cs.forEach((c, i) => {
    if (c < 0x80) { out += String.fromCharCode(c); return; }
    const [uni, word] = L.icons[c - 0x80];
    if (uni && font.glyphs[uni]) { out += uni; return; }
    out += sanitize(font, word) + (L.modIcons.includes(c) && i + 1 < cs.length ? "+" : "");
  });
  return out;
}
function keyCodeAt(i) { // what key i sends on the simulated layer (transparent falls through to layer 0)
  const layers = S.meta.keymapLayers?.layers || [];
  let kc = layers[S.sim.layer]?.[i] ?? 0;
  if (kc === 1) kc = layers[0]?.[i] ?? 0;
  return kc;
}
