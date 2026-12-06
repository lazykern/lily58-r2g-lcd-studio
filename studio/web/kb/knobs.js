// Knobs are the one assignment surface the keycap grid cannot express. The geometry gives a knob no
// matrix cell - `row`/`col` are null and `index`/`direction` address it instead (CONTRACTS.md
// correction 3) - the session keeps one `[cw, ccw]` pair per layer and encoder, and the firmware takes
// a direction where 0 is clockwise and 1 is counter-clockwise. So the editor is its own surface: one
// card per knob, both directions of the layer being edited, each row opening the shared keycode
// picker.
//
// The picker arrives as a callback (`on.pickKeycode`), never as an import: the pane owns one tray with
// one set of pins and recents, and this module has to stay importable from plain node so its model can
// be tested without a DOM.
//
// Two states look alike and are not. A cell can hold KC_NO - "this turn does nothing", an assignment
// that reads back - or be missing from `encoder_map` altogether, because the map is shorter than the
// layer list (mock, half-read session) or the firmware has no such encoder. The second is *unassigned*,
// and drawing that differently is what keeps a half-read map visible instead of looking like a
// keyboard full of "None".
//
// Writes are addressed and unoptimistic: the row goes to `pending`, and the keycode shown afterwards is
// the one the session read *back* (`value`), not the one we sent. A firmware that keeps something else
// wins the argument, and the row says so instead of showing the click we made.

import { h } from "./dom.js";
import { KC_NO } from "./store.js";

export const DIR_CW = 0;
export const DIR_CCW = 1;

// The wire addresses directions by number; every label a human reads comes from here, so the panel, its
// aria-labels and the test cannot drift apart.
export const KNOB_DIRECTIONS = [
  { direction: DIR_CW, key: "cw", label: "Clockwise", short: "CW" },
  { direction: DIR_CCW, key: "ccw", label: "Counter-clockwise", short: "CCW" },
];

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

export function defaultLabelOf(code) {
  if (!Number.isInteger(code)) return "";
  if (code === KC_NO) return "None";
  if (code === 0x0001) return "Transparent";
  return `0x${code.toString(16).padStart(4, "0")}`;
}

// Which encoders this keyboard has. Geometry is the authority - it knows the index, the direction and
// where the cap sits - and `state.encoders` is only a count, used to fill the gaps so a definition that
// lists no knob entries still yields the right number of cards.
export function encoderIndices(state) {
  const seen = new Set();
  for (const key of state?.geometry?.keys || []) {
    if (key && key.encoder != null && Number.isInteger(key.index)) seen.add(key.index);
  }
  for (const key of state?.geometry?.encoders || []) {
    if (key && Number.isInteger(key.index)) seen.add(key.index);
  }
  const count = Number.isInteger(state?.encoders) ? Math.max(0, state.encoders) : 0;
  for (let index = 0; index < count; index++) seen.add(index);
  return [...seen].sort((a, b) => a - b);
}

// Where each knob is drawn, when the definition says. A knob appears once per direction, so the first
// entry per index wins - but the real knob beats a decal placeholder, because that one is where the cap
// actually is.
export function encoderCells(state) {
  const cells = new Map();
  const note = (key) => {
    if (!key || key.encoder == null || !Number.isInteger(key.index)) return;
    const seen = cells.get(key.index);
    if (seen && !(seen.decal && !key.decal)) return;
    cells.set(key.index, {
      index: key.index,
      x: key.x, y: key.y, w: key.w, h: key.h,
      rot: key.rot || 0, rx: key.rx || 0, ry: key.ry || 0,
      labels: Array.isArray(key.labels) ? key.labels.slice() : [],
      decal: !!key.decal,
    });
  };
  for (const key of state?.geometry?.keys || []) note(key);
  for (const key of state?.geometry?.encoders || []) note(key);
  return cells;
}

export const encoderCellKey = (layer, index, direction) => `${layer}:${index}:${direction}`;

// `encoder_map` is [layer][encoder][cw, ccw] and may be shorter than either list. A missing entry is
// null, never 0: null means "the keyboard never told us", 0 means "the keyboard told us KC_NO".
export function rawKeycode(encoderMap, layer, index, direction) {
  const pair = encoderMap?.[layer]?.[index];
  const value = Array.isArray(pair) ? pair[direction] : undefined;
  return Number.isInteger(value) ? value : null;
}

// One direction as the panel shows it. `assigned` is what separates a KC_NO cell from an absent one,
// and pending/error ride on top without touching the keycode, because nothing is written until the
// session answers.
export function directionModel(code, { direction, labelOf = defaultLabelOf, pending = false, error = null } = {}) {
  const assigned = Number.isInteger(code);
  return {
    direction,
    assigned,
    keycode: assigned ? code : null,
    label: assigned ? labelOf(code) : "unassigned",
    isNo: assigned && code === KC_NO,
    state: !assigned ? "unassigned" : error ? "error" : pending ? "pending" : "assigned",
    pending: !!pending,
    error: error || null,
  };
}

export function knobCards(state, { layer = 0, encoderMap = null, labelOf = defaultLabelOf, pending = null, errors = null } = {}) {
  const map = encoderMap || state?.encoder_map || [];
  const cells = encoderCells(state);
  return encoderIndices(state).map((index) => {
    const cell = cells.get(index) || { index };
    const directions = KNOB_DIRECTIONS.map(({ direction, key, label }) => {
      const cellKey = encoderCellKey(layer, index, direction);
      const model = directionModel(rawKeycode(map, layer, index, direction), {
        direction,
        labelOf,
        pending: collect(pending, cellKey),
        error: lookup(errors, cellKey),
      });
      return { ...model, key, directionLabel: label, cellKey };
    });
    return {
      index,
      layer,
      title: `Knob ${index + 1}`,
      legend: cell.labels && cell.labels.length ? cell.labels[0] : "",
      position: Number.isFinite(cell.x) && Number.isFinite(cell.y)
        ? { x: cell.x, y: cell.y, w: cell.w, h: cell.h, rot: cell.rot || 0 }
        : null,
      directions,
      unassigned: directions.filter((entry) => !entry.assigned).length,
    };
  });
}

export function knobModel(state, { layer = 0, layers = null, ...rest } = {}) {
  const count = encoderIndices(state).length;
  const cards = knobCards(state, { layer, ...rest });
  return {
    layer,
    layers: Number.isInteger(layers) ? layers : Number.isInteger(state?.layers) ? state.layers : 1,
    count,
    cards,
    unassigned: cards.reduce((sum, card) => sum + card.unassigned, 0),
  };
}

// ---------------------------------------------------------------------------------------------------------------
// the controller: the state machine the panel draws, and the only place a write happens

const cloneMap = (map) => (Array.isArray(map)
  ? map.map((layer) => (Array.isArray(layer)
    ? layer.map((pair) => (Array.isArray(pair) ? pair.slice() : pair))
    : layer))
  : []);

// `api` needs one method: setEncoder({layer, index, direction, keycode}) -> the session's answer
// ({ok, applied, value, rejected:[{read, reason}], error}). Two writes may overlap (the link serialises
// them anyway), but one cell at a time: a second click on the same direction is refused rather than
// queued, because the answer belongs to the click.
export function createKnobsController({ api = null, state = null, encoderMap = null, layers = null, onChange = null } = {}) {
  let snapshot = state;
  let map = cloneMap(encoderMap || state?.encoder_map || []);
  const pending = new Set();
  const errors = new Map();
  const notices = new Map();
  let layerCount = Number.isInteger(layers) ? layers : Number.isInteger(state?.layers) ? state.layers : 1;

  const emit = (reason, detail = null) => {
    if (typeof onChange === "function") onChange({ reason, detail, model: controller.model() });
  };

  // null is the "no entry here" filler, so writing one direction leaves the other one unassigned.
  function put(layer, index, direction, code) {
    while (map.length <= layer) map.push([]);
    const pairs = map[layer];
    while (pairs.length <= index) pairs.push([]);
    const pair = Array.isArray(pairs[index]) ? pairs[index].slice() : [];
    while (pair.length < 2) pair.push(null);
    pair[direction] = code;
    pairs[index] = pair;
  }

  async function assign(layer, index, direction, keycode) {
    const cell = encoderCellKey(layer, index, direction);
    if (!Number.isInteger(layer) || layer < 0 || layer >= layerCount) {
      return { ok: false, cell, value: null, error: `layer ${layer} is outside 0..${layerCount - 1}` };
    }
    if (!Number.isInteger(index) || index < 0) {
      return { ok: false, cell, value: null, error: `encoder ${index} is not an index` };
    }
    if (direction !== DIR_CW && direction !== DIR_CCW) {
      return { ok: false, cell, value: null, error: `direction ${direction} is neither clockwise nor counter-clockwise` };
    }
    if (!Number.isInteger(keycode) || keycode < 0 || keycode > 0xffff) {
      return { ok: false, cell, value: null, error: `keycode ${String(keycode)} is not a 16-bit keycode` };
    }
    if (pending.has(cell)) {
      return { ok: false, cell, value: rawKeycode(map, layer, index, direction), error: "this knob is still waiting for the keyboard" };
    }
    pending.add(cell);
    errors.delete(cell);
    notices.delete(cell);
    emit("pending", cell);

    let result;
    try {
      result = await api.setEncoder({ layer, index, direction, keycode });
    } catch (exc) {
      result = { ok: false, error: exc?.message || String(exc) };
    }

    pending.delete(cell);
    const refused = Array.isArray(result?.rejected) ? result.rejected[0] : null;
    if (result?.error) {
      errors.set(cell, result.error);
      notices.set(cell, { kind: "err", text: `Not written: ${result.error}` });
    } else if (!result || result.ok === false) {
      if (Number.isInteger(refused?.read)) put(layer, index, direction, refused.read);
      const why = refused?.reason || "the keyboard refused the change";
      errors.set(cell, why);
      notices.set(cell, { kind: "err", text: why });
    } else {
      // The read-back is the truth, including when it is not what we asked for.
      const value = Number.isInteger(result.value) ? result.value : keycode;
      put(layer, index, direction, value);
      if (value !== keycode) {
        const text = "the keyboard kept a different keycode";
        errors.set(cell, text);
        notices.set(cell, { kind: "err", text });
      } else {
        notices.set(cell, { kind: "ok", text: "written" });
      }
    }

    emit("answer", cell);
    return {
      ok: !errors.has(cell) && !!result && result.ok !== false && !result.error,
      cell,
      value: rawKeycode(map, layer, index, direction),
      keycode,
      error: errors.get(cell) || null,
      notice: notices.get(cell) || null,
      detail: result?.detail ?? null,
    };
  }

  const controller = {
    get map() { return cloneMap(map); },
    get pending() { return new Set(pending); },
    get errors() { return new Map(errors); },
    get notices() { return new Map(notices); },
    get layers() { return layerCount; },
    get state() { return snapshot; },
    raw: (layer, index, direction) => rawKeycode(map, layer, index, direction),
    isPending: (layer, index, direction) => pending.has(encoderCellKey(layer, index, direction)),
    error: (layer, index, direction) => errors.get(encoderCellKey(layer, index, direction)) || null,
    notice: (layer, index, direction) => notices.get(encoderCellKey(layer, index, direction)) || null,
    model: ({ layer = 0, labelOf = defaultLabelOf } = {}) =>
      knobModel(snapshot, { layer, layers: layerCount, encoderMap: map, labelOf, pending, errors }),
    assign,
    // Adopt a fresh snapshot (a reconnect, a re-read after the keyboard re-enumerated its keys).
    sync(next = null) {
      if (next) snapshot = next;
      map = cloneMap(next?.encoder_map || snapshot?.encoder_map || map);
      layerCount = Number.isInteger(next?.layers) ? next.layers : Number.isInteger(snapshot?.layers) ? snapshot.layers : layerCount;
      pending.clear();
      errors.clear();
      notices.clear();
      emit("sync");
    },
  };
  return controller;
}

// ---------------------------------------------------------------------------------------------------------------
// the client: `POST /api/kb/encoder {layer, index, direction, keycode}` -> {ok, applied, value, rejected}

export function createKnobsApi({ base = "", fetchImpl = null, header = "1", live = true, state = null } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const mockMap = cloneMap(state?.encoder_map || []);
  const api = {
    mode: live && doFetch ? "live" : "mock",
    lastError: null,
    get map() { return cloneMap(mockMap); },
    async setEncoder({ layer, index, direction, keycode }) {
      if (api.mode !== "live") {
        // Mock mode edits the snapshot, so the pane renders as if a keyboard answered. It says so.
        while (mockMap.length <= layer) mockMap.push([]);
        while (mockMap[layer].length <= index) mockMap[layer].push([]);
        const pair = Array.isArray(mockMap[layer][index]) ? mockMap[layer][index].slice() : [];
        while (pair.length < 2) pair.push(null);
        pair[direction] = keycode;
        mockMap[layer][index] = pair;
        return { ok: true, applied: 1, skipped: 0, rejected: [], value: keycode, mock: true };
      }
      try {
        const reply = await doFetch(`${base}/api/kb/encoder`, {
          method: "POST",
          headers: { "X-Studio": header, Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify({ layer, index, direction, keycode }),
        });
        const payload = await reply.json().catch(() => null);
        // A 409 (locked, unplugged) carries the session's own sentence; prose built here would be worse.
        if (payload && payload.error) return { ok: false, applied: 0, rejected: payload.rejected || [], error: payload.error, detail: payload.detail ?? null };
        if (!reply.ok || !payload) throw new Error(`POST /api/kb/encoder -> ${reply.status}`);
        return payload;
      } catch (exc) {
        api.lastError = exc.message;
        return { ok: false, applied: 0, rejected: [], error: exc.message };
      }
    },
  };
  return api;
}

// The pane's own api (api.js) knows only the keymap, so a panel handed that object posts for itself; a
// caller that already has an encoder writer just passes it.
export function resolveKnobsApi(api = null) {
  if (api && typeof api.setEncoder === "function") return api;
  return createKnobsApi({
    live: api?.mode === "live",
    base: typeof api?.base === "string" ? api.base : "",
    fetchImpl: typeof api?.fetchImpl === "function" ? api.fetchImpl : null,
    header: typeof api?.header === "string" ? api.header : "1",
    state: api?.state && typeof api.state === "object" ? api.state : null,
  });
}

// ---------------------------------------------------------------------------------------------------------------
// panel

const STATE_MARK = { assigned: "", unassigned: "\u2013", pending: "\u2026", error: "!" };

export function mountKnobs({ root, api = null, store = null, state = null, on = {} } = {}) {
  if (!root) throw new Error("mountKnobs needs a root element");
  const labelOf = typeof on.labelOf === "function" ? on.labelOf : defaultLabelOf;
  const say = typeof on.status === "function" ? on.status : () => {};
  const pane = api;
  const writer = resolveKnobsApi(api);
  let snapshot = state || store?.state || null;
  const controller = createKnobsController({
    api: writer,
    state: snapshot,
    // Both events redraw the cards, not just the status line: the pending state and the answer are
    // exactly the two frames where the panel must not look like it already succeeded.
    onChange: () => render(),
  });

  root.classList.add("kbkn");
  root.innerHTML = "";
  const head = h("div", { class: "kbkn-head" });
  const layerBadge = h("span", { class: "kbkn-layer" });
  const hint = h("p", { class: "kbkn-hint" },
    "Knob assignments belong to one layer. Changing one writes immediately; direction 0 is clockwise on the wire.");
  const statusEl = h("p", { class: "kbkn-status", role: "status", "aria-live": "polite" });
  const body = h("div", { class: "kbkn-cards" });
  head.append(layerBadge);
  root.append(head, hint, statusEl, body);

  const currentLayer = () => (store && Number.isInteger(store.layer) ? store.layer : 0);
  const layers = () => (store && Number.isInteger(store.layers) ? store.layers : Number.isInteger(snapshot?.layers) ? snapshot.layers : 1);

  function paintStatus(text = null, cls = "") {
    if (text != null) { statusEl.textContent = text; statusEl.className = `kbkn-status ${cls}`; return; }
    const card = controller.model({ layer: currentLayer(), labelOf });
    const unassigned = card.unassigned;
    statusEl.textContent = unassigned
      ? `${unassigned} of ${card.count * 2} directions have no assignment on layer ${card.layer + 1}`
      : "";
    statusEl.className = "kbkn-status";
  }

  function row(card, entry) {
    const busy = entry.state === "pending";
    const label = entry.assigned ? entry.label : "unassigned";
    const describe = entry.assigned
      ? `${entry.label}${entry.isNo ? " (no keycode)" : ""}`
      : "unassigned, activate to assign a keycode";
    const button = h("button", {
      type: "button",
      class: "kbkn-row",
      "data-direction": String(entry.direction),
      "data-state": entry.state,
      "aria-label": `${card.title}, ${entry.directionLabel}: ${describe}${entry.error ? `, ${entry.error}` : ""}`,
      title: entry.error || `${entry.directionLabel}: ${describe}`,
      disabled: busy,
      onclick: () => choose(card, entry),
    },
      h("span", { class: "kbkn-dir" }, entry.directionLabel),
      h("span", { class: "kbkn-kc" }, label),
      h("span", { class: "kbkn-mark", "aria-hidden": "true" }, STATE_MARK[entry.state] || ""));
    if (entry.error) button.append(h("span", { class: "kbkn-error" }, entry.error));
    return button;
  }

  function cardEl(card) {
    const section = h("section", {
      class: "kbkn-card",
      "data-index": String(card.index),
      "aria-label": `${card.title}, layer ${card.layer + 1}`,
    });
    const title = h("h3", { class: "kbkn-title" }, card.title);
    if (card.legend) title.append(h("span", { class: "kbkn-legend" }, card.legend));
    if (card.position) title.append(h("span", { class: "kbkn-pos" }, `${round(card.position.x)}, ${round(card.position.y)}`));
    section.append(title);
    for (const entry of card.directions) section.append(row(card, entry));
    return section;
  }

  async function choose(card, entry) {
    if (typeof on.pickKeycode !== "function") {
      say(`${card.title}: the keycode picker is not available in this pane`, "err");
      return null;
    }
    let picked = null;
    try {
      picked = await on.pickKeycode({
        layer: card.layer, index: card.index, direction: entry.direction,
        keycode: entry.keycode, title: `${card.title} ${entry.directionLabel}`,
      });
    } catch (exc) {
      say(`${card.title}: the keycode picker failed: ${exc?.message || exc}`, "err");
      return null;
    }
    const code = typeof picked === "number" ? picked : Number.isInteger(picked?.code) ? picked.code : null;
    if (!Number.isInteger(code)) return null; // cancelled
    const result = await controller.assign(card.layer, card.index, entry.direction, code);
    render();
    const name = labelOf(result.value ?? code);
    say(
      result.ok ? `${card.title} ${entry.directionLabel}: ${name}` : `${card.title} ${entry.directionLabel}: ${result.error || "not written"}`,
      result.ok ? "ok" : "err",
    );
    return result;
  }

  function render() {
    const layer = currentLayer();
    const model = controller.model({ layer, labelOf });
    layerBadge.textContent = `Layer ${layer + 1}${layers() > 1 ? ` of ${layers()}` : ""}`;
    body.innerHTML = "";
    if (!model.count) {
      body.append(h("p", { class: "kbkn-empty" }, "This keyboard's vial.json lists no encoders, so there is nothing to assign."));
      paintStatus();
      return;
    }
    for (const card of model.cards) body.append(cardEl(card));
    paintStatus();
    return model;
  }

  const unsubscribe = store && typeof store.subscribe === "function"
    ? store.subscribe((reason) => { if (reason === "layer") render(); })
    : () => {};

  render();
  return {
    element: root,
    controller,
    refresh: render,
    model: () => controller.model({ layer: currentLayer(), labelOf }),
    // A reconnect or a re-read lands here: new snapshot, fresh map, redrawn cards.
    setState(next) { snapshot = next || snapshot; controller.sync(snapshot); render(); },
    // The tab strip calls this when the panel opens, and it is the only way the map follows a keyboard
    // that re-enumerated its encoders behind our back.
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
        say(`Could not re-read the knob assignments: ${exc?.message || exc}`, "err");
        return false;
      }
    },
    save() {
      say("Knob assignments are written as you pick them, so there is nothing to save");
      return false;
    },
    focus() { (body.querySelector("button:not(:disabled)") || root).focus?.(); },
    destroy() {
      unsubscribe?.();
      root.innerHTML = "";
    },
  };
}

const round = (value) => Number(Number(value).toFixed(4));
