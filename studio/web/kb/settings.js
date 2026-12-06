// QMK Settings: the schema the firmware publishes, drawn as widgets, written back one qsid at a time.
//
// Vial's Settings tab is a grid of hand-placed Qt widgets that knows the qsids as magic numbers. Ours is
// generated from `catalog.settings` (Vial's own qmk_settings.json crossed with what this firmware reports), so
// a setting we have never seen still gets a widget of the right shape. The three shapes that matter:
//
//   int   one number field, `min`/`max` from the schema, clamped before it is sent;
//   bool  a single checkbox: the qsid's bit, written back as the whole qsid;
//   bits  several checkboxes over one qsid (Magic's ten flags, Tap-Hold's permissive hold...), and every click
//         writes the whole qsid with that one bit changed. Writing only the bit is how a settings screen
//         silently clears its neighbours.
//
// A field the firmware does not report stays visible and disabled with the reason, because "the keyboard does
// not have this" is information, and a widget that vanishes is not.
//
// The model half is DOM-free: tests/kb_tabs.mjs drives it under node.

// The schema carries no step; 1 is the only safe default for a byte or a u16 timer.
export const DEFAULT_STEP = 1;

const isInt = (v) => Number.isInteger(v);
const clone = (value) => structuredClone(value);

// A field's current raw qsid value, from the bit-major information the catalogue serves.
function rawOf(fields) {
  let raw = 0;
  for (const field of fields) {
    if (field.type === "int") return num(field.value, 0);
    const bit = isInt(field.bit) ? field.bit : 0;
    if (field.value) raw |= 1 << bit;
  }
  return raw;
}
const num = (value, fallback) => (isInt(value) ? value : Number.isFinite(value) ? Math.trunc(value) : fallback);

// One control per qsid: fields sharing a qsid are one widget, because they are one byte or one u32 on the wire.
export function settingControls(tab) {
  const byQsid = new Map();
  for (const field of tab?.fields || []) {
    const qsid = num(field.qsid, -1);
    if (qsid < 0) continue;
    if (!byQsid.has(qsid)) byQsid.set(qsid, []);
    byQsid.get(qsid).push(field);
  }
  const controls = [];
  for (const [qsid, fields] of byQsid) {
    const supported = fields.every((field) => field.supported !== false);
    const width = fields.reduce((widest, field) => Math.max(widest, num(field.width, 1) || 1), 1);
    const reason = supported ? "" : `the firmware does not report QMK setting ${qsid}`;
    const bools = fields.filter((field) => field.type === "bool");
    if (bools.length) {
      const bits = bools
        .map((field) => ({ title: field.title || `bit ${field.bit}`, bit: isInt(field.bit) ? field.bit : 0, value: !!field.value }))
        .sort((a, b) => a.bit - b.bit);
      const single = bits.length === 1;
      controls.push({
        id: `qsid:${qsid}`, qsid,
        kind: single ? "bool" : "bits",
        title: single ? bits[0].title : tab.title,
        groupTitle: tab.title,
        bits, width, supported, reason,
        min: 0,
        max: (1 << (bits[bits.length - 1].bit + 1)) - 1,
        step: 1,
        value: rawOf(bools),
      });
      continue;
    }
    const field = fields[0];
    const min = num(field.min, 0);
    const max = num(field.max, min);
    controls.push({
      id: `qsid:${qsid}`, qsid,
      kind: "int",
      title: field.title || `QMK setting ${qsid}`,
      groupTitle: tab.title,
      bits: [], width, supported, reason,
      min, max, step: num(field.step, DEFAULT_STEP) || DEFAULT_STEP,
      value: clampInt({ min, max, step: num(field.step, DEFAULT_STEP) || DEFAULT_STEP }, num(field.value, min)),
    });
  }
  return controls;
}

export function clampInt(control, value) {
  const step = control.step && control.step > 1 ? control.step : 1;
  let next = Number.isFinite(Number(value)) ? Math.round(Number(value)) : control.min;
  if (step > 1) next = control.min + Math.round((next - control.min) / step) * step;
  return Math.max(control.min, Math.min(control.max, next));
}

export function settingsModel(catalog, { values = null } = {}) {
  const tabs = (catalog?.tabs || []).map((tab) => {
    const controls = settingControls(tab);
    for (const control of controls) if (values && isInt(values[control.qsid])) control.value = num(values[control.qsid], control.value);
    const supported = controls.some((control) => control.supported);
    return {
      id: tab.id || `tab-${tab.title}`,
      title: tab.title || tab.id,
      hidden: !supported,
      reason: supported ? "" : "this firmware reports none of the settings in this group",
      controls,
    };
  });
  const visible = tabs.filter((tab) => !tab.hidden);
  return {
    tabs,
    supported: visible.length > 0,
    controls: visible.flatMap((tab) => tab.controls),
    hidden: tabs.filter((tab) => tab.hidden),
  };
}

// The draft is plain data (qsid -> whole-field value) so a caller can keep it in localStorage, compare it and
// post it without this module holding a DOM or a Map.
export function draftFrom(model) {
  const draft = {};
  for (const control of model?.controls || []) draft[control.qsid] = control.value;
  for (const tab of model?.hidden || []) for (const control of tab.controls) if (!(control.qsid in draft)) draft[control.qsid] = control.value;
  return draft;
}

export function controlBit(control, raw) {
  const out = {};
  for (const bit of control.bits) out[bit.bit] = ((raw ?? 0) & (1 << bit.bit)) !== 0;
  return out;
}

export function withBit(raw, bit, on) {
  return on ? ((raw ?? 0) | (1 << bit)) >>> 0 : ((raw ?? 0) & ~(1 << bit)) >>> 0;
}

// One edit, applied to the draft. `patch` is {value} for an int or {bit, on} for a checkbox; anything the
// control cannot express comes back unchanged, so a stale UI cannot corrupt the wire.
export function applyEdit(draft, control, patch) {
  const next = { ...draft };
  const current = isInt(next[control.qsid]) ? next[control.qsid] : control.value;
  if (control.kind === "int") {
    if (!("value" in (patch || {}))) return next;
    next[control.qsid] = clampInt(control, patch.value);
    return next;
  }
  if (!patch || !isInt(patch.bit) || !control.bits.some((bit) => bit.bit === patch.bit)) return next;
  next[control.qsid] = withBit(current, patch.bit, !!patch.on);
  return next;
}

// What POST /api/kb/settings should carry: only the values that moved, and only for settings this keyboard
// actually reports (a disabled widget must never sneak a write in).
export function changeList(model, draft, baseline = null) {
  const base = baseline || draftFrom(model);
  const changes = [];
  const seen = new Set();
  for (const control of model?.controls || []) {
    const value = isInt(draft?.[control.qsid]) ? draft[control.qsid] : control.value;
    if (!control.supported) continue;
    if (value === base[control.qsid]) continue;
    if (seen.has(control.qsid)) continue;
    seen.add(control.qsid);
    changes.push({ qsid: control.qsid, value });
  }
  return changes;
}

// Reset to the firmware's own defaults: `qmk_settings_reset` writes them, and a host-side reset can only replay
// values it was told. The catalogue does not serve them yet, so the plan says so instead of inventing numbers.
export function resetPlan(model, { defaults = null } = {}) {
  if (!defaults || !Object.keys(defaults).length) {
    return {
      ok: false,
      changes: [],
      reason: "the catalogue does not report the firmware's QMK defaults, and the session cannot reset them yet",
    };
  }
  const changes = [];
  for (const control of model?.controls || []) {
    if (!control.supported) continue;
    const value = defaults[control.qsid];
    if (!isInt(value)) continue;
    changes.push({ qsid: control.qsid, value: control.kind === "int" ? clampInt(control, value) : value >>> 0 });
  }
  return changes.length
    ? { ok: true, changes, reason: "" }
    : { ok: false, changes: [], reason: "no default for any setting this keyboard reports" };
}

// ---------------------------------------------------------------------------------------------------------------
// panel

export function mountSettings(root, ctx) {
  const { dom, api } = ctx;
  const h = dom.h;
  let model = null;
  let draft = {};
  let baseline = {};
  let busy = false;
  let notice = null;
  let plan = { ok: false, changes: [], reason: "" };

  root.classList.add("kbs");
  root.innerHTML = "";
  const body = h("div", { class: "kbs-body" });
  const head = h("div", { class: "kbs-head" });
  const saveBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => save() }, "Save settings");
  const resetBtn = h("button", { type: "button", class: "kb-btn", onclick: () => defaults() }, "Reset to defaults");
  const revertBtn = h("button", { type: "button", class: "kb-btn", onclick: () => { draft = { ...baseline }; notice = null; render(); } }, "Revert");
  const statusEl = h("p", { class: "kbs-status", role: "status", "aria-live": "polite" });
  const badge = h("span", { class: "kb-badge" }, "mock");
  head.append(badge, h("span", { class: "kbs-count" }), saveBtn, revertBtn, resetBtn);
  root.append(head, statusEl, body);

  function paint(text, cls = "") {
    statusEl.textContent = text || "";
    statusEl.className = `kbs-status ${cls}`;
  }

  function changesNow() { return changeList(model, draft, baseline); }

  // A change is a local edit first: `notice` belongs to the last round trip, so it goes as soon as the draft
  // moves (otherwise "Saved 2 settings" sits there while the next two are unsaved).
  const edit = (next) => { draft = next; notice = null; render(); };

  function controlWidget(control) {
    const wrap = h("div", { class: `kbs-field${control.supported ? "" : " off"}`, "data-qsid": control.qsid });
    const value = draft[control.qsid];
    if (control.kind === "int") {
      const id = `kbs-${control.qsid}`;
      const input = h("input", {
        type: "number", id, class: "kbs-int", min: String(control.min), max: String(control.max),
        step: String(control.step), value: String(value), disabled: !control.supported,
        "aria-describedby": `kbs-${control.qsid}-hint`,
        onchange: () => {
          edit(applyEdit(draft, control, { value: input.value }));
          // applyEdit clamps, so the field has to show what will actually be written.
          input.value = String(draft[control.qsid]);
        },
      });
      wrap.append(h("label", { class: "kbs-label", for: id }, control.title), input,
        h("span", { class: "kbs-hint", id: `kbs-${control.qsid}-hint` },
          control.supported ? `${control.min}\u2013${control.max}${control.step > 1 ? `, step ${control.step}` : ""}`
            : control.reason));
      return wrap;
    }

    const on = controlBit(control, value);
    const check = (bit, title, id) => {
      const box = h("input", {
        type: "checkbox", id, checked: !!on[bit], disabled: !control.supported,
        onchange: () => edit(applyEdit(draft, control, { bit, on: box.checked })),
      });
      return h("div", { class: "kbs-check" }, box, h("label", { for: id }, title));
    };

    if (control.kind === "bool") {
      // One bit is one checkbox: a fieldset with a legend for a single box is noise in a screen reader.
      const id = `kbs-${control.qsid}-${control.bits[0].bit}`;
      wrap.append(check(control.bits[0].bit, control.title, id));
    } else {
      // Several bits in one qsid are one checkbox group, and every click writes the whole qsid back.
      const group = h("fieldset", { class: "kbs-bits", disabled: !control.supported });
      // The section heading already carries the tab's name, so the group names the qsid it writes.
      group.append(h("legend", {}, `QMK setting ${control.qsid}`));
      const boxes = h("div", { class: "kbs-checks" });
      for (const bit of control.bits) boxes.append(check(bit.bit, bit.title, `kbs-${control.qsid}-${bit.bit}`));
      group.append(boxes);
      group.append(h("p", { class: "kbs-hint" }, control.supported
        ? `every box in this group writes one value: ${value}`
        : control.reason));
      wrap.append(group);
      if (!control.supported) group.setAttribute("title", control.reason);
    }
    if (!control.supported && control.kind === "bool") {
      wrap.append(h("p", { class: "kbs-hint" }, control.reason));
    }
    return wrap;
  }

  function render() {
    const changes = changesNow();
    head.querySelector(".kbs-count").textContent = changes.length
      ? `${changes.length} setting${changes.length === 1 ? "" : "s"} changed`
      : model?.supported ? "nothing to save" : "no settings";
    saveBtn.disabled = busy || changes.length === 0;
    saveBtn.textContent = busy ? "Saving\u2026" : "Save settings";
    revertBtn.disabled = busy || changes.length === 0;
    resetBtn.disabled = busy || !plan.ok;
    resetBtn.title = plan.ok ? `Write ${plan.changes.length} settings back to the firmware defaults` : plan.reason;
    resetBtn.setAttribute("aria-disabled", plan.ok ? "false" : "true");
    badge.dataset.mode = api.mode;
    badge.textContent = api.mode;

    body.innerHTML = "";
    if (!model || !model.tabs.length) {
      body.append(h("p", { class: "kbs-empty" }, "This keyboard reports no QMK settings (needs Vial protocol 4 or newer)."));
      return;
    }
    for (const tab of model.tabs) {
      if (tab.hidden) {
        // Hidden with a reason rather than an empty fieldset: the schema knows about it, this firmware does not.
        body.append(h("p", { class: "kbs-absent" }, `${tab.title}: ${tab.reason}`));
        continue;
      }
      const section = h("section", { class: "kbs-tab", "aria-label": tab.title });
      section.append(h("h3", { class: "kbs-title" }, tab.title));
      for (const control of tab.controls) section.append(controlWidget(control));
      body.append(section);
    }
    if (!notice) paint(changes.length ? "Unsaved changes" : "", changes.length ? "" : "");
    else paint(notice.text, notice.cls);
  }

  async function load(force = false) {
    if (model && !force) return;
    busy = true;
    try {
      const catalog = await api.loadSettings();
      model = settingsModel(catalog);
      draft = draftFrom(model);
      baseline = { ...draft };
      plan = resetPlan(model, { defaults: catalog?.defaults || null });
      notice = api.mode === "mock" ? { text: `Editing mock settings: ${api.lastError || "no /api/kb/catalog"}`, cls: "" } : null;
    } catch (exc) {
      notice = { text: `Could not read the settings: ${exc.message}`, cls: "err" };
      model = settingsModel({ tabs: [] });
      draft = {};
      baseline = {};
    } finally {
      busy = false;
      render();
    }
  }

  async function save() {
    const changes = changesNow();
    if (!changes.length) return false;
    busy = true;
    notice = { text: `Writing ${changes.length} setting${changes.length === 1 ? "" : "s"}\u2026`, cls: "" };
    render();
    let result;
    try { result = await api.saveSettings(changes); } catch (exc) { result = { ok: false, error: exc.message }; }
    busy = false;
    if (result.error) { notice = { text: `Save failed: ${result.error}`, cls: "err" }; render(); return false; }
    const rejected = result.rejected || [];
    if (rejected.length) {
      const why = rejected[0].reason || `the keyboard refused QMK setting ${rejected[0].qsid}`;
      notice = { text: `Refused: ${why}`, cls: "err" };
      render();
      return false;
    }
    baseline = { ...draft };
    notice = { text: `Saved ${result.applied ?? changes.length} setting${(result.applied ?? changes.length) === 1 ? "" : "s"} (they persist across a replug)`, cls: "ok" };
    render();
    return true;
  }

  // Reset to the firmware's own defaults: the one action here that writes without a human edit first.
  async function defaults() {
    if (!plan.ok) { notice = { text: plan.reason, cls: "err" }; render(); return false; }
    for (const change of plan.changes) draft[change.qsid] = change.value;
    return save();
  }

  const revert = () => { draft = { ...baseline }; notice = null; render(); return true; };

  return {
    element: root,
    load,
    reload: () => load(true),
    save,
    defaults,
    // "Reset this tab" means the draft goes back to what the keyboard reports, as it does on every other tab.
    reset: revert,
    revert,
    get dirty() { return changesNow().length > 0; },
    focus() { (body.querySelector("input:not(:disabled)") || body).focus?.(); },
    model: () => clone(model),
    destroy() {},
  };
}

// ---------------------------------------------------------------------------------------------------------------
// What GET /api/kb/catalog's `settings` would answer, in the shape `catalog.settings` builds. Two things it has to
// exercise: a ten-bit bitfield written as one u32 (Magic), and a group this firmware does not implement (qsid 8,
// "Permissive Hold" before tapping_v2) so the disabled path has something to show. A fresh object every call, so a
// mock write in one place cannot leak into another.

const int = (qsid, title, min, max, value, supported = true, width = 2) =>
  ({ qsid, title, type: "int", min, max, bit: null, width, value, supported });
const flag = (qsid, title, bit, value, supported = true, width = 1) =>
  ({ qsid, title, type: "bool", min: null, max: null, bit, width, value, supported });

export function mockSettings() {
  return {
    supported: true,
    tabs: [
      {
        id: "magic", title: "Magic", hidden: false,
        fields: [
          flag(21, "Swap Caps Lock and Left Control", 0, false, true, 4),
          flag(21, "Treat Caps Lock as Control", 1, false, true, 4),
          flag(21, "Swap Left Alt and GUI", 2, false, true, 4),
          flag(21, "Swap Right Alt and GUI", 3, false, true, 4),
          flag(21, "Disable the GUI keys", 4, false, true, 4),
          flag(21, "Swap ` and Escape", 5, true, true, 4),
          flag(21, "Swap \\ and Backspace", 6, false, true, 4),
          flag(21, "Enable N-key rollover", 7, true, true, 4),
          flag(21, "Swap Left Control and GUI", 8, false, true, 4),
          flag(21, "Swap Right Control and GUI", 9, false, true, 4),
        ],
      },
      {
        id: "tap-hold", title: "Tap-Hold", hidden: false,
        fields: [
          int(7, "Tapping Term", 0, 10000, 200, true, 2),
          flag(8, "Permissive Hold", 0, false, false, 1),
          flag(8, "Ignore Mod Tap Interrupt", 1, false, false, 1),
          flag(8, "Tapping Force Hold", 2, false, false, 1),
          flag(8, "Retro Tapping", 3, false, false, 1),
          flag(22, "Permissive Hold (tapping v2)", 0, true, true, 1),
          int(25, "Quick Tap Term", 0, 10000, 200, true, 2),
        ],
      },
      { id: "combo", title: "Combo", hidden: false, fields: [int(2, "Time out period for combos", 0, 10000, 50, true, 2)] },
      {
        id: "mouse-keys", title: "Mouse keys", hidden: true,
        fields: [int(9, "Delay between pressing a movement key and its repeat", 0, 10000, 10, false), int(10, "Time between repeats", 0, 10000, 20, false)],
      },
    ],
  };
}
