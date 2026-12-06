// Lighting: backlight, rgblight and VialRGB, with one explicit Save.
//
// Vial writes a lighting change to the keyboard as you drag and *never* persists it, so the effect you picked is
// gone after a replug unless you remember to press Save — and Save is a different VIA command (`id_lighting_save`,
// 0x09) than the write (0x07). This tab therefore keeps the change in a draft and has one Save that writes and
// then persists, and says which of the two happened.
//
// The three kinds are not the same shape, so the model describes each as a list of fields rather than the panel
// hard-coding three layouts:
//
//   backlight  brightness + effect, both single bytes, no colour (a single-colour backlight has no HSV);
//   rgblight   brightness, effect, effect speed and colour, each behind its own VIA value id;
//   vialrgb    one 16-bit effect id, a speed byte and HSV, written as one 7-byte SET_MODE payload, plus the
//              separate persist. The effect set is negotiated: the firmware lists the ids it has, the server
//              names them, and this file only intersects the two.
//
// The model half is DOM-free: tests/kb_tabs.mjs drives it under node.

// `id_lighting_save`, the command that makes a lighting change survive a reboot.
export const VIA_LIGHTING_SAVE = 0x09;
export const VIA_LIGHTING_SET_VALUE = 0x07;
export const VIALRGB_SET_MODE = 0x41;

// VIA's value ids, from the vendored constants.py: the same register for the write and for the persist.
export const WIRE = {
  backlightBrightness: 0x09,
  backlightEffect: 0x0a,
  rgblightBrightness: 0x80,
  rgblightEffect: 0x81,
  rgblightSpeed: 0x82,
  rgblightColor: 0x83,
};

export const MODE_OFF = 0;
export const KINDS = ["backlight", "rgblight", "vialrgb"];

// Enough of VialRGB's effect list to render a mock keyboard, in the enum order of
// quantum/vialrgb_effects.inc so an id means the same thing here as on the board. The served list from
// GET /api/kb/lighting always wins; an id it does not name falls back to "Effect N".
export const MOCK_EFFECTS = [
  { id: 1, name: "Solid Color" }, { id: 2, name: "Alphas Mods" }, { id: 3, name: "Gradient Up Down" },
  { id: 4, name: "Gradient Left Right" }, { id: 5, name: "Breathing" }, { id: 6, name: "Band Sat" },
  { id: 7, name: "Band Val" }, { id: 13, name: "Cycle Left Right" }, { id: 14, name: "Cycle Up Down" },
  { id: 15, name: "Rainbow Moving Chevron" }, { id: 16, name: "Cycle Out In" }, { id: 19, name: "Cycle Spiral" },
  { id: 20, name: "Dual Beacon" }, { id: 22, name: "Jellybean Raindrops" }, { id: 25, name: "Digital Rain" },
  { id: 26, name: "Reactive Simple" },
];

const byte = (value) => Math.max(0, Math.min(255, Math.round(Number(value) || 0)));

// ---------------------------------------------------------------------------------------------------------------
// effects

// The pickable set is what the firmware says it has, named by the served list. `available` is false for an id the
// list names but the firmware does not report, so the panel can explain instead of hiding it.
export function effectOptions({ served = [], supported = null } = {}) {
  const names = new Map((Array.isArray(served) ? served : []).map((effect) => [Number(effect.id), effect.name || ""]));
  // The firmware decides which effects exist (it lists its ids); the served list only supplies the names. With no
  // id list from the keyboard, the served list is the best guess we have.
  const ids = supported ? [...new Set([...supported].map(Number))] : [...names.keys()];
  return ids
    .sort((a, b) => a - b)
    .map((id) => ({
      id,
      name: id === MODE_OFF ? "Off (no effect)" : names.get(id) || `Effect ${id}`,
      available: true,
    }));
}

// ---------------------------------------------------------------------------------------------------------------
// colour. HSV is the wire form for every lighting kind that has colour: three bytes, hue 0..255 rather than 0..360.

export function hsvToRgb({ h = 0, s = 0, v = 0 } = {}) {
  const hue = (byte(h) / 255) * 6;
  const sat = byte(s) / 255;
  const val = byte(v) / 255;
  const sector = Math.floor(hue) % 6;
  const f = hue - Math.floor(hue);
  const p = val * (1 - sat);
  const q = val * (1 - sat * f);
  const t = val * (1 - sat * (1 - f));
  const [r, g, b] = [[val, t, p], [q, val, p], [p, val, t], [p, q, val], [t, p, val], [val, p, q]][sector];
  return { r: Math.round(r * 255), g: Math.round(g * 255), b: Math.round(b * 255) };
}

export const hsvToCss = (hsv) => {
  const { r, g, b } = hsvToRgb(hsv);
  return `rgb(${r}, ${g}, ${b})`;
};
export const hsvToHex = (hsv) => {
  const { r, g, b } = hsvToRgb(hsv);
  return `#${[r, g, b].map((part) => part.toString(16).padStart(2, "0")).join("")}`;
};

// ---------------------------------------------------------------------------------------------------------------
// the model

const DEFAULT_COLOUR = { h: 0, s: 255, v: 200 }; // VialRGB's power-on value, and the one the fake reports

export function lightingModel({
  lighting = "", protocol = 6, served = MOCK_EFFECTS, supported = null,
  current = {}, maxBrightness = 255, withColour = null,
} = {}) {
  const kind = KINDS.includes(String(lighting)) ? String(lighting) : "";
  const effects = effectOptions({ served, supported });
  // The value the keyboard is on has to be selectable even when its own effect list does not mention it.
  const currentEffect = Number(current.mode ?? current.effect ?? 1);
  if (!effects.some((effect) => effect.id === currentEffect)) {
    effects.unshift({ id: currentEffect, name: `Effect ${currentEffect}`, available: false });
  }
  const colour = withColour ?? (kind === "rgblight" || kind === "vialrgb");
  const asleep = kind === "";
  const hsv = { ...DEFAULT_COLOUR, ...(current.hsv || {}) };
  const fields = [];
  const powerOn = current.on !== undefined ? !!current.on : true;

  if (kind === "backlight") {
    fields.push(
      { id: "brightness", label: "Brightness", kind: "range", min: 0, max: 255, step: 1, value: byte(current.brightness ?? 128), wire: WIRE.backlightBrightness },
      { id: "effect", label: "Effect", kind: "select", value: Number(current.effect ?? 0), options: effects, wire: WIRE.backlightEffect },
    );
  } else if (kind === "rgblight") {
    fields.push(
      { id: "brightness", label: "Brightness", kind: "range", min: 0, max: 255, step: 1, value: byte(current.brightness ?? 128), wire: WIRE.rgblightBrightness },
      { id: "effect", label: "Effect", kind: "select", value: Number(current.effect ?? 1), options: effects, wire: WIRE.rgblightEffect },
      { id: "speed", label: "Effect speed", kind: "range", min: 0, max: 255, step: 1, value: byte(current.speed ?? 128), wire: WIRE.rgblightSpeed },
    );
  } else if (kind === "vialrgb") {
    fields.push(
      { id: "effect", label: "Effect", kind: "select", value: Number(current.mode ?? (powerOn ? 1 : MODE_OFF)), options: effects, wire: VIALRGB_SET_MODE },
      { id: "speed", label: "Effect speed", kind: "range", min: 0, max: 255, step: 1, value: byte(current.speed ?? 128), wire: null },
    );
  }

  return {
    kind,
    protocol,
    label: kind === "backlight" ? "Backlight" : kind === "rgblight" ? "RGB Light" : kind === "vialrgb" ? "VialRGB" : "Lighting",
    supported: !asleep,
    reason: asleep ? "this keyboard's vial.json reports no lighting, so there is nothing to configure" : "",
    fields,
    effects,
    on: powerOn,
    hsv,
    colour: colour && !asleep,
    maxBrightness: byte(maxBrightness),
    // Backlight has no HSV and rgblight's colour does not persist through SET_MODE, so only VialRGB writes one.
    wireColour: kind === "vialrgb" ? { h: hsv.h, s: hsv.s, v: hsv.v } : null,
  };
}

// The 6 bytes `vialrgb_set_mode` reads and `vialrgb_get_mode` returns (see `_rgb_bytes` in fake.py): mode
// little-endian, speed, h, s, v. Tests assert this against the bytes the fake firmware decodes.
export function wireBytes(model) {
  if (model?.kind !== "vialrgb") return null;
  const effect = Number(model.fields.find((field) => field.id === "effect")?.value ?? 1);
  const speed = byte(model.fields.find((field) => field.id === "speed")?.value ?? 128);
  const mode = model.on ? effect : MODE_OFF;
  const { h, s, v } = model.hsv;
  return [mode & 0xff, (mode >> 8) & 0xff, speed, byte(h), byte(s), byte(v)];
}

export function parseModeBytes(bytes) {
  const data = [...(bytes || [])];
  if (data.length < 6) return null;
  const mode = data[0] | (data[1] << 8);
  return { mode, speed: data[2], hsv: { h: data[3], s: data[4], v: data[5] }, on: mode !== MODE_OFF };
}

// What POST /api/kb/lighting should carry. `persist` is the whole point: 0x07 writes, 0x09 keeps.
export function lightingPayload(model, { persist = true } = {}) {
  const fields = {};
  for (const field of model?.fields || []) fields[field.id] = field.value;
  return {
    kind: model?.kind || "",
    fields,
    hsv: model?.colour ? { h: byte(model.hsv.h), s: byte(model.hsv.s), v: byte(model.hsv.v) } : null,
    mode: model?.kind === "vialrgb" ? (model.on ? Number(fields.effect ?? 1) : MODE_OFF) : null,
    speed: Number.isInteger(fields.speed) ? byte(fields.speed) : null,
    on: !!model?.on,
    persist: !!persist,
    commands: persist ? [VIA_LIGHTING_SET_VALUE, VIA_LIGHTING_SAVE] : [VIA_LIGHTING_SET_VALUE],
  };
}

export function lightingDraft(model, patch) {
  const next = structuredClone(model);
  if (!patch) return next;
  if ("on" in patch) next.on = !!patch.on;
  if ("hsv" in patch) {
    next.hsv = { ...next.hsv };
    for (const channel of ["h", "s", "v"]) {
      if (patch.hsv && channel in patch.hsv) next.hsv[channel] = byte(patch.hsv[channel]);
    }
  }
  if ("field" in patch) {
    const field = next.fields.find((entry) => entry.id === patch.field);
    if (field) field.value = field.kind === "select" ? Number(patch.value) : byte(patch.value);
  }
  return next;
}

// Save is for pending work only; a disabled button is a state, not a hint.
export function lightingChanges(model, device = null) {
  if (!model?.supported || !device?.supported) return false;
  if (model.on !== device.on) return true;
  if (model.colour !== device.colour) return true;
  if (JSON.stringify(model.hsv) !== JSON.stringify(device.hsv)) return true;
  const before = new Map((device.fields || []).map((field) => [field.id, field.value]));
  return (model.fields || []).some((field) => before.get(field.id) !== field.value);
}

// What a fresh keyboard is assumed to report until GET /api/kb/lighting answers.
export function mockLighting({ lighting = "vialrgb", protocol = 6 } = {}) {
  return {
    lighting,
    protocol,
    supported: lighting === "vialrgb" ? [0, 1, 2, 4, 5, 6, 13, 14, 15, 19, 20] : [1, 2, 3, 4],
    served: MOCK_EFFECTS,
    current: { on: true, mode: 2, speed: 128, brightness: 128, effect: 1, hsv: { h: 0, s: 255, v: 200 } },
    maxBrightness: 255,
    persisted: false,
  };
}

// ---------------------------------------------------------------------------------------------------------------
// panel

export function mountLighting(root, ctx) {
  const { dom, api } = ctx;
  const h = dom.h;
  let model = null;
  let device = null;
  let busy = false;
  let notice = null;

  root.classList.add("kbl2");
  root.innerHTML = "";
  const body = h("div", { class: "kbl2-body" });
  const head = h("div", { class: "kbs-head" });
  const saveBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => save() }, "Save and persist");
  const revertBtn = h("button", { type: "button", class: "kb-btn", onclick: () => { model = structuredClone(device); notice = null; render(); } }, "Revert");
  const statusEl = h("p", { class: "kbs-status", role: "status", "aria-live": "polite" });
  const badge = h("span", { class: "kb-badge" }, "mock");
  head.append(badge, h("span", { class: "kbs-count" }), saveBtn, revertBtn);
  root.append(head, statusEl, body,
    h("p", { class: "kbl2-note" },
      "Vial writes a lighting change as you drag and never keeps it: this Save writes the values and then sends ",
      h("code", {}, "0x09"),
      ", which is what a lighting setting needs to survive a reboot."));

  function paint(text, cls = "") {
    statusEl.textContent = text || "";
    statusEl.className = `kbs-status ${cls}`;
  }

  const edit = (next) => { model = next; notice = null; render(); };

  const CHANNEL_LABEL = { h: "Hue", s: "Saturation", v: "Value" };

  function swatch() {
    const { h: hue, s, v } = model.hsv;
    const name = `${hsvToHex(model.hsv)}, hue ${hue}, saturation ${s}, value ${v}`;
    const group = h("div", { class: "kbl2-colour", role: "group", "aria-label": "Colour" },
      h("div", { class: "kbl2-swatchrow" },
        h("span", { class: "kbl2-swatch", style: `background:${hsvToCss(model.hsv)}`, role: "img", "aria-label": name }),
        // The hex and the H/S/V numbers are the same information as the swatch: state is never colour alone.
        h("span", { class: "kbl2-swatchtext" }, `${hsvToHex(model.hsv)} H${hue} S${s} V${v}`)));
    for (const channel of ["h", "s", "v"]) {
      const input = h("input", {
        type: "range", class: "kbl2-hsv", min: "0", max: "255", step: "1", value: String(model.hsv[channel]),
        "aria-label": CHANNEL_LABEL[channel],
        oninput: () => edit(lightingDraft(model, { hsv: { [channel]: Number(input.value) } })),
      });
      group.append(h("label", { class: "kbl2-slider" },
        h("span", {}, CHANNEL_LABEL[channel]), input,
        h("output", { class: "kbl2-num" }, String(model.hsv[channel]))));
    }
    return group;
  }

  function fieldWidget(field) {
    const id = `kbl2-${field.id}`;
    if (field.kind === "select") {
      const select = h("select", {
        id, class: "kbl2-select",
        onchange: () => edit(lightingDraft(model, { field: field.id, value: select.value })),
      }, field.options.map((option) => h("option", {
        value: String(option.id), selected: option.id === field.value, disabled: !option.available,
      }, option.available ? option.name : `${option.name} (not reported by this keyboard)`)));
      return h("div", { class: "kbs-field" }, h("label", { class: "kbs-label", for: id }, field.label), select);
    }
    const input = h("input", {
      type: "range", id, min: String(field.min), max: String(field.max), step: String(field.step),
      value: String(field.value), class: "kbl2-range",
      oninput: () => edit(lightingDraft(model, { field: field.id, value: Number(input.value) })),
    });
    return h("div", { class: "kbs-field" },
      h("label", { class: "kbs-label", for: id }, field.label), input,
      h("output", { class: "kbl2-num", for: id }, String(field.value)));
  }

  function render() {
    if (!model) { body.textContent = ""; return; }
    badge.dataset.mode = api.mode;
    badge.textContent = api.mode;
    body.innerHTML = "";
    if (!model.supported) {
      body.append(h("p", { class: "kbs-absent" }, model.reason));
      saveBtn.disabled = true;
      revertBtn.disabled = true;
      head.querySelector(".kbs-count").textContent = "";
      paint("");
      return;
    }
    const pending = lightingChanges(model, device);
    saveBtn.disabled = busy || !pending;
    saveBtn.textContent = busy ? "Saving\u2026" : pending ? "Save and persist" : "Saved";
    revertBtn.disabled = busy || !pending;
    head.querySelector(".kbs-count").textContent = pending ? "unsaved lighting changes" : "matches the keyboard";

    const power = h("label", { class: "kbl2-power" });
    const powerBox = h("input", {
      type: "checkbox", checked: model.on,
      onchange: () => edit(lightingDraft(model, { on: powerBox.checked })),
    });
    power.append(powerBox, h("span", {}, "Lighting on"));
    body.append(h("div", { class: "kbl2-row" }, power));
    for (const field of model.fields) body.append(fieldWidget(field));
    if (model.colour) body.append(swatch());
    else body.append(h("p", { class: "kbs-absent" }, "This keyboard's lighting has no colour: a single-colour backlight reports brightness and effect only."));
    if (notice) paint(notice.text, notice.cls);
    else paint(pending ? "Unsaved changes" : "", "");
  }

  async function load(force = false) {
    if (model && !force) return;
    busy = true;
    try {
      const payload = await api.loadLighting();
      model = lightingModel({
        lighting: payload.lighting ?? ctx.lighting, protocol: payload.protocol ?? ctx.protocol,
        served: payload.served || MOCK_EFFECTS, supported: payload.supported ?? null,
        current: payload.current || {}, maxBrightness: payload.maxBrightness ?? 255,
      });
      device = structuredClone(model);
      notice = api.mode === "mock" ? { text: `Editing mock lighting: ${api.lastError || "no /api/kb/lighting"}`, cls: "" } : null;
    } catch (exc) {
      notice = { text: `Could not read the lighting: ${exc.message}`, cls: "err" };
      model = lightingModel({ lighting: "" });
      device = structuredClone(model);
    } finally {
      busy = false;
      render();
    }
  }

  async function save() {
    if (!model?.supported) return false;
    const payload = lightingPayload(model, { persist: true });
    busy = true;
    notice = { text: "Writing the lighting and persisting it\u2026", cls: "" };
    render();
    let result;
    try { result = await api.saveLighting(payload); } catch (exc) { result = { ok: false, error: exc.message }; }
    busy = false;
    if (result.error) { notice = { text: `Save failed: ${result.error}`, cls: "err" }; render(); return false; }
    if (!result.ok) {
      notice = { text: `Refused: ${result.rejected?.[0]?.reason || "the keyboard did not keep the lighting"}`, cls: "err" };
      render();
      return false;
    }
    device = structuredClone(model);
    notice = { text: result.persisted === false
      ? "Written, but the keyboard did not confirm the persist (0x09): it may not survive a reboot"
      : "Saved and persisted: this survives a reboot", cls: result.persisted === false ? "" : "ok" };
    render();
    return true;
  }

  return {
    element: root,
    load,
    reload: () => load(true),
    save,
    get dirty() { return lightingChanges(model, device); },
    focus() { (body.querySelector("select, input") || body).focus?.(); },
    model: () => structuredClone(model),
    destroy() {},
  };
}
