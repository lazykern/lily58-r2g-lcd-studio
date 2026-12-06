// Layout options are the half of a physical layout the keycap grid cannot show: one matrix cell can be
// drawn as an ANSI 2u backspace or as two 1u keys, a knob can only exist while its option is on, and a
// case option moves whole groups of keys. Vial puts that on a separate page; here it is a panel beside
// the grid, and the grid keeps its own rendering. This module therefore exports the two things the
// grid needs and does not rewrite it: the packing rule, and "where does this key move".
//
// The packing rule is VIA's `0x03` bitfield: each option takes `(choices - 1).bit_length()` bits (one
// for a boolean), the *first* option of vial.json lands in the highest bits, and packing therefore
// shifts right-to-left. `studio/vial/definition.py::pack_options/unpack_options` is the authority; this
// is the same rule in the browser, and it is what turns a `layout_options` integer into checkboxes.
//
// Shifts are Vial's own trick (`definition.py::_shifts`): every layout option is drawn in the space of
// its choice 0, and a variant is drawn at its own rectangle plus the shift of the choice it belongs to,
// so changing a case option does not slide the whole board. `previewRect` is that sum.
//
// A toggle writes immediately - there is no draft and no Save button, because the keyboard only
// re-places keys once it has the new bitfield - so the panel shows a per-option pending state and
// never reports success before the API answers. The answer carries the value the firmware read back,
// and that value wins over the click.

import { h } from "./dom.js";

const bitLength = (value) => (value <= 0 ? 0 : 32 - Math.clz32(value));
const num = (value, fallback = 0) => (Number.isFinite(Number(value)) ? Number(value) : fallback);
const collect = (collection, key) => {
  if (!collection) return false;
  if (typeof collection.has === "function") return collection.has(key);
  if (Array.isArray(collection)) return collection.includes(key);
  return false;
};
const lookup = (collection, key) => {
  if (!collection) return null;
  if (typeof collection.get === "function") return collection.get(key) ?? null;
  return collection[key] ?? null;
};
const shiftText = (dx, dy) => {
  const axes = [];
  if (dx) axes.push(`${Math.abs(dx)} ${dx > 0 ? "right" : "left"}`);
  if (dy) axes.push(`${Math.abs(dy)} ${dy > 0 ? "down" : "up"}`);
  return axes.join(" and ");
};

// One descriptor, with the defaults a mock or an older payload may be missing. `bits` is copied from
// the definition whenever it is there - it is the firmware's own width - and derived from the choice
// list only as a fallback, with `(choices - 1).bit_length()` as definition.py computes it.
export function normalizeOption(option, index = 0) {
  const type = option?.type === "select" || Array.isArray(option?.choices) ? "select" : "bool";
  const choices = type === "select" && Array.isArray(option.choices) ? option.choices.map((choice) => String(choice)) : null;
  const declared = Number.isInteger(option?.bits) && option.bits >= 0 ? option.bits : null;
  const bits = declared ?? (type === "bool" ? 1 : choices.length < 2 ? 0 : bitLength(choices.length - 1));
  const shifts = Array.isArray(option?.shifts)
    ? option.shifts.map((shift) => (Array.isArray(shift) ? [num(shift[0]), num(shift[1])] : [0, 0]))
    : [];
  return {
    index: Number.isInteger(option?.index) ? option.index : index,
    type,
    title: option?.title ? String(option.title) : `Layout option ${index + 1}`,
    choices,
    count: type === "select" ? Math.max(1, choices.length) : 2,
    bits,
    shifts,
  };
}

const normalizeAll = (options) => (Array.isArray(options) ? options.map((option, index) => normalizeOption(option, index)) : []);

// What the panel needs from a state snapshot, tolerating a definition that serves no options at all.
export function layoutOptionState(state) {
  const options = normalizeAll(state?.geometry?.options || []);
  const packed = Number.isInteger(state?.layout_options) ? state.layout_options >>> 0 : 0;
  return { options, packed };
}

// choices -> the u32 at `0x03`. MSB-first: the first option occupies the highest bits, so the last one
// ends up in bit 0 (which is why unpacking walks the list backwards).
export function packOptions(values, options) {
  const list = normalizeAll(options);
  const given = Array.isArray(values) ? values : [];
  if (given.length !== list.length) throw new Error(`${given.length} values for ${list.length} layout options`);
  let packed = 0;
  for (let position = 0; position < list.length; position++) {
    const option = list[position];
    let value = given[position];
    if (typeof value === "boolean") value = value ? 1 : 0;
    if (!Number.isInteger(value)) throw new Error(`layout option choice ${JSON.stringify(given[position])} is not an integer`);
    const limit = option.bits >= 32 ? Infinity : 1 << option.bits;
    if (value < 0 || value >= limit) throw new Error(`layout option choice ${value} does not fit in ${option.bits} bits`);
    packed = ((packed << option.bits) | value) >>> 0;
  }
  return packed >>> 0;
}

// The u32 at `0x03` -> one choice per option, right to left. Bits above the last option are ignored, as
// the firmware may leave junk there.
export function unpackOptions(value, options) {
  const list = normalizeAll(options);
  if (!Number.isInteger(value) || value < 0) throw new Error(`layout options ${String(value)} is not an unsigned integer`);
  const choices = new Array(list.length).fill(0);
  let rest = value >>> 0;
  for (let position = list.length - 1; position >= 0; position--) {
    const bits = list[position].bits;
    const mask = bits >= 32 ? 0xffffffff : (1 << bits) - 1;
    choices[position] = rest & mask;
    rest = bits >= 32 ? 0 : rest >>> bits;
  }
  return choices;
}

export function clampChoice(option, value) {
  const descriptor = normalizeOption(option, option?.index ?? 0);
  const whole = typeof value === "boolean" ? (value ? 1 : 0) : Math.trunc(num(value, 0));
  return Math.max(0, Math.min(descriptor.count - 1, whole));
}

export function withChoice(choices, option, value) {
  const descriptor = normalizeOption(option, option?.index ?? 0);
  const next = Array.isArray(choices) ? choices.slice() : [];
  while (next.length <= descriptor.index) next.push(0);
  next[descriptor.index] = clampChoice(descriptor, value);
  return next;
}

export function choiceText(option, value) {
  const descriptor = normalizeOption(option, option?.index ?? 0);
  if (descriptor.type === "bool") return value ? "on" : "off";
  return descriptor.choices?.[value] ?? `choice ${value}`;
}

// The panel's rows, in packing order. `value` comes from the packed integer, which is the only thing
// the keyboard actually holds.
export function optionModel({ options = [], packed = 0, pending = null, errors = null, busy = false } = {}) {
  const list = normalizeAll(options);
  const choices = list.length ? unpackOptions(packed, list) : [];
  return list.map((option, position) => {
    const value = choices[position] ?? 0;
    const error = lookup(errors, option.index);
    const waiting = collect(pending, option.index);
    return {
      ...option,
      position,
      value,
      valueText: choiceText(option, value),
      pending: waiting,
      error: error || null,
      status: error ? "error" : waiting ? "pending" : "idle",
      disabled: busy || waiting,
    };
  });
}

// Where one key is drawn under a set of choices: its variant plus that variant's option shift. A key
// whose only variants belong to choices that are not current is not drawn at all - the split-backspace
// cell that becomes two 1u keys is exactly this case - so `drawn` says so instead of leaving a key at a
// rectangle that belongs to another option.
export function previewRect(key, choices = [], options = []) {
  const list = normalizeAll(options);
  const variants = Array.isArray(key?.variants) && key.variants.length ? key.variants : [key || {}];
  let chosen = null;
  let always = null;
  for (const variant of variants) {
    const layout = Array.isArray(variant?.layout) ? variant.layout : null;
    if (!layout) { if (!always) always = variant; continue; }
    if (chosen) continue;
    if ((choices?.[layout[0]] ?? 0) === layout[1]) chosen = variant;
  }
  const pick = chosen || always || variants[0] || {};
  const layout = Array.isArray(pick.layout) ? pick.layout : null;
  const drawn = !!chosen || !!always;
  let dx = 0;
  let dy = 0;
  // A variant that is not drawn under these choices has no position to shift: `drawn` is the answer,
  // and the rectangle is only there so a caller can still measure something.
  if (layout && drawn) {
    const option = list.find((entry) => entry.index === layout[0]);
    const shift = option?.shifts?.[layout[1]];
    if (Array.isArray(shift)) { dx = num(shift[0]); dy = num(shift[1]); }
  }
  return {
    x: num(pick.x) + dx,
    y: num(pick.y) + dy,
    dx,
    dy,
    w: num(pick.w, 1),
    h: num(pick.h, 1),
    x2: num(pick.x2),
    y2: num(pick.y2),
    w2: num(pick.w2, num(pick.w, 1)),
    h2: num(pick.h2, num(pick.h, 1)),
    rot: num(pick.rot),
    rx: num(pick.rx),
    ry: num(pick.ry),
    layout,
    drawn,
    decal: !!pick.decal,
    moved: dx !== 0 || dy !== 0,
  };
}

// The whole board's movement for a set of choices: what the preview lists, without touching the grid.
export function layoutPreview(geometry, choices = [], options = null) {
  const list = normalizeAll(options || geometry?.options || []);
  const moved = [];
  const hidden = [];
  for (const key of geometry?.keys || []) {
    const where = key?.encoder != null
      ? { encoder: key.index, direction: Number.isInteger(key.direction) ? key.direction : 0 }
      : { row: key?.row ?? null, col: key?.col ?? null };
    const rect = previewRect(key, choices, list);
    if (!rect.drawn && !rect.decal) { hidden.push({ ...where, from: [num(key.x), num(key.y)] }); continue; }
    if (rect.moved) moved.push({ ...where, dx: rect.dx, dy: rect.dy, from: [num(key.x), num(key.y)], to: [rect.x, rect.y] });
  }
  return { moved, hidden };
}

// ---------------------------------------------------------------------------------------------------------------
// the controller: the state machine the panel draws, and the only place a write happens

// `api` needs one method: setOptions({choices, value}) -> the session's answer ({ok, applied, value,
// rejected, error}), where `value` is the bitfield the firmware read back. One write at a time: the
// bitfield is a single cell on the wire, so a second answer would describe a state the first one already
// replaced.
export function createOptionsController({ api = null, state = null, options = null, packed = null, onChange = null } = {}) {
  let snapshot = state;
  let list = normalizeAll(options || state?.geometry?.options || []);
  let current = Number.isInteger(packed) ? packed >>> 0 : Number.isInteger(state?.layout_options) ? state.layout_options >>> 0 : 0;
  const pending = new Set();
  const errors = new Map();
  const notices = new Map();
  let busy = false;

  const emit = (reason, detail = null) => {
    if (typeof onChange === "function") onChange({ reason, detail, value: current, choices: unpackOptions(current, list) });
  };

  async function choose(index, value) {
    const option = list.find((entry) => entry.index === index);
    if (!option) return { ok: false, value: current, choices: unpackOptions(current, list), error: `there is no layout option ${index}` };
    const before = unpackOptions(current, list);
    const wantedChoices = withChoice(before, option, value);
    if (wantedChoices[index] === before[index]) {
      return { ok: true, value: current, choices: before, unchanged: true, error: null };
    }
    if (busy) {
      return { ok: false, value: current, choices: before, error: "the keyboard is still answering the last change" };
    }
    let wanted;
    try {
      wanted = packOptions(wantedChoices, list);
    } catch (exc) {
      return { ok: false, value: current, choices: before, error: exc.message };
    }

    busy = true;
    pending.add(index);
    errors.delete(index);
    notices.delete(index);
    emit("pending", index);

    let result;
    try {
      result = await api.setOptions({ choices: wantedChoices, value: wanted });
    } catch (exc) {
      result = { ok: false, error: exc?.message || String(exc) };
    }

    pending.delete(index);
    busy = false;
    // When the firmware reported a value it is the truth, even when it disagrees with what we asked for.
    if (Number.isInteger(result?.value)) current = result.value >>> 0;
    else if (result?.ok && !result?.error) current = wanted;

    if (result?.error) {
      errors.set(index, result.error);
      notices.set(index, { kind: "err", text: `Not written: ${result.error}` });
    } else if (!result || result.ok === false) {
      const why = Array.isArray(result?.rejected) && result.rejected[0]?.reason
        ? result.rejected[0].reason
        : "the keyboard refused the change";
      errors.set(index, why);
      notices.set(index, { kind: "err", text: why });
    } else if (current !== wanted) {
      const text = `the keyboard kept a different value (0x${current.toString(16).padStart(8, "0")})`;
      errors.set(index, text);
      notices.set(index, { kind: "err", text });
    } else {
      notices.set(index, { kind: "ok", text: "written" });
    }

    emit("answer", index);
    return {
      ok: !errors.has(index) && !!result && result.ok !== false && !result.error,
      value: current,
      choices: unpackOptions(current, list),
      applied: Number.isInteger(result?.applied) ? result.applied : 0,
      error: errors.get(index) || null,
      notice: notices.get(index) || null,
      detail: result?.detail ?? null,
      unchanged: false,
    };
  }

  const controller = {
    get options() { return list.map((option) => ({ ...option })); },
    get choices() { return unpackOptions(current, list); },
    get value() { return current; },
    get packed() { return current; },
    get busy() { return busy; },
    get pending() { return new Set(pending); },
    get errors() { return new Map(errors); },
    get notices() { return new Map(notices); },
    get state() { return snapshot; },
    notice: (index) => notices.get(index) || null,
    error: (index) => errors.get(index) || null,
    model: () => optionModel({ options: list, packed: current, pending, errors, busy }),
    choose,
    // Adopt a fresh snapshot: the packed integer is whatever the keyboard now holds.
    sync(next = null) {
      if (next) snapshot = next;
      const source = next || snapshot;
      if (source?.geometry?.options) list = normalizeAll(source.geometry.options);
      current = Number.isInteger(source?.layout_options) ? source.layout_options >>> 0 : current;
      pending.clear();
      errors.clear();
      notices.clear();
      busy = false;
      emit("sync");
    },
  };
  return controller;
}

// ---------------------------------------------------------------------------------------------------------------
// the client: `POST /api/kb/options {options: [choice, ...]}` -> {ok, applied, value, rejected}

export function createOptionsApi({ base = "", fetchImpl = null, header = "1", live = true, packed = 0 } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  let mockValue = Number.isInteger(packed) ? packed >>> 0 : 0;
  const api = {
    mode: live && doFetch ? "live" : "mock",
    lastError: null,
    get value() { return mockValue; },
    // The choices go on the wire and the session packs them with definition.py's own rule, so the two
    // implementations are checked against each other every time this runs: the answer's `value` is
    // unpacked for display, and a disagreement shows up as a mismatch in the panel.
    async setOptions({ choices = null, value = null } = {}) {
      if (api.mode !== "live") {
        mockValue = Number.isInteger(value) ? value >>> 0 : mockValue;
        return { ok: true, applied: 1, skipped: 0, rejected: [], value: mockValue, mock: true };
      }
      try {
        const reply = await doFetch(`${base}/api/kb/options`, {
          method: "POST",
          headers: { "X-Studio": header, Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify({ options: choices }),
        });
        const payload = await reply.json().catch(() => null);
        if (payload && payload.error) return { ok: false, applied: 0, rejected: payload.rejected || [], error: payload.error, detail: payload.detail ?? null };
        if (!reply.ok || !payload) throw new Error(`POST /api/kb/options -> ${reply.status}`);
        return payload;
      } catch (exc) {
        api.lastError = exc.message;
        return { ok: false, applied: 0, rejected: [], error: exc.message };
      }
    },
  };
  return api;
}

export function resolveOptionsApi(api = null) {
  if (api && typeof api.setOptions === "function") return api;
  return createOptionsApi({
    live: api?.mode === "live",
    base: typeof api?.base === "string" ? api.base : "",
    fetchImpl: typeof api?.fetchImpl === "function" ? api.fetchImpl : null,
    header: typeof api?.header === "string" ? api.header : "1",
    packed: Number.isInteger(api?.state?.layout_options) ? api.state.layout_options : 0,
  });
}

// ---------------------------------------------------------------------------------------------------------------
// panel

const STATE_MARK = { idle: "", pending: "\u2026", error: "!" };
const round = (value) => Number(Number(value).toFixed(4));

export function mountOptions({ root, api = null, store = null, state = null, on = {} } = {}) {
  if (!root) throw new Error("mountOptions needs a root element");
  const say = typeof on.status === "function" ? on.status : () => {};
  const pane = api;
  const writer = resolveOptionsApi(api);
  let snapshot = state || store?.state || null;
  // Both events redraw the rows, not just the status line: the pending frame and the answer are the
  // two where the panel must not look like the keyboard already agreed.
  const controller = createOptionsController({ api: writer, state: snapshot, onChange: () => render() });

  root.classList.add("kbop");
  root.innerHTML = "";
  const head = h("div", { class: "kbop-head" });
  const packedEl = h("span", { class: "kbop-packed" });
  const statusEl = h("p", { class: "kbop-status", role: "status", "aria-live": "polite" });
  const note = h("p", { class: "kbop-note" },
    "Each change is written to the keyboard as soon as you make it, and the keyboard may re-enumerate "
    + "its keys: positions and encoders can change while the answer is in flight.");
  const body = h("div", { class: "kbop-rows" });
  const preview = h("div", { class: "kbop-preview" });
  head.append(packedEl);
  root.append(head, note, statusEl, body, preview);

  function paintStatus(text = null, cls = "") {
    if (text != null) { statusEl.textContent = text; statusEl.className = `kbop-status ${cls}`; return; }
    const model = controller.model();
    const waiting = model.filter((option) => option.pending).length;
    const broken = model.filter((option) => option.error).length;
    statusEl.textContent = waiting ? `Writing ${waiting} option${waiting === 1 ? "" : "s"}\u2026`
      : broken ? `${broken} option${broken === 1 ? "" : "s"} not written`
        : "";
    statusEl.className = `kbop-status ${broken ? "err" : ""}`;
  }

  function rowEl(option) {
    const row = h("div", { class: "kbop-row", "data-index": String(option.index), "data-state": option.status });
    const id = `kbop-${option.index}`;
    if (option.type === "bool") {
      const box = h("input", {
        type: "checkbox", id, class: "kbop-check", checked: option.value === 1, disabled: option.disabled,
        onchange: () => choose(option, box.checked ? 1 : 0),
      });
      row.append(box, h("label", { class: "kbop-label", for: id }, option.title));
    } else {
      const select = h("select", {
        id, class: "kbop-select", disabled: option.disabled,
        onchange: () => choose(option, Number(select.value)),
      });
      (option.choices || []).forEach((text, value) => {
        select.append(h("option", { value: String(value), selected: value === option.value }, text));
      });
      row.append(h("label", { class: "kbop-label", for: id }, option.title), select);
    }
    row.append(h("span", { class: "kbop-value" }, option.type === "bool" ? "" : option.valueText));
    row.append(h("span", { class: "kbop-mark", "aria-hidden": "true" }, STATE_MARK[option.status] || ""));
    if (option.status === "pending") row.append(h("span", { class: "kbop-state" }, "writing\u2026"));
    if (option.error) row.append(h("span", { class: "kbop-error" }, option.error));
    return row;
  }

  function where(key) {
    if (Number.isInteger(key.encoder)) {
      const direction = key.direction === 1 ? "counter-clockwise" : "clockwise";
      return `Knob ${key.encoder + 1} ${direction}`;
    }
    return `Row ${(key.row ?? 0) + 1}, column ${(key.col ?? 0) + 1}`;
  }

  function renderPreview(model) {
    preview.innerHTML = "";
    const geometry = snapshot?.geometry || { keys: [] };
    const choices = model.map((option) => option.value);
    const { moved, hidden } = layoutPreview(geometry, choices, model);
    preview.append(h("h4", { class: "kbop-sub" }, "Where keys move"));
    if (!moved.length && !hidden.length) {
      preview.append(h("p", { class: "kbop-hint" }, "No key changes position at these choices."));
      return;
    }
    const list = h("ul", { class: "kbop-moves" });
    for (const key of moved) {
      list.append(h("li", {}, `${where(key)} moves ${shiftText(key.dx, key.dy)}`));
    }
    for (const key of hidden) {
      list.append(h("li", { class: "kbop-hidden" }, `${where(key)} is not drawn at these choices`));
    }
    preview.append(list);
  }

  function render() {
    const model = controller.model();
    packedEl.textContent = `0x${controller.packed.toString(16).padStart(8, "0")}`;
    body.innerHTML = "";
    if (!model.length) {
      body.append(h("p", { class: "kbop-empty" }, "This keyboard's vial.json defines no layout options."));
      preview.innerHTML = "";
      paintStatus();
      return;
    }
    for (const option of model) body.append(rowEl(option));
    renderPreview(model);
    paintStatus();
    return model;
  }

  async function choose(option, value) {
    const result = await controller.choose(option.index, value);
    render();
    const text = result.unchanged
      ? `${option.title} is already ${choiceText(option, result.choices[option.index])}`
      : result.ok
        ? `${option.title}: ${choiceText(option, result.choices[option.index])}`
        : `${option.title}: ${result.error || "not written"}`;
    say(text, result.ok ? "ok" : "err");
    if (!result.unchanged && typeof on.changed === "function") {
      on.changed({ value: result.value, choices: result.choices, applied: result.applied || 0, ok: result.ok });
    }
    return result;
  }

  render();
  return {
    element: root,
    controller,
    refresh: render,
    model: () => controller.model(),
    preview: () => layoutPreview(snapshot?.geometry || { keys: [] }, controller.choices, controller.model()),
    // A reconnect can bring a different bitfield and a different option list.
    setState(next) { snapshot = next || snapshot; controller.sync(snapshot); render(); },
    // The tab strip calls this when the panel opens: the keyboard's own bitfield is the truth, and this
    // is what makes a reconnect (or a re-enumerated key list) show up instead of a stale checkbox.
    async load() {
      if (typeof pane?.loadState !== "function") return false;
      try {
        const next = await pane.loadState();
        if (!next) return false;
        snapshot = next;
        controller.sync(next);
        render();
        return true;
      } catch (exc) {
        say(`Could not re-read the layout options: ${exc?.message || exc}`, "err");
        return false;
      }
    },
    save() {
      say("Layout options are written as you change them, so there is nothing to save");
      return false;
    },
    focus() { (body.querySelector("input:not(:disabled), select:not(:disabled)") || root).focus?.(); },
    destroy() { root.innerHTML = ""; },
  };
}
