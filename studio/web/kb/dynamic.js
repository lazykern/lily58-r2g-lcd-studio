// Tap Dance, Combos, Key Overrides and Alt Repeat: one slot editor, four field sets.
//
// Vial gives each of these its own tab with its own hand-built form, and they share almost everything: a list of
// numbered slots, one wire struct per slot, "free" meaning "an empty entry" (except for the two kinds that carry
// an explicit enabled bit, where an empty entry with the bit clear is what firmware selects on), and the same
// `FE 0D` get/set command. So this file is one editor driven by a table of fields per kind:
//
//   tap_dance     10 bytes  4 keycodes + tapping term
//   combo         10 bytes  4 input keycodes + 1 output keycode
//   key_override  10 bytes  trigger, replacement, layer mask, trigger mods, negative mod mask, suppressed mods,
//                           and one options byte whose bit 7 is "enabled"
//   alt_repeat     6 bytes  keycode, alt keycode, allowed mods, and one options byte whose bit 3 is "enabled"
//
// The option bits and the byte layouts are the firmware's, copied from studio/vial/upstream/protocol/
// {key_override,alt_repeat_key}.py and the _Static_asserts in quantum/vial.h; `entryBytes` exists so the test can
// prove the bytes we would post are the bytes the session builds.
//
// The keycode fields never show a raw number: they open the same tray picker the grid uses, because a number is
// not a keycode anybody recognises.
//
// The model half is DOM-free: tests/kb_tabs.mjs drives it under node.

export const KINDS = ["tap_dance", "combo", "key_override", "alt_repeat"];

export const KIND_INFO = {
  tap_dance: { label: "Tap Dance", singular: "tap dance", slot: "TD", bytes: 10, enabledBit: null },
  combo: { label: "Combos", singular: "combo", slot: "COMBO", bytes: 10, enabledBit: null },
  key_override: { label: "Key Overrides", singular: "key override", slot: "KO", bytes: 10, enabledBit: 7 },
  alt_repeat: { label: "Alt Repeat", singular: "alt repeat", slot: "AR", bytes: 6, enabledBit: 3 },
};

export const KC_NO = Object.freeze({ id: "KC_NO", code: 0 });
export const ALL_LAYERS = 0xffff;

// QMK's MOD_* bits, in the order `get_mods()` reports them: five bits per hand.
export const MOD_BITS = [
  { bit: 0x01, name: "L Ctrl" }, { bit: 0x02, name: "L Shift" }, { bit: 0x04, name: "L Alt" }, { bit: 0x08, name: "L GUI" },
  { bit: 0x10, name: "R Ctrl" }, { bit: 0x20, name: "R Shift" }, { bit: 0x40, name: "R Alt" }, { bit: 0x80, name: "R GUI" },
];

// `KeyOverrideOptions` (upstream/protocol/key_override.py). Bit 6 is unused, bit 7 is "enabled".
export const KEY_OVERRIDE_OPTIONS = [
  { bit: 0, label: "Active on trigger down", help: "the override fires as the trigger is pressed, not on release" },
  { bit: 1, label: "Active on required mods down", help: "also fires when the required modifiers are pressed after the trigger" },
  { bit: 2, label: "Active on negative mods up", help: "also fires when a negative modifier is released" },
  { bit: 3, label: "One mod only", help: "only one of the trigger modifiers has to be held" },
  { bit: 4, label: "No re-register trigger", help: "do not press the trigger again when the override ends" },
  { bit: 5, label: "No unregister on other key", help: "keep the override while another key is pressed" },
  { bit: 7, label: "Enabled", help: "a key override with this bit clear is an empty slot" },
];

// `AltRepeatKeyOptions` (upstream/protocol/alt_repeat_key.py). Bit 3 is "enabled".
export const ALT_REPEAT_OPTIONS = [
  { bit: 0, label: "Default to this alt key", help: "use this entry when no other entry matches the last key" },
  { bit: 1, label: "Bidirectional", help: "repeat in both directions" },
  { bit: 2, label: "Ignore mod handedness", help: "treat left and right modifiers as the same" },
  { bit: 3, label: "Enabled", help: "an alt repeat with this bit clear is an empty slot" },
];

// The three default flags of `vial_key_override_entry_t` as QMK ships them, plus "enabled": an entry that exists
// but is switched off is worse than one that says what it is.
export const DEFAULT_KEY_OVERRIDE_OPTIONS = 0x07 | (1 << 7);
export const DEFAULT_ALT_REPEAT_OPTIONS = 1 << 3;
export const DEFAULT_TAPPING_TERM = 200; // QMK's TAPPING_TERM, what Vial puts in a fresh tap dance

const isInt = (v) => Number.isInteger(v);
const clone = (value) => structuredClone(value);

// ---------------------------------------------------------------------------------------------------------------
// field tables. A field descriptor is all the panel needs to draw a control, and all the tests need to know the
// wire order.

export function entryFields(kind, { layers = 4 } = {}) {
  const keycode = (id, label, help = "") => ({ id, label, kind: "keycode", help });
  switch (kind) {
    case "tap_dance":
      return [
        keycode("tap", "On tap", "the tap count is 1"),
        keycode("hold", "On hold"),
        keycode("double", "On double tap", "the tap count is 2"),
        keycode("tapHold", "On tap then hold", "the tap count is 1 and the key is still down"),
        { id: "term", label: "Tapping term", kind: "int", min: 0, max: 0xffff, step: 5, help: "milliseconds; 0 uses the keyboard's own tapping term" },
      ];
    case "combo":
      return [
        keycode("input1", "Key 1"),
        keycode("input2", "Key 2"),
        keycode("input3", "Key 3"),
        keycode("input4", "Key 4"),
        keycode("output", "Output", "what the combo types; KC_NO means the slot is free"),
      ];
    case "key_override":
      return [
        keycode("trigger", "Trigger", "the key being held"),
        keycode("replacement", "Replacement", "what it sends while the modifiers match"),
        { id: "layers", label: "Layers", kind: "layers", count: layers, help: "which layers the override is active on; all of them is 0xFFFF" },
        { id: "triggerMods", label: "Trigger modifiers", kind: "mods", help: "the modifiers that have to be held" },
        { id: "negativeModMask", label: "Negative modifiers", kind: "mods", help: "modifiers that must NOT be held" },
        { id: "suppressedMods", label: "Suppressed modifiers", kind: "mods", help: "modifiers removed from the replacement" },
        { id: "options", label: "Options", kind: "options", options: KEY_OVERRIDE_OPTIONS },
      ];
    case "alt_repeat":
      return [
        keycode("keycode", "Keycode", "the key that was pressed"),
        keycode("altKeycode", "Alt keycode", "what Alternate Repeat repeats the key as"),
        { id: "allowedMods", label: "Allowed modifiers", kind: "mods", help: "the mods that may be held for this entry to apply" },
        { id: "options", label: "Options", kind: "options", options: ALT_REPEAT_OPTIONS },
      ];
    default:
      throw new Error(`unknown dynamic entry kind "${kind}"`);
  }
}

export function emptyEntry(kind) {
  switch (kind) {
    case "tap_dance":
      return { tap: { ...KC_NO }, hold: { ...KC_NO }, double: { ...KC_NO }, tapHold: { ...KC_NO }, term: DEFAULT_TAPPING_TERM };
    case "combo":
      return { input1: { ...KC_NO }, input2: { ...KC_NO }, input3: { ...KC_NO }, input4: { ...KC_NO }, output: { ...KC_NO } };
    case "key_override":
      return {
        trigger: { ...KC_NO }, replacement: { ...KC_NO }, layers: ALL_LAYERS,
        triggerMods: 0, negativeModMask: 0, suppressedMods: 0, options: DEFAULT_KEY_OVERRIDE_OPTIONS,
      };
    case "alt_repeat":
      return { keycode: { ...KC_NO }, altKeycode: { ...KC_NO }, allowedMods: 0, options: DEFAULT_ALT_REPEAT_OPTIONS };
    default:
      throw new Error(`unknown dynamic entry kind "${kind}"`);
  }
}

// The API's own form: the array the session writes (`[on_tap, on_hold, ...]` with keycode ids, numbers for the
// rest). Both directions exist so a value can survive a round trip through the server without being reinterpreted.
export function entryToArray(kind, draft) {
  const id = (key) => (key && (key.id ?? key.code)) ?? 0;
  switch (kind) {
    case "tap_dance":
      return [id(draft.tap), id(draft.hold), id(draft.double), id(draft.tapHold), asU16(draft.term)];
    case "combo":
      return [id(draft.input1), id(draft.input2), id(draft.input3), id(draft.input4), id(draft.output)];
    case "key_override":
      return [
        id(draft.trigger), id(draft.replacement), asU16(draft.layers, ALL_LAYERS),
        asByte(draft.triggerMods), asByte(draft.negativeModMask), asByte(draft.suppressedMods), asByte(draft.options),
      ];
    case "alt_repeat":
      return [id(draft.keycode), id(draft.altKeycode), asByte(draft.allowedMods), asByte(draft.options)];
    default:
      throw new Error(`unknown dynamic entry kind "${kind}"`);
  }
}

export function entryFromArray(kind, entry, { codeOf = null } = {}) {
  const out = emptyEntry(kind);
  const list = Array.isArray(entry) ? entry : [];
  const key = (value) => {
    if (value && typeof value === "object") return { id: value.id ?? value.code, code: isInt(value.code) ? value.code : null };
    if (isInt(value)) return { id: value, code: value };
    const code = typeof codeOf === "function" ? codeOf(value) : null;
    return { id: value, code: isInt(code) ? code : null };
  };
  switch (kind) {
    case "tap_dance":
      ["tap", "hold", "double", "tapHold"].forEach((field, index) => { if (index < list.length) out[field] = key(list[index]); });
      if (list.length > 4) out.term = asU16(list[4]);
      return out;
    case "combo":
      ["input1", "input2", "input3", "input4", "output"].forEach((field, index) => { if (index < list.length) out[field] = key(list[index]); });
      return out;
    case "key_override":
      if (list.length > 0) out.trigger = key(list[0]);
      if (list.length > 1) out.replacement = key(list[1]);
      if (list.length > 2) out.layers = asU16(list[2], ALL_LAYERS);
      if (list.length > 3) out.triggerMods = asByte(list[3]);
      if (list.length > 4) out.negativeModMask = asByte(list[4]);
      if (list.length > 5) out.suppressedMods = asByte(list[5]);
      if (list.length > 6) out.options = asByte(list[6]);
      return out;
    case "alt_repeat":
      if (list.length > 0) out.keycode = key(list[0]);
      if (list.length > 1) out.altKeycode = key(list[1]);
      if (list.length > 2) out.allowedMods = asByte(list[2]);
      if (list.length > 3) out.options = asByte(list[3]);
      return out;
    default:
      throw new Error(`unknown dynamic entry kind "${kind}"`);
  }
}

const asU16 = (value, fallback = 0) => (isInt(value) || Number.isFinite(value) ? Math.max(0, Math.min(0xffff, Math.round(Number(value)))) : fallback);
const asByte = (value, fallback = 0) => (isInt(value) || Number.isFinite(value) ? Math.max(0, Math.min(0xff, Math.round(Number(value)))) : fallback);

// The struct on the wire: little-endian u16s then bytes, exactly what `struct.pack` builds in session.py.
// All four entry structs are "N keycodes, then M option bytes", which is why one function covers them.
export function entryBytes(kind, draft) {
  const size = KIND_INFO[kind].bytes;
  const words = [];   // u16, little-endian on the wire
  const bytes = [];   // u8, in order after the words
  const missing = [];
  const pushKey = (key, label) => {
    const code = key && typeof key === "object" ? key.code : key;
    if (isInt(code)) words.push(code & 0xffff);
    else missing.push(label);
  };
  const pushU16 = (value) => words.push(asU16(value));
  const pushByte = (value) => bytes.push(asByte(value));

  switch (kind) {
    case "tap_dance":
      pushKey(draft.tap, "On tap");
      pushKey(draft.hold, "On hold");
      pushKey(draft.double, "On double tap");
      pushKey(draft.tapHold, "On tap then hold");
      pushU16(draft.term);
      break;
    case "combo":
      pushKey(draft.input1, "Key 1");
      pushKey(draft.input2, "Key 2");
      pushKey(draft.input3, "Key 3");
      pushKey(draft.input4, "Key 4");
      pushKey(draft.output, "Output");
      break;
    case "key_override":
      pushKey(draft.trigger, "Trigger");
      pushKey(draft.replacement, "Replacement");
      pushU16(draft.layers);
      pushByte(draft.triggerMods);
      pushByte(draft.negativeModMask);
      pushByte(draft.suppressedMods);
      pushByte(draft.options);
      break;
    case "alt_repeat":
      pushKey(draft.keycode, "Keycode");
      pushKey(draft.altKeycode, "Alt keycode");
      pushByte(draft.allowedMods);
      pushByte(draft.options);
      break;
    default:
      throw new Error(`unknown dynamic entry kind "${kind}"`);
  }
  if (missing.length) {
    return { ok: false, bytes: [], size, reason: `${missing[0]} is not a keycode this keyboard reports` };
  }
  const out = [];
  for (const word of words) out.push(word & 0xff, (word >> 8) & 0xff);
  for (const value of bytes) out.push(value & 0xff);
  return { ok: out.length === size, bytes: out, size, reason: "" };
}

// ---------------------------------------------------------------------------------------------------------------
// reading a draft

export function optionNames(kind) {
  return kind === "key_override" ? KEY_OVERRIDE_OPTIONS : kind === "alt_repeat" ? ALT_REPEAT_OPTIONS : [];
}

export function entryEnabled(kind, draft) {
  const bit = KIND_INFO[kind]?.enabledBit;
  if (bit == null) return null; // tap dance and combos have no enabled bit: being non-empty is what enables them
  return ((draft?.options ?? 0) & (1 << bit)) !== 0;
}

export function setEntryEnabled(kind, draft, on) {
  const bit = KIND_INFO[kind]?.enabledBit;
  if (bit == null) return { ...draft };
  return { ...draft, options: on ? (draft.options | (1 << bit)) : (draft.options & ~(1 << bit)) };
}

export function entryDefined(kind, draft) {
  if (!draft) return false;
  const enabled = entryEnabled(kind, draft);
  if (enabled !== null) return enabled;
  if (kind === "combo") return (draft.output?.code ?? 0) !== 0;
  // A tap dance is in use when it has something to send; its tapping term alone does not make it defined.
  return ["tap", "hold", "double", "tapHold"].some((field) => (draft[field]?.code ?? 0) !== 0);
}

export function toggleBit(value, bit, on) {
  return on ? ((value | (1 << bit)) >>> 0) : ((value & ~(1 << bit)) >>> 0);
}

// The modifier bitfields are already masks (QMK's MOD_BIT), the option bytes are bit indices; both end up as one
// byte on the wire, and mixing the two is how a settings screen clears the wrong flag.
export function toggleMask(value, mask, on) {
  return on ? ((value | mask) >>> 0) : ((value & ~mask) >>> 0);
}

export function entrySummary(kind, draft, { labelOf = null } = {}) {
  if (!draft) return "empty";
  const name = (key) => {
    if (!key) return "?";
    if (labelOf && isInt(key.code)) return labelOf(key.code);
    return String(key.id ?? key.code ?? "?");
  };
  switch (kind) {
    case "tap_dance":
      return `${name(draft.tap)}/${name(draft.hold)}/${name(draft.double)}, ${draft.term}ms`;
    case "combo": {
      const inputs = [draft.input1, draft.input2, draft.input3, draft.input4]
        .filter((key) => key && (key.code ?? 0) !== 0)
        .map(name);
      return `${inputs.join("+")} \u2192 ${name(draft.output)}`;
    }
    case "key_override":
      return `${name(draft.trigger)} \u2192 ${name(draft.replacement)}`;
    case "alt_repeat":
      return `${name(draft.keycode)} \u2192 ${name(draft.altKeycode)}`;
    default:
      return "empty";
  }
}

// The slot strip: which slots are defined, which are free and where the first free one is.
export function slotOverview(kind, entries, opts = {}) {
  const list = (entries || []).map((entry, index) => {
    const draft = entry && !Array.isArray(entry) ? entry : entryFromArray(kind, entry, opts);
    return {
      index,
      draft,
      defined: entryDefined(kind, draft),
      summary: entryDefined(kind, draft) ? entrySummary(kind, draft, opts) : "free",
    };
  });
  return { slots: list, free: list.filter((slot) => !slot.defined).length, firstFree: list.findIndex((slot) => !slot.defined) };
}

export function mockDynamic({ kind = "tap_dance", count = 32 } = {}) {
  // A free slot on a real keyboard has its enabled bit clear (the firmware selects on that bit), so the mock has to
  // write it that way or thirty empty key overrides would look defined.
  const free = setEntryEnabled(kind, emptyEntry(kind), false);
  const entries = Array.from({ length: count }, () => entryToArray(kind, free));
  if (kind === "tap_dance") {
    entries[0] = ["KC_A", "KC_B", "KC_C", "KC_NO", 200];
    entries[1] = ["KC_LSFT", "KC_NO", "KC_NO", "KC_NO", 180];
  } else if (kind === "combo") {
    entries[0] = ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"];
    entries[3] = ["KC_J", "KC_K", "KC_NO", "KC_NO", "KC_ENT"];
  } else if (kind === "key_override") {
    entries[0] = ["KC_A", "KC_B", 0xffff, 0x02, 0, 0, DEFAULT_KEY_OVERRIDE_OPTIONS];
    entries[2] = ["KC_ESC", "KC_GRV", 0x0001, 0x00, 0, 0, 0x07];
  } else {
    entries[0] = ["KC_COMM", "KC_SLSH", 0x02, DEFAULT_ALT_REPEAT_OPTIONS];
  }
  return { kind, count, entries };
}

// ---------------------------------------------------------------------------------------------------------------
// panel

export function mountDynamic(root, ctx, kind) {
  const { dom, api, labelOf, state } = ctx;
  const h = dom.h;
  const info = KIND_INFO[kind];
  const fields = entryFields(kind, { layers: state?.layers ?? 4 });
  let entries = [];
  let current = 0;
  let draft = emptyEntry(kind);
  let busy = false;
  let notice = null;
  const slotState = new Map(); // index -> {state, reason}

  root.classList.add("kbd");
  root.innerHTML = "";
  const slotList = h("div", { class: "kbd-slots", role: "listbox", "aria-label": `${info.label} slots`, tabindex: "0" });
  const form = h("div", { class: "kbd-form" });
  const saveBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => save() }, "Save entry");
  const revertBtn = h("button", { type: "button", class: "kb-btn", onclick: () => { draft = entryFromArray(kind, entries[current]); notice = null; render(); } }, "Revert");
  const clearBtn = h("button", { type: "button", class: "kb-btn", onclick: () => { draft = emptyEntry(kind); notice = { text: "Cleared: Save writes an empty entry", cls: "" }; render(); } }, "Clear slot");
  const enabledRow = h("div", { class: "kbd-enabled" });
  const statusEl = h("p", { class: "kbs-status", role: "status", "aria-live": "polite" });
  const badge = h("span", { class: "kb-badge" }, "mock");
  root.append(
    h("div", { class: "kbs-head" }, badge, h("span", { class: "kbs-count" }), saveBtn, revertBtn, clearBtn),
    statusEl,
    h("div", { class: "kbd-grid" }, slotList, h("div", { class: "kbd-col" }, enabledRow, form)),
  );

  const paint = (text, cls = "") => { statusEl.textContent = text || ""; statusEl.className = `kbs-status ${cls}`; };
  const dirty = () => JSON.stringify(entryToArray(kind, draft)) !== JSON.stringify(entryToArray(kind, entries[current] ?? emptyEntry(kind)));

  function renderSlots() {
    slotList.innerHTML = "";
    const view = slotOverview(kind, entries, { labelOf });
    for (const slot of view.slots) {
      const mark = slotState.get(slot.index);
      const state = mark?.state || "clean";
      slotList.append(h("button", {
        type: "button", role: "option", class: `kbd-slot${slot.index === current ? " on" : ""}${slot.defined ? " used" : ""}`,
        "aria-selected": slot.index === current ? "true" : "false", "data-index": slot.index,
        "aria-label": `${info.slot} ${slot.index}, ${slot.defined ? slot.summary : "free"}${state === "clean" ? "" : `, ${state}${mark?.reason ? `: ${mark.reason}` : ""}`}`,
        title: mark?.reason || slot.summary,
        onclick: () => selectSlot(slot.index),
      },
        h("span", { class: "kbd-slotbody" },
          h("span", { class: "kbd-slotidx" }, `${info.slot} ${slot.index}`),
          h("span", { class: "kbd-slotstate" }, slot.defined ? slot.summary : "free"),
          // Pending and rejected are words with a glyph, never only a colour.
          mark ? h("span", { class: `kbd-mark ${state}` }, state === "rejected" ? "! rejected" : "\u2026 pending") : null)));
    }
  }

  function fieldWidget(field) {
    const id = `kbd-${kind}-${field.id}`;
    if (field.kind === "keycode") {
      const key = draft[field.id] || KC_NO;
      const button = h("button", {
        type: "button", class: "kbd-key", id, "aria-describedby": `${id}-label`,
        onclick: async () => {
          const hit = await ctx.pickKeycode();
          if (!hit) return;
          draft = { ...draft, [field.id]: { id: hit.id, code: hit.code } };
          // Picking a keycode for a kind with an enabled bit is meant to make the entry live.
          if (info.enabledBit != null && !entryEnabled(kind, draft)) draft = setEntryEnabled(kind, draft, true);
          notice = null;
          render();
        },
      }, isInt(key.code) ? labelOf(key.code) : String(key.id ?? "\u2014"),
        h("span", { class: "kbd-keyid" }, String(key.id ?? "")));
      return h("div", { class: "kbs-field kbd-keyrow" },
        h("span", { class: "kbs-label", id: `${id}-label` }, field.label), button);
    }
    if (field.kind === "int") {
      const input = h("input", {
        type: "number", id, class: "kbs-int", min: String(field.min), max: String(field.max),
        step: String(field.step), value: String(draft[field.id] ?? 0),
        onchange: () => { draft = { ...draft, [field.id]: asU16(input.value) }; input.value = String(draft[field.id]); notice = null; render(); },
      });
      return h("div", { class: "kbs-field" }, h("label", { class: "kbs-label", for: id }, field.label), input,
        field.help ? h("span", { class: "kbs-hint" }, field.help) : null);
    }
    if (field.kind === "mods" || field.kind === "options") {
      const group = h("fieldset", { class: "kbs-bits kbd-bits" });
      group.append(h("legend", {}, field.label));
      const boxes = h("div", { class: "kbd-checks" });
      const bits = field.kind === "mods" ? MOD_BITS : field.options;
      for (const entry of bits) {
        const mask = field.kind === "mods" ? entry.bit : 1 << entry.bit;
        const box = h("input", {
          type: "checkbox", id: `${id}-${entry.bit}`, checked: ((draft[field.id] ?? 0) & mask) !== 0,
          onchange: () => { draft = { ...draft, [field.id]: toggleMask(draft[field.id] ?? 0, mask, box.checked) }; notice = null; render(); },
        });
        boxes.append(h("div", { class: "kbs-check" }, box,
          h("label", { for: `${id}-${entry.bit}`, title: entry.help || entry.name || "" }, entry.label ?? entry.name)));
      }
      group.append(boxes);
      if (field.help) group.append(h("p", { class: "kbs-hint" }, field.help));
      return group;
    }
    // layers: one checkbox per layer plus "all", because a bitmask typed by hand is how you clear the wrong layer
    const group = h("fieldset", { class: "kbs-bits kbd-bits" });
    group.append(h("legend", {}, field.label));
    const layerBoxes = h("div", { class: "kbd-checks" });
    group.append(layerBoxes);
    const mask = draft[field.id] ?? ALL_LAYERS;
    const setMask = (next) => { draft = { ...draft, [field.id]: asU16(next) }; notice = null; render(); };
    for (let layer = 0; layer < (field.count || 4); layer++) {
      const box = h("input", {
        type: "checkbox", id: `${id}-${layer}`, checked: (mask & (1 << layer)) !== 0,
        onchange: () => setMask(toggleBit(mask, layer, box.checked)),
      });
      layerBoxes.append(h("div", { class: "kbs-check" }, box, h("label", { for: `${id}-${layer}` }, `Layer ${layer}`)));
    }
    const all = h("input", {
      type: "checkbox", id: `${id}-all`, checked: (mask & ALL_LAYERS) === ALL_LAYERS,
      onchange: () => setMask(all.checked ? ALL_LAYERS : 0),
    });
    layerBoxes.append(h("div", { class: "kbs-check" }, all, h("label", { for: `${id}-all` }, "All layers")));
    group.append(h("p", { class: "kbs-hint" }, `mask ${mask}`));
    return group;
  }

  function render() {
    renderSlots();
    form.innerHTML = "";
    enabledRow.innerHTML = "";
    const enabled = entryEnabled(kind, draft);
    if (info.enabledBit != null) {
      const box = h("input", {
        type: "checkbox", id: `kbd-${kind}-enabled`, checked: !!enabled,
        onchange: () => { draft = setEntryEnabled(kind, draft, box.checked); notice = null; render(); },
      });
      enabledRow.append(h("label", { class: "kbd-enabledlabel" }, box,
        h("span", {}, `Entry in use (option bit ${info.enabledBit})`)));
    } else {
      enabledRow.append(h("p", { class: "kbs-hint" },
        `${info.label} entries have no enabled bit: an entry with a keycode is in use, an empty one is free.`));
    }
    for (const field of fields) form.append(fieldWidget(field));

    const now = dirty();
    const bytes = entryBytes(kind, draft);
    badge.dataset.mode = api.mode;
    badge.textContent = api.mode;
    root.querySelector(".kbs-count").textContent =
      `${info.bytes} bytes on the wire${bytes.ok ? "" : " (incomplete)"}`;
    saveBtn.disabled = busy || !now || !bytes.ok;
    saveBtn.textContent = busy ? "Saving\u2026" : now ? "Save entry" : "Saved";
    revertBtn.disabled = busy || !now;
    clearBtn.disabled = busy || !entryDefined(kind, draft);

    if (!bytes.ok) paint(bytes.reason, "err");
    else if (notice) paint(notice.text, notice.cls);
    else paint(now ? "Unsaved changes" : "", "");
  }

  function selectSlot(index) {
    if (index < 0 || index >= entries.length) return;
    current = index;
    draft = clone(entries[current]);
    notice = null;
    render();
  }

  async function load(force = false) {
    if (entries.length && !force) return;
    busy = true;
    try {
      const payload = await api.loadDynamic(kind);
      entries = (payload.entries || []).map((entry) => entryFromArray(kind, entry, { codeOf: ctx.codeOf }));
      if (!entries.length) entries = [emptyEntry(kind)];
      current = Math.min(current, entries.length - 1);
      draft = clone(entries[current]);
      notice = api.mode === "mock" ? { text: `Editing mock ${info.label.toLowerCase()}: ${api.lastError || `no /api/kb/dynamic?kind=${kind}`}`, cls: "" } : null;
    } catch (exc) {
      notice = { text: `Could not read ${info.label.toLowerCase()}: ${exc.message}`, cls: "err" };
      entries = [emptyEntry(kind)];
      draft = emptyEntry(kind);
    } finally {
      busy = false;
      render();
    }
  }

  async function save() {
    const entry = entryToArray(kind, draft);
    const bytes = entryBytes(kind, draft);
    if (!bytes.ok) { paint(bytes.reason, "err"); return false; }
    busy = true;
    slotState.set(current, { state: "pending" });
    notice = { text: `Writing ${info.slot} ${current}\u2026`, cls: "" };
    render();
    let result;
    try { result = await api.saveDynamic(kind, current, entry); } catch (exc) { result = { ok: false, error: exc.message }; }
    busy = false;
    if (result.error) {
      slotState.set(current, { state: "rejected", reason: result.error });
      notice = { text: `Save failed: ${result.error}`, cls: "err" };
      render();
      return false;
    }
    if (!result.ok) {
      const why = result.rejected?.[0]?.reason || "the keyboard did not keep this entry";
      slotState.set(current, { state: "rejected", reason: why });
      notice = { text: `Refused: ${why}`, cls: "err" };
      render();
      return false;
    }
    entries[current] = clone(draft);
    slotState.delete(current);
    notice = { text: `${info.slot} ${current} saved and read back`, cls: "ok" };
    render();
    return true;
  }

  return {
    element: root,
    load,
    reload: () => load(true),
    save,
    kind,
    get dirty() { return dirty(); },
    focus() { (slotList.querySelector(".on") || slotList).focus(); },
    selectSlot,
    // Palette verbs for the open slot.
    addEntry: () => { draft = setEntryEnabled(kind, emptyEntry(kind), true); notice = null; render(); return true; },
    clearEntry: () => { draft = emptyEntry(kind); notice = { text: "Cleared: Save writes an empty entry", cls: "" }; render(); return true; },
    reset() { draft = clone(entries[current]); notice = null; render(); return true; },
    get slot() { return current; },
    destroy() {},
  };
}
