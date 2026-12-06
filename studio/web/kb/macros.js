// Macros: 16 slots of ordered actions, Vial's macro codec in both directions, and a size meter against the
// buffer the firmware reports.
//
// This is the tab Vial does not have. Upstream's editor can only append to the end of a macro: it cannot
// delete one action (vial-gui issue #250), cannot copy one (#386), has no names (71 votes on its feedback
// board) and never says how much of the macro buffer is left before the write fails. All of that is host-side,
// so all of it works on stock Vial firmware.
//
// What is not host-side is the write ordering: the macro buffer is rewritten whole, every slot is terminated
// by 0x00, and the last byte of the buffer is a validity flag whose non-zero value makes the firmware replay
// nothing at all. That ordering belongs to the session (0x0F before the payload, 0 after), so this file only
// models the buffer and lets the meter say "does not fit" before anything is written.
//
// The model half is DOM-free on purpose: tests/kb_tabs.mjs drives it under plain node, and `mountMacros` is
// the only part that touches the document.

const SS_PREFIX = 1;   // 0x01: "the next byte is a macro action" (Vial protocol >= 2 only)
const SS_TAP = 1;
const SS_DOWN = 2;
const SS_UP = 3;
const SS_DELAY = 4;
const EXT_TAP = 5;     // the same three, for a keycode that needs two bytes
const EXT_DOWN = 6;
const EXT_UP = 7;

const KEY_KINDS = { tap: SS_TAP, down: SS_DOWN, up: SS_UP };
const EXT_KINDS = { tap: EXT_TAP, down: EXT_DOWN, up: EXT_UP };
const CODE_KINDS = { 1: "tap", 2: "down", 3: "up", 5: "tap", 6: "down", 7: "up" };

export const MACRO_KINDS = ["text", "tap", "down", "up", "delay"];
export const KIND_LABEL = { text: "Text", tap: "Tap", down: "Down", up: "Up", delay: "Delay" };

// When the codec changed (studio/vial/upstream/protocol/constants.py): >= 2 adds the 0x01 prefix and delays,
// >= 5 is what the firmware needs to replay a keycode that does not fit in one byte.
export const PROTOCOL_ADVANCED_MACROS = 2;
export const PROTOCOL_EXT_MACROS = 5;

// `(delay // 255) + 1` has to fit in a byte, so this is the longest delay the wire form can carry.
export const DELAY_MAX = 255 * 254;

// VIA's defaults, used only when the keyboard has not told us its own numbers yet.
export const DEFAULT_SLOTS = 16;
export const DEFAULT_CAPACITY = 2351;

const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: false });
const clone = (value) => structuredClone(value);
const isInt = (value) => Number.isInteger(value);

// ---------------------------------------------------------------------------------------------------------------
// actions. A keycode keeps both halves of its identity: `id` is what a `.vil` calls it (`KC_A`) and what the
// API accepts, `code` is the u16 on the wire. Carrying both is what makes the tag form lossless without this
// module needing the keycode catalogue.

export function keycode(value, codeOf = null) {
  if (value && typeof value === "object") {
    return { id: value.id ?? value.code, code: isInt(value.code) ? value.code : null };
  }
  if (isInt(value)) return { id: value, code: value };
  const code = typeof codeOf === "function" ? codeOf(value) : null;
  return { id: value, code: isInt(code) ? code : null };
}

export const textAction = (text) => ({ kind: "text", text: String(text ?? "") });
export const delayAction = (delay) => ({ kind: "delay", delay: Number(delay) });
export const keyAction = (kind, keys = [], codeOf = null) => ({
  kind: KEY_KINDS[kind] ? kind : "tap",
  keys: keys.map((key) => keycode(key, codeOf)),
});

// A macro action as the `.vil` tag array Vial writes: ["text", "hi"], ["tap", "KC_A", "KC_B"], ["delay", 100].
export function toTag(action) {
  if (!action || !MACRO_KINDS.includes(action.kind)) return null;
  if (action.kind === "text") return ["text", action.text];
  if (action.kind === "delay") return ["delay", action.delay];
  return [action.kind, ...(action.keys || []).map((key) => (key.id ?? key.code))];
}

export function fromTag(tag, { codeOf = null } = {}) {
  if (!Array.isArray(tag) || !MACRO_KINDS.includes(tag[0])) return null;
  if (tag[0] === "text") return textAction(tag[1]);
  if (tag[0] === "delay") {
    const delay = Number(tag[1]);
    return isInt(delay) && delay >= 0 ? delayAction(delay) : null;
  }
  const keys = tag.slice(1).map((value) => keycode(value, codeOf));
  return keys.length ? { kind: tag[0], keys } : null;
}

export const actionsToTags = (actions) => (actions || []).map(toTag).filter(Boolean);
export const tagsToActions = (tags, opts) => (tags || []).map((tag) => fromTag(tag, opts)).filter(Boolean);

// The wire form of one action, and the same arithmetic the size meter uses -- one function, so a meter that
// says "it fits" and an encode that overflows cannot disagree.
export function actionBytes(action, { protocol = 6 } = {}) {
  const fail = (reason) => ({ ok: false, reason, bytes: [], size: 0 });
  if (!action || !MACRO_KINDS.includes(action.kind)) return fail(`"${action?.kind}" is not a macro action`);

  if (action.kind === "delay") {
    if (protocol < PROTOCOL_ADVANCED_MACROS) return fail("delays need Vial protocol 2 or newer");
    const delay = action.delay;
    if (!isInt(delay) || delay < 0 || delay > DELAY_MAX) return fail(`a delay is 0..${DELAY_MAX} ms`);
    return { ok: true, bytes: [SS_PREFIX, SS_DELAY, (delay % 255) + 1, Math.floor(delay / 255) + 1], size: 4 };
  }

  if (action.kind === "text") {
    const text = String(action.text ?? "");
    if (!text.length) return fail("a text action needs at least one character");
    // A NUL would be read as the next slot's start: the buffer separates macros with it.
    if (text.includes("\u0000")) return fail("a macro cannot contain a NUL byte");
    const bytes = [...encoder.encode(text)];
    return { ok: true, bytes, size: bytes.length };
  }

  const keys = action.keys || [];
  if (!keys.length) return fail(`${KIND_LABEL[action.kind]} needs at least one keycode`);
  const bytes = [];
  for (const key of keys) {
    const code = typeof key === "object" ? key.code : key;
    if (!isInt(code) || code < 0 || code > 0xffff) {
      return fail(`${typeof key === "object" ? key.id : key} is not a keycode this keyboard reports`);
    }
    if (protocol < PROTOCOL_ADVANCED_MACROS) {
      // Vial protocol 1 has no action prefix at all, so one byte per keycode and nothing wider.
      if (code >= 256) return fail("2-byte keycodes need Vial protocol 2 or newer");
      bytes.push(KEY_KINDS[action.kind], code);
      continue;
    }
    bytes.push(SS_PREFIX);
    if (code < 256) {
      bytes.push(KEY_KINDS[action.kind], code);
    } else {
      // QMK's decode_keycode() clears the low byte for an exact 0xFF00 page keycode, so it is packed backwards.
      const packed = code % 256 === 0 ? (0xff00 | (code >> 8)) : code;
      bytes.push(EXT_KINDS[action.kind], packed & 0xff, (packed >> 8) & 0xff);
    }
  }
  return { ok: true, bytes, size: bytes.length };
}

export function encodeActions(actions, opts = {}) {
  const out = { ok: true, bytes: [], size: 0, problem: null, protocol: opts.protocol ?? 6 };
  for (const action of actions || []) {
    const part = actionBytes(action, opts);
    if (!part.ok) {
      out.ok = false;
      out.problem = part.reason;
      break;
    }
    out.bytes.push(...part.bytes);
    out.size += part.size;
  }
  return out;
}

// The inverse, ported from upstream's `macro_deserialize_v2`/`_v1`. Upstream decodes text one byte per
// `chr()`, which mangles anything above ASCII; we decode UTF-8 because UTF-8 is what both we and Vial *write*,
// and a round trip through our own encoder has to come back unchanged.
export function decodeMacro(data, { protocol = 6, codeOf = null, nameOf = null } = {}) {
  const bytes = [...(data || [])];
  const out = [];
  let text = [];
  let i = 0;
  const flushText = () => {
    if (!text.length) return;
    out.push(textAction(decoder.decode(new Uint8Array(text))));
    text = [];
  };
  const pushKey = (kind, code) => {
    const previous = out[out.length - 1];
    const key = keycode(code);
    // A tag carries the id when one is known, so a decoded macro can be written straight back as .vil JSON.
    if (typeof nameOf === "function") {
      const name = nameOf(code);
      if (name != null) key.id = name;
    }
    if (previous && previous.kind === kind) previous.keys.push(key);
    else out.push({ kind, keys: [key] });
  };

  while (i < bytes.length) {
    const byte = bytes[i];
    if (byte === 0) break; // the slot terminator; anything after it belongs to the next slot
    const prefixed = protocol >= PROTOCOL_ADVANCED_MACROS && byte === SS_PREFIX;
    if (prefixed && i + 1 < bytes.length) {
      flushText();
      const op = bytes[i + 1];
      if (op === SS_DELAY) {
        if (i + 4 > bytes.length) break;
        out.push(delayAction((bytes[i + 2] - 1) + (bytes[i + 3] - 1) * 255));
        i += 4;
        continue;
      }
      const kind = CODE_KINDS[op];
      if (!kind) {
        i += 2; // malformed: skip the pair, exactly as upstream does
        continue;
      }
      if (op >= EXT_TAP && op <= EXT_UP) {
        if (i + 4 > bytes.length) break;
        let code = bytes[i + 2] | (bytes[i + 3] << 8);
        if (code > 0xff00) code = (code & 0xff) << 8;
        pushKey(kind, code);
        i += 4;
      } else {
        if (i + 3 > bytes.length) break;
        pushKey(kind, bytes[i + 2]);
        i += 3;
      }
      continue;
    }
    if (!prefixed && CODE_KINDS[byte] && byte <= SS_UP) {
      flushText();
      if (i + 2 > bytes.length) break;
      pushKey(CODE_KINDS[byte], bytes[i + 1]);
      i += 2;
      continue;
    }
    text.push(byte);
    i += 1;
  }
  flushText();
  return out;
}

// ---------------------------------------------------------------------------------------------------------------
// the size meter. The buffer holds every slot at once (one write rewrites all of them), each non-empty slot
// costs its own 0x00 terminator, and the final byte is the validity flag, so an empty keyboard is 1 byte used.

export function slotUse(actions, opts = {}) {
  const encoded = encodeActions(actions, opts);
  const defined = (actions || []).length > 0;
  return {
    ok: encoded.ok,
    problem: encoded.problem,
    size: encoded.size,
    defined,
    bytes: encoded.size + (defined ? 1 : 0),
    actions: (actions || []).length,
  };
}

export function bufferUse(slots, { capacity = DEFAULT_CAPACITY, protocol = 6, codeOf = null } = {}) {
  const opts = { protocol, codeOf };
  const per = (slots || []).map((slot, index) => ({ index, ...slotUse(slot?.actions || [], opts) }));
  const used = per.reduce((sum, slot) => sum + slot.bytes, 0) + 1; // + the validity byte
  const invalid = per.filter((slot) => !slot.ok).map((slot) => ({ index: slot.index, reason: slot.problem }));
  return {
    used,
    capacity,
    free: capacity - used,
    fits: used <= capacity && invalid.length === 0,
    over: Math.max(0, used - capacity),
    invalid,
    slots: per,
    defined: per.filter((slot) => slot.defined).length,
  };
}

export const firstFreeSlot = (slots) => (slots || []).findIndex((slot) => !(slot?.actions || []).length);

// What the slot column shows: index, whether it is defined, how big it is and whether it is usable at all.
export function slotView(slots, { names = {}, capacity = DEFAULT_CAPACITY, protocol = 6, labelOf = null } = {}) {
  const use = bufferUse(slots, { capacity, protocol });
  return (slots || []).map((slot, index) => {
    const actions = slot?.actions || [];
    const row = use.slots[index];
    return {
      index,
      name: names[index] || "",
      label: names[index] || `Macro ${index}`,
      defined: actions.length > 0,
      actions: actions.length,
      size: row.size,
      ok: row.ok,
      problem: row.problem,
      summary: actions.length ? summarise(actions, { labelOf }) : "empty",
    };
  });
}

// A one-line preview for the slot list, built from the tags so it reads like Vial's own .vil representation.
export function summarise(actions = [], { limit = 3, labelOf = null } = {}) {
  const parts = [];
  const name = (key) => (labelOf && Number.isInteger(key?.code) ? labelOf(key.code) : (key?.id ?? key?.code));
  for (const action of actions.slice(0, limit)) {
    if (action.kind === "text") parts.push(JSON.stringify(action.text));
    else if (action.kind === "delay") parts.push(`${action.delay}ms`);
    else parts.push(`${KIND_LABEL[action.kind]} ${(action.keys || []).map(name).join("+")}`);
  }
  return parts.join(" \u00b7 ") + (actions.length > limit ? ` \u00b7 +${actions.length - limit} more` : "");
}

// ---------------------------------------------------------------------------------------------------------------
// edits. Every one is immutable and returns a new array, so the panel keeps an undo-able draft per slot with
// plain assignment and the tests can assert the before and the after.

export function addAction(actions, action, at = null) {
  const next = clone(actions || []);
  const index = at == null ? next.length : Math.max(0, Math.min(next.length, at));
  next.splice(index, 0, action);
  return next;
}

export function removeAction(actions, index) {
  const next = clone(actions || []);
  if (index < 0 || index >= next.length) return next;
  next.splice(index, 1);
  return next;
}

export function moveAction(actions, from, to) {
  const next = clone(actions || []);
  if (from < 0 || from >= next.length) return next;
  const target = Math.max(0, Math.min(next.length - 1, to));
  if (target === from) return next;
  const [moved] = next.splice(from, 1);
  next.splice(target, 0, moved);
  return next;
}

// vial-gui #386: copy one action without retyping it. Lands right after the original, which is where a copy
// is useful (Vial can only append at the end of the macro).
export function copyAction(actions, index) {
  const next = clone(actions || []);
  if (index < 0 || index >= next.length) return next;
  next.splice(index + 1, 0, clone(next[index]));
  return next;
}

export function replaceAction(actions, index, action) {
  const next = clone(actions || []);
  if (index < 0 || index >= next.length) return next;
  next[index] = action;
  return next;
}

// ---------------------------------------------------------------------------------------------------------------
// what the API hands us when GET /api/kb/macros does not exist yet. The shapes are the ones macros.js models and
// the ones the panel renders, so nothing downstream knows whether the data came from a keyboard.

const KC = (id, code) => ({ id, code });

export function mockMacros({ count = DEFAULT_SLOTS, capacity = DEFAULT_CAPACITY, protocol = 6 } = {}) {
  const slots = Array.from({ length: count }, () => ({ actions: [] }));
  slots[0] = { actions: [textAction("hello"), { kind: "tap", keys: [KC("KC_ENT", 0x28)] }] };
  slots[1] = { actions: [
    { kind: "down", keys: [KC("KC_LSFT", 0xe1)] },
    { kind: "tap", keys: [KC("KC_A", 0x04)] },
    { kind: "up", keys: [KC("KC_LSFT", 0xe1)] },
  ] };
  slots[2] = { actions: [
    { kind: "tap", keys: [KC("KC_A", 0x04)] },
    delayAction(120),
    { kind: "tap", keys: [KC("KC_B", 0x05)] },
  ] };
  return { count, capacity, protocol, slots };
}

// ---------------------------------------------------------------------------------------------------------------
// the panel

const NAMES_KEY = "kbMacroNames";

export function mountMacros(root, ctx) {
  const { dom, api, labelOf } = ctx;
  const h = dom.h;
  let data = null;             // the last payload from the API
  let slots = [];              // the draft (what Save would write)
  let names = dom.readLocal(NAMES_KEY, {});
  let current = 0;
  let cursor = 0;              // the selected action inside the current slot
  let pending = { kind: "text", text: "", delay: 100, keys: [] };
  let editing = null;          // index of the action the form is editing, or null when it is adding
  let busy = false;
  let feedback = null;         // {text, cls, slots?}

  root.classList.add("kbm");
  root.innerHTML = "";
  const slotList = h("div", { class: "kbm-slots", role: "listbox", "aria-label": "Macro slots", tabindex: "0" });
  const actList = h("ol", { class: "kbm-actions", role: "listbox", "aria-label": "Actions in this macro", tabindex: "0" });
  const nameInput = h("input", { type: "text", class: "kbm-name", "aria-label": "Macro name", maxlength: "32", placeholder: "Name this macro" });
  const addKind = h("select", { class: "kbm-kind", "aria-label": "Action type" },
    MACRO_KINDS.map((kind) => h("option", { value: kind }, KIND_LABEL[kind])));
  const addValue = h("div", { class: "kbm-value" });
  const addBtn = h("button", { type: "button", class: "kb-btn", onclick: () => doAdd() }, "Add action");
  const cancelEdit = h("button", { type: "button", class: "kb-btn", onclick: () => stopEditing() }, "Cancel");
  const meter = h("div", { class: "kbm-meter", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0" });
  const meterText = h("span", { class: "kbm-metertext" });
  const meterBar = h("span", { class: "kbm-meterbar", "aria-hidden": "true" });
  const problem = h("p", { class: "kbm-problem", role: "status" });
  const saveBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => save() }, "Save macros");
  const revertBtn = h("button", { type: "button", class: "kb-btn", onclick: () => { load(true); } }, "Revert");
  const toolbar = h("div", { class: "kbm-tools", role: "toolbar", "aria-label": "Action tools" });
  meter.append(meterBar, meterText);

  root.append(
    h("div", { class: "kbm-grid" },
      h("div", { class: "kbm-col" }, slotList),
      h("div", { class: "kbm-col kbm-edit" },
        h("div", { class: "kbm-head" }, h("label", { class: "kbm-namelabel" }, "Name", nameInput),
          h("span", { class: "kbm-count" })),
        actList,
        toolbar,
        h("div", { class: "kbm-add" }, addKind, addValue, addBtn, cancelEdit),
        meter,
        problem,
        h("div", { class: "kbm-foot" }, revertBtn, saveBtn))),
  );

  // ---- the add form: text, a delay, or a sequence of keycodes picked from the tray ---------------------------------
  function renderAddValue() {
    addValue.innerHTML = "";
    if (pending.kind === "text") {
      const input = h("input", {
        type: "text", class: "kbm-text", "aria-label": "Text to type", value: pending.text, placeholder: "Text to type",
        oninput: () => { pending.text = input.value; },
        onkeydown: (ev) => { if (ev.key === "Enter") { ev.preventDefault(); doAdd(); } },
      });
      addValue.append(input);
    } else if (pending.kind === "delay") {
      const input = h("input", {
        type: "number", class: "kbm-delay", min: "0", max: String(DELAY_MAX), step: "10",
        value: String(pending.delay), "aria-label": "Delay in milliseconds",
        oninput: () => { pending.delay = Number(input.value); },
        onkeydown: (ev) => { if (ev.key === "Enter") { ev.preventDefault(); doAdd(); } },
      });
      addValue.append(input, h("span", { class: "kbm-unit" }, "ms"));
    } else {
      const pick = h("button", {
        type: "button", class: "kb-btn", onclick: async () => {
          const hit = await ctx.pickKeycode();
          if (hit) { pending.keys.push(keycode(hit)); renderAddValue(); }
        },
      }, pending.keys.length ? "Add another key" : "Pick keycode");
      addValue.append(pick, h("span", { class: "kbm-keys" }, pending.keys.map((key) => key.id).join(", ") || "no keycode yet"));
      if (pending.keys.length) {
        addValue.append(h("button", { type: "button", class: "kb-btn", onclick: () => { pending.keys = []; renderAddValue(); } }, "Clear"));
      }
    }
  }

  addKind.addEventListener("change", () => {
    pending = { ...pending, kind: addKind.value };
    if (pending.kind === "text" || pending.kind === "delay") pending.keys = [];
    renderAddValue();
    // The kind picker is a <select>; the field it reveals is what you came for.
    addValue.querySelector("input")?.focus();
  });

  function doAdd() {
    const action = pendingAction();
    if (!action.ok) { notice(action.reason, "err"); return false; }
    const actions = slots[current].actions || [];
    if (editing != null) {
      // Edit in place: the action keeps its position, which is the whole point of editing one instead of
      // deleting it and adding another at the end.
      slots[current].actions = replaceAction(actions, editing, action.value);
      cursor = editing;
      stopEditing();
      return true;
    }
    const at = actions.length ? Math.min(actions.length, cursor + 1) : 0;
    slots[current].actions = addAction(actions, action.value, at);
    cursor = at;
    pending = { ...pending, text: "", keys: [] };
    feedback = null;
    render();
    return true;
  }

  // Load the selected action into the form. Enter on the action list does this, so a macro can be corrected
  // without a mouse and without rebuilding it.
  function beginEdit(index) {
    const action = slots[current]?.actions?.[index];
    if (!action) return false;
    editing = index;
    cursor = index;
    if (action.kind === "delay") pending = { kind: "delay", delay: action.delay, text: "", keys: [] };
    else if (action.kind === "text") pending = { kind: "text", text: action.text, delay: 100, keys: [] };
    else pending = { kind: action.kind, keys: action.keys.map((key) => keycode(key)), text: "", delay: 100 };
    addKind.value = pending.kind;
    feedback = null;
    render();
    return true;
  }

  function stopEditing() {
    editing = null;
    pending = { kind: pending.kind, text: "", delay: 100, keys: [] };
    render();
  }

  // The pending form as an action, validated by the same function the Save button trusts.
  function pendingAction() {
    let action;
    if (pending.kind === "text") action = textAction(pending.text);
    else if (pending.kind === "delay") action = delayAction(pending.delay);
    else action = { kind: pending.kind, keys: pending.keys.map((key) => keycode(key)) };
    const checked = actionBytes(action, { protocol: protocolNow() });
    return checked.ok ? { ok: true, value: action } : { ok: false, reason: checked.reason };
  }

  const protocolNow = () => data?.protocol ?? ctx.protocol ?? 6;
  const capacityNow = () => data?.capacity ?? DEFAULT_CAPACITY;

  // ---- rendering ---------------------------------------------------------------------------------------------------
  const use = () => bufferUse(slots, { capacity: capacityNow(), protocol: protocolNow() });

  // `paint` only draws the line; `notice` also remembers it, so a fresh result survives the next render and a
  // derived message ("unsaved changes") does not.
  function paint(text, cls = "") {
    problem.textContent = text || "";
    problem.className = `kbm-problem ${cls}`;
  }
  function notice(text, cls = "") {
    feedback = text ? { text, cls } : null;
    paint(text, cls);
  }

  function renderSlots() {
    slotList.innerHTML = "";
    const view = slotView(slots, { names, capacity: capacityNow(), protocol: protocolNow(), labelOf });
    for (const slot of view) {
      const option = h("button", {
        type: "button", role: "option", class: `kbm-slot${slot.index === current ? " on" : ""}`,
        "aria-selected": slot.index === current ? "true" : "false", "data-index": slot.index,
        "aria-label": `${slot.label}, ${slot.defined ? `${slot.actions} actions, ${slot.size} bytes` : "empty"}`,
        onclick: () => selectSlot(slot.index),
      },
        h("span", { class: "kbm-slotbody" },
          h("span", { class: "kbm-slotname" }, slot.label),
          h("span", { class: `kbm-slotstate${slot.ok ? "" : " bad"}` }, slot.ok ? (slot.defined ? `${slot.size} B` : "empty") : "invalid"),
          h("span", { class: "kbm-slotsum" }, slot.summary)));
      if (!slot.ok) option.title = slot.problem;
      slotList.append(option);
    }
  }

  function renderActions() {
    const actions = slots[current]?.actions || [];
    if (cursor >= actions.length) cursor = Math.max(0, actions.length - 1);
    actList.innerHTML = "";
    actList.setAttribute("aria-label", `Actions in ${names[current] || `macro ${current}`}`);
    if (!actions.length) {
      actList.append(h("li", { class: "kbm-empty", role: "presentation" }, "No actions yet: add a text, a key or a delay"));
    }
    actions.forEach((action, index) => {
      const checked = actionBytes(action, { protocol: protocolNow() });
      const label = describe(action);
      actList.append(h("li", {
        role: "option", class: `kbm-act${index === cursor ? " on" : ""}${checked.ok ? "" : " bad"}`,
        "aria-selected": index === cursor ? "true" : "false", "data-index": index,
        "aria-label": `${index + 1}. ${label}${checked.ok ? "" : `, ${checked.reason}`}`,
        tabindex: index === cursor ? "0" : "-1",
        onclick: () => { cursor = index; renderActions(); },
        ondblclick: () => beginEdit(index),
      },
        h("span", { class: "kbm-actkind" }, KIND_LABEL[action.kind]),
        h("span", { class: "kbm-actvalue" }, label),
        h("span", { class: "kbm-actsize" }, checked.ok ? `${checked.size} B` : "!")));
    });

    toolbar.innerHTML = "";
    const moves = [
      ["Move up", "\u2191", () => shift(-1), cursor <= 0],
      ["Move down", "\u2193", () => shift(1), cursor >= actions.length - 1],
      ["Copy action", "Copy", () => copyCurrent(), actions.length === 0],
      ["Delete action", "Delete", () => removeCurrent(), actions.length === 0],
    ];
    for (const [name, text, run, disabled] of moves) {
      toolbar.append(h("button", {
        type: "button", class: "kb-btn", "aria-label": name, title: name, disabled, onclick: run,
      }, text));
    }
    addBtn.textContent = editing == null ? "Add action" : `Update action ${editing + 1}`;
    cancelEdit.hidden = editing == null;
    nameInput.value = names[current] || "";
    root.querySelector(".kbm-count").textContent =
      `${actions.length} action${actions.length === 1 ? "" : "s"} in slot ${current} of ${slots.length}`;
  }

  function renderMeter() {
    const usage = use();
    const percent = usage.capacity ? Math.min(100, Math.round((usage.used / usage.capacity) * 100)) : 0;
    meter.setAttribute("aria-valuenow", String(percent));
    meter.setAttribute("aria-valuetext", `${usage.used} of ${usage.capacity} bytes used`);
    meterBar.style.width = `${percent}%`;
    meterText.textContent = `${usage.used} / ${usage.capacity} bytes (${percent}%), ${usage.free >= 0 ? `${usage.free} free` : `${usage.over} over`}`;
    meter.dataset.state = usage.fits ? (percent > 90 ? "warn" : "ok") : "over";

    const dirty = isDirty();
    saveBtn.disabled = busy || !usage.fits || !dirty;
    saveBtn.textContent = busy ? "Saving\u2026" : dirty ? "Save macros" : "Saved";
    revertBtn.disabled = busy || !dirty;

    // One line, most urgent first: a broken slot, an overflow, a fresh result, then "unsaved work".
    const over = usage.invalid.length
      ? `slot ${usage.invalid[0].index}: ${usage.invalid[0].reason}`
      : usage.over > 0 ? `${usage.over} bytes over the macro buffer` : "";
    if (over) paint(over, "err");
    else if (feedback) paint(feedback.text, feedback.cls);
    else paint(dirty ? "Unsaved changes" : "", "");
  }

  function render() {
    renderSlots();
    renderActions();
    renderMeter();
    renderAddValue();
  }

  const isDirty = () => JSON.stringify(slots) !== JSON.stringify(data?.slots || []);

  function describe(action) {
    if (action.kind === "text") return JSON.stringify(action.text);
    if (action.kind === "delay") return `${action.delay} ms`;
    return (action.keys || []).map((key) => (key.code != null ? labelOf(key.code) : String(key.id))).join(" + ");
  }

  function selectSlot(index) {
    if (index < 0 || index >= slots.length) return;
    current = index;
    cursor = 0;
    editing = null;
    pending = { kind: pending.kind, text: "", delay: 100, keys: [] };
    render();
    nameInput.focus();
  }

  function shift(delta) {
    const actions = slots[current].actions;
    if (cursor < 0) return false;
    const to = cursor + delta;
    if (to < 0 || to >= actions.length) return false;
    slots[current].actions = moveAction(actions, cursor, to);
    cursor = to;
    feedback = null;
    render();
    return true;
  }
  function copyCurrent() {
    if (!slots[current].actions.length) return false;
    slots[current].actions = copyAction(slots[current].actions, cursor);
    cursor += 1;
    feedback = { text: `Copied action ${cursor + 1}`, cls: "ok" };
    render();
    return true;
  }
  function removeCurrent() {
    if (!slots[current].actions.length) return false;
    slots[current].actions = removeAction(slots[current].actions, cursor);
    cursor = Math.max(0, cursor - 1);
    feedback = null;
    render();
    return true;
  }

  nameInput.addEventListener("input", () => {
    const text = nameInput.value.trim().slice(0, 32);
    if (text) names[current] = text; else delete names[current];
    dom.writeLocal(NAMES_KEY, names);
    renderSlots();
  });

  // Keyboard-first: the action list is a listbox with reorder, copy and delete on the keys a list would use.
  actList.addEventListener("keydown", (ev) => {
    const actions = slots[current]?.actions || [];
    const plain = !ev.ctrlKey && !ev.metaKey && !ev.altKey;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (ev.altKey) { shift(ev.key === "ArrowDown" ? 1 : -1); return; }
      if (!actions.length) return;
      cursor = Math.max(0, Math.min(actions.length - 1, cursor + (ev.key === "ArrowDown" ? 1 : -1)));
      renderActions();
      actList.querySelector(`[data-index="${cursor}"]`)?.focus();
      return;
    }
    if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); removeCurrent(); return; }
    if ((ev.ctrlKey || ev.metaKey) && (ev.key === "d" || ev.key === "D")) { ev.preventDefault(); copyCurrent(); return; }
    if (ev.key === "Home") { ev.preventDefault(); cursor = 0; renderActions(); actList.querySelector('[data-index="0"]')?.focus(); return; }
    if (ev.key === "End") {
      ev.preventDefault(); cursor = Math.max(0, actions.length - 1); renderActions();
      actList.querySelector(`[data-index="${cursor}"]`)?.focus();
      return;
    }
    if (plain && ev.key === "Enter") { ev.preventDefault(); beginEdit(cursor); return; }
    if (ev.altKey && ev.key === "Enter") { ev.preventDefault(); doAdd(); }
  });
  slotList.addEventListener("keydown", (ev) => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    ev.preventDefault();
    selectSlot(Math.max(0, Math.min(slots.length - 1, current + (ev.key === "ArrowDown" ? 1 : -1))));
    slotList.querySelector(`[data-index="${current}"]`)?.focus();
  });

  // ---- data --------------------------------------------------------------------------------------------------------
  async function load(force = false) {
    if (data && !force) return;
    busy = true;
    saveBtn.textContent = "Loading\u2026";
    try {
      data = await api.loadMacros();
      slots = clone(data.slots || []);
      current = Math.min(current, Math.max(0, slots.length - 1));
      cursor = 0;
      notice(api.mode === "mock" ? `Editing mock macros: ${api.lastError || "no /api/kb/macros"}` : "");
    } catch (exc) {
      notice(`Could not read the macros: ${exc.message}`, "err");
      data = data || mockMacros();
      slots = clone(data.slots || []);
    } finally {
      busy = false;
      render();
    }
  }

  async function save() {
    const usage = use();
    if (!usage.fits) { notice(`${usage.over} bytes over the macro buffer: remove or shorten an action`, "err"); return false; }
    busy = true;
    notice("Saving the macro buffer\u2026");
    renderMeter();
    let result;
    try {
      result = await api.saveMacros({ slots, protocol: protocolNow() });
    } catch (exc) {
      result = { ok: false, error: exc.message };
    }
    busy = false;
    if (result.error) { notice(`Save failed: ${result.error}`, "err"); renderMeter(); return false; }
    if (!result.ok) {
      const why = result.rejected?.[0]?.reason || "the keyboard refused the macro buffer";
      notice(`Refused: ${why}`, "err");
      renderMeter();
      return false;
    }
    data = { ...(data || {}), slots: clone(slots) };
    notice("Macros saved: the buffer was rewritten whole", "ok");
    render();
    return true;
  }

  return {
    element: root,
    load,
    save,
    reload: () => load(true),
    get dirty() { return isDirty(); },
    focus() { (slotList.querySelector(".on") || slotList).focus(); },
    // palette verbs (see shortcuts.js): they act on the selected action of the selected slot
    addAction(action) {
      if (!action) return doAdd();
      slots[current].actions = addAction(slots[current].actions, action);
      render();
      return true;
    },
    deleteAction: () => removeCurrent(),
    copyAction: () => copyCurrent(),
    moveActionUp: () => shift(-1),
    moveActionDown: () => shift(1),
    // A reset that is useful without a keyboard: throw the draft away and re-read the buffer.
    reset() { load(true); return true; },
    selectSlot,
    get slot() { return current; },
    destroy() {},
  };
}
