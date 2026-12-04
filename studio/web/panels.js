"use strict";
// =====================================================================================================================
// panels
function renderAll() { renderScreens(); renderList(); renderInspector(); renderWarnings(); renderBuildPanel(); updateUndoButtons(); }

// widgets that differ only in where their content comes from share one palette button; the inspector's Kind select
// switches between them (stored types are unchanged, so firmware, presets and saved layouts are unaffected)
const FAMILIES = {
  text: { label: "Text", ic: "T", kinds: { text: "Fixed text", ptext: "Companion text", value: "Live value", clock: "Clock / date" } },
  layer: { label: "Layer", ic: "▦", kinds: { layer: "Layer boxes", "layer:badge": "Layer badge", layername: "Layer name" } },
  bar: { label: "Gauge", ic: "◔", kinds: { bar: "Bar", ring: "Ring" } },
};
const FAMILY_OF = Object.fromEntries(Object.entries(FAMILIES).flatMap(([f, F]) => Object.keys(F.kinds).map((k) => [k.split(":")[0], f])));
const KIND_PROPS = { "layer:badge": { mode: "current", font: "px24", cellW: 40 }, layer: { mode: "all" } };
const kindOf = (el) => (el.type === "layer" && el.mode === "current" ? "layer:badge" : el.type);
const KEEP_KEYS = ["id", "name", "group", "locked", "hidden", "when", "layers"];
const SHARED_KEYS = ["font", "align", "color", "source", "max", "percent", "marquee", "width", "speed"];

function renderPalette() {
  const p = $("#palette"); p.innerHTML = "";
  for (const [type, t] of Object.entries(TYPES)) {
    if (FAMILY_OF[type] && FAMILY_OF[type] !== type) continue;
    const fam = FAMILIES[type];
    const label = fam ? fam.label : t.label, ic = fam ? fam.ic : t.ic;
    const pc = !fam && PALETTE_PC.has(type);
    p.append(h("button", {
      title: type === "image" ? "PNG, GIF, WebP or APNG; or drop files onto a screen"
        : `Add ${label} to the ${S.side} screen${fam ? ` (Kind: ${Object.values(fam.kinds).join(", ")})` : ""}${pc ? " (uses PC companion)" : ""}`,
      onclick: () => (type === "image" ? $("#imgFile").click() : addElement(type)),
    }, h("span", { class: "ic" }, ic), label, pc ? h("span", { class: "pcdot", title: "Requires PC companion" }) : null));
    if (type === "image") p.append(h("button", { title: "Draw your own sprite or animation here (32×32 to start)", onclick: () => pixOpen() }, h("span", { class: "ic" }, "✏"), "Pixel art"));
  }
}

function switchKind(el, kind) {
  if (kindOf(el) === kind || el.locked) return;
  const type = kind.split(":")[0];
  const side = S.sel.side, els = S.doc.screens[side].elements, old = boxOf(side, el.id);
  const n = el.type === type ? { ...el } : { type, ...TYPES[type].make() };
  for (const k of KEEP_KEYS) if (el[k] !== undefined) n[k] = el[k];
  if (el.type !== type) for (const k of SHARED_KEYS) if (el[k] !== undefined && k in n) n[k] = el[k];
  Object.assign(n, KIND_PROPS[kind] || {});
  if (el.type === "text" && type === "ptext") n.placeholder = el.text;
  if (el.type === "ptext" && type === "text" && el.placeholder) n.text = el.placeholder;
  n.x = el.x; n.y = el.y;
  clampEl(n);
  els[els.indexOf(el)] = n;
  renderScreens();
  const nb = boxOf(side, n.id);
  if (old && nb) { // keep the visual centre where it was
    n.x += Math.round(old.x + old.w / 2 - (nb.x + nb.w / 2)); n.y += Math.round(old.y + old.h / 2 - (nb.y + nb.h / 2)); clampEl(n);
  }
  commit(); renderAll();
}

function renderList() {
  for (const b of $$(".sideTab")) b.classList.toggle("on", b.dataset.side === S.side);
  const list = $("#elList"); list.innerHTML = "";
  const els = S.doc.screens[S.side].elements;
  if (!els.length) list.append(h("div", { class: "empty" }, "Nothing here yet. Add something above, or pick a preset."));
  els.forEach((el) => {
    const sel = isSelected(S.side, el.id);
    const masked = Array.isArray(el.layers) && el.layers.length;
    list.append(h("div", {
      class: `elrow${sel ? " sel" : ""}${el.hidden ? " hidden" : ""}`, tabindex: "0", role: "button", "aria-pressed": String(sel),
      onclick: (e) => select({ side: S.side, id: el.id }, { toggle: e.shiftKey || e.ctrlKey }),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select({ side: S.side, id: el.id }, { toggle: e.shiftKey || e.ctrlKey }); } },
      onmouseenter: () => { S.hover = { side: S.side, id: el.id }; drawOverlay(S.side); },
      onmouseleave: () => { S.hover = null; drawOverlay(S.side); },
    },
      h("span", { class: "ic" }, TYPES[el.type].ic),
      h("span", { class: "nm", title: elName(el) }, elName(el), masked ? h("span", { class: "muted" }, ` · L${el.layers.map((l) => l + 1).join(",")}`) : null,
        hasWhen(el) ? h("span", { class: "muted", title: "Has 'Show when' conditions" }, " · ⚑") : null,
        el.group ? h("span", { class: "muted", title: "Grouped: selects together" }, " · ⛓") : null, el.locked ? h("span", { class: "muted", title: "Locked" }, " · 🔒") : null),
      needsCompanion(el) ? h("span", { class: "pctag", title: "Requires PC companion running" }, "PC") : null,
      h("button", { class: "eye", title: el.hidden ? "Show (also included in build)" : "Hide (excluded from build)", onclick: (e) => { e.stopPropagation(); el.hidden = !el.hidden; commit(); renderAll(); } }, el.hidden ? "◌" : "●")));
  });
}

// ---- inspector fields
const MARQUEE_FIELDS = [["marquee", "Scroll", "bool", { hint: "long text scrolls in a window instead of being dropped" }],
  ["width", "Window (px)", "num", { min: 8, max: W, when: (el) => el.marquee }], ["speed", "Speed", "num", { min: 1, max: 20, hint: "chars/s", when: (el) => el.marquee }]];
const MAX_FIELD = ["max", "Max (100%)", "num", { min: 1, max: 100000, when: (el) => MAXED.has(el.source) }];
const SMOOTHED = (el) => !!el.smooth;
const FIELDS = {
  text: [["text", "Text", "text", { primary: true }], ["font"], ["align"], ["color", "Color", "color"],
    ...MARQUEE_FIELDS],
  ptext: [["slot", "Slot", "select", { options: { 0: "Slot 0 (now playing)", 1: "Slot 1", 2: "Slot 2", 3: "Slot 3" } }],
    ["placeholder", "Placeholder", "text", { hint: "shown without the companion" }], ["font"], ["align"], ["color", "Color", "color"],
    ...MARQUEE_FIELDS],
  encoder: [["cw", "Clockwise", "text", { primary: true }], ["ccw", "Counter-cw", "text"], ["idle", "Idle", "text", { hint: "shown when not turning" }],
    ["hold", "Hold (ms)", "num", { min: 100, max: 10000 }], ["font"], ["align"], ["color", "Turning", "color"], ["idleColor", "Idle", "color"]],
  keymap: [["scope", "Keys", "select", { options: { board: "Whole keyboard", left: "Left half", right: "Right half" } }],
    ["mode", "Shows", "select", { options: { heat: "Heat trail (fades out)", press: "Only while held" } }], ["pitch", "Key size", "num", { min: 4, max: (el) => keymapMaxPitch(el.scope, el.knobs), hint: "px incl. gap; the max fills the screen width" }],
    ["knobs", "Knob buttons", "bool"], ["legends", "Legends", "bool"], ["legendColor", "Legend", "color", { when: (el) => el.legends }],
    ["legendSize", "Legend size", "select", { when: (el) => el.legends, options: { 0: "Auto (fits the key)", 1: "Small (1×)", 2: "Medium (2×)", 3: "Large (3×)" } }],
    ["gap", "Gap", "num", { min: 0, max: 4 }], ["decay", "Fade speed", "num", { min: 1, max: 255, hint: "heat lost per 100ms", when: (el) => el.mode === "heat" }],
    ["idle", "Idle key", "color"], ["hot", "Pressed key", "color"]],
  ring: [["source", "Shows", "source"], MAX_FIELD,
    ["shape", "Shape", "select", { options: { gauge: "Gauge (270°)", full: "Full circle", half: "Half (180°)" } }], ["diam"],
    ["thickness", "Thickness", "num", { min: 1, max: 67 }], ["color", "Color", "color"], ["track", "Track", "color"]],
  aclock: [["diam"], ["seconds", "Second hand", "bool"], ["color", "Hands", "color"], ["secColor", "Seconds", "color"], ["tickColor", "Face", "color"]],
  cover: [["size"], ["scale", "Pixel size", "select", { options: { 1: "1× (native)", 2: "2× (pixel art)", 3: "3× (chunky)", 4: "4× (retro)" } }], ["border", "Border", "color"], ["sharpen", "Sharpen", "num", { min: 0, max: 200, hint: "% — crisper edges after shrinking; 0 off, ~50 subtle, 100+ strong" }],
    ["linear", "Gamma-correct scaling", "bool"], ["dither", "Dither", "bool", { hint: "smoother gradients with the 256/16-colour palette" }]],
  value: [["source", "Shows", "source"], ["template", "Template", "text", { hint: "{} is replaced by the value", primary: true }], ["percent", "As percent", "bool"],
    MAX_FIELD, ["font"], ["align"], ["color", "Color", "color"]],
  layer: [["mode", "Shows", "select", { options: { all: "A cell per layer", current: "Current layer only" } }],
    ["count", "Layers", "num", { min: 1, max: 9, when: (el) => el.mode !== "current" }], ["style", "Style", "select", { options: { box: "Filled box", glyph: "Stock (glyph)", underline: "Underline", color: "Color only" } }],
    ["labels", "Labels", "list", { hint: "one per line, top = layer 1 (default 1,2,3…)", max: MAX_LAYERS }], ["font"], ["cellW", "Cell width", "num", { min: 4, max: W }],
    ["step", "Spacing", "num", { min: 4, max: W, when: (el) => el.mode !== "current" }],
    ["color", "Highlight", "color"], ["textColor", "Text", "color", { when: (el) => el.mode !== "current" }], ["activeTextColor", "Active text", "color", { when: (el) => el.style === "box" || el.style === "glyph" }]],
  layername: [["names", "Names", "list", { hint: "one per layer, top = layer 1", max: MAX_LAYERS, primary: true }], ["font"], ["align"], ["color", "Color", "color"]],
  clock: [["clockSrc", "Time from", "select", { options: { time: "PC clock (companion)", uptime: "Uptime since power-on" } }],
    ["format", "Format", "clockfmt", { primary: true }], ["font"], ["align"], ["color", "Color", "color"]],
  lock: [["lock", "Shows", "select", { options: LOCKS }], ["label", "Label (on)", "text", { primary: true, hint: "default: CAP, NUM, SFT…", when: (el) => el.lock !== "music" }],
    ["labelOff", "Label (off)", "text", { hint: "blank = same as on", when: (el) => el.lock !== "music" }],
    ["label", "Playing", "text", { primary: true, hint: "default: PLAYING", when: (el) => el.lock === "music" }],
    ["labelPaused", "Paused", "text", { hint: "default: PAUSED", when: (el) => el.lock === "music" }],
    ["labelOff", "Stopped", "text", { hint: "default: STOPPED; also shown while the companion is off", when: (el) => el.lock === "music" }],
    ["font"], ["align"], ["color", "On color", "color"], ["pausedColor", "Paused color", "color", { when: (el) => el.lock === "music" }], ["offColor", "Off color", "color", { noAccent: false }]],
  os: [["font"], ["align"], ["color", "Color", "color"], ["names", "Names", "osnames"]],
  rgbmode: [["lines", "Max lines", "num", { min: 1, max: 3 }], ["gap", "Line spacing", "num", { min: 1, max: 80 }], ["font"], ["align"], ["color", "Color", "color"]],
  bar: [["source", "Shows", "source"], MAX_FIELD,
    ["direction", "Fills", "select", { options: { right: "Left → right", up: "Bottom → up" } }], ["size"], ["color", "Color", "color"], ["outline", "Outline", "bool"]],
  graph: [["source", "Shows", "source"], MAX_FIELD,
    ["every", "Speed", "num", { min: 1, max: 50, hint: "×100ms per column" }], ["size"], ["color", "Color", "color"]],
  rect: [["size"], ["color", "Color", "color"], ["filled", "Filled", "bool"]],
  image: [["scale"], ["pixelScale", "Pixelate", "select", { options: { 1: "1× (sharp)", 2: "2× (retro)", 3: "3× (blocky)", 4: "4× (chunky)" } }],
    ["sharpen", "Sharpen", "num", { min: 0, max: 200, hint: "% — crisper edges after shrinking; 0 off, ~50 subtle, 100+ strong", when: SMOOTHED }],
    ["linear", "Gamma-correct scaling", "bool", { when: SMOOTHED }], ["dither", "Dither", "bool", { hint: "smoother gradients with the 256/16-colour palette" }]],
};

let _rafRender = 0;
function scheduleRenderScreens() {
  if (_rafRender) return;
  _rafRender = requestAnimationFrame(() => { _rafRender = 0; renderScreens(); });
}

function field(label, ...ctl) {
  const row = h("div", { class: "field" }, h("span", {}, label), h("div", { class: "ctl" }, ...ctl));
  if (typeof label === "string" && label) {
    const first = row.querySelector("input, select, textarea");
    if (first && !first.hasAttribute("aria-label") && !first.id) first.setAttribute("aria-label", label);
  }
  return row;
}

function renderInspector() {
  const box = $("#inspector"); box.innerHTML = "";
  const el = getEl(S.sel);
  if (!el) {
    box.append(h("h3", {}, "Screen"),
      h("div", { class: "muted" }, "Click an element on a screen to edit it. Add elements from the left, or start from a preset."),
      field("Left bg", colorCtl(S.doc.screens.left, "bg", "bgleft", true)),
      field("Right bg", colorCtl(S.doc.screens.right, "bg", "bgright", true)));
    return;
  }
  if (S.extra.length) { renderMultiInspector(box); return; }
  const side = S.sel.side;
  const set = (k, v, key = k) => { if (el.locked && (k === "x" || k === "y" || k === "w" || k === "h" || k === "scale")) return warnLocked(); el[k] = v; clampEl(el); commit(el.id + key); renderScreens(); renderList(); renderWarnings(); syncInspectorXY(); };

  box.append(h("div", { class: "insp-title" },
    h("span", { class: "ic", style: "color:var(--accent);font-weight:700" }, TYPES[el.type].ic),
    h("input", { type: "text", value: el.name || "", placeholder: elName({ ...el, name: "" }), title: "Name (only shown here)", oninput: (e) => { el.name = e.target.value; commit(el.id + "name"); renderList(); } })));
  const fam = FAMILIES[FAMILY_OF[el.type]];
  if (fam) {
    box.append(field("Kind", h("select", { title: el.locked ? "Unlock to change the kind" : "Switch what this element shows; position and shared settings are kept",
      disabled: !!el.locked, onchange: (e) => switchKind(el, e.target.value) },
      ...Object.entries(fam.kinds).map(([k, label]) => h("option", { value: k, selected: k === kindOf(el) }, label + (PALETTE_PC.has(k) ? " (companion)" : ""))))));
  }
  if (needsCompanion(el)) {
    box.append(h("div", { class: "pcnote" },
      h("div", { class: "row" }, h("span", { style: "color:var(--accent)" }, "Uses PC companion"), h("button", { onclick: openCompanionDlg }, "Setup…")),
      h("div", { class: "muted" }, "Shows -- / placeholder until the companion runs on your computer.")));
  }
  box.append(h("div", { class: "row" },
    h("button", { class: "icon", title: "Draw earlier (behind) [", onclick: () => moveOrder(-1) }, "↑"),
    h("button", { class: "icon", title: "Draw later (on top) ]", onclick: () => moveOrder(1) }, "↓"),
    h("button", { title: "Cut (Ctrl+X)", onclick: () => copySel(true) }, "Cut"),
    h("button", { title: "Copy (Ctrl+C); paste with Ctrl+V or right-click → Paste here", onclick: () => copySel() }, "Copy"),
    h("button", { title: "Duplicate (Ctrl+D)", onclick: () => duplicateSel() }, "Duplicate"),
    h("button", { class: el.locked ? "on" : "", title: "Lock: can't be moved, resized or deleted by accident", onclick: () => setLock(!el.locked) }, el.locked ? "🔒 Locked" : "Lock"),
    h("button", { title: `Copy to the ${side === "left" ? "right" : "left"} screen`, onclick: () => duplicateSel(side === "left" ? "right" : "left") }, side === "left" ? "→ Right" : "← Left"),
    h("button", { class: "danger", title: "Delete (Del)", onclick: deleteSel }, "Delete")));

  // position + alignment
  const xy = h("div", { class: "xy" },
    "x", h("input", { type: "number", "data-xy": "x", value: el.x, oninput: (e) => set("x", e.target.value, "xy") }),
    "y", h("input", { type: "number", "data-xy": "y", value: el.y, oninput: (e) => set("y", e.target.value, "xy") }));
  box.append(field(TEXTLIKE.has(el.type) ? "Anchor" : "Position", xy));
  const ab = h("div", { class: "alignbar" });
  for (const [k, t, tip] of [["left", "⇤", "Align left"], ["hcenter", "↔", "Center horizontally"], ["right", "⇥", "Align right"], ["top", "⤒", "Align top"], ["vcenter", "↕", "Center vertically"], ["bottom", "⤓", "Align bottom"], ["center", "⊕", "Center both X & Y"], ["gap", "Fit gap", "Center in the biggest empty space"]])
    ab.append(h("button", { class: "icon", title: tip, onclick: () => alignSel(k) }, t));
  box.append(field("Align", ab));

  for (const [k, label, kind, opt = {}] of FIELDS[el.type]) {
    if (opt.when && !opt.when(el)) continue;
    if (k === "font") { box.append(field("Font", fontSelect(el.font, (v) => set("font", v)))); continue; }
    if (k === "align") {
      const g = h("div", { class: "alignbar" });
      for (const a of ["left", "center", "right"]) g.append(h("button", { class: `icon${el.align === a ? " on" : ""}`, title: `Anchor = ${a} edge of the text`, onclick: () => { set("align", a); renderInspector(); } }, { left: "⟸", center: "⟺", right: "⟹" }[a]));
      box.append(field("Text align", g)); continue;
    }
    if (k === "diam") {
      box.append(field("Diameter", h("input", { type: "number", min: 8, max: W, value: el.w, onchange: (e) => { el.w = el.h = +e.target.value; clampEl(el); commit(); renderAll(); } }),
        h("span", { class: "muted" }, el.type === "aclock" ? "odd sizes only" : "")));
      continue;
    }
    if (k === "size") {
      const sqDef = el.type === "cover" || el.type === "ring" || el.type === "aclock";
      const lock = el.lockAspect !== undefined ? !!el.lockAspect : sqDef;
      const wIn = h("input", { type: "number", min: 1, max: W, value: el.w, oninput: (e) => {
        const nw = Math.max(1, Math.min(W, Math.round(+e.target.value) || 1));
        if (lock && el.w) el.h = Math.max(1, Math.min(H, Math.round((nw * el.h) / el.w)));
        el.w = nw; clampEl(el); commit("size"); renderScreens();
      } });
      const hIn = h("input", { type: "number", min: 1, max: H, value: el.h, oninput: (e) => {
        const nh = Math.max(1, Math.min(H, Math.round(+e.target.value) || 1));
        if (lock && el.h) el.w = Math.max(1, Math.min(W, Math.round((nh * el.w) / el.h)));
        el.h = nh; clampEl(el); commit("size"); renderScreens();
      } });
      box.append(field("Size", h("div", { class: "xy" }, "w", wIn, "h", hIn,
        h("button", { class: `icon${lock ? " on" : ""}`, title: lock ? "Aspect locked (corner handles keep it; hold Shift to free)" : "Aspect free",
          onclick: () => { el.lockAspect = !lock; commit(); renderInspector(); } }, lock ? "🔗" : "⛓︎"))));
      continue;
    }
    if (k === "scale" && el.type === "image") {
      const info = S.images[el.asset];
      const [sw, sh] = srcDims(el);
      const place = (w, hh, center = true) => { // resize keeping the visual center (or top-left)
        const cx = el.x + el.w / 2, cy = el.y + el.h / 2;
        el.w = Math.max(1, Math.round(w)); el.h = Math.max(1, Math.round(hh));
        if (center) { el.x = Math.round(cx - el.w / 2); el.y = Math.round(cy - el.h / 2); }
        clampEl(el); commit(); renderAll();
      };
      const fill = (mode) => { // fit = whole image visible, fill = covers the screen (crops), stretch = exact screen
        const s = mode === "fit" ? Math.min(W / sw, H / sh) : Math.max(W / sw, H / sh);
        if (mode === "stretch") { el.w = W; el.h = H; } else { el.w = Math.max(1, Math.round(sw * s)); el.h = Math.max(1, Math.round(sh * s)); }
        el.x = Math.trunc((W - el.w) / 2); el.y = Math.trunc((H - el.h) / 2); clampEl(el); commit(); renderAll();
      };
      const lock = el.lockAspect !== false;
      const wIn = h("input", { type: "number", min: 1, max: IMG_MAX_W, value: el.w, onchange: (e) => place(+e.target.value, lock ? (+e.target.value * el.h) / el.w : el.h, false) });
      const hIn = h("input", { type: "number", min: 1, max: IMG_MAX_H, value: el.h, onchange: (e) => place(lock ? (+e.target.value * el.w) / el.h : el.w, +e.target.value, false) });
      box.append(field("Size", h("div", { class: "xy" }, "w", wIn, "h", hIn,
        h("button", { class: `icon${lock ? " on" : ""}`, title: lock ? "Aspect locked (corner handles keep it; hold Shift to free)" : "Aspect free", onclick: () => { el.lockAspect = !lock; commit(); renderInspector(); } }, lock ? "🔗" : "⛓︎"))));
      const fit = h("div", { class: "alignbar" },
        h("button", { title: "Whole image visible, as large as possible", onclick: () => fill("fit") }, "Fit"),
        h("button", { title: "Cover the whole screen, keeping aspect (edges get cropped)", onclick: () => fill("fill") }, "Fill screen"),
        h("button", { title: "Exactly 135×240 (distorts)", onclick: () => fill("stretch") }, "Stretch"));
      box.append(field("Screen", fit));
      const px = h("div", { class: "alignbar" });
      for (const s of [1, 2, 3, 4]) px.append(h("button", { class: `icon${el.w === sw * s && el.h === sh * s ? " on" : ""}`, title: `${s}× pixel-perfect (${sw * s}×${sh * s})`, onclick: () => place(sw * s, sh * s) }, `${s}×`));
      px.append(h("button", { class: "icon", title: "Half size", onclick: () => place(el.w / 2, el.h / 2) }, "½"));
      box.append(field("Pixel scale", px));
      box.append(field("Transform", h("div", { class: "alignbar" },
        h("button", { class: `icon${el.flipH ? " on" : ""}`, title: "Flip horizontally", onclick: () => { el.flipH = !el.flipH; commit(); renderAll(); } }, "⇋ Flip H"),
        h("button", { class: `icon${el.flipV ? " on" : ""}`, title: "Flip vertically", onclick: () => { el.flipV = !el.flipV; commit(); renderAll(); } }, "⥮ Flip V"),
        h("button", { class: "icon", title: "Rotate 90° clockwise (keeps the center)", onclick: () => {
          const cx = el.x + el.w / 2, cy = el.y + el.h / 2;
          el.rot = (el.rot + 90) % 360; [el.w, el.h] = [el.h, el.w];
          el.x = Math.round(cx - el.w / 2); el.y = Math.round(cy - el.h / 2); clampEl(el); commit(); renderAll();
        } }, `⟳ ${el.rot}°`))));
      box.append(field("Smooth", h("label", { title: "Smooth scaling for photos; off keeps pixel art crisp" }, h("input", { type: "checkbox", checked: el.smooth, onchange: (e) => { el.smooth = e.target.checked; commit(); renderAll(); } }), " smooth scaling (photos)")));
      if (info) {
        const bpp = { pal256: 1, pal16: 0.5, rgb565: 2 }[S.doc.format] || 1, v = visibleRect(el);
        const est = Math.round((v.w * v.h * bpp * info.frames) / 1024);
        const cropped = v.w < el.w || v.h < el.h;
        box.append(h("div", { class: "muted" }, `source ${info.w}×${info.h}${info.original ? ` (downscaled from ${info.original.join("×")}; 540×960 is the largest usable size)` : ""} · ${info.frames} frame${info.frames > 1 ? "s" : ""} · on screen ${v.w}×${v.h}${cropped ? " (rest is cropped)" : ""} · ≈${est} KB flash before compression`));
      }
      box.append(h("div", { class: "row" }, h("button", { onclick: () => { S.replaceTarget = { ...S.sel }; $("#imgFile").click(); } }, "Replace image…"),
        h("button", { title: "Edit this image's pixels and frames in the pixel editor", onclick: () => editImagePixels({ ...S.sel }) }, "Edit pixels…")));
      // slideshow: more images shown in the same box (stretched to its size), switching every N seconds
      const slides = Array.isArray(el.slides) ? el.slides.filter((a) => S.images[a]) : [];
      box.append(h("h3", { style: "margin-top:8px" }, `Slideshow${slides.length ? ` · ${slides.length + 1} images` : ""}`));
      for (const a of slides) {
        box.append(h("div", { class: "row" }, h("img", { src: `/api/images/${a}`, style: "height:28px;image-rendering:pixelated;border-radius:3px" }),
          h("span", { class: "muted" }, `${S.images[a].w}×${S.images[a].h}${S.images[a].frames > 1 ? ` · ${S.images[a].frames}f` : ""}`),
          h("button", { class: "icon", title: "Remove from slideshow", onclick: () => { el.slides = slides.filter((x) => x !== a); commit(); renderAll(); } }, "✕")));
      }
      box.append(h("button", { onclick: () => { S.slideTarget = { ...S.sel }; $("#imgFile").click(); } }, "Add image to slideshow…"));
      if (slides.length) {
        box.append(field("Switch every", h("input", { type: "number", min: 1, max: 3600, value: el.slideSecs ?? 10, onchange: (e) => { el.slideSecs = clampI(e.target.value, 1, 3600, 10); commit(); renderAll(); } }), "s"),
          field("Order", h("label", {}, h("input", { type: "checkbox", checked: !!el.shuffle, onchange: (e) => { el.shuffle = e.target.checked; commit(); renderAll(); } }), " shuffle")));
      }
      continue;
    }
    if (kind === "text") {
      box.append(field(label, h("input", { type: "text", value: el[k] ?? "", placeholder: opt.hint || "", "data-primary": opt.primary ? "" : null, maxlength: MAX_TEXT, oninput: (e) => set(k, e.target.value) })));
    } else if (kind === "num") {
      const mx = typeof opt.max === "function" ? opt.max(el) : opt.max;
      box.append(field(label, h("input", { type: "number", min: opt.min, max: mx, value: el[k], oninput: (e) => set(k, e.target.value) }), opt.hint ? h("span", { class: "muted" }, opt.hint) : null));
    } else if (kind === "bool") {
      box.append(field(label, h("input", { type: "checkbox", checked: !!el[k], onchange: (e) => { set(k, e.target.checked); renderInspector(); } })));
    } else if (kind === "select" || kind === "source") {
      const opts = kind === "source" ? (el.type === "value" ? { ...SOURCES, lastkey: "Last key pressed" } : SOURCES) : opt.options;
      box.append(field(label, h("select", { onchange: (e) => { set(k, e.target.value); renderInspector(); } }, ...Object.entries(opts).map(([v, t]) => h("option", { value: v, selected: String(el[k]) === v }, t)))));
    } else if (kind === "color") {
      box.append(field(label, colorCtl(el, k, el.id + k)));
    } else if (kind === "list") {
      box.append(field(label, h("textarea", { rows: Math.min(6, Math.max(3, (el[k] || []).length + 1)), placeholder: opt.hint, "data-primary": opt.primary ? "" : null,
        oninput: (e) => set(k, e.target.value.split("\n").slice(0, opt.max)), }, (el[k] || []).join("\n"))));
    } else if (kind === "clockfmt") {
      const inp = h("input", { type: "text", value: el.format ?? "HH:mm", maxlength: MAX_TEXT, "data-primary": "", oninput: (e) => set("format", e.target.value) });
      const presets = h("div", { class: "chips" }, ...["HH:mm", "HH:mm:ss", "h:mm A", "ddd D MMM", "DD/MM/YYYY", "YYYY-MM-DD", "ddd HH:mm"].map((f) =>
        h("button", { title: f, onclick: () => { set("format", f); renderInspector(); } }, f)));
      box.append(field(label, inp), field("", presets),
        h("div", { class: "muted" }, "HH/H 24h · hh/h 12h · A AM/PM · mm · ss · YYYY/YY · MM/M · MMM Jan · DD/D · ddd Mon · [text] literal. Time comes from the PC companion; shows --:-- without it."));
    } else if (kind === "osnames") {
      const g = h("div", { style: "display:grid;grid-template-columns:auto 1fr;gap:4px 6px;align-items:center;width:100%" });
      for (const [os, def] of Object.entries(OS_DEFAULT)) g.append(h("span", { class: "muted" }, os), h("input", { type: "text", value: el.names?.[os] ?? "", placeholder: def, oninput: (e) => { el.names = { ...(el.names || {}), [os]: e.target.value || undefined }; set("names", el.names); } }));
      box.append(field(label, g));
    }
  }

  // layer visibility
  const chips = h("div", { class: "chips" });
  const all = !Array.isArray(el.layers) || !el.layers.length;
  chips.append(h("button", { class: all ? "on" : "", title: "Visible on every layer", onclick: () => { el.layers = []; commit(); renderAll(); } }, "All"));
  for (let i = 0; i < 8; i++) {
    const on = !all && el.layers.includes(i);
    chips.append(h("button", { class: on ? "on" : "", title: `Toggle layer ${i + 1}`, onclick: () => {
      const set2 = new Set(all ? [] : el.layers); set2.has(i) ? set2.delete(i) : set2.add(i);
      el.layers = [...set2].sort((a, b) => a - b); commit(); renderAll();
    } }, String(i + 1)));
  }
  box.append(h("h3", { style: "margin-top:6px" }, "Show when"));
  box.append(field("Layers", chips));
  const w = (el.when ||= {});
  const setW = (k, v) => { w[k] = v; commit(); renderAll(); };
  const tri = (k, label, title) => field(label, h("select", { title, onchange: (e) => setW(k, e.target.value) },
    ...[["any", "Any"], ["on", "On"], ["off", "Off"]].map(([v, t]) => h("option", { value: v, selected: (w[k] || "any") === v }, t))));
  box.append(field("Typing", h("select", { onchange: (e) => setW("activity", e.target.value) },
    ...[["any", "Any"], ["active", "While typing"], ["idle", "When idle"]].map(([v, t]) => h("option", { value: v, selected: (w.activity || "any") === v }, t))),
    (w.activity || "any") !== "any" ? h("span", { class: "row" }, h("input", { type: "number", min: 1, max: 3600, value: w.activitySecs ?? 5, title: "seconds since the last key",
      onchange: (e) => setW("activitySecs", clampI(e.target.value, 1, 3600, 5)) }), "s") : null));
  box.append(field("WPM range", h("div", { class: "xy" },
    h("input", { type: "number", min: 0, max: 255, value: w.wpmMin ?? 0, onchange: (e) => setW("wpmMin", clampI(e.target.value, 0, 255, 0)) }), "–",
    h("input", { type: "number", min: 0, max: 255, value: w.wpmMax ?? 255, onchange: (e) => setW("wpmMax", clampI(e.target.value, 0, 255, 255)) }))));
  box.append(tri("caps", "Caps Lock"), tri("capsWord", "Caps Word"), tri("host", "Companion", "PC companion program connected (clock / CPU / RAM available)"));
  box.append(field("Music", h("select", { title: "Spotify / Apple Music / playerctl state from the companion; stopped also covers no player and companion off", onchange: (e) => setW("music", e.target.value) },
    ...[["any", "Any"], ["playing", "Playing"], ["paused", "Paused"], ["active", "Playing or paused"], ["stopped", "Stopped"]].map(([v, t]) => h("option", { value: v, selected: (w.music || "any") === v }, t)))));
  const mods = h("div", { class: "chips", title: "Show while any of these is held" });
  for (const m of ["shift", "ctrl", "alt", "gui"]) {
    const on = Array.isArray(w.mods) && w.mods.includes(m);
    mods.append(h("button", { class: on ? "on" : "", onclick: () => { const s = new Set(w.mods || []); on ? s.delete(m) : s.add(m); setW("mods", [...s]); } }, m[0].toUpperCase() + m.slice(1)));
  }
  box.append(field("Held mods", mods));
  box.append(field("Blink", h("label", { title: "Visible half of every period; redraws the screen on each toggle (restarts GIFs)" },
    h("input", { type: "checkbox", checked: !!w.blink, onchange: (e) => setW("blink", e.target.checked) }), " blink"),
    w.blink ? h("span", { class: "row" }, h("input", { type: "number", min: 100, max: 10000, step: 100, value: w.blinkMs ?? 500, onchange: (e) => setW("blinkMs", clampI(e.target.value, 100, 10000, 500)) }), "ms") : null));
  const cn = clampI(w.cycleN, 0, 8, 0);
  box.append(field("Pages", h("select", { title: "Rotate automatically between pages of elements", onchange: (e) => setW("cycleN", +e.target.value) },
    h("option", { value: 0, selected: cn < 2 }, "Always shown"), ...[2, 3, 4, 5, 6].map((n) => h("option", { value: n, selected: cn === n }, `Cycles through ${n} pages`)))));
  if (cn >= 2) {
    box.append(field("This is page", h("select", { onchange: (e) => setW("cycleIdx", +e.target.value) }, ...Array.from({ length: cn }, (_, i) => h("option", { value: i, selected: clampI(w.cycleIdx, 0, cn - 1, 0) === i }, String(i + 1))))),
      field("Switch every", h("input", { type: "number", min: 1, max: 3600, value: w.cycleSecs ?? 10, onchange: (e) => setW("cycleSecs", clampI(e.target.value, 1, 3600, 10)) }), "s"));
  }
  if (!visible(el) && !el.hidden) box.append(h("div", { class: "muted" }, "Hidden in the current simulator state. ",
    Array.isArray(el.layers) && el.layers.length && !el.layers.includes(S.sim.layer)
      ? h("a", { href: "#", style: "color:var(--accent)", onclick: (e) => { e.preventDefault(); S.sim.layer = el.layers[0]; renderSim(); renderAll(); } }, "Jump to its layer") : null));
}

function renderMultiInspector(box) {
  const els = selEls(), side = S.sel.side, locked = els.filter((e) => e.locked).length, grouped = els.some((e) => e.group);
  box.append(h("h3", {}, `${els.length} elements selected`),
    h("div", { class: "muted" }, "Drag to move them together · Shift+click adds or removes · drag on empty space to box-select · Ctrl+A selects all on this screen."));
  const row = (label, kids) => box.append(field(label, h("div", { class: "alignbar" }, ...kids)));
  const btn = (txt, title, fn, cls = "icon") => h("button", { class: cls, title, onclick: fn }, txt);
  box.append(field("Align to", h("select", { onchange: (e) => { S.alignTo = e.target.value; } },
    h("option", { value: "selection", selected: S.alignTo === "selection" }, "the selection"),
    h("option", { value: "first", selected: S.alignTo === "first" }, "first selected (anchor)"),
    h("option", { value: "screen", selected: S.alignTo === "screen" }, "the screen"))));
  row("Align", [["left", "⇤", "left edges"], ["hcenter", "↔", "centers horizontally"], ["right", "⇥", "right edges"], ["top", "⤒", "top edges"], ["vcenter", "↕", "centers vertically"], ["bottom", "⤓", "bottom edges"], ["center", "⊕", "center both X & Y"]]
    .map(([k, t, tip]) => btn(t, `Align ${tip}`, () => alignSel(k))));
  row("Distribute", [btn("⇔ Horizontally", "Equal gaps between elements, left to right (3+)", () => distribute("h"), ""), btn("⇕ Vertically", "Equal gaps between elements, top to bottom (3+)", () => distribute("v"), "")]);
  const gapIn = h("input", { type: "number", min: 0, max: 120, value: S.stackGap ?? 4, style: "width:48px", title: "Gap in pixels", "aria-label": "Stack gap in pixels",
    onchange: (e) => { S.stackGap = Math.max(0, Math.min(120, +e.target.value || 0)); } });
  row("Stack", [gapIn, h("span", { class: "muted" }, "px"), btn("→ Horiz", "Place side-by-side with fixed gap", () => stackWithGap("h", gapIn.value), ""),
    btn("↓ Vert", "Stack top-to-bottom with fixed gap", () => stackWithGap("v", gapIn.value), "")]);
  row("Group", [btn(grouped ? "Regroup" : "Group", "Select and move these together from now on", groupSel, ""), grouped ? btn("Ungroup", "Break the group(s) apart", ungroupSel, "") : null].filter(Boolean));
  row("Lock", [btn(locked === els.length ? "🔒 Unlock" : "Lock", "Locked elements can't be moved, resized or deleted by accident", () => setLock(locked !== els.length), "")]);
  row("Order", [btn("↑ Backward", "Draw earlier [", () => moveOrder(-1), ""), btn("↓ Forward", "Draw later ]", () => moveOrder(1), "")]);
  row("Edit", [btn("Cut", "Ctrl+X", () => copySel(true), ""), btn("Copy", "Ctrl+C", () => copySel(), ""), btn("Duplicate", "Ctrl+D", () => duplicateSel(), ""),
    btn(side === "left" ? "→ Right" : "← Left", "Copy all to the other screen", () => duplicateSel(side === "left" ? "right" : "left"), ""), btn("Delete", "Del", deleteSel, "danger")]);

  const hasField = (name) => els.filter((e) => (FIELDS[e.type] || []).some((f) => f[0] === name));
  const applyAll = (targets, fn) => { for (const e of targets) { fn(e); clampEl(e); } commit(); renderAll(); };
  const fontEls = hasField("font"), alignEls = hasField("align"), colorEls = hasField("color");
  if (fontEls.length || alignEls.length || colorEls.length) {
    box.append(h("h3", { style: "margin-top:4px" }, "Shared properties"));
    if (fontEls.length) {
      const fvals = [...new Set(fontEls.map((e) => e.font))];
      const sel = h("select", { onchange: (e) => {
        if (e.target.value === "__add") { e.target.value = fvals.length === 1 ? fvals[0] : "__mixed"; openFonts(); return; }
        if (e.target.value === "__mixed") return;
        applyAll(fontEls, (el) => { el.font = e.target.value; });
      } });
      if (fvals.length > 1) sel.append(h("option", { value: "__mixed", selected: true }, `Mixed (${fontEls.length} items)…`));
      for (const f of S.fontList) sel.append(h("option", { value: f.id, selected: fvals.length === 1 && f.id === fvals[0] }, `${f.name} · ${f.lineHeight}px`));
      sel.append(h("option", { value: "__add" }, "+ Add font…"));
      box.append(field(fontEls.length === els.length ? "Font" : `Font (${fontEls.length})`, sel));
    }
    if (alignEls.length) {
      const avals = [...new Set(alignEls.map((e) => e.align))];
      const g = h("div", { class: "alignbar" });
      for (const a of ["left", "center", "right"]) {
        g.append(h("button", { class: `icon${avals.length === 1 && avals[0] === a ? " on" : ""}`, title: `Set align = ${a} on ${alignEls.length} item(s)`,
          onclick: () => applyAll(alignEls, (el) => { el.align = a; }) }, { left: "⟸", center: "⟺", right: "⟹" }[a]));
      }
      box.append(field(alignEls.length === els.length ? "Text align" : `Align (${alignEls.length})`, g));
    }
    if (colorEls.length) {
      const cvals = [...new Set(colorEls.map((e) => e.color))];
      const allAcc = cvals.length === 1 && cvals[0] === "accent";
      const pick = h("input", { type: "color", value: !allAcc && cvals.length === 1 && cvals[0]?.startsWith("#") ? cvals[0] : "#ffffff",
        oninput: (e) => applyAll(colorEls, (el) => { el.color = e.target.value; }) });
      const accBtn = h("button", { class: allAcc ? "on" : "", title: "Follow RGB accent on all selected",
        onclick: () => applyAll(colorEls, (el) => { el.color = allAcc ? pick.value : "accent"; }) }, "RGB accent");
      box.append(field(colorEls.length === els.length ? "Color" : `Color (${colorEls.length})`, h("div", { class: "row" }, pick, accBtn)));
    }
  }
  box.append(h("div", { class: "muted", style: "margin-top:4px" }, els.map(elName).join(" · ")));
}

function syncInspectorXY() { const el = getEl(S.sel); if (!el) return; for (const i of $$("#inspector [data-xy]")) if (document.activeElement !== i) i.value = el[i.dataset.xy]; }

function colorCtl(obj, k, key, noAccent = false) {
  const isAcc = obj[k] === "accent";
  const wrap = h("div", { class: "row" });
  const pick = h("input", { type: "color", value: isAcc ? "#5eb0ff" : obj[k] || "#ffffff", disabled: isAcc,
    oninput: (e) => { obj[k] = e.target.value; commit(key); renderScreens(); renderList(); } });
  wrap.append(pick);
  if (!noAccent) wrap.append(h("label", { title: "Follow the RGB matrix color (updates live on the keyboard)" },
    h("input", { type: "checkbox", checked: isAcc, onchange: (e) => { obj[k] = e.target.checked ? "accent" : pick.value; commit(); renderAll(); } }), " RGB accent"));
  return wrap;
}

function fontSelect(cur, onchange) {
  const sel = h("select", { onchange: (e) => { if (e.target.value === "__add") { e.target.value = cur; openFonts(); return; } onchange(e.target.value); } });
  for (const f of S.fontList) sel.append(h("option", { value: f.id, selected: f.id === cur }, `${f.name} · ${f.lineHeight}px`));
  sel.append(h("option", { value: "__add" }, "+ Add font…"));
  return sel;
}

// ---- simulator
function renderSim() {
  const p = $("#simPanel"); p.innerHTML = "";
  const acc = cssRgb(hsvToRgb(accentHsv()));
  const hdr = h("h3", { style: "cursor:pointer;display:flex;justify-content:space-between;align-items:center", role: "button", tabindex: "0",
    "aria-expanded": String(S.simOpen),
    onclick: () => { S.simOpen = !S.simOpen; renderSim(); },
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); S.simOpen = !S.simOpen; renderSim(); } } },
    h("span", {}, "Simulate keyboard state"), h("span", { style: "color:var(--muted)" }, S.simOpen ? "▾" : "▸"));
  p.append(hdr);
  if (!S.simOpen) return;
  const slider = (k, label, max, fmt = (v) => v) => {
    const out = h("output", {}, fmt(S.sim[k]));
    return h("div", { class: "field" }, h("span", {}, label), h("input", { type: "range", min: 0, max, value: S.sim[k], "aria-label": label, oninput: (e) => { S.sim[k] = +e.target.value; out.textContent = fmt(S.sim[k]); if (k === "hue" || k === "sat") $("#accSw").style.background = cssRgb(hsvToRgb(accentHsv())); scheduleRenderScreens(); } }), out);
  };
  const layerSel = h("select", { "aria-label": "Layer", onchange: (e) => { S.sim.layer = +e.target.value; renderAll(); } }, ...Array.from({ length: 8 }, (_, i) => h("option", { value: i, selected: S.sim.layer === i }, `Layer ${i + 1}`)));
  p.append(h("div", { class: "field" }, h("span", {}, "Layer"), layerSel, h("span")));
  p.append(h("div", { class: "row" }, ...["caps", "num", "scroll"].map((k) => h("label", {}, h("input", { type: "checkbox", checked: S.sim[k], onchange: (e) => { S.sim[k] = e.target.checked; renderScreens(); } }), ` ${k[0].toUpperCase() + k.slice(1)}`))));
  const check = (k, label) => h("label", {}, h("input", { type: "checkbox", checked: S.sim[k], onchange: (e) => { S.sim[k] = e.target.checked; renderScreens(); renderInspector(); } }), ` ${label}`);
  p.append(h("div", { class: "row" }, check("capsword", "Caps Word"), check("shift", "Shift"), check("ctrl", "Ctrl"), check("alt", "Alt"), check("gui", "GUI")));
  p.append(slider("wpm", "WPM", 200));
  p.append(slider("idle", "Idle (s)", 60, (v) => (v ? `${v}s` : "typing")));
  p.append(h("div", { class: "row" }, check("host", "PC companion connected"),
    h("label", {}, "keys ", h("input", { type: "number", min: 0, value: S.sim.keys, style: "width:72px", oninput: (e) => { S.sim.keys = Math.max(0, +e.target.value || 0); renderScreens(); } }))));
  p.append(slider("cpu", "PC CPU", 100, (v) => `${v}%`), slider("ram", "PC RAM", 100, (v) => `${v}%`), slider("peakwpm", "Peak WPM", 255),
    slider("temp", "CPU temp", 110, (v) => `${v}°`), slider("vol", "Volume", 100, (v) => `${v}%`), slider("mediapos", "Song pos", 100, (v) => `${v}%`),
    slider("netdown", "Net down", 5000, (v) => `${v}K`), slider("netup", "Net up", 5000, (v) => `${v}K`));
  p.append(h("div", { class: "row" }, check("micmute", "Mic muted"), check("hold", "Hold some keys")));
  p.append(h("div", { class: "field" }, h("span", {}, "Music"), h("select", { title: "What the companion reports from Spotify / Apple Music / playerctl", onchange: (e) => { S.sim.playing = e.target.value === "1"; S.sim.paused = e.target.value === "2"; renderScreens(); renderInspector(); } },
    ...[[1, "Playing"], [2, "Paused"], [0, "Stopped"]].map(([v, t]) => h("option", { value: v, selected: (S.sim.playing ? 1 : S.sim.paused ? 2 : 0) === v }, t))), h("span")));
  p.append(h("div", { class: "field" }, h("span", {}, "Knob"), h("select", { title: "What the encoder just did (the Knob element shows it for its hold time)", onchange: (e) => { S.sim.encDir = +e.target.value; renderScreens(); } },
    ...[[0, "Idle"], [1, "Turning clockwise"], [2, "Turning counter-cw"]].map(([v, t]) => h("option", { value: v, selected: S.sim.encDir === v }, t))), h("span")));
  for (let i = 0; i < 4; i++) {
    p.append(h("div", { class: "field" }, h("span", {}, `Text slot ${i}`), h("input", { type: "text", value: S.sim.slots[i], maxlength: 28, placeholder: "what the companion sends",
      oninput: (e) => { S.sim.slots[i] = e.target.value; renderScreens(); } }), h("span")));
  }
  p.append(h("div", { class: "field" }, h("span", {}, "Accent ", h("span", { class: "swatch", id: "accSw", style: `background:${acc}` })), h("input", { type: "range", min: 0, max: 255, value: S.sim.hue, "aria-label": "Accent hue", oninput: (e) => { S.sim.hue = +e.target.value; $("#accSw").style.background = cssRgb(hsvToRgb(accentHsv())); scheduleRenderScreens(); } }), h("output", {}, "hue")));
  p.append(slider("sat", "Sat", 255), slider("val", "Bright", 255), slider("speed", "Speed", 255), slider("bl", "Backlight", S.meta.backlightLevels));
  p.append(h("div", { class: "field" }, h("span", {}, "OS"), h("select", { onchange: (e) => { S.sim.os = e.target.value; renderScreens(); } }, ...Object.entries(OS_DEFAULT).map(([k, v]) => h("option", { value: k, selected: S.sim.os === k }, v))), h("span")));
  p.append(h("div", { class: "field" }, h("span", {}, "Effect"), h("select", { onchange: (e) => { S.sim.mode = e.target.value; renderScreens(); } }, ...S.meta.rgbModes.map((m) => h("option", { value: m, selected: S.sim.mode === m }, m))), h("span")));
  p.append(h("label", { title: "Animate typing speed and graphs in real time (100ms ticks like the firmware)" }, h("input", { type: "checkbox", checked: S.sim.demo, onchange: (e) => { S.sim.demo = e.target.checked; demo(); } }), " Live typing demo"));
}

let demoTimer = null, demoT = 0;
function demo() {
  clearInterval(demoTimer);
  if (!S.sim.demo) { S.graphs = {}; renderScreens(); return; }
  demoTimer = setInterval(() => {
    demoT++;
    const typing = demoT % 200 < 140; // type for 14s, pause for 6s (exercises "while typing / when idle")
    if (typing) {
      S.sim.wpm = Math.max(0, Math.round(70 + 45 * Math.sin(demoT / 25) + 20 * Math.sin(demoT / 7) + (Math.random() - 0.5) * 12));
      S.sim.idle = 0; if (Math.random() < 0.6) S.sim.keys++;
    } else {
      S.sim.wpm = Math.max(0, Math.round(S.sim.wpm * 0.93)); if (demoT % 10 === 0) S.sim.idle++;
    }
    S.sim.peakwpm = Math.max(S.sim.peakwpm, S.sim.wpm);
    for (const k of [...S.sim.down]) if (demoT >= (S.sim.downUntil?.[k] ?? 0)) { S.sim.down.delete(k); S.sim.keyUp[k] = simNow(); } // release after ~2 ticks
    if (typing && S.keys && Math.random() < 0.5) { const k = Math.floor(Math.random() * S.keys.length); S.sim.down.add(k); (S.sim.downUntil ||= {})[k] = demoT + 2; }
    for (const side of SIDES) for (const el of S.doc.screens[side].elements) {
      if (el.type !== "graph" || !visible(el)) continue;
      const g = (S.graphs[el.id] ||= { col: 0, tick: 0, vals: [] });
      if (++g.tick >= el.every) { g.tick = 0; g.vals[g.col] = srcVal(el.source); g.col = (g.col + 1) % el.w; }
    }
    const out = $("#simPanel output"); if (out) out.textContent = S.sim.wpm;
    renderScreens();
  }, 100);
}

// ---- warnings
function renderWarnings() {
  const p = $("#warnPanel"); p.innerHTML = ""; p.append(h("h3", {}, "Checks"));
  const items = [];
  for (const side of SIDES) {
    const scr = S.doc.screens[side];
    const tmp = new Raster(hsvOf(scr.bg));
    const drawn = [];
    for (const el of scr.elements) { if (!visible(el)) continue; const r = drawEl(tmp, el, scr); drawn.push({ el, ...r }); }
    for (const d of drawn) for (const n of new Set(d.notes)) items.push({ side, id: d.el.id, msg: `${elName(d.el)}: ${n}` });
    for (const a of drawn) {
      if (!DYNAMIC.has(a.el.type) || a.box.ghost) continue;
      for (const b of drawn) {
        if (b.el.type !== "image" || !overlaps(a.box, b.box)) continue;
        items.push({ side, id: a.el.id, msg: `${elName(a.el)} repaints its box over ${elName(b.el)} whenever it changes` });
      }
    }
    const anims = scr.elements.filter((e) => e.type === "image" && !e.hidden && S.images[e.asset]?.frames > 1).length;
    if (anims > 4) items.push({ side, msg: `${anims} animations on the ${side} screen: may stutter (SPI bandwidth)` });
  }
  let flash = 0;
  const bpp = { pal256: 1, pal16: 0.5, rgb565: 2 }[S.doc.format] || 1;
  for (const side of SIDES) for (const el of S.doc.screens[side].elements) if (el.type === "image" && !el.hidden && S.images[el.asset]) { const v = visibleRect(el); flash += v.w * v.h * bpp * S.images[el.asset].frames; }
  if (flash > 1.4 * 1024 * 1024) items.push({ msg: `Images need ≈${(flash / 1048576).toFixed(1)} MB before compression: may not fit in flash. Try pal16, fewer frames or smaller scale.` });
  if (!items.length) p.append(h("div", { class: "okline" }, "✓ No problems found"));
  for (const it of items.slice(0, 30)) p.append(h("div", { class: "warn", tabindex: "0", role: "button", title: it.side ? `On the ${it.side} screen` : "", onclick: () => it.id && select({ side: it.side, id: it.id }), onkeydown: (e) => { if ((e.key === "Enter" || e.key === " ") && it.id) { e.preventDefault(); select({ side: it.side, id: it.id }); } } }, `${it.side ? it.side[0].toUpperCase() + ": " : ""}${it.msg}`));
}

// ---- build panel
function renderBuildPanel() {
  const p = $("#buildPanel"); p.innerHTML = "";
  p.append(h("h3", {}, "Firmware"));
  p.append(field("Image format", h("select", { onchange: (e) => { S.doc.format = e.target.value; commit(); renderAll(); } },
    ...[["pal256", "256 colors (pixel art)"], ["pal16", "16 colors (smallest)"], ["rgb565", "full color (biggest)"]].map(([v, t]) => h("option", { value: v, selected: S.doc.format === v }, t)))));
  const boot = (S.doc.boot ||= { mode: S.doc.splash === false ? "none" : "stock", secs: 3, text: "LILY58", font: "px24", color: "#ffffff", bg: "#000000", asset: "" });
  p.append(field("Boot screen", h("select", { title: "What appears on the screens when powered on", onchange: (e) => { boot.mode = e.target.value; S.doc.splash = boot.mode === "stock"; commit(); renderBuildPanel(); } },
    ...[["stock", "Stock splash (7s)"], ["none", "Instant (no splash)"], ["text", "Custom text"], ["image", "Custom image / GIF"]].map(([v, t]) =>
      h("option", { value: v, selected: boot.mode === v }, t)))));
  if (boot.mode === "text" || boot.mode === "image") {
    p.append(field("Boot secs", h("input", { type: "number", min: 1, max: 30, value: boot.secs ?? 3, onchange: (e) => { boot.secs = clampI(e.target.value, 1, 30, 3); commit(); } }), h("span", { class: "muted" }, "1–30s")));
    p.append(field("Boot bg", colorCtl(boot, "bg", "bootbg", true)));
  }
  if (boot.mode === "text") {
    p.append(field("Boot text", h("input", { type: "text", value: boot.text ?? "LILY58", maxlength: MAX_TEXT, oninput: (e) => { boot.text = e.target.value; commit("boottext"); } })));
    p.append(field("Boot font", fontSelect(boot.font || "px24", (v) => { boot.font = v; commit(); renderBuildPanel(); })));
    p.append(field("Boot color", colorCtl(boot, "color", "bootcol", true)));
  }
  if (boot.mode === "image") {
    const curImg = boot.asset && S.images[boot.asset] ? `${boot.asset.slice(0, 8)} (${S.images[boot.asset].w}×${S.images[boot.asset].h})` : "none";
    p.append(field("Boot image", h("div", { class: "row", style: "justify-content:space-between;width:100%" },
      h("span", { class: "muted" }, curImg),
      h("button", { onclick: () => { S.bootTarget = true; $("#imgFile").click(); } }, "Choose…"))));
  }
  const acc = (S.doc.accent ||= { mode: "rgb" });
  p.append(field("Accent color", h("select", { title: "What the 'RGB accent' color follows on the keyboard", onchange: (e) => { acc.mode = e.target.value; commit(); renderAll(); } },
    ...[["rgb", "Follow RGB lighting"], ["fixed", "One fixed color"], ["layer", "A color per layer"], ["cover", "Cover art (companion)"]].map(([v, t]) => h("option", { value: v, selected: acc.mode === v }, t)))));
  if (acc.mode !== "rgb") {
    acc.fixed ||= "#38bdf8";
    p.append(field(acc.mode === "layer" ? "Default" : acc.mode === "cover" ? "Fallback" : "Color", colorCtl(acc, "fixed", "accfixed", true)));
    if (acc.mode === "layer") {
      acc.layers ||= {};
      for (let i = 0; i < 8; i++) { acc.layers[i] ||= acc.fixed; p.append(field(`Layer ${i + 1}`, colorCtl(acc.layers, String(i), "acclayer" + i, true))); }
    }
    p.append(field("Key lighting", h("label", { title: "Also set the RGB matrix hue/saturation to the accent (not saved to the keyboard's EEPROM)" },
      h("input", { type: "checkbox", checked: !!acc.syncRgb, onchange: (e) => { acc.syncRgb = e.target.checked; commit(); } }), " match the accent")));
  }
  p.append(field("Screen dim", h("select", { title: "Dim the LCD backlight after this long without a keypress", onchange: (e) => { (S.doc.dim ||= { level: 1 }).secs = +e.target.value; commit(); renderBuildPanel(); } },
    ...[[0, "Never"], [10, "10 seconds"], [30, "30 seconds"], [60, "1 minute"], [120, "2 minutes"], [300, "5 minutes"]].map(([v, t]) =>
      h("option", { value: v, selected: (S.doc.dim?.secs || 0) === v }, t)))));
  if (S.doc.dim?.secs) {
    p.append(field("Dim level", h("input", { type: "number", min: 1, max: S.meta.backlightLevels, value: S.doc.dim?.level || 1,
      onchange: (e) => { (S.doc.dim ||= {}).level = clampI(e.target.value, 1, S.meta.backlightLevels, 1); commit(); } }),
      h("span", { class: "muted" }, `1–${S.meta.backlightLevels}`)));
  }
  p.append(field("Screen sleep", h("select", { title: "Turn the panels and backlight off after this long without a keypress on either half", onchange: (e) => { S.doc.sleep = { mins: +e.target.value }; commit(); } },
    ...[[0, "Never"], [1, "1 minute"], [2, "2 minutes"], [5, "5 minutes"], [10, "10 minutes"], [15, "15 minutes"], [30, "30 minutes"], [60, "1 hour"]].map(([v, t]) =>
      h("option", { value: v, selected: (S.doc.sleep?.mins || 0) === v }, t)))));
  const liveAct = async (action) => {
    try {
      status(action === "save" ? "Saving live layout to EEPROM…" : "Pushing live layout…", "busy");
      const res = await api("POST", "/api/live", { action, layout: S.doc });
      const msg = !res.saved ? `Live updated ${res.count} element(s) (RAM preview).`
        : res.persisted < res.count ? `Saved the first ${res.persisted} of ${res.count} elements to EEPROM; the rest go back to the flashed values on reboot.`
        : `Saved ${res.count} element(s) to keyboard EEPROM.`;
      status(res.partial ? msg + " Some edits need Build & Flash." : msg, res.partial ? "busy" : "ok");
    } catch (err) { status(err.message, "err"); }
  };
  window._liveAct = liveAct;
  p.append(field("Live HID", h("div", { class: "row" },
    h("button", { title: "Update positions, colors, compiled fonts, dim & sleep on the keyboard without reflashing", onclick: () => liveAct("push") }, "Push live"),
    h("button", { title: "Save live layout to keyboard EEPROM so it persists across reboots", onclick: () => liveAct("save") }, "Save EEPROM"),
    h("button", { title: "Read the flashed layout (plus any live EEPROM tweaks) from the keyboard into Studio", onclick: () => loadFromKeyboard(false) }, "Load"))));
  p.append(h("div", { class: "muted" }, "Vial User tab includes LCD On/Off & LCD Dim keycodes."));
  p.append(field("Vial keymap", h("div", { class: "row" },
    h("button", { title: "Save the keymap, macros, combos, tap dance, key overrides and QMK settings of the plugged-in half to data/vial-backups (done automatically before each flash)", onclick: () => vialAct("backup") }, "Back up"),
    h("button", { title: "Write the latest backup back to the keyboard (only what differs)", onclick: () => vialAct("restore") }, "Restore"),
    h("button", { title: "Back up the half on USB, then move the cable: the other half gets the same keymap", onclick: openVialSync }, "Sync to other half"))));
  const pcCount = companionElements().length;
  p.append(field("PC companion", h("div", { class: "row", style: "justify-content:space-between;width:100%" },
    h("span", { style: `color:${pcCount ? "var(--accent)" : "var(--muted)"}` }, pcCount ? `Needed (${pcCount})` : "Standalone"),
    h("button", { onclick: openCompanionDlg }, "Setup…"))));
  const b = S.lastBuild;
  if (b) {
    const r = h("div", { class: "report" });
    r.append(h("div", { style: `color:${b.ok ? "var(--ok)" : "var(--danger)"}` }, b.ok ? `✓ Built ${new Date(b.t).toLocaleTimeString()} · .uf2 ${(b.uf2Bytes / 1024).toFixed(0)} KB` : "✗ Build failed"));
    if (b.sizeLine) r.append(h("div", {}, b.sizeLine));
    if (b.usage) for (const [k, label] of [["flash", "Flash"], ["ram", "RAM"]]) r.append(usageBar(label, b.usage[k], b.usage[k + "Max"]));
    for (const a of b.assets || []) r.append(h("div", {}, `${a.name}: ${(a.bytes / 1024).toFixed(1)} KB`));
    r.append(h("a", { href: "#", style: "color:var(--accent)", onclick: (e) => { e.preventDefault(); showLog("Build log", b.log); } }, "Show log"));
    p.append(r);
  }
}

function usageBar(label, used, max) {
  const pct = Math.min(100, (100 * used) / max), col = pct > 90 ? "var(--danger)" : pct > 75 ? "var(--warn)" : "var(--ok)";
  return h("div", { class: "usage", title: `${used.toLocaleString()} of ${max.toLocaleString()} bytes` },
    h("span", {}, label), h("div", { class: "meter" }, h("i", { style: `width:${pct.toFixed(1)}%;background:${col}` })),
    h("span", {}, `${(used / 1024).toFixed(0)}/${(max / 1024).toFixed(0)} KB`));
}
function showLog(title, text) { $("#logTitle").textContent = title; $("#logText").textContent = text || "(empty)"; $("#logDlg").showModal(); }
function confirmDlg(title, text) {
  return new Promise((res) => {
    $("#confirmTitle").textContent = title; $("#confirmText").textContent = text;
    const d = $("#confirmDlg"); d.showModal();
    $("#confirmYes").onclick = () => { d.close(); res(true); };
    $("#confirmNo").onclick = () => { d.close(); res(false); };
  });
}

