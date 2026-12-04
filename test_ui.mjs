// Real-browser smoke test: drives the running studio (python3 server.py) in headless Chromium over CDP.
//   node test_ui.mjs [--build] [--shots DIR]      env: LCDSTUDIO_URL, CHROME (browser binary)
// Restores the saved layout afterwards. --build also compiles firmware then restores the stock keymap.
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const URL = process.env.LCDSTUDIO_URL || "http://127.0.0.1:8765/";
const args = process.argv.slice(2);
const doBuild = args.includes("--build");
const shots = args.includes("--shots") ? args[args.indexOf("--shots") + 1] : null;
const profile = mkdtempSync(join(tmpdir(), "lcdstudio-chrome-"));
const chrome = spawn(process.env.CHROME || "chromium", ["--headless=new", "--remote-debugging-port=9333", `--user-data-dir=${profile}`, "--window-size=1500,1000", "--no-first-run", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, seq = 0;
const pending = new Map(), errors = [];
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); });
const ev = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error("page: " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
};
const ok = (cond, msg) => { if (!cond) throw new Error("FAIL: " + msg); console.log("OK  " + msg); };
const shot = async (name) => { if (!shots) return; const r = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(shots, name), Buffer.from(r.data, "base64")); };
const mouse = (type, x, y, extra = {}) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, ...extra });
const key = async (k, code, mods = 0) => { await send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, modifiers: mods, windowsVirtualKeyCode: { Delete: 46, ArrowRight: 39, z: 90 }[k] }); await send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code, modifiers: mods }); };

let saved;
try {
  let target;
  for (let i = 0; i < 50 && !target; i++) { await sleep(200); try { target = (await (await fetch("http://127.0.0.1:9333/json")).json()).find((t) => t.type === "page"); } catch {} }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { const p = pending.get(d.id); pending.delete(d.id); d.error ? p.rej(new Error(d.error.message)) : p.res(d.result); }
    if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text);
    if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") errors.push(d.params.args.map((a) => a.value ?? a.description).join(" "));
  };
  await send("Runtime.enable"); await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
  saved = await (await fetch(URL + "api/layout")).json();
  await send("Page.navigate", { url: URL });
  for (let i = 0; i < 50; i++) { await sleep(200); if (await ev("return !!(window.S && S.doc && S.fontList.length)").catch(() => false)) break; }
  await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.stock.layout))); commit(); return 1`);
  await sleep(300);
  ok(await ev("return S.doc.screens.left.elements.length") === 8, "stock preset loaded (8 left elements)");
  const liveBadge = await ev(`await saveNow(); const b = () => document.querySelector("#liveBadge");
    const out = [b().textContent];
    S.fw = { ...S.layoutHashes }; renderLiveBadge(); out.push(b().textContent);
    S.doc.screens.left.elements[0].x += 1; await saveNow(); out.push(b().textContent);
    S.doc.screens.left.elements[0].text = "changed"; await saveNow(); out.push(b().textContent);
    S.fw = { hash: S.fw.hash, content: null }; renderLiveBadge(); out.push(b().textContent);
    S.fw = null; renderLiveBadge(); out.push(b().textContent);
    return out.join("|")`);
  ok(liveBadge === "Live ?|● Live|● Live|▲ Flash|Live ~|Live ?", `live badge: unknown → live → move stays live → text edit needs flash → old fw → unknown (${liveBadge})`);
  await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.stock.layout))); commit(); return 1`);
  await shot("01-stock.png");

  // the LAYER title must be drawn with real Pixellari pixels: white ink inside its 71px-wide box, black outside
  const px = await ev(`const c = document.querySelector('.stage[data-side=left] .lcd').getContext('2d');
    const d = c.getImageData(0, 0, 135, 240).data; let ink = 0, out = 0;
    for (let y = 10; y < 33; y++) for (let x = 0; x < 135; x++) { const w = d[(y*135+x)*4] > 200; if (w && (x < 32 || x >= 103)) out++; if (w) ink++; }
    return {ink, out}`);
  ok(px.ink > 150 && px.out === 0, `LAYER title rendered with bitmap font inside x=32..102 (ink=${px.ink})`);

  // add every element type: palette buttons, then the other kinds of each family through the inspector's Kind select
  const before = await ev("return S.doc.screens.left.elements.length");
  const clicked = await ev(`let n = 0; for (const b of document.querySelectorAll('#palette button')) if (!/Image|Pixel art/.test(b.textContent)) { b.click(); n++; } return n`);
  const kinds = await ev(`const made = [];
    for (const [fam, F] of Object.entries(FAMILIES)) for (const kind of Object.keys(F.kinds).slice(1)) {
      const btn = [...document.querySelectorAll('#palette button')].find((b) => b.textContent.includes(F.label)); btn.click();
      const sel = [...document.querySelectorAll('#inspector .field')].find((f) => f.textContent.startsWith('Kind')).querySelector('select');
      sel.value = kind; sel.dispatchEvent(new Event('change')); made.push(kindOf(getEl(S.sel)));
      if (kind === 'layer:badge') getEl(S.sel).name = 'Layer badge';
    }
    return made`);
  const missing = await ev("const have = new Set(S.doc.screens.left.elements.map((e) => e.type)); return Object.keys(TYPES).filter((t) => t !== 'image' && !have.has(t))");
  ok(clicked === 12 && await ev("return S.doc.screens.left.elements.length") === before + clicked + kinds.length && kinds.join() === "ptext,value,clock,layer:badge,layername,ring"
     && !missing.length, `palette (${clicked} buttons) + Kind select add every element type (${kinds.join(", ")}${missing.length ? "; missing " + missing : ""})`);
  const sw = await ev(`addElement("text", "left", { text: "Swap", x: 67, y: 200, group: "g9", name: "swap" }); const id = S.sel.id, b0 = boxOf("left", id);
    const sel = () => [...document.querySelectorAll('#inspector .field')].find((f) => f.textContent.startsWith('Kind')).querySelector('select');
    sel().value = "ptext"; sel().dispatchEvent(new Event('change')); const p = getEl(S.sel); const b1 = boxOf("left", id);
    undo(); const back = getEl({ side: "left", id });
    return { id: p.id === id, type: p.type, ph: p.placeholder, grp: p.group, name: p.name, cx: Math.abs((b0.x + b0.w / 2) - (b1.x + b1.w / 2)) <= 1, undo: back.type }`);
  ok(sw.id && sw.type === "ptext" && sw.ph === "Swap" && sw.grp === "g9" && sw.name === "swap" && sw.cx && sw.undo === "text",
     `switching kind keeps id, name, group, centre and text, and undoes in one step (${JSON.stringify(sw)})`);
  await ev(`deleteSel(); return 1`);
  const badge = await ev(`const e = S.doc.screens.left.elements.find(e => e.name === 'Layer badge'); const others = S.doc.screens.left.elements.filter((o) => o !== e && !o.hidden);
    others.forEach((o) => (o.hidden = true)); S.sim.layer = 2; renderScreens(); others.forEach((o) => (o.hidden = false));
    const b = S.bboxes.left.find(x => x.id === e.id).box; const d = document.querySelector('.stage[data-side=left] .lcd').getContext('2d').getImageData(b.x, b.y, 1, 1).data;
    S.sim.layer = 0; renderScreens(); return {w: b.w, accent: d[1] > 200 && d[2] > 200}`);
  ok(badge.w === 40 && badge.accent, `layer badge draws one 40px accent box (${JSON.stringify(badge)})`);
  ok(await ev("return S.doc.screens.left.elements.every(e => { const c = JSON.parse(JSON.stringify(e)); clampEl(c); return JSON.stringify(c) === JSON.stringify(e); })"), "every element is already clamped (valid)");

  // image upload via the real addImages path (animated? use a canvas PNG)
  await ev(`const c = document.createElement('canvas'); c.width = 16; c.height = 16; const x = c.getContext('2d'); x.fillStyle = '#f0f'; x.fillRect(2,2,12,12);
    const blob = await new Promise(r => c.toBlob(r)); await addImages([new File([blob], 'pink.png', {type: 'image/png'})], 'right'); return 1`);
  const img = await ev("const e = S.doc.screens.right.elements.at(-1); return {type: e.type, w: e.w, h: e.h}");
  ok(img.type === "image" && img.w === 80 && img.h === 80, `16px pixel art auto-upscaled ×5 to 80px (${JSON.stringify(img)})`);
  await sleep(400);
  const pink = await ev(`const e = S.doc.screens.right.elements.at(-1); const d = document.querySelector('.stage[data-side=right] .lcd').getContext('2d').getImageData(e.x + 40, e.y + 40, 1, 1).data; return [...d]`);
  ok(pink[0] > 240 && pink[1] < 10 && pink[2] > 240, "image pixels drawn into the preview");
  const q0 = await ev(`const e = S.doc.screens.right.elements.at(-1); select({side: 'right', id: e.id}); renderAll();
    return [...document.querySelectorAll('#inspector .field')].map((f) => f.innerText.split('\\n')[0]).filter((t) => /Sharpen|Gamma|Dither/.test(t))`);
  await ev(`const e = S.doc.screens.right.elements.at(-1); e.smooth = true; e.sharpen = 80; e.linear = true; e.dither = true; clampEl(e); commit(); renderAll(); return 1`);
  await sleep(1200);
  const q1 = await ev(`const e = S.doc.screens.right.elements.at(-1); const url = processedUrl(e, S.doc.screens.right.bg);
    const d = document.querySelector('.stage[data-side=right] .lcd').getContext('2d').getImageData(e.x + 40, e.y + 40, 1, 1).data;
    return { url: !!url, loaded: !!(urlImgs[url] && urlImgs[url].px), px: [...d].slice(0, 3),
      fields: [...document.querySelectorAll('#inspector .field')].map((f) => f.innerText.split('\\n')[0]).filter((t) => /Sharpen|Gamma|Dither/.test(t)) }`);
  ok(q0.join() === "Dither" && q1.fields.length === 3, `quality fields: ${q0} without smooth scaling, ${q1.fields} with it`);
  ok(q1.url && q1.loaded && q1.px[0] > 240 && q1.px[1] < 10 && q1.px[2] > 240, `preview shows the server-rendered (sharpened/dithered) image ${JSON.stringify(q1)}`);

  // transform: "Fill screen" covers 135x240 (cropping the rest); dragging the SE handle resizes keeping aspect
  const fillRes = await ev(`const e = S.doc.screens.right.elements.at(-1); select({side: 'right', id: e.id});
    [...document.querySelectorAll('#inspector button')].find(b => b.textContent === 'Fill screen').click();
    const f = getEl(S.sel); return {x: f.x, y: f.y, w: f.w, h: f.h}`);
  ok(fillRes.x <= 0 && fillRes.y <= 0 && fillRes.x + fillRes.w >= 135 && fillRes.y + fillRes.h >= 240, `Fill screen covers the screen (${JSON.stringify(fillRes)})`);
  await sleep(300); await shot("01b-fill.png");
  await ev(`const e = getEl(S.sel); e.w = 40; e.h = 40; e.x = 10; e.y = 10; clampEl(e); commit(); renderAll(); return 1`);
  const ro = await ev(`const r = document.querySelector('.stage[data-side=right] .ov').getBoundingClientRect(); return {x: r.left + OV_M, y: r.top + OV_M}`);
  const zz = await ev("return S.zoom");
  const hx = ro.x + 50 * zz, hy = ro.y + 50 * zz; // SE corner of the 40x40 image at (10,10)
  await mouse("mouseMoved", hx, hy, { buttons: 0 }); await mouse("mousePressed", hx, hy); await mouse("mouseMoved", hx + 20 * zz, hy + 5 * zz); await mouse("mouseReleased", hx + 20 * zz, hy + 5 * zz);
  const rs = await ev("const e = getEl(S.sel); return {x: e.x, y: e.y, w: e.w, h: e.h}");
  ok(rs.x === 10 && rs.y === 10 && rs.w === 60 && rs.h === 60, `corner handle resizes keeping aspect (${JSON.stringify(rs)})`);
  await ev(`[...document.querySelectorAll('#inspector button')].find(b => b.textContent.startsWith('⟳')).click(); return 1`);
  ok(await ev("return getEl(S.sel).rot") === 90, "rotate button turns the image 90°");

  // drag the WPM value on the left screen with the mouse; it should move and snap to center
  await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.stock.layout))); commit(); return 1`);
  await sleep(200);
  const r = await ev(`const r = document.querySelector('.stage[data-side=left] .ov').getBoundingClientRect(); return {x: r.left + OV_M, y: r.top + OV_M}`);
  const z = await ev("return S.zoom");
  const sx = r.x + 67 * z, sy = r.y + 90 * z; // inside "WPM:72"
  await mouse("mousePressed", sx, sy); await mouse("mouseMoved", sx + 2 * z, sy + 30 * z); await mouse("mouseMoved", sx + 2 * z, sy + 41 * z); await mouse("mouseReleased", sx + 2 * z, sy + 41 * z);
  const wpm = await ev("return S.doc.screens.left.elements.find(e => e.type === 'value')");
  ok(wpm.y === 121 && wpm.x === 67, `drag moved WPM to y=121 and snapped x back to center 67 (got ${wpm.x},${wpm.y})`);
  ok(await ev("return S.sel && getEl(S.sel).type") === "value", "drag selected the element");

  // keyboard: nudge, undo, delete
  await key("ArrowRight", "ArrowRight");
  ok((await ev("return getEl(S.sel).x")) === 68, "arrow key nudges 1px");
  await key("z", "KeyZ", 2); await key("z", "KeyZ", 2);
  ok((await ev("return S.doc.screens.left.elements.find(e => e.type === 'value').y")) === 80, "Ctrl+Z twice undoes nudge + drag");
  await ev("select({side:'left', id: S.doc.screens.left.elements[0].id}); return 1");
  await key("Delete", "Delete");
  ok(await ev("return S.doc.screens.left.elements.length") === 7, "Delete removes the selected element");
  await shot("02-edited.png");

  // clipboard: copy -> paste on the other screen, cut removes, pasting plain text makes a Text element
  const clip = await ev(`
    const fire = (type, dt) => document.dispatchEvent(new ClipboardEvent(type, { clipboardData: dt, bubbles: true, cancelable: true }));
    const src = S.doc.screens.left.elements.find(e => e.type === 'os'); select({side: 'left', id: src.id});
    const dt = new DataTransfer(); fire('copy', dt); const json = dt.getData('text/plain');
    S.side = 'right'; const before = S.doc.screens.right.elements.length;
    const p = new DataTransfer(); p.setData('text/plain', json); fire('paste', p);
    const pasted = S.doc.screens.right.elements.at(-1);
    select({side: 'left', id: src.id}); const nLeft = S.doc.screens.left.elements.length; fire('cut', new DataTransfer());
    const afterCut = S.doc.screens.left.elements.length;
    const t = new DataTransfer(); t.setData('text/plain', 'hi there\\nsecond line'); fire('paste', t);
    const txt = S.doc.screens[S.side].elements.at(-1);
    return { marker: JSON.parse(json).lcdStudio, added: S.doc.screens.right.elements.length - before, pastedType: pasted.type, newId: pasted.id !== src.id,
             cut: nLeft - afterCut, txt: txt.type + ':' + txt.text }`);
  ok(clip.marker === 1 && clip.pastedType === "os" && clip.newId, "copy → paste puts a new copy on the other screen");
  ok(clip.cut === 1, "cut removes the element");
  ok(clip.txt === "text:hi there", "pasting plain text adds a Text element");

  // right-click on a screen opens the menu; "Paste here" centers the clipboard element on the click
  const rr = await ev(`const r = document.querySelector('.stage[data-side=left] .ov').getBoundingClientRect(); return {x: r.left + OV_M, y: r.top + OV_M}`);
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: rr.x + 67 * z, y: rr.y + 150 * z, button: "right", buttons: 2, clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: rr.x + 67 * z, y: rr.y + 150 * z, button: "right", buttons: 0, clickCount: 1 });
  const menu = await ev(`const m = document.querySelector('#ctxMenu'); return m ? [...m.querySelectorAll('button')].map(b => b.textContent) : null`);
  ok(menu && menu.some((t) => t.startsWith("Paste here")), `right-click opens the menu (${menu && menu.length} items)`);
  const here = await ev(`[...document.querySelectorAll('#ctxMenu button')].find(b => b.textContent.startsWith('Paste here')).click();
    const e = S.doc.screens.left.elements.at(-1); const b = S.bboxes.left.find(x => x.id === e.id).box; return {type: e.type, cy: b.y + b.h / 2, menu: !!document.querySelector('#ctxMenu')}`);
  ok(here.type === "os" && Math.abs(here.cy - 150) <= 1 && !here.menu, `Paste here centers it on the click (center y=${here.cy})`);

  // clock / conditions / modifier indicators (Clock & stats preset)
  const cs = await ev(`
    setDoc(JSON.parse(JSON.stringify(S.presets.clockstats.layout))); commit();
    const find = (side, id) => S.bboxes[side].find(b => b.id === id);
    Object.assign(S.sim, { host: true, idle: 0, shift: false }); renderScreens();
    const now = new Date(), hhmm = String(now.getHours()).padStart(2, '0') + ':' + String(now.getMinutes()).padStart(2, '0');
    const clockTxt = clockText('HH:mm', S.fonts.px24, now);
    const typingVis = [!!find('left', 'c6'), !!find('left', 'c5')];
    S.sim.idle = 45; renderScreens(); const idleVis = [!!find('left', 'c6'), !!find('left', 'c5')];
    S.sim.host = false; renderScreens(); const ph = clockText('HH:mm', S.fonts.px24, null); const hint = !!find('right', 'c18');
    const px = (side, x, y) => [...document.querySelector('.stage[data-side=' + side + '] .lcd').getContext('2d').getImageData(x, y, 1, 1).data];
    const sft = find('left', 'c8').box; const col = (on) => { S.sim.shift = on; renderScreens(); let lit = 0; const d = document.querySelector('.stage[data-side=left] .lcd').getContext('2d').getImageData(sft.x, sft.y, sft.w, sft.h).data; for (let i = 0; i < d.length; i += 4) lit = Math.max(lit, d[i + 1]); return lit; };
    return { clockTxt, hhmm, typingVis, idleVis, ph, hint, off: col(false), on: col(true) }`);
  ok(cs.clockTxt === cs.hhmm, `clock shows the time (${cs.clockTxt})`);
  ok(cs.typingVis.join() === "true,false" && cs.idleVis.join() === "false,true", "'while typing' / 'when idle' conditions swap elements");
  ok(cs.ph === "--:--" && cs.hint, "without the companion: clock shows --:-- and the 'run companion' hint appears");
  ok(cs.on > cs.off + 60, `Shift indicator lights up while Shift is held (green ${cs.off} → ${cs.on})`);
  if (shots) { await ev("Object.assign(S.sim, { host: true, idle: 0, shift: true }); renderAll(); return 1"); await sleep(200); await shot("06-clockstats.png"); }

  // Watch face preset: rings fill with their value, analog clock draws hands, marquee scrolls, knob shows feedback
  const wf = await ev(`
    setDoc(JSON.parse(JSON.stringify(S.presets.watch.layout))); commit(); Object.assign(S.sim, { host: true, cpu: 50, vol: 100, encDir: 0, slots: ['Daft Punk - Harder, Better, Faster, Stronger', '', '', ''] });
    const lcd = (side) => document.querySelector('.stage[data-side=' + side + '] .lcd').getContext('2d').getImageData(0, 0, 135, 240).data;
    const count = (data, box, pred) => { let n = 0; for (let y = box.y; y < box.y + box.h; y++) for (let x = box.x; x < box.x + box.w; x++) { const o = (y * 135 + x) * 4; if (pred(data[o], data[o + 1], data[o + 2])) n++; } return n; };
    const accent = (r, g, b) => g > 200 && b > 200 && r < 120;
    S.sim.cpu = 0; renderScreens(); const empty = count(lcd('left'), { x: 8, y: 160, w: 56, h: 56 }, accent);
    S.sim.cpu = 50; renderScreens(); const half = count(lcd('left'), { x: 8, y: 160, w: 56, h: 56 }, accent);
    S.sim.cpu = 100; renderScreens(); const full = count(lcd('left'), { x: 8, y: 160, w: 56, h: 56 }, accent);
    const white = count(lcd('left'), { x: 17, y: 12, w: 101, h: 101 }, (r, g, b) => r > 240 && g > 240 && b > 240);
    S.sim.host = false; renderScreens(); const whiteNoHost = count(lcd('left'), { x: 17, y: 12, w: 101, h: 101 }, (r, g, b) => r > 240 && g > 240 && b > 240); S.sim.host = true;
    const m = S.doc.screens.right.elements.find(e => e.type === 'ptext');
    const w0 = marqueeWindow(S.fonts.px18, S.sim.slots[0], m.width, 0), w5 = marqueeWindow(S.fonts.px18, S.sim.slots[0], m.width, 5);
    S.sim.encDir = 0; renderScreens(); const idleKnob = count(lcd('right'), { x: 0, y: 170, w: 135, h: 18 }, accent);
    S.sim.encDir = 1; renderScreens(); const turnKnob = count(lcd('right'), { x: 0, y: 170, w: 135, h: 18 }, accent);
    S.sim.encDir = 0;
    return { empty, half, full, white, whiteNoHost, w0, w5, idleKnob, turnKnob }`);
  ok(wf.empty === 0 && wf.half > 0 && wf.full > wf.half * 1.7 && wf.full < wf.half * 2.4, `ring fills proportionally (0 → ${wf.empty}, 50% → ${wf.half}, 100% → ${wf.full} px)`);
  ok(wf.white > wf.whiteNoHost + 15, `analog clock draws hands only with the companion (${wf.whiteNoHost} → ${wf.white} bright px)`);
  ok(wf.w0 !== wf.w5 && wf.w0.length > 5, `marquee window scrolls ("${wf.w0}" → "${wf.w5}")`);
  ok(wf.idleKnob === 0 && wf.turnKnob > 20, `knob element shows feedback only while turning (${wf.idleKnob} → ${wf.turnKnob} px)`);
  const vis = await ev(`
    const pin = (ms) => { S.sim.uptimeOffset = ms - (performance.now() - T0); }; // simulated uptime = exactly ms
    const el = { type: 'text', when: { blink: true, blinkMs: 1000 } };
    pin(500); const a = visible(el); pin(1500); const b = visible(el);
    const pg = (idx) => visible({ type: 'text', when: { cycleN: 3, cycleIdx: idx, cycleSecs: 10 } });
    pin(5000); const p0 = [pg(0), pg(1), pg(2)]; pin(15000); const p1 = [pg(0), pg(1), pg(2)]; pin(25000); const p2 = [pg(0), pg(1), pg(2)];
    S.sim.uptimeOffset = 0; return { blink: [a, b], pages: [p0.join(), p1.join(), p2.join()] }`);
  ok(vis.blink[0] === true && vis.blink[1] === false, "blink condition toggles each period");
  ok(vis.pages.join("|") === "true,false,false|false,true,false|false,false,true", `page cycling shows exactly one page at a time (${vis.pages.join(" | ")})`);
  if (shots) { await ev("renderAll(); return 1"); await sleep(250); await shot("07-watch.png"); }

  // multi-select: rubber band, rigid group move, align/distribute, lock, group, copy/paste of several, grid snapping
  const ms = await ev(`
    setDoc({ format: 'pal256', splash: true, screens: { left: { bg: '#000000', elements: [
      { id: 'a', type: 'rect', x: 10, y: 20, w: 20, h: 10, color: '#ff0000', filled: true },
      { id: 'b', type: 'rect', x: 50, y: 60, w: 20, h: 10, color: '#00ff00', filled: true },
      { id: 'c', type: 'rect', x: 100, y: 140, w: 30, h: 10, color: '#0000ff', filled: true },
      { id: 'd', type: 'rect', x: 20, y: 200, w: 10, h: 10, color: '#ffffff', filled: true }] }, right: { bg: '#000000', elements: [] } } });
    const L = () => S.doc.screens.left.elements, by = (id) => L().find((e) => e.id === id);
    const out = {};
    selectMany('left', ['a', 'b', 'c']); out.three = selIds().length;
    // rigid move: pushing 200px right is stopped by the right-most element (c at 100..130 -> max dx 5), a and b keep their spacing
    const items = selEls().map((e) => ({ id: e.id, box: { ...boxOf('left', e.id) } }));
    out.gapBefore = by('b').x - by('a').x;
    alignSel('left'); out.leftAligned = [by('a').x, by('b').x, by('c').x];
    S.alignTo = 'screen'; alignSel('right'); out.rightEdges = [by('a').x + by('a').w, by('c').x + by('c').w];
    S.alignTo = 'selection';
    by('a').x = 5; by('b').x = 20; by('c').x = 100; commit(); selectMany('left', ['a', 'b', 'c']); renderScreens(); distribute('h');
    out.gaps = [by('b').x - (by('a').x + by('a').w), by('c').x - (by('b').x + by('b').w)];
    setLock(true); out.lockedAll = L().filter((e) => e.locked).length;
    const before = L().length; deleteSel(); out.keptWhenLocked = L().length === before;
    const x0 = by('a').x; document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })); out.lockedStill = by('a').x === x0;
    setLock(false);
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', shiftKey: true, bubbles: true })); out.moved10 = by('a').x === x0 + 10;
    groupSel(); select({ side: 'left', id: 'b' }); out.groupSel = selIds().sort().join('');
    select({ side: 'left', id: 'd' }); out.single = selIds().length;
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', ctrlKey: true, bubbles: true })); out.all = selIds().length;
    select({ side: 'left', id: 'a' }); copySel(); const n0 = L().length; pasteElements(S.clipboard, 'left'); out.pasted = L().length - n0; out.pastedSel = selIds().length;
    const grpBefore = L().filter((e) => e.group).length; ungroupSel(); out.ungrouped = selEls().every((e) => !e.group) && L().filter((e) => e.group).length === grpBefore - 3;
    S.grid = { on: true, size: 10 }; const sn = snap('right', ['zz'], { x: 12, y: 23, w: 20, h: 10 }); out.gridSnap = [sn.dx, sn.dy]; S.grid.on = false;
    return out`);
  ok(ms.three === 3 && ms.gapBefore === 40, "select several elements");
  ok(ms.leftAligned.join() === "10,10,10", `align lefts to the selection (${ms.leftAligned})`);
  ok(ms.rightEdges.join() === "135,135", `align rights to the screen (${ms.rightEdges})`);
  ok(Math.abs(ms.gaps[0] - ms.gaps[1]) <= 1, `distribute makes the gaps equal (${ms.gaps})`);
  ok(ms.lockedAll === 3 && ms.keptWhenLocked && ms.lockedStill, "locked elements survive Delete and arrow-key moves");
  ok(ms.moved10, "Shift+arrow moves the unlocked selection 10px");
  ok(ms.groupSel === "abc" && ms.single === 1, `groups select together (${ms.groupSel})`);
  ok(ms.all === 4, "Ctrl+A selects everything on the screen");
  ok(ms.pasted === 3 && ms.pastedSel === 3, "copying one grouped element pastes the whole group");
  ok(ms.ungrouped && ms.gridSnap.join() === "-2,-3", `ungroup works; grid snaps edges to 10px lines (${ms.gridSnap})`);
  // rubber band with the real mouse: drag a box over a and b only
  await ev(`setDoc({ format: 'pal256', splash: true, screens: { left: { bg: '#000000', elements: [
      { id: 'a', type: 'rect', x: 10, y: 20, w: 20, h: 10, color: '#ff0000', filled: true }, { id: 'b', type: 'rect', x: 50, y: 60, w: 20, h: 10, color: '#00ff00', filled: true },
      { id: 'c', type: 'rect', x: 100, y: 200, w: 30, h: 10, color: '#0000ff', filled: true }] }, right: { bg: '#000000', elements: [] } } }); return 1`);
  await sleep(200);
  const bo = await ev(`const r = document.querySelector('.stage[data-side=left] .ov').getBoundingClientRect(); return {x: r.left + OV_M, y: r.top + OV_M}`);
  const bz = await ev("return S.zoom");
  await mouse("mousePressed", bo.x + 2 * bz, bo.y + 5 * bz); await mouse("mouseMoved", bo.x + 40 * bz, bo.y + 40 * bz); await mouse("mouseMoved", bo.x + 80 * bz, bo.y + 90 * bz); await mouse("mouseReleased", bo.x + 80 * bz, bo.y + 90 * bz);
  ok(await ev("return selIds().sort().join('')") === "ab", "rubber band selects exactly the elements it touches");
  // dragging one member moves both, keeping their spacing
  const mx = bo.x + 20 * bz, my = bo.y + 25 * bz;
  await mouse("mousePressed", mx, my); await mouse("mouseMoved", mx + 10 * bz, my + 5 * bz); await mouse("mouseMoved", mx + 30 * bz, my + 10 * bz); await mouse("mouseReleased", mx + 30 * bz, my + 10 * bz);
  const mv = await ev("const g = (id) => getEl({ side: 'left', id }); return { dx: g('a').x - 10, dy: g('a').y - 20, bdx: g('b').x - 50, bdy: g('b').y - 60 }");
  ok(mv.dx === mv.bdx && mv.dy === mv.bdy && mv.dx >= 29, `dragging one selected element moves the whole selection (${JSON.stringify(mv)})`);
  // across screens: a row on the right screen is a (lower priority) snap target, mirrored as a cyan guide; rulers track the pointer on both
  await ev(`setDoc({ format: 'pal256', splash: true, screens: { left: { bg: '#000000', elements: [{ id: 'm', type: 'rect', x: 10, y: 20, w: 20, h: 10, color: '#ff0000', filled: true }] },
    right: { bg: '#000000', elements: [{ id: 'r', type: 'rect', x: 60, y: 100, w: 20, h: 10, color: '#00ff00', filled: true }] } } }); S.grid.rulers = true; return 1`);
  await sleep(150);
  const cx0 = bo.x + 15 * bz, cy0 = bo.y + 25 * bz;
  const guidesNow = `return { right: S.guides.right.map((g) => g.axis + g.v + (g.x ? 'x' : '')).join(), y: getEl({ side: 'left', id: 'm' }).y }`;
  await mouse("mousePressed", cx0, cy0); await mouse("mouseMoved", cx0 + 20 * bz, cy0 + 40 * bz); await mouse("mouseMoved", cx0 + 40 * bz, cy0 + 78 * bz);
  const near = await ev(guidesNow);
  await mouse("mouseMoved", cx0 + 40 * bz, cy0 + 80 * bz);
  const exact = await ev(`const ov = document.querySelector('.stage[data-side=right] .ov'), d = devicePixelRatio;
    const px = ov.getContext('2d').getImageData(Math.round((OV_M + (S.cursor.x + 0.5) * S.zoom) * d), Math.round((OV_M - RULER_OFF - 4) * d), 1, 1).data;
    return { ...(() => { ${guidesNow} })(), cursor: S.cursor && S.cursor.side + ':' + S.cursor.x + ',' + S.cursor.y, rulerTick: px[2] > 150 && px[1] > 150 && px[0] < 120 }`);
  await mouse("mouseReleased", cx0 + 40 * bz, cy0 + 80 * bz);
  ok(near.y === 98 && near.right === "" && exact.y === 100 && exact.right === "y100x",
     `rows on the other screen don't pull without Ctrl, but exact alignment shows a mirrored guide (${JSON.stringify({ near, exact: exact.right })})`);
  ok(exact.cursor === "left:55,105" && exact.rulerTick, `rulers show the pointer on both screens (${exact.cursor}, cyan tick on the right ruler: ${exact.rulerTick})`);
  await ev(`Object.assign(getEl({ side: 'left', id: 'm' }), { x: 10, y: 20 }); renderScreens(); return 1`);
  const ctrl = { modifiers: 2 };
  await ev("select({ side: 'left', id: 'm' }); return 1");
  await mouse("mousePressed", cx0, cy0); await mouse("mouseMoved", cx0 + 20 * bz, cy0 + 40 * bz, ctrl); await mouse("mouseMoved", cx0 + 40 * bz, cy0 + 78 * bz, ctrl);
  const pulled = await ev(guidesNow);
  await mouse("mouseReleased", cx0 + 40 * bz, cy0 + 78 * bz, ctrl);
  ok(pulled.y === 100 && pulled.right === "y100x" && await ev("return S.guides.right.length") === 0, `holding Ctrl/⌘ while dragging makes a nearby row on the other screen snap (${JSON.stringify(pulled)})`);
  // equal spacing: a gap that already exists in the column, and the midpoint between two neighbours; zoom-aware reach
  const eq = await ev(`setDoc({ format: 'pal256', splash: true, screens: { left: { bg: '#000000', elements: [
      { id: 'a', type: 'rect', x: 10, y: 10, w: 20, h: 10, color: '#ff0000', filled: true }, { id: 'b', type: 'rect', x: 10, y: 30, w: 20, h: 10, color: '#00ff00', filled: true },
      { id: 'c', type: 'rect', x: 10, y: 100, w: 20, h: 10, color: '#0000ff', filled: true }, { id: 'd', type: 'rect', x: 80, y: 150, w: 20, h: 10, color: '#0000ff', filled: true },
      { id: 'e', type: 'rect', x: 80, y: 200, w: 20, h: 10, color: '#0000ff', filled: true }] }, right: { bg: '#000000', elements: [] } } });
    const z0 = S.zoom; S.zoom = 2; const next = snap('left', ['c'], { x: 10, y: 52, w: 20, h: 10 });
    const middle = snap('left', ['zz'], { x: 80, y: 173, w: 20, h: 10 });
    const reach = [2, 3, 4, 5].map((zz) => { S.zoom = zz; return snapPx(); }); S.zoom = z0;
    return { next: next.dy, badge: next.guides.filter((g) => g.gap).map((g) => g.gap).join(), middle: middle.dy, reach: reach.join() }`);
  ok(eq.next === -2 && eq.badge.split(",").every((g) => g === "10") && eq.middle === 2 && eq.reach === "5,3,3,2",
     `equal-gap snap (next ${eq.next}, gaps ${eq.badge}), midpoint snap (${eq.middle}), snap reach per zoom 2-5× (${eq.reach})`);
  // drag an element onto the other screen: preview there, moved on release (one undo step)
  await ev(`setDoc({ format: 'pal256', splash: true, screens: { left: { bg: '#000000', elements: [{ id: 'm', type: 'rect', x: 10, y: 20, w: 20, h: 10, color: '#ff0000', filled: true }] },
    right: { bg: '#000000', elements: [{ id: 'm', type: 'rect', x: 100, y: 200, w: 20, h: 10, color: '#00ff00', filled: true }] } } }); commit(); return 1`);
  await sleep(150);
  const rso = await ev(`const r = document.querySelector('.stage[data-side=right] .ov').getBoundingClientRect(); return {x: r.left + OV_M, y: r.top + OV_M}`);
  await mouse("mousePressed", bo.x + 15 * bz, bo.y + 25 * bz); await mouse("mouseMoved", bo.x + 60 * bz, bo.y + 40 * bz);
  await mouse("mouseMoved", rso.x + 45 * bz, rso.y + 65 * bz);
  const pre = await ev("return { ghost: S.xferGhost && S.xferGhost.side + ':' + S.xferGhost.boxes[0].x + ',' + S.xferGhost.boxes[0].y, stay: getEl({ side: 'left', id: 'm' }).x }");
  await mouse("mouseReleased", rso.x + 45 * bz, rso.y + 65 * bz);
  const xfer = await ev(`const R = S.doc.screens.right.elements, L = S.doc.screens.left.elements, n = R.find((e) => e.color === '#ff0000');
    const out = { left: L.length, right: R.length, at: n && n.x + ',' + n.y, newId: n && n.id !== 'm', side: S.side, sel: S.sel && S.sel.id === n?.id };
    undo(); out.undone = S.doc.screens.left.elements.length === 1 && S.doc.screens.right.elements.length === 1; S.side = 'left'; renderAll(); return out`);
  ok(pre.ghost === "right:40,60" && pre.stay === 10 && xfer.left === 0 && xfer.right === 2 && xfer.at === "40,60" && xfer.newId && xfer.side === "right" && xfer.sel && xfer.undone,
     `dragging onto the other screen previews, moves it there (taken id renamed), selects it, and undoes in one step (${JSON.stringify({ ...pre, ...xfer })})`);
  const hdr = await ev(`const i = document.querySelector('.screen[data-side=left] .head input'), r = i.getBoundingClientRect(); return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === i`);
  ok(hdr, "the screen background picker is clickable (not covered by the overlay)");

  // key map: 60 keys, lit while held, fading heat trail after release; accent per layer
  const km = await ev(`
    setDoc(JSON.parse(JSON.stringify(S.presets.typing.layout))); commit();
    const el = S.doc.screens.right.elements.find((e) => e.type === 'keymap');
    const g = keymapGeometry(el.pitch, el.gap);
    const px = (i) => { const [rx, ry] = g.rects[i]; return [...document.querySelector('.stage[data-side=right] .lcd').getContext('2d').getImageData(el.x + rx + 1, el.y + ry + 1, 1, 1).data]; };
    S.sim.down = new Set(); S.sim.keyUp = {}; S.sim.hold = false; renderScreens(); const idle = px(8);
    S.sim.down.add(8); renderScreens(); const hot = px(8);
    S.sim.down = new Set(); S.sim.keyUp = { 8: simNow() - 250 }; renderScreens(); const fading = px(8);
    S.sim.keyUp = { 8: simNow() - 10000 }; renderScreens(); const cold = px(8);
    S.sim.keyUp = {}; S.doc.accent = { mode: 'layer', fixed: '#ff0000', layers: { 0: '#ff0000', 1: '#00ff00' } };
    S.sim.layer = 0; const h0 = accentHsv()[0]; S.sim.layer = 1; const h1 = accentHsv()[0]; S.sim.layer = 3; const h3 = accentHsv()[0]; S.sim.layer = 0;
    S.doc.accent = { mode: 'fixed', fixed: '#0000ff' }; const hf = accentHsv();
    S.doc.accent = { mode: 'rgb' }; const hr = accentHsv()[0] === S.sim.hue;
    return { n: g.rects.length, w: g.w, h: g.h, idle, hot, fading, cold, h0, h1, h3, hf, hr }`);
  ok(km.n === 60 && km.w <= 135 && km.h <= 60, `key map draws all ${km.n} keys in ${km.w}×${km.h}px`);
  ok(km.hot[1] > 200 && km.hot[2] > 200 && km.idle[1] < 80, `held key lights up (idle ${km.idle.slice(0, 3)} → pressed ${km.hot.slice(0, 3)})`);
  ok(km.fading[1] > km.idle[1] + 20 && km.fading[1] < km.hot[1] && km.cold.join() === km.idle.join(), `heat fades after release (${km.fading.slice(0, 3)}) and returns to idle`);
  ok(km.h0 === 0 && km.h1 > 70 && km.h1 < 100 && km.h3 === 0 && km.hf[0] > 150 && km.hr, `accent: per-layer (${km.h0}/${km.h1}, unset layer → default ${km.h3}), fixed (${km.hf[0]}), follow RGB`);

  // legends: a half per screen with real keycodes, OS-aware modifier glyphs, and the last-key value
  const lg = await ev(`
    setDoc({ screens: { left: { bg: '#000000', elements: [{ id: 'k', type: 'keymap', scope: 'left', pitch: 16, gap: 1, legends: true, legendColor: '#ffffff', idle: '#000000', hot: '#000000', x: 0, y: 0 },
      { id: 'v', type: 'value', source: 'lastkey', template: '{}', font: 'px18', x: 67, y: 200, color: '#ffffff' }] }, right: { bg: '#000000', elements: [] } } }); commit();
    const el = S.doc.screens.left.elements[0], g = keymapGeometry(el.pitch, el.gap, el.scope);
    const ctx = document.querySelector('.stage[data-side=left] .lcd').getContext('2d');
    const lit = (j) => { const [rx, ry, rw, rh] = g.rects[j]; const d = ctx.getImageData(el.x + rx, el.y + ry, rw, rh).data; let n = 0; for (let i = 0; i < d.length; i += 4) n += d[i] > 128; return n; };
    const gui = g.keys.findIndex((i) => keyCodeAt(i) === 0xE3);
    S.sim.layer = 0; S.sim.os = 'macos'; renderScreens(); const mac = gui >= 0 ? lit(gui) : -1, all = g.keys.map((_, j) => lit(j));
    S.sim.os = 'windows'; renderScreens(); const win = gui >= 0 ? lit(gui) : -1;
    S.sim.os = 'macos'; S.sim.lastKc = 0x06; S.sim.lastMods = 0x08; renderScreens();
    return { n: g.keys.length, w: el.w, pitch: el.pitch, gui, mac, win, lit: all.filter((n) => n > 0).length, mk: legendQpText(legendLast(0x06, 0x08, 'mac'), S.fonts.px18), wk: legendQpText(legendLast(0x06, 0x01, 'win'), S.fonts.px18) }`);
  ok(lg.n === 30 && lg.pitch === 16 && lg.w <= 135, `left-half key map: ${lg.n} keys at ${lg.pitch}px (${lg.w}px wide)`);
  ok(lg.lit >= 25, `legends drawn on ${lg.lit}/${lg.n} keys from the keymap`);
  ok(lg.gui >= 0 && lg.mac > 0 && lg.win > 0 && lg.mac !== lg.win, `GUI key glyph follows the host OS (⌘ ${lg.mac}px vs ⊞ ${lg.win}px)`);
  const st = await ev(`
    const el = S.doc.screens.left.elements[0]; el.knobs = false; clampEl(el); const g = keymapGeometry(el.pitch, el.gap, el.scope, el.knobs);
    const one = g.keys.find((i) => keyCodeAt(i) === 0x1E); const kc = (sh) => legendStateKc(keyCodeAt(one), sh, true);
    S.sim.shift = true; renderScreens(); S.sim.shift = false; renderScreens();
    return { n: g.keys.length, pitch: keymapMaxPitch(el.scope, el.knobs), plain: kc(false), shifted: kc(true) }`);
  ok(st.n === 29 && st.pitch === 19, `knob buttons hidden: ${st.n} keys, max key size grows to ${st.pitch}px`);
  ok(st.plain === 0x1E && st.shifted === 0x21E, `holding Shift turns the 1 legend into ! (${st.plain} → ${st.shifted})`);
  ok(/C$/.test(lg.mk) && /C$/.test(lg.wk) && lg.mk !== lg.wk, `last key value: ${lg.mk} on macOS, ${lg.wk} on Windows`);

  // pixel editor: real mouse drawing, fill, frames, undo, save as an image, then edit it again
  await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.blank.layout))); commit(); pixOpen({ w: 8, h: 8 }); P.color = '#ff0000'; pixSync(); return 1`);
  await sleep(200);
  const pr = await ev(`const c = document.querySelector('#pixCanvas').getBoundingClientRect(); return { x: c.left, y: c.top, z: c.width / P.w }`);
  const cellXY = (cx, cy) => [pr.x + (cx + 0.5) * pr.z, pr.y + (cy + 0.5) * pr.z];
  const pxAt = (cx, cy, f = 0) => ev(`const d = pixCtx(${f}).getImageData(${cx}, ${cy}, 1, 1).data; return [d[0], d[1], d[2], d[3]]`);
  let qx, qy;
  [qx, qy] = cellXY(1, 1); await mouse("mousePressed", qx, qy); [qx, qy] = cellXY(4, 1); await mouse("mouseMoved", qx, qy); [qx, qy] = cellXY(6, 1); await mouse("mouseMoved", qx, qy); await mouse("mouseReleased", qx, qy);
  const line = [await pxAt(1, 1), await pxAt(3, 1), await pxAt(6, 1), await pxAt(7, 1), await pxAt(3, 2)];
  ok(line[0].join() === "255,0,0,255" && line[1].join() === "255,0,0,255" && line[2].join() === "255,0,0,255" && line[3][3] === 0 && line[4][3] === 0, "pencil draws a connected stroke between mouse samples");
  await ev(`P.tool = 'fill'; P.color = '#0000ff'; pixSync(); return 1`);
  [qx, qy] = cellXY(0, 7); await mouse("mousePressed", qx, qy); await mouse("mouseReleased", qx, qy);
  const filled = [await pxAt(0, 7), await pxAt(7, 7), await pxAt(3, 3), await pxAt(3, 1)];
  ok(filled[0].join() === "0,0,255,255" && filled[1].join() === "0,0,255,255" && filled[2].join() === "0,0,255,255" && filled[3].join() === "255,0,0,255", "flood fill stops at the red line");
  await ev(`pixUndo(); return 1`);
  ok((await pxAt(0, 7))[3] === 0 && (await pxAt(3, 1))[0] === 255, "undo reverts only the fill");
  await ev(`[...document.querySelectorAll('#pixBar button')].find((b) => b.textContent === '+ Blank').click(); P.tool = 'pencil'; P.color = '#00ff00'; pixSync(); return 1`);
  [qx, qy] = cellXY(2, 2); await mouse("mousePressed", qx, qy); await mouse("mouseReleased", qx, qy);
  ok(await ev("return P.frames.length === 2 && P.cur === 1") && (await pxAt(2, 2, 1)).join() === "0,255,0,255" && (await pxAt(2, 2, 0))[3] === 0, "second frame is independent of the first");
  await shot("08-pixel.png");
  const pixSaved = await ev(`
    document.querySelector('#pixSave').click(); for (let i = 0; i < 40 && !S.doc.screens.left.elements.some((e) => e.type === 'image'); i++) await new Promise((r) => setTimeout(r, 100));
    const el = S.doc.screens.left.elements.find((e) => e.type === 'image'); return el && { frames: S.images[el.asset].frames, w: S.images[el.asset].w, scale: el.w / S.images[el.asset].w, id: el.id, asset: el.asset }`);
  ok(pixSaved && pixSaved.frames === 2 && pixSaved.w === 8 && pixSaved.scale >= 4, `saving adds a 2-frame animated image, auto-scaled for pixel art (×${pixSaved && pixSaved.scale})`);
  const again = await ev(`
    select({ side: 'left', id: '${pixSaved.id}' }); [...document.querySelectorAll('#inspector button')].find((b) => b.textContent === 'Edit pixels…').click();
    for (let i = 0; i < 40 && !document.querySelector('#pixDlg').open; i++) await new Promise((r) => setTimeout(r, 100));
    await new Promise((r) => setTimeout(r, 300));
    const loaded = { frames: P.frames.length, red: [...pixCtx(0).getImageData(1, 1, 1, 1).data].join(), green: [...pixCtx(1).getImageData(2, 2, 1, 1).data].join() };
    pixCtx(0).fillStyle = '#ffffff'; pixCtx(0).fillRect(7, 7, 1, 1);
    document.querySelector('#pixSave').click(); for (let i = 0; i < 40 && getEl({ side: 'left', id: '${pixSaved.id}' }).asset === '${pixSaved.asset}'; i++) await new Promise((r) => setTimeout(r, 100));
    const el = getEl({ side: 'left', id: '${pixSaved.id}' }); return { loaded, replaced: el.asset !== '${pixSaved.asset}', frames: S.images[el.asset].frames, count: S.doc.screens.left.elements.length }`);
  ok(again.loaded.frames === 2 && again.loaded.red === "255,0,0,255" && again.loaded.green === "0,255,0,255" && again.replaced && again.frames === 2 && again.count === 1, "Edit pixels reloads every frame and saving swaps the element's image in place");

  const pixelHistory = await ev(`
    pixOpen({w: 4, h: 4}); P.color = '#ff0000';
    pixPush(P.cur); pixSet(0, 0, false);
    pixPush(); P.frames.push(pixNewFrame()); P.delays.push(20); P.cur = 1; pixSync();
    pixPush(P.cur); pixSet(1, 1, false);
    pixUndo(); const erased = pixCtx(1).getImageData(1, 1, 1, 1).data[3] === 0;
    pixUndo(); const one = P.frames.length === 1;
    pixUndo(); const blank = pixCtx(0).getImageData(0, 0, 1, 1).data[3] === 0;
    pixRedo(); pixRedo(); pixRedo();
    const restored = P.frames.length === 2 && pixCtx(0).getImageData(0, 0, 1, 1).data[3] && pixCtx(1).getImageData(1, 1, 1, 1).data[3];
    P.delays = [20, 20]; pixPlay(); const node = document.querySelector('#pixFrames').firstElementChild;
    await new Promise((r) => setTimeout(r, 80));
    const sameNode = node === document.querySelector('#pixFrames').firstElementChild;
    pixPlay(); document.querySelector('#pixDlg').close();
    return { erased, one, blank, restored: !!restored, sameNode }`);
  ok(Object.values(pixelHistory).every(Boolean), `frame undo/redo and incremental playback (${JSON.stringify(pixelHistory)})`);

  // File menu, saved layouts (save -> change -> load -> delete), firmware history dialog, guided flash dialog
  const fm = await ev(`
    document.querySelector('#fileBtn').click(); const items = [...document.querySelectorAll('#ctxMenu button')].map((b) => b.textContent);
    closeMenu(); return items`);
  ok(fm.some((t) => t.startsWith("Saved layouts")) && fm.some((t) => t.startsWith("Firmware history")) && fm.some((t) => t.startsWith("Save PNG")), `File menu lists layouts, history and export items (${fm.length})`);
  const lib = await ev(`
    setDoc(JSON.parse(JSON.stringify(S.presets.stock.layout))); commit();
    const marker = 'ui-test-' + Date.now();
    await openLayouts(); document.querySelector('#layoutName').value = marker; await saveLayoutAs(); await new Promise((r) => setTimeout(r, 400));
    const card = () => [...document.querySelectorAll('#layoutGrid .card')].find((c) => c.querySelector('.nm').textContent === marker);
    const saved = !!card(), thumb = card()?.querySelector('img')?.src.startsWith('data:image/png');
    setDoc(JSON.parse(JSON.stringify(S.presets.blank.layout))); commit(); const blankCount = S.doc.screens.left.elements.length;
    [...card().querySelectorAll('button')].find((b) => b.textContent === 'Load').click(); await new Promise((r) => setTimeout(r, 500));
    const loaded = S.doc.screens.left.elements.length;
    await openLayouts(); [...card().querySelectorAll('button')].find((b) => b.textContent === 'Delete').click(); await new Promise((r) => setTimeout(r, 500));
    const gone = !card(); document.querySelector('#layoutsDlg').close();
    return { saved, thumb, blankCount, loaded, gone }`);
  ok(lib.saved && lib.thumb && lib.blankCount === 0 && lib.loaded === 8 && lib.gone, `saved layout round trip with thumbnail (${JSON.stringify(lib)})`);
  const dialogs = await ev(`
    await openBuilds(); const buildsOk = document.querySelector('#buildsDlg').open; document.querySelector('#buildsDlg').close();
    await openFlash(null); const two = [...document.querySelectorAll('#flashDlg button')].map((b) => b.textContent);
    document.querySelector('#flashDlg').close(); return { buildsOk, two }`);
  ok(dialogs.buildsOk && dialogs.two.includes('Flash both halves') && dialogs.two.includes('One half only'), 'builds and flash dialogs open');
  if (doBuild) {
    const fl = await ev(`
    await openFlash(null); document.querySelector('#flashBoth').click();
    let first = ''; for (let i = 0; i < 600 && !/Half 1 of 2|error|failed/i.test(first); i++) { await new Promise((r) => setTimeout(r, 300)); first = document.querySelector('#flashMsg').textContent; }
    const shown = !document.querySelector('#flashProgress').hidden;
    let last = first; for (let i = 0; i < 40 && !/not found/.test(last); i++) { await new Promise((r) => setTimeout(r, 300)); last = document.querySelector('#flashMsg').textContent; }
    const cls = document.querySelector('#flashProgress').className, enabled = !document.querySelector('#flashBoth').disabled;
    document.querySelector('#flashDlg').close(); return { first, shown, last, cls, enabled }`);
    ok(fl.shown && /Half 1 of 2/.test(fl.first) && /not found/.test(fl.last) && /err/.test(fl.cls) && fl.enabled, `guided flash reports progress, then a clear error without a board ("${fl.first.slice(0, 40)}…" → "${fl.last.slice(0, 40)}…")`);
  }

  // inspector edits text live + layer masks hide elements in preview
  await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.dashboard.layout))); commit(); select({side:'left', id: S.doc.screens.left.elements[0].id}); return 1`);
  ok(await ev("return document.querySelector('#inspector textarea').value") === "BASE\nLOWER\nRAISE\nADJUST", "inspector shows layer names");
  await ev(`const el = getEl(S.sel); el.layers = [1]; commit(); renderAll(); return 1`);
  ok(await ev("return S.bboxes.left.some(b => b.id === S.sel.id)") === false, "element limited to layer 2 is hidden on layer 1");
  await ev(`S.sim.layer = 1; renderAll(); return 1`);
  ok(await ev("return S.bboxes.left.some(b => b.id === S.sel.id)") === true, "…and shown on layer 2");
  await ev(`S.sim.demo = true; demo(); return 1`); await sleep(700); await ev(`S.sim.demo = false; demo(); return 1`);
  await shot("03-dashboard.png");

  // fonts dialog lists system fonts
  await ev(`await openFonts(); return 1`); await sleep(300);
  ok(await ev("return document.querySelectorAll('#sysFontList option').length") > 10, "fonts dialog lists system fonts");
  await shot("04-fonts.png");
  await ev(`document.querySelector('#fontsDlg').close(); return 1`);

  // CSRF guard: POST without the header is rejected
  ok((await fetch(URL + "api/flash", { method: "POST" })).status === 403, "POST without X-Studio header is refused");

  if (doBuild) {
    await ev(`setDoc(JSON.parse(JSON.stringify(S.presets.stock.layout))); commit(); return 1`);
    await ev(`await doBuild(); return 1`);
    ok(await ev("return S.lastBuild && S.lastBuild.ok"), "Build button compiles the stock preset");
  }
  ok(errors.length === 0, `no page errors${errors.length ? ": " + errors.join(" | ") : ""}`);
} catch (e) {
  console.error(e.message); if (errors.length) console.error("page errors:", errors); process.exitCode = 1;
} finally {
  // put the user's layout back (or remove ours)
  try {
    const restore = saved ?? (await (await fetch(URL + "api/presets")).json()).stock.layout;
    await fetch(URL + "api/layout", { method: "PUT", headers: { "X-Studio": "1", "Content-Type": "application/json" }, body: JSON.stringify(restore) });
    if (doBuild) await fetch(URL + "api/reset", { method: "POST", headers: { "X-Studio": "1" } });
  } catch {}
  ws?.close(); chrome.kill(); await sleep(300); rmSync(profile, { recursive: true, force: true });
}
