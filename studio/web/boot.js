"use strict";
// =====================================================================================================================
// boot
function wire() {
  pixWire();
  $("#undoBtn").onclick = undo; $("#redoBtn").onclick = redo;
  $("#gridOn").onchange = (e) => { S.grid.on = e.target.checked; saveGrid(); SIDES.forEach(drawOverlay); };
  $("#gridSize").onchange = (e) => { S.grid.size = +e.target.value; saveGrid(); SIDES.forEach(drawOverlay); };
  $("#rulersOn").onchange = (e) => { S.grid.rulers = e.target.checked; saveGrid(); $(".screens").classList.toggle("rulers", S.grid.rulers); SIDES.forEach(drawOverlay); };
  $("#buildBtn").onclick = doBuild; $("#pushBtn").onclick = () => window._liveAct?.("push");
  $("#liveBadge").onclick = () => pingFw(false); $("#liveBadge").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pingFw(false); } }; $("#flashBtn").onclick = doFlash; $("#stockBtn").onclick = doStock;
  $("#fileBtn").onclick = (e) => { e.stopPropagation(); $("#ctxMenu") ? closeMenu() : fileMenu(); };
  $("#layoutsClose").onclick = () => $("#layoutsDlg").close(); $("#layoutSave").onclick = saveLayoutAs;
  $("#layoutName").onkeydown = (e) => { if (e.key === "Enter") saveLayoutAs(); };
  $("#buildsClose").onclick = () => $("#buildsDlg").close();
  $("#flashClose").onclick = () => $("#flashDlg").close(); $("#flashBoth").onclick = () => startFlash(2); $("#flashOne").onclick = async () => {
    if (await confirmDlg("Flash one half only?", "Both halves need the same firmware. The other half keeps its old firmware until you flash it too, and plugging USB into it then runs the old build.")) startFlash(1);
  };
  $("#flashVial").onchange = (e) => { $("#flashVialSync").disabled = !e.target.checked; };
  $("#flashVialSync").onchange = (e) => { try { localStorage.setItem("lcdVialSync", e.target.checked ? "1" : "0"); } catch {} };
  $("#flashVialUnlock").onclick = () => { $("#flashMsg").textContent = "Hold the 4 and 5 keys (left half, top row, the two inner keys) until this finishes…"; vialAct("restore", true).then(() => { $("#flashMsg").textContent = $("#status")?.textContent || "Done."; }); };
  $("#fontsBtn").onclick = openFonts; $("#fontClose").onclick = () => $("#fontsDlg").close(); $("#fontCreate").onclick = createFont;
  $("#logClose").onclick = () => $("#logDlg").close();
  $("#helpLink").onclick = (e) => { e.preventDefault(); $("#helpDlg").showModal(); }; $("#helpClose").onclick = () => $("#helpDlg").close();
  $("#companionBtn").onclick = openCompanionDlg; $("#companionClose").onclick = () => $("#companionDlg").close();
  $("#zoomSel").onchange = (e) => { S.zoomPref = e.target.value; try { localStorage.setItem("lcdZoom", S.zoomPref); } catch {} fitZoom(); };
  window.addEventListener("resize", () => { if (S.zoomPref === "auto") fitZoom(); });
  for (const b of $$(".sideTab")) b.onclick = () => { S.side = b.dataset.side; renderAll(); renderPalette(); };
  $("#imgFile").onchange = async (e) => {
    const files = [...e.target.files]; e.target.value = "";
    if (S.bootTarget && files[0]) {
      S.bootTarget = false;
      try {
        const dataUrl = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(files[0]); });
        const info = await api("POST", "/api/images", { dataUrl }); S.images[info.id] = info;
        (S.doc.boot ||= {}).asset = info.id; S.doc.boot.mode = "image"; S.doc.splash = false; commit(); renderBuildPanel();
      } catch (err) { status(err.message, "err"); }
      return;
    }
    if (S.slideTarget && files[0]) {
      const ref = S.slideTarget; S.slideTarget = null;
      try {
        const dataUrl = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(files[0]); });
        const info = await api("POST", "/api/images", { dataUrl }); S.images[info.id] = info;
        const el = getEl(ref); if (el) { el.slides = [...(el.slides || []), info.id].slice(0, 7); commit(); renderAll(); }
      } catch (err) { status(err.message, "err"); }
      return;
    }
    if (S.replaceTarget && files[0]) {
      const ref = S.replaceTarget; S.replaceTarget = null;
      try {
        const dataUrl = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(files[0]); });
        const info = await api("POST", "/api/images", { dataUrl }); S.images[info.id] = info;
        const el = getEl(ref);
        if (el) { el.asset = info.id; const [sw, sh] = srcDims(el); el.h = Math.max(1, Math.round((el.w * sh) / sw)); clampEl(el); commit(); renderAll(); } // keep width, new aspect
      } catch (err) { status(err.message, "err"); }
      return;
    }
    addImages(files);
  };
  $("#importFile").onchange = async (e) => {
    const f = e.target.files[0]; e.target.value = ""; if (!f) return;
    try {
      status("Importing…", "busy");
      const layout = await api("POST", "/api/import", JSON.parse(await f.text()));
      await loadFonts(); S.images = await api("GET", "/api/images");
      setDoc(layout); commit(); status(`Imported ${f.name}`, "ok");
    } catch (err) { status("Import failed: " + err.message, "err"); }
  };
  $("#presetSel").onchange = async (e) => {
    const key = e.target.value; e.target.value = ""; if (!key) return;
    setDoc(clone(S.presets[key].layout)); commit(); status(`Loaded preset "${S.presets[key].name}" (Ctrl+Z to undo)`, "ok");
  };
}

function setDoc(layout) {
  const d = layout && layout.screens ? layout : clone(S.presets.stock.layout);
  d.format ||= "pal256"; if (d.splash === undefined) d.splash = true;
  for (const side of SIDES) {
    d.screens[side] ||= { bg: "#000000", elements: [] };
    d.screens[side].bg ||= "#000000";
    d.screens[side].elements = (d.screens[side].elements || []).filter((el) => TYPES[el.type]);
    for (const el of d.screens[side].elements) { el.id ||= uid(); clampEl(el); }
  }
  S.doc = d; S.sel = null; S.extra = []; S.graphs = {};
  renderAll();
}

(async function boot() {
  wire();
  try { const g = JSON.parse(localStorage.getItem("lcdGrid")); if (g && [4, 5, 8, 10, 15].includes(g.size)) { S.grid = { on: !!g.on, size: g.size, rulers: g.rulers !== false }; $("#rulersOn").checked = S.grid.rulers; $("#gridOn").checked = S.grid.on; $("#gridSize").value = g.size; } } catch {}
  $(".screens").classList.toggle("rulers", S.grid.rulers);
  S.zoomPref = "auto";
  try { const z = localStorage.getItem("lcdZoom"); if (["auto", "2", "3", "4"].includes(z)) { S.zoomPref = z; $("#zoomSel").value = z; } } catch {}
  try {
    let [meta, presets, layout, images] = await Promise.all([api("GET", "/api/meta"), api("GET", "/api/presets"), api("GET", "/api/layout"), api("GET", "/api/images")]);
    await loadFonts();
    S.meta = meta; S.presets = presets; S.images = images; S.keys = meta.keys || [];
    for (const [k, p] of Object.entries(presets)) $("#presetSel").append(h("option", { value: k, title: p.description }, p.name));
    let loadedFromKb = false;
    if (!layout) {
      const r = await loadFromKeyboard(true);
      if (r?.layout) { layout = r.layout; loadedFromKb = true; }
    }
    const pollNowPlaying = async () => {
      if (!S.liveMusic || document.hidden) return;
      try {
        const np = await api("GET", "/api/nowplaying");
        if (np.state > 0) {
          S.sim.host = true;
          S.sim.playing = np.state === 1;
          S.sim.paused = np.state === 2;
          S.sim.mediapos = np.pos || 0;
          if (np.title) S.sim.slots[0] = np.title;
          S.npAccent = np.accent || "#ffc600";
          if (np.cover !== S.npCoverUrl) {
            S.npCoverUrl = np.cover; S.npCoverGen = (S.npCoverGen || 0) + 1;
            if (np.cover) {
              const im = new Image();
              im.onload = () => { S.npCover = im; scheduleRenderScreens(); };
              im.src = np.cover;
            } else { S.npCover = null; }
          }
        } else {
          S.sim.playing = false; S.sim.paused = false; S.sim.mediapos = 0;
          S.npCover = null; S.npCoverUrl = null; S.npAccent = "#ffc600";
        }
        scheduleRenderScreens();
      } catch {}
    };
    pollNowPlaying();
    setInterval(pollNowPlaying, 3000);
    buildScreens(); renderPalette();
    setDoc(layout);
    S.current = JSON.stringify(S.doc);
    saveNow(); pingFw();
    renderSim();
    // keep clock elements ticking in the preview (the live demo already re-renders every 100ms)
    const timeDriven = (e) => !e.hidden && (["clock", "aclock"].includes(e.type) || (e.type === "value" && e.source === "uptime") || e.marquee || (e.when && (e.when.blink || clampI(e.when.cycleN, 0, 8, 0) >= 2)) ||
      (e.type === "image" && Array.isArray(e.slides) && e.slides.length));
    let lastTick = 0;
    setInterval(() => { // 250 ms like a fast firmware tick, only while something on screen moves by itself
      if (S.sim.demo || S.drag || $("dialog[open]")) return;
      const els = SIDES.flatMap((s) => S.doc.screens[s].elements).filter(timeDriven);
      const fast = els.some((e) => e.marquee || (e.when && e.when.blink));
      if (els.length && (fast || Date.now() - lastTick >= 1000)) { lastTick = Date.now(); renderScreens(); }
    }, 250);
    status(loadedFromKb ? "Loaded your layout from the keyboard" : meta.customActive ? "Ready · keymap currently has a custom display" : "Ready · keymap currently stock", loadedFromKb ? "ok" : "");
  } catch (e) { status("Failed to load: " + e.message, "err"); }
})();
