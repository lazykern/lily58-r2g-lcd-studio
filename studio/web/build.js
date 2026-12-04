"use strict";
// =====================================================================================================================
// fonts dialog
let sysFonts = null;
async function openFonts() {
  $("#fontsDlg").showModal(); renderFontList();
  if (!sysFonts) {
    sysFonts = await api("GET", "/api/system-fonts").catch(() => []);
    const dl = $("#sysFontList"); dl.innerHTML = "";
    for (const f of sysFonts) dl.append(h("option", { value: `${f.family} — ${f.style}` }));
  }
}
function fontPreview(f, text = "Abc 123") {
  const s = sanitize(f, text), w = Math.max(1, textWidth(f, s));
  const R = { w, h: f.lineHeight };
  const c = h("canvas", { width: w, height: R.h, style: `height:${Math.min(40, R.h * 2)}px` });
  const ctx = c.getContext("2d"), img = ctx.createImageData(w, R.h);
  const pal = palette([0, 0, 255], [0, 0, 0], 1 << f.bpp);
  let cx = 0;
  for (const ch of s) { const g = f.glyphs[ch]; for (let j = 0; j < f.lineHeight; j++) for (let i = 0; i < g.w; i++) { const v = pal[g.rows[j].charCodeAt(i) - 48], o = (j * w + cx + i) * 4; img.data[o] = v[0]; img.data[o + 1] = v[1]; img.data[o + 2] = v[2]; img.data[o + 3] = 255; } cx += g.w; }
  ctx.putImageData(img, 0, 0); return c;
}
function renderFontList() {
  const l = $("#fontList"); l.innerHTML = "";
  for (const f of S.fontList) {
    const used = SIDES.some((s) => S.doc.screens[s].elements.some((e) => e.font === f.id));
    l.append(h("div", { class: "fontrow" }, fontPreview(f),
      h("span", { class: "nm" }, f.name, h("span", { class: "muted" }, ` · ${f.lineHeight}px · ${f.bpp === 2 ? "smooth" : "crisp"} · ${Object.keys(f.glyphs).length} glyphs`)),
      f.builtin ? h("span", { class: "muted" }, "built in") : h("button", { class: "danger", disabled: used, title: used ? "In use" : "Delete font", onclick: async () => { await api("DELETE", `/api/fonts/${f.id}`); await loadFonts(); renderFontList(); renderAll(); } }, "Delete")));
  }
}
async function createFont() {
  const sizes = [...new Set(String($("#fontSize").value).split(/[,\s]+/).map((s) => Math.round(+s)).filter((n) => n >= 6 && n <= 72))];
  if (!sizes.length) { $("#fontMsg").textContent = "Enter size(s) between 6 and 72 (e.g. 12, 16, 24)."; return; }
  const aa = $("#fontAA").checked, glyphs = $("#fontGlyphs").value;
  const base = { aa, glyphs };
  const file = $("#fontFile").files[0];
  if (file) {
    base.data = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(file); });
    base.filename = file.name;
  } else {
    const q = $("#sysFontSearch").value.trim();
    const f = (sysFonts || []).find((x) => `${x.family} — ${x.style}` === q);
    if (!f) { $("#fontMsg").textContent = "Pick a system font from the list, or choose a file."; return; }
    base.file = f.file;
  }
  const added = [];
  try {
    for (let i = 0; i < sizes.length; i++) {
      $("#fontMsg").innerHTML = ""; $("#fontMsg").append(h("span", { class: "spin" }), ` rendering ${i + 1}/${sizes.length} (${sizes[i]}px)…`);
      added.push(await api("POST", "/api/fonts", { ...base, size: sizes[i] }));
    }
    await loadFonts(); renderFontList();
    $("#fontMsg").textContent = added.length === 1 ? `Added ${added[0].name}` : `Added ${added.length} fonts (${sizes.join(", ")}px)`;
    const el = getEl(S.sel); if (el && el.font !== undefined && added.length) { el.font = added[0].id; clampEl(el); commit(); }
    renderAll();
  } catch (e) { $("#fontMsg").textContent = e.message; }
}
async function loadFonts() {
  S.fontList = await api("GET", "/api/fonts");
  S.fonts = Object.fromEntries(S.fontList.map((f) => [f.id, f]));
}

// =====================================================================================================================
// build / flash / stock
async function doBuild() {
  if (S.building) return;
  S.building = true; $("#buildBtn").disabled = true; status("Converting assets & compiling…", "busy");
  await saveNow();
  try {
    const r = await api("POST", "/api/build", S.doc).catch((e) => e.data || { ok: false, log: e.message });
    S.lastBuild = { ...r, t: Date.now() };
    if (r.ok) status(`${r.cached ? "Cached build" : "Built"} ✓ ${(r.uf2Bytes / 1024).toFixed(0)} KB — click Flash… to install`, "ok");
    else if (/already running/.test(r.log || "")) status(r.log, "err");
    else { status(r.error || "Build failed — see log", "err"); showLog(r.error || "Build failed", r.log); }
  } finally { S.building = false; $("#buildBtn").disabled = false; renderBuildPanel(); }
}
async function loadFromKeyboard(quiet = false) {
  if (!quiet) status("Reading layout from keyboard…", "busy");
  try {
    const r = await api("POST", "/api/live", { action: "pull" });
    await loadFonts();
    S.images = await api("GET", "/api/images");
    if (quiet) return r;
    setDoc(r.layout);
    commit();
    status(r.liveModified ? "Loaded layout + live EEPROM settings from keyboard" : "Loaded layout from keyboard", "ok");
    return r;
  } catch (e) {
    if (!quiet) status("Load from keyboard failed: " + e.message, "err");
    return null;
  }
}

// ---- File menu, saved layouts, firmware history, guided flashing ----------------------------------------------------------------
function fileMenu() {
  closeMenu();
  const item = (label, fn, keys = "") => h("button", { onclick: () => { closeMenu(); fn(); } }, h("span", {}, label), h("span", { class: "k" }, keys));
  const m = h("div", { id: "ctxMenu", class: "ctx" },
    item("Saved layouts…", openLayouts), item("Firmware history…", openBuilds),
    item("Load from keyboard", () => loadFromKeyboard(false)), h("hr"),
    item("Import layout file…", () => $("#importFile").click()), item("Export layout file", async () => { await saveNow(); location.href = "/api/export"; }),
    item("Save PNG mockup", exportPng), item("Download last .uf2", () => { location.href = "/api/download"; }));
  document.body.append(m);
  const r = $("#fileBtn").getBoundingClientRect();
  m.style.left = r.left + "px"; m.style.top = r.bottom + 4 + "px";
}
const ago = (t) => { const d = (Date.now() / 1000 - t); return d < 90 ? "just now" : d < 5400 ? `${Math.round(d / 60)} min ago` : d < 129600 ? `${Math.round(d / 3600)} h ago` : new Date(t * 1000).toLocaleDateString(); };

function thumbnail() { // both screens at 1x side by side
  const c = h("canvas", { width: W * 2 + 8, height: H }), ctx = c.getContext("2d");
  ctx.fillStyle = "#05060a"; ctx.fillRect(0, 0, c.width, c.height);
  SIDES.forEach((side, i) => ctx.drawImage($(`.stage[data-side="${side}"] .lcd`), i * (W + 8), 0));
  return c.toDataURL("image/png");
}
async function openLayouts() {
  $("#layoutsDlg").showModal();
  const grid = $("#layoutGrid"); grid.innerHTML = "";
  const list = await api("GET", "/api/layouts").catch(() => []);
  if (!list.length) grid.append(h("div", { class: "empty" }, "Nothing saved yet. Type a name above and press Save current."));
  for (const m of list) {
    grid.append(h("div", { class: "card" }, m.thumb ? h("img", { src: m.thumb, alt: m.name }) : null,
      h("div", { class: "nm", title: m.name }, m.name), h("div", { class: "muted" }, `saved ${ago(m.updated)}`),
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: async () => {
          const full = await api("GET", `/api/layouts/${m.id}`); setDoc(full.layout); commit(); $("#layoutsDlg").close(); status(`Loaded "${m.name}" (Ctrl+Z to undo)`, "ok");
        } }, "Load"),
        h("button", { onclick: () => { $("#layoutName").value = m.name; $("#layoutName").focus(); }, title: "Use this name to overwrite it with the current layout" }, "Rename/overwrite"),
        h("button", { class: "danger", onclick: async () => { await api("DELETE", `/api/layouts/${m.id}`); openLayouts(); } }, "Delete"))));
  }
}
async function saveLayoutAs() {
  const name = $("#layoutName").value.trim();
  if (!name) { $("#layoutName").focus(); return; }
  try {
    await api("POST", "/api/layouts", { name, layout: S.doc, thumb: thumbnail() });
    $("#layoutName").value = ""; status(`Saved layout "${name}"`, "ok"); openLayouts();
  } catch (e) { status(e.message, "err"); }
}

async function openBuilds() {
  $("#buildsDlg").showModal();
  const box = $("#buildList"); box.innerHTML = "";
  const list = await api("GET", "/api/builds").catch(() => []);
  if (!list.length) box.append(h("div", { class: "empty" }, "No builds yet. Press Build."));
  list.forEach((b, i) => box.append(h("div", { class: "fontrow" },
    h("span", { class: "nm" }, `${new Date(b.time * 1000).toLocaleString()}${i === 0 ? "  · latest" : ""}`,
      h("span", { class: "muted" }, ` · ${(b.bytes / 1024).toFixed(0)} KB${(b.assets || []).length ? ` · ${(b.assets || []).length} assets` : ""} · ${ago(b.time)}`)),
    h("button", { class: "primary", onclick: () => { $("#buildsDlg").close(); openFlash(b.id, b); } }, "Flash…"),
    h("button", { title: "Replace the editor contents with the layout this build came from", onclick: async () => {
      setDoc(await api("GET", `/api/builds/${b.id}/layout`)); commit(); $("#buildsDlg").close(); status("Loaded the layout of that build (Ctrl+Z to undo)", "ok");
    } }, "Load layout"),
    h("button", { onclick: () => { location.href = `/api/builds/${b.id}/download`; } }, ".uf2"),
    h("button", { class: "danger", onclick: async () => { await api("DELETE", `/api/builds/${b.id}`); openBuilds(); } }, "✕"))));
}

let flashPoll = null;
const FLASH_RUNNING = new Set(["backup", "waiting", "copying", "verifying", "restoring"]);
async function openFlash(buildId = null, meta = null) {
  S.flashBuild = buildId;
  $("#flashTitle").textContent = buildId ? "Flash an older build" : "Build & Flash current layout";
  for (const id of ["#flashOne", "#flashBoth", "#flashVial"]) $(id).hidden = false;
  $("#flashVial").parentElement.hidden = $("#flashVialSyncRow").hidden = false;
  $("#flashVialSync").checked = localStorage.getItem("lcdVialSync") === "1";
  $("#flashVialSync").disabled = !$("#flashVial").checked;
  $("#flashBody").innerHTML = "";
  $("#flashBody").append(buildId ? `Build from ${new Date(meta.time * 1000).toLocaleString()} (${(meta.bytes / 1024).toFixed(0)} KB). ` : "Builds the layout currently on screen, then flashes it. ",
    h("br"), "Both halves need the same firmware. For each half: unplug it, hold its BOOT button while plugging it in until RPI-RP2 mounts. On macOS quit Vial.app first: it locks the keyboard, so the keymap backup can't read it.");
  $("#flashProgress").hidden = true; $("#flashProgress").className = "flashbox";
  $("#flashMsg").textContent = "";
  $("#flashBoth").disabled = $("#flashOne").disabled = false;
  $("#flashCancel").hidden = true;
  $("#flashDlg").showModal();
  const st = await api("GET", "/api/flash/status").catch(() => null);
  $("#flashVialUnlock").hidden = true;
  if (st && FLASH_RUNNING.has(st.state)) trackFlash(); // a flash is already running
}
async function startFlash(halves) {
  try {
    if (!S.flashBuild) {
      $("#flashProgress").hidden = false; $("#flashProgress").className = "flashbox";
      $("#flashSpin").style.display = ""; $("#flashMsg").textContent = "Compiling current layout…";
      $("#flashBoth").disabled = $("#flashOne").disabled = true;
      await saveNow();
    }
    const vialBackup = $("#flashVial").checked, vialSync = vialBackup && $("#flashVialSync").checked;
    await api("POST", "/api/flash", S.flashBuild ? { build: S.flashBuild, halves, vialBackup, vialSync } : { layout: S.doc, halves, vialBackup, vialSync });
    trackFlash();
  } catch (e) {
    $("#flashBoth").disabled = $("#flashOne").disabled = false; $("#flashSpin").style.display = "none";
    $("#flashProgress").hidden = false; $("#flashProgress").className = "flashbox err"; $("#flashMsg").textContent = e.message;
  }
}
function trackFlash() {
  clearInterval(flashPoll);
  const box = $("#flashProgress"), cancelBtn = $("#flashCancel"); box.hidden = false;
  cancelBtn.onclick = async () => { cancelBtn.disabled = true; await api("POST", "/api/flash/cancel").catch(() => {}); };
  const busy = (b) => { $("#flashBoth").disabled = $("#flashOne").disabled = b; $("#flashSpin").style.display = b ? "" : "none"; };
  const tick = async () => {
    const st = await api("GET", "/api/flash/status").catch(() => null); if (!st) return;
    $("#flashMsg").textContent = st.message;
    box.className = "flashbox" + (st.state === "done" ? " ok" : st.state === "error" ? " err" : "");
    const running = FLASH_RUNNING.has(st.state);
    $("#flashVialUnlock").hidden = !(st.state === "done" && st.vialUnlock);
    cancelBtn.hidden = st.state !== "waiting" && st.state !== "verifying";
    cancelBtn.disabled = false;
    busy(running);
    if (!running) {
      clearInterval(flashPoll);
      if (st.state === "done") setTimeout(pingFw, 4000);
      status(st.state === "done" ? st.message : st.state === "cancelled" ? "Flash cancelled." : "Flash failed: " + st.message, st.state === "done" ? "ok" : st.state === "cancelled" ? "" : "err");
    }
  };
  tick(); flashPoll = setInterval(tick, 400);
}
async function doFlash() { openFlash(null); }
async function openVialSync() {
  $("#flashTitle").textContent = "Sync Vial keymap to the other half";
  $("#flashBody").innerHTML = "";
  $("#flashBody").append("Backs up the half on USB now, then waits for you to move the cable to the other half and copies the keymap, macros, combos, tap dance, key overrides, QMK settings and lighting onto it. What the other half had is kept in data/vial-backups/replaced. On macOS quit Vial.app first.");
  for (const id of ["#flashOne", "#flashBoth"]) $(id).hidden = true;
  $("#flashVial").parentElement.hidden = $("#flashVialSyncRow").hidden = true;
  $("#flashVialUnlock").hidden = true; $("#flashCancel").hidden = true;
  $("#flashProgress").hidden = false; $("#flashProgress").className = "flashbox"; $("#flashMsg").textContent = "Starting…";
  $("#flashDlg").showModal();
  try { await api("POST", "/api/vial/sync"); trackFlash(); }
  catch (e) { $("#flashSpin").style.display = "none"; $("#flashProgress").className = "flashbox err"; $("#flashMsg").textContent = e.message; }
}
async function vialAct(kind, unlock = false) {
  try {
    if (kind === "backup") { const r = await api("POST", "/api/vial/backup"); status(`Vial keymap backed up (${r.name}).`, "ok"); return; }
    let r = await api("POST", "/api/vial/restore", { unlock });
    if (!unlock && r.skipped.length) {
      if (!await confirmDlg("Unlock Vial to finish?", `${r.skipped.join(", ")} can only be written while Vial is unlocked. After clicking OK, hold the 4 and 5 keys (left half, top row, the two inner keys) until it finishes (up to 30 s).`)) {
        status(`Vial keymap restored except ${r.skipped.join(", ")}.`, "err"); return;
      }
      status("Hold the 4 and 5 keys on the left half…", "");
      r = await api("POST", "/api/vial/restore", { unlock: true });
    }
    const half = { L: "left", R: "right" }, where = r.half && r.backupHalf && r.half !== r.backupHalf ? ` Written to the ${half[r.half]} half; the backup came from the ${half[r.backupHalf]} half.` : "";
    const lost = r.dropped.length ? ` Not restorable: ${r.dropped.join(", ")}.` : "";
    status((r.changed.length ? (r.remaining.length ? `Restored, but still different: ${r.remaining.join(", ")}.` : `Vial keymap restored (${r.changed.join(", ")}).`) : "Vial keymap already matches the backup.") + where + lost, r.remaining.length || lost ? "err" : "ok");
  } catch (e) { status("Vial " + kind + " failed: " + e.message, "err"); }
}
async function doStock() {
  if (!await confirmDlg("Restore stock display?", "Removes the custom display code from the keymap and rebuilds the factory Mechboards firmware. Your layout here is kept.")) return;
  status("Restoring stock firmware…", "busy");
  try { const r = await api("POST", "/api/reset"); status(r.message + " Flash it to go back.", "ok"); }
  catch (e) { status(e.message, "err"); }
}

