// Live switch matrix: the board's keys on screen while they move, plus a typing test on top of the same edges.
//
// Four pieces, and the seams between them are the design. `decodeFrame`/`parseFrame` turn the SSE stream
// (`GET /api/kb/matrix/stream`, see CONTRACTS.md WS5) into frames with no I/O in them; `createMatrixModel`
// turns press/release edges into the set of cells down right now and a bounded ring of the last keys, each
// frozen with the keycode the *store* says that cell sent at the moment it went down -- so a transparent key
// shows what it actually sends instead of "KC_TRNS"; `matrixView` is the whole of the rendering decision, as a
// pure function, because the keycap grid owns its nodes: this module never queries `[data-cell]`, it says which
// ids to mark and the pane paints them; and `createTypingTest` scores those same edges over a window.
//
// Around them: `createMatrixClient` owns the EventSource and its backoff, and `createCoalescer` is what turns a
// 30 Hz stream into the one paint per animation frame the DOM can actually afford. `mountMatrix` is the single
// call that wires it into a pane.
//
// Two wire facts drive the code below. A stream that arrives for a *locked* keyboard is a JSON 409 before the
// SSE headers exist, and EventSource cannot see an HTTP status -- so a stream failure is resolved by asking
// `/api/kb/matrix/state` what is actually wrong. Locked is the one answer retrying cannot fix (the user has to
// hold keys on the board), so it stops the loop and carries the keys to hold; everything else backs off.
// And `pressed` means two different things on the wire: an array of cells in `hello`, a count in every later
// frame. The decoder is where that trap is contained, once.
//
// Nothing here touches the DOM at import time and nothing decides anything without a DOM, which is what lets
// tests/kb_matrix.mjs drive all of it under plain node.

import { h } from "./dom.js";

export const HISTORY_LIMIT = 24;
export const DEFAULT_TYPING_WINDOW_MS = 15000;
export const WPM_CHARS_PER_WORD = 5;
export const FRAME_EVENTS = ["hello", "press", "release", "ping", "error"];

// The grid renders one layer at a time and its cells are `data-cell="row:col"`
// (studio/web/kb/grid.js), so a highlight id is layer-free. The layer stays a parameter because a caller that
// paints must say which layer it painted, and `matrixView` echoes it back: a paint against a stale layer can
// then be spotted instead of silently marking the right cell on the wrong picture.
export function cellId(row, col, layer = 0) {
  if (!Number.isInteger(row) || !Number.isInteger(col) || row < 0 || col < 0) return null;
  if (!Number.isInteger(layer) || layer < 0) return null;
  return `${row}:${col}`;
}

const int = (v) => (Number.isFinite(Number(v)) ? Math.trunc(Number(v)) : 0);
const isCell = (pair) => Array.isArray(pair) && Number.isInteger(pair[0]) && Number.isInteger(pair[1])
  && pair[0] >= 0 && pair[1] >= 0;

// `detail` is `[[row, col], ...]` on the wire; normalise it once so the hold-keys dialog and the highlight both
// get ids they can use.
export function holdKeys(detail) {
  if (!Array.isArray(detail)) return [];
  const out = [];
  for (const entry of detail) {
    const row = Array.isArray(entry) ? entry[0] : entry?.row;
    const col = Array.isArray(entry) ? entry[1] : entry?.col;
    const id = cellId(row, col);
    if (id) out.push({ row, col, id });
  }
  return out.sort((a, b) => a.row - b.row || a.col - b.col);
}

// ---------------------------------------------------------------------------------------------------------------
// SSE frames
//
// `decodeFrame` is shared by the EventSource handlers and by the text parser, so a frame's meaning is decided in
// one place. It returns null for an event this client has no business with, which keeps an unknown future frame
// from looking like a key press.

export function decodeFrame(name, text = "") {
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    return null;
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  const type = String(name || data.event || "message");
  if (type === "hello") {
    return {
      type, rows: int(data.rows), cols: int(data.cols), hz: int(data.hz) || null,
      interval: Number(data.interval) || null,
      pressed: Array.isArray(data.pressed) ? data.pressed.filter(isCell).map(([r, c]) => [r, c]) : [],
      t: int(data.t),
    };
  }
  if (type === "press" || type === "release") {
    if (!Number.isInteger(data.row) || !Number.isInteger(data.col)) return null;
    return { type, row: data.row, col: data.col, t: int(data.t), seq: int(data.seq), held: int(data.pressed) };
  }
  if (type === "ping") return { type, t: int(data.t), seq: int(data.seq), held: int(data.pressed) };
  if (type === "error") {
    return { type, error: String(data.error || ""), status: int(data.status), detail: data.detail ?? null, keys: holdKeys(data.detail) };
  }
  return null;
}

// One SSE frame's text -> one decoded frame. Fields follow the SSE grammar: `event:`, repeated `data:` lines
// joined with a newline, comments (a leading colon) ignored, one optional space after the colon.
export function parseFrame(block) {
  let name = "";
  const data = [];
  for (const line of String(block ?? "").split(/\r\n|\r|\n/)) {
    if (!line || line.startsWith(":")) continue;
    const at = line.indexOf(":");
    const field = at < 0 ? line : line.slice(0, at);
    let value = at < 0 ? "" : line.slice(at + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") name = value;
    else if (field === "data") data.push(value);
  }
  if (!name && !data.length) return null;
  return decodeFrame(name || "message", data.join("\n"));
}

// EventSource does the chunking in the browser; this is the same framing over raw text, so a recorded stream is
// readable by a test and a future non-EventSource transport (a fetch body reader) needs no second decoder.
export function parseSseChunk(buffer, chunk = "") {
  const text = `${buffer ?? ""}${chunk ?? ""}`.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const blocks = text.split("\n\n");
  const rest = blocks.pop() ?? "";
  const frames = [];
  for (const block of blocks) {
    const frame = parseFrame(block);
    if (frame) frames.push(frame);
  }
  return { frames, rest };
}

// ---------------------------------------------------------------------------------------------------------------
// the bounded last-key history: a fixed ring, so a two-hour session costs the same memory as a two-second one
// and the oldest strike is overwritten rather than pushed out of a growing array.

export function createRing(capacity = HISTORY_LIMIT) {
  const size = Math.max(1, Math.trunc(Number(capacity)) || 1);
  const slots = new Array(size);
  let next = 0;
  let used = 0;
  return {
    get capacity() { return size; },
    get size() { return used; },
    push(value) {
      slots[next] = value;
      next = (next + 1) % size;
      if (used < size) used += 1;
      return value;
    },
    newest(limit = size) {
      const count = Math.min(limit, used);
      const out = [];
      for (let i = 1; i <= count; i++) out.push(slots[(next - i + size * 2) % size]);
      return out;
    },
    clear() {
      slots.fill(undefined);
      next = 0;
      used = 0;
    },
  };
}

// ---------------------------------------------------------------------------------------------------------------
// the model
//
// `keycodeAt(row, col)` is injected rather than imported: the model must not depend on store.js, and a test can
// hand it anything. `storeKeycodeAt` is the adapter the pane uses, and it is what makes history read like the
// keymap -- `store.resolve` already walks KC_TRNS down the layer stack, so the entry records the layer that
// answered and whether the walk was needed.

export function storeKeycodeAt(store) {
  return (row, col) => {
    const layer = Number.isInteger(store?.layer) ? store.layer : 0;
    if (typeof store?.resolve === "function") {
      const hit = store.resolve(layer, row, col) || {};
      return { code: Number.isInteger(hit.code) ? hit.code : null, layer: Number.isInteger(hit.layer) ? hit.layer : layer, transparent: !!hit.transparent };
    }
    if (typeof store?.keycode === "function") return { code: store.keycode(layer, row, col), layer, transparent: false };
    return { code: null, layer, transparent: false };
  };
}

const byCell = (a, b) => a.row - b.row || a.col - b.col;

export function createMatrixModel({ rows = 0, cols = 0, historyLimit = HISTORY_LIMIT, keycodeAt = null, now = () => Date.now() } = {}) {
  const hold = new Map();
  const ring = createRing(historyLimit);
  let dims = { rows: int(rows), cols: int(cols) };
  let hz = null;
  let seq = 0;

  function resolve(row, col) {
    if (typeof keycodeAt !== "function") return { code: null, layer: null, transparent: false };
    const hit = keycodeAt(row, col);
    if (hit == null) return { code: null, layer: null, transparent: false };
    if (typeof hit === "number") return { code: hit, layer: null, transparent: false };
    return {
      code: Number.isInteger(hit.code) ? hit.code : null,
      layer: Number.isInteger(hit.layer) ? hit.layer : null,
      transparent: !!hit.transparent,
    };
  }

  // A snapshot only ever adds: a cell that is already down keeps its original timestamp, so a reconnect does not
  // make a held key look freshly pressed.
  function down(row, col, t, { record }) {
    const id = cellId(row, col);
    if (!id || hold.has(id)) return false;
    const entry = { id, row, col, t, ...resolve(row, col) };
    hold.set(id, entry);
    if (record) ring.push(entry);
    return true;
  }

  const model = {
    get rows() { return dims.rows; },
    get cols() { return dims.cols; },
    get hz() { return hz; },
    get count() { return hold.size; },
    get lastSeq() { return seq; },
    get historyCapacity() { return ring.capacity; },
    get held() { return [...hold.values()].map((entry) => ({ ...entry })).sort(byCell); },
    // Newest first: the first row of the history list is what was just typed.
    get history() { return ring.newest().map((entry) => ({ ...entry })); },
    isHeld(row, col) { return hold.has(cellId(row, col)); },

    apply(frame) {
      if (!frame || typeof frame !== "object") return null;
      if (frame.type === "hello") {
        dims = { rows: frame.rows || dims.rows, cols: frame.cols || dims.cols };
        hz = frame.hz || hz;
        // A hello is the stream's own snapshot: it replaces the hold set (the stream is authoritative and may
        // have reconnected), and the cells it lists go in without a history entry -- nothing was seen to arrive.
        hold.clear();
        for (const [row, col] of frame.pressed) down(row, col, frame.t || now(), { record: false });
        return { type: "hello", rows: dims.rows, cols: dims.cols, hz, count: hold.size };
      }
      if (frame.type === "press") {
        seq = Math.max(seq, frame.seq || 0);
        const changed = down(frame.row, frame.col, frame.t || now(), { record: true });
        return { type: "press", row: frame.row, col: frame.col, changed, count: hold.size };
      }
      if (frame.type === "release") {
        seq = Math.max(seq, frame.seq || 0);
        const id = cellId(frame.row, frame.col);
        const changed = !!id && hold.delete(id);
        return { type: "release", row: frame.row, col: frame.col, changed, count: hold.size };
      }
      if (frame.type === "ping") {
        seq = Math.max(seq, frame.seq || 0);
        return { type: "ping", t: frame.t, seq: frame.seq, count: hold.size };
      }
      if (frame.type === "error") return { type: "error", error: frame.error, status: frame.status, keys: frame.keys };
      return null;
    },

    // The hold set and the history are what a session would want to keep across a re-mount; a reconnect keeps
    // going rather than starting from zero.
    reset() {
      hold.clear();
      ring.clear();
      seq = 0;
    },
  };
  return model;
}

// ---------------------------------------------------------------------------------------------------------------
// what the DOM should mark

export const HELD_CLASS = "kbx-held";
export const LAST_CLASS = "kbx-last";

const hexLabel = (code) => (Number.isInteger(code) ? `0x${code.toString(16).padStart(4, "0")}` : "");

// `input` is anything with `held` and `history` arrays -- the model has them as getters, so `matrixView(model)`
// works, and so does a plain `{held, history}` snapshot a test builds by hand.
export function matrixView(input, { layer = 0, labelOf = hexLabel, historyLimit = HISTORY_LIMIT } = {}) {
  const held = Array.isArray(input?.held) ? input.held : [];
  const history = Array.isArray(input?.history) ? input.history : [];
  const ids = new Set();
  const cells = [];
  for (const cell of held) {
    const id = cellId(cell.row, cell.col, layer);
    if (!id) continue;
    ids.add(id);
    const code = cell.code ?? cell.keycode ?? null;
    cells.push({
      id, row: cell.row, col: cell.col, keycode: code,
      label: labelOf(code, { transparent: !!cell.transparent }),
      transparent: !!cell.transparent, codeLayer: cell.layer ?? null, t: cell.t ?? 0, state: "held",
    });
  }
  cells.sort(byCell);
  const recent = history.slice(0, Math.max(0, historyLimit)).map((entry) => {
    const id = cellId(entry.row, entry.col, layer);
    const code = entry.code ?? entry.keycode ?? null;
    return {
      id, row: entry.row, col: entry.col, keycode: code,
      label: labelOf(code, { transparent: !!entry.transparent }),
      transparent: !!entry.transparent, codeLayer: entry.layer ?? null, t: entry.t ?? 0,
      state: id && ids.has(id) ? "held" : "released",
    };
  }).filter((entry) => entry.id);
  const last = recent[0] || null;
  // Two different "lasts", because a grid wants both: `last` is the newest strike (flash it and forget it), and
  // `lastHeld` is the newest strike still down -- on a keyboard the newest press is often already released by the
  // time the paint runs, so a held highlight keyed off `last` would blink instead of stay.
  const lastHeld = recent.find((entry) => entry.state === "held") || last;
  return {
    layer,
    count: cells.length,
    cells,
    ids: cells.map((cell) => cell.id),
    history: recent,
    last: last ? last.id : null,
    lastHeld: lastHeld ? lastHeld.id : null,
    mark: HELD_CLASS,
    lastMark: LAST_CLASS,
    status: cells.length ? `${cells.length} key${cells.length === 1 ? "" : "s"} down` : "No keys down",
    empty: cells.length === 0,
  };
}

// ---------------------------------------------------------------------------------------------------------------
// the typing test
//
// One keystroke is one press edge; the window starts at the first one and stops counting at the end of it, so a
// run is comparable between attempts. WPM uses the usual 5-characters-per-word convention, and there is no
// target text here -- the keyboard is under test, not the typist -- so every counted strike is a "character".

export function wpmFrom(keys, ms) {
  const n = Number(keys);
  const span = Number(ms);
  if (!Number.isFinite(n) || !Number.isFinite(span) || n <= 0 || span <= 0) return 0;
  return (n / WPM_CHARS_PER_WORD) / (span / 60000);
}

export function createTypingTest({ windowMs = DEFAULT_TYPING_WINDOW_MS, now = () => Date.now() } = {}) {
  const span = Math.max(1, int(windowMs) || DEFAULT_TYPING_WINDOW_MS);
  const times = [];
  let startedAt = null;
  let endedAt = null;

  const test = {
    windowMs: span,
    get startedAt() { return startedAt; },
    get keys() { return times.length; },
    get running() { return startedAt != null && endedAt == null; },
    get done() { return endedAt != null; },

    // Returns false for a strike the window no longer counts: the test is over, and the panel says so rather
    // than quietly resetting under the user.
    record(t = now()) {
      if (startedAt == null) startedAt = t;
      if (endedAt != null || t - startedAt >= span) {
        if (endedAt == null) endedAt = startedAt + span;
        return false;
      }
      times.push(t);
      return true;
    },

    finish(t = now()) {
      if (startedAt == null) return test.stats(t);
      endedAt = Math.min(t, startedAt + span);
      return test.stats(endedAt);
    },

    stats(t = now()) {
      if (startedAt == null) {
        return { running: false, done: false, startedAt: null, keys: 0, elapsedMs: 0, wpm: 0, remainingMs: span, windowMs: span };
      }
      const end = endedAt ?? Math.min(t, startedAt + span);
      const elapsed = Math.max(0, end - startedAt);
      return {
        running: endedAt == null && elapsed < span,
        done: endedAt != null || elapsed >= span,
        startedAt, keys: times.length, elapsedMs: elapsed,
        wpm: wpmFrom(times.length, elapsed),
        remainingMs: Math.max(0, span - elapsed),
        windowMs: span,
      };
    },

    reset() {
      times.length = 0;
      startedAt = null;
      endedAt = null;
    },
  };
  return test;
}

// ---------------------------------------------------------------------------------------------------------------
// the stream client
//
// EventSource cannot report why a connection failed, and it retries on its own with no backoff and no way to say
// "this will never work". So its errors are turned into a decision: close it, ask the one-shot state endpoint
// what is wrong, and either stop with the reason (locked: the keys to hold) or come back after a backoff.

export const RECONNECT = { base: 500, max: 15000, factor: 2, jitter: 0.2, maxAttempts: Infinity };

export function reconnectDelay(attempt, { base = RECONNECT.base, max = RECONNECT.max, factor = RECONNECT.factor, jitter = RECONNECT.jitter, random = Math.random } = {}) {
  const step = Math.max(0, Math.trunc(Number(attempt) || 0));
  const floor = Math.max(1, Number(base) || RECONNECT.base);
  const ceiling = Math.max(floor, Number(max) || RECONNECT.max);
  const raw = Math.min(ceiling, floor * Math.max(1, Number(factor) || RECONNECT.factor) ** step);
  const spread = raw * Math.max(0, Number(jitter) || 0);
  const wobble = typeof random === "function" ? (Number(random()) || 0) : 0.5;
  return Math.round(Math.min(ceiling, Math.max(floor, raw + (wobble * 2 - 1) * spread)));
}

// One `{status, payload}` -> what to do about it. `retry:false` means a person has to change something first.
export function classifyFailure({ status = 0, payload = null } = {}) {
  const code = int(status);
  const message = typeof payload?.error === "string" ? payload.error : "";
  const keys = holdKeys(payload?.detail);
  if (code === 409) {
    // Locked carries the keys to hold; a missing keyboard is the same status without them, and plugging one in
    // is not something the user does by holding keys, so only the lock stops the loop.
    if (keys.length) return { retry: false, status: code, reason: "locked", message: message || "the keyboard is locked", keys };
    return { retry: true, status: code, reason: "unavailable", message: message || "there is no keyboard to read the matrix from", keys };
  }
  if (code === 429) return { retry: true, status: code, reason: "limited", message: message || "too many matrix streams are open", keys };
  if (code === 0) return { retry: true, status: 0, reason: "down", message: message || "the server did not answer", keys };
  if (code >= 500) return { retry: true, status: code, reason: "server", message: message || `the server failed (${code})`, keys };
  if (code >= 400) return { retry: false, status: code, reason: "refused", message: message || `the server refused the stream (${code})`, keys };
  return { retry: true, status: code, reason: "closed", message: message || "the keyboard stopped answering", keys };
}

const IDLE_STATUS = "idle";

export function createMatrixClient({
  base = "", hz = null, header = "1", EventSourceImpl = null, fetchImpl = null,
  onFrame = null, onStatus = null, retry = {}, schedule = null, cancel = null, random = Math.random,
} = {}) {
  const policy = { ...RECONNECT, ...retry };
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const later = schedule || ((fn, ms) => setTimeout(fn, ms));
  const drop = cancel || ((handle) => clearTimeout(handle));
  // `false` is an explicit "there is no EventSource here", which is what lets the test prove that path on a
  // runtime that has one.
  const eventsource = () => (EventSourceImpl === false ? null : (EventSourceImpl || globalThis.EventSource || null));

  let source = null;
  let timer = null;
  let attempt = 0;
  let status = IDLE_STATUS;
  let reason = "";
  let message = "";
  let keys = [];
  let stopped = true;

  const url = () => `${base}/api/kb/matrix/stream${hz ? `?hz=${encodeURIComponent(hz)}` : ""}`;

  function announce(extra = {}) {
    onStatus?.({ status, reason, message, keys, attempt, url: url(), ...extra });
  }

  function close() {
    if (timer != null) {
      drop(timer);
      timer = null;
    }
    if (source) {
      source.close();
      source = null;
    }
  }

  // A stop the user asked for, or one the answer forced: both leave the client quiet until `start()`.
  const SELF_NAMED = new Set(["locked", "unsupported"]);
  function finish(nextReason, nextMessage, nextKeys = []) {
    close();
    stopped = true;
    status = SELF_NAMED.has(nextReason) ? nextReason : "stopped";
    reason = nextReason;
    message = nextMessage;
    keys = nextKeys;
    announce();
    return false;
  }

  async function probe() {
    if (!doFetch) return { retry: true, status: 0, reason: "down", message: "this browser cannot check the stream's status", keys: [] };
    try {
      const reply = await doFetch(`${base}/api/kb/matrix/state`, { headers: { "X-Studio": header, Accept: "application/json" } });
      const payload = await reply.json().catch(() => null);
      return classifyFailure({ status: reply.status, payload });
    } catch (exc) {
      return { retry: true, status: 0, reason: "down", message: String(exc?.message || exc), keys: [] };
    }
  }

  function open() {
    const Impl = eventsource();
    if (!Impl) return finish("unsupported", "this browser has no EventSource, so live keys cannot follow the board");
    close();
    stopped = false;
    // Always "connecting": the attempt counter says whether it is a retry, and a stream that exists but has not
    // said hello yet is not the same thing as one that is waiting to be retried.
    status = "connecting";
    message = "";
    reason = "";
    announce();
    let stream;
    try {
      stream = new Impl(url());
    } catch (exc) {
      failed({ retry: true, status: 0, reason: "down", message: String(exc?.message || exc), keys: [] });
      return true;
    }
    source = stream;
    for (const name of FRAME_EVENTS) stream.addEventListener(name, (ev) => onEvent(name, ev?.data));
    // EventSource's own retry has no backoff and cannot see a 409, so every error is ours to decide.
    stream.onerror = () => { failed(); };
    return true;
  }

  function onEvent(name, text) {
    const frame = decodeFrame(name, text);
    if (!frame) return;
    if (frame.type === "hello") {
      attempt = 0;
      status = "open";
      reason = "";
      message = "";
      keys = [];
      announce();
      onFrame?.(frame);
      return;
    }
    if (frame.type === "error") {
      const verdict = classifyFailure({ status: frame.status, payload: { error: frame.error, detail: frame.detail } });
      if (!verdict.retry) return finish(verdict.reason, verdict.message, verdict.keys);
      failed(verdict);
      return;
    }
    onFrame?.(frame);
  }

  // `explicit` is a verdict the server already gave (an error frame); without one the state endpoint is asked,
  // because the stream's own failure carries no status.
  async function failed(explicit = null) {
    if (stopped) return;
    close();
    const verdict = explicit || await probe();
    if (stopped) return; // stop() landed while the probe was in flight
    if (!verdict.retry) return finish(verdict.reason, verdict.message, verdict.keys);
    if (attempt + 1 > policy.maxAttempts) {
      return finish(verdict.reason, `${verdict.message} (gave up after ${attempt} attempt${attempt === 1 ? "" : "s"})`, verdict.keys);
    }
    const wait = reconnectDelay(attempt, { ...policy, random });
    attempt += 1;
    status = "retrying";
    reason = verdict.reason;
    message = verdict.message;
    keys = verdict.keys;
    announce({ waitMs: wait });
    timer = later(() => {
      timer = null;
      open();
    }, wait);
  }

  const client = {
    get status() { return status; },
    get reason() { return reason; },
    get message() { return message; },
    get keys() { return keys; },
    get attempt() { return attempt; },
    get open() { return !!source; },
    url,
    start() { return open(); },
    stop() {
      close();
      stopped = true;
      attempt = 0;
      status = IDLE_STATUS;
      reason = "";
      message = "";
      keys = [];
      announce();
      return false;
    },
    // A manual retry after a stop: same as start, but the attempt counter really does start over.
    restart() {
      attempt = 0;
      return open();
    },
  };
  return client;
}

// ---------------------------------------------------------------------------------------------------------------
// painting faster than the stream can arrive
//
// A 30 Hz stream is not a 60 Hz paint, and a paint that takes 20 ms with frames every 33 ms leaves one frame out
// of three on the floor. So a frame only marks the view dirty and asks for one animation frame; every frame that
// arrives before that paint collapses into it, and the paint reads the model, which already has all of them.

export function createCoalescer({ paint, raf = null, cancel = null } = {}) {
  const requestFrame = raf || globalThis.requestAnimationFrame?.bind(globalThis) || ((fn) => setTimeout(fn, 16));
  const dropFrame = cancel || globalThis.cancelAnimationFrame?.bind(globalThis) || ((handle) => clearTimeout(handle));
  let handle = null;
  let dirty = false;
  let runs = 0;

  function flush() {
    if (handle != null) {
      dropFrame(handle);
      handle = null;
    }
    if (!dirty) return false;
    dirty = false;
    runs += 1;
    paint({ runs });
    return true;
  }

  return {
    // True when this call is the one that asked for the frame; false means it joined a paint already pending.
    schedule() {
      dirty = true;
      if (handle != null) return false;
      handle = requestFrame(() => {
        handle = null;
        flush();
      });
      return true;
    },
    flush,
    get pending() { return dirty; },
    get runs() { return runs; },
    destroy() {
      dirty = false;
      if (handle != null) dropFrame(handle);
      handle = null;
    },
  };
}

// ---------------------------------------------------------------------------------------------------------------
// the panel
//
// Callable either way: `mountMatrix({ root, api, store, state, on })` (the shape the pane's other mounts use) or
// `mountMatrix(root, { ... })`. Wiring is one import and one call; the returned object is what the registry and
// the grid painter need (`start`, `stop`, `marks`, `typing`), and nothing here reaches for `[data-cell]` -- the
// maintainer paints `marks()` onto the grid it already owns.
//
// The stream is not started on mount: a browser tab that opens four EventSources to a server whose limit is four
// (CONTRACTS.md, KB_STREAM_LIMIT) is a stream leak with a nice UI. `autoStart` exists for a pane that wants it.

export function mountMatrix(rootOrOptions, maybeOptions = {}) {
  const options = rootOrOptions && rootOrOptions.nodeType ? { ...maybeOptions, root: rootOrOptions } : (rootOrOptions || {});
  const {
    root = null, api = null, store = null, state = null, on = null, labelOf = null,
    autoStart = false, hz = null, EventSourceImpl = null, fetchImpl = null, now = () => Date.now(),
    typingWindowMs = DEFAULT_TYPING_WINDOW_MS,
  } = options;

  const element = root || h("div");
  element.classList.add("kbx");
  element.innerHTML = "";
  const label = typeof labelOf === "function" ? labelOf : hexLabel;
  const caps = state?.capabilities || {};
  const noMatrix = caps.matrix === false;
  const mockOnly = !!api && api.mode === "mock";

  const model = createMatrixModel({
    rows: state?.rows || 0, cols: state?.cols || 0, keycodeAt: store ? storeKeycodeAt(store) : null, now,
  });
  const typing = createTypingTest({ windowMs: typingWindowMs, now });
  let typingTimer = null;
  let testArmed = false;
  let announced = null;
  let waitMs = 0;

  let dead = false;
  const say = (text, kind = "") => { if (!dead && typeof on === "function") on(text, kind); };

  const badge = h("span", { class: "kb-badge", "data-kbx-badge": "" }, IDLE_STATUS);
  const countEl = h("span", { class: "kbx-count", role: "status", "aria-live": "polite" }, "No keys down");
  const startBtn = h("button", { type: "button", class: "kb-btn primary", onclick: () => toggle() }, "Watch keys");
  const testBtn = h("button", { type: "button", class: "kb-btn", onclick: () => startTest() }, "Typing test");
  const resetBtn = h("button", { type: "button", class: "kb-btn", onclick: () => resetTest() }, "Reset");
  const statusEl = h("p", { class: "kbs-status", "data-kbx-status": "" });
  const heldList = h("ul", { class: "kbx-held", "aria-label": "Keys down" });
  const histList = h("ol", { class: "kbx-hist", "aria-label": "Last keys" });
  const typingOut = h("p", { class: "kbx-test", "aria-live": "polite" });

  element.append(
    h("div", { class: "kbs-head" }, h("b", {}, "Live matrix"), badge, countEl, startBtn, testBtn, resetBtn),
    statusEl,
    h("div", { class: "kbx-grid" },
      h("section", { class: "kbx-col" }, h("h3", { class: "kbx-h" }, "Down now"), heldList),
      h("section", { class: "kbx-col" }, h("h3", { class: "kbx-h" }, "Last keys"), histList),
      h("section", { class: "kbx-col" }, h("h3", { class: "kbx-h" }, "Typing"), typingOut)),
  );

  // One path for a frame, whichever way it arrives: the client calls this, and so can a caller feeding frames
  // from somewhere else (a recorded stream, a transport of its own) without losing the typing count.
  function feed(frame) {
    const change = model.apply(frame);
    if (!change) return null;
    if (change.type === "press" && change.changed) typing.record(frame.t || now());
    painter.schedule();
    return change;
  }

  const client = createMatrixClient({
    hz, fetchImpl, EventSourceImpl,
    onFrame: (frame) => { feed(frame); },
    onStatus(info) {
      // The pane's status line is for state changes, not for the 30 Hz traffic in between.
      waitMs = info.waitMs || 0;
      if (info.status === announced) return;
      announced = info.status;
      const kind = ["locked", "stopped", "unsupported"].includes(info.status) ? "err" : info.status === "open" ? "ok" : "";
      say(describe(info), kind);
    },
  });

  const painter = createCoalescer({ paint: () => render() });

  function describe(info) {
    const sentence = info.message || "";
    if (info.status === "locked") return `${sentence}${info.keys.length ? ` (hold ${info.keys.map((k) => k.id).join(", ")})` : ""}`;
    if (info.status === "retrying") return `Live keys: ${sentence}; retrying in ${Math.round((info.waitMs || 0) / 100) / 10}s`;
    if (info.status === "open") return "Live keys: following the matrix";
    if (info.status === "connecting") return "Live keys: connecting to the matrix stream";
    if (info.status === "stopped" || info.status === "unsupported") return `Live keys stopped: ${sentence}`;
    return "Live keys: not watching";
  }

  function render() {
    const view = matrixView(model, { layer: store?.layer ?? 0, labelOf: label });
    const info = { status: client.status, message: client.message, keys: client.keys };
    badge.textContent = client.status;
    element.dataset.state = client.status;
    countEl.textContent = view.status;
    statusEl.textContent = describe({ ...info, waitMs });
    statusEl.className = `kbs-status ${info.status === "locked" || info.status === "stopped" || info.status === "unsupported"
      ? "err" : info.status === "open" ? "ok" : ""}`;

    heldList.innerHTML = "";
    if (!view.cells.length) heldList.append(h("li", { class: "kbx-empty" }, "Nothing is down."));
    for (const cell of view.cells) {
      heldList.append(h("li", { class: cell.id === view.lastHeld ? `${HELD_CLASS} ${LAST_CLASS}` : HELD_CLASS, "data-matrix-cell": cell.id },
        h("span", { class: "kbx-id" }, cell.id),
        h("span", { class: "kbx-label" }, cell.label),
        h("span", { class: "kbx-cellayer" }, cell.transparent ? `via layer ${(cell.codeLayer ?? 0) + 1}` : "")));
    }

    histList.innerHTML = "";
    if (!view.history.length) histList.append(h("li", { class: "kbx-empty" }, "No keys yet."));
    for (const entry of view.history) {
      histList.append(h("li", { class: entry.id === view.last ? `${LAST_CLASS}` : "", "data-matrix-cell": entry.id, "data-state": entry.state },
        h("span", { class: "kbx-id" }, entry.id),
        h("span", { class: "kbx-label" }, entry.label)));
    }

    const stats = typing.stats(now());
    typingOut.textContent = stats.startedAt == null
      ? `Press "Typing test" and type: keystrokes, elapsed time and words per minute over ${Math.round(stats.windowMs / 1000)}s.`
      : `${stats.keys} keystroke${stats.keys === 1 ? "" : "s"} in ${(stats.elapsedMs / 1000).toFixed(1)}s - `
        + `${stats.wpm.toFixed(1)} WPM${stats.done ? " (finished)" : ` - ${(stats.remainingMs / 1000).toFixed(1)}s left`}`;
    startBtn.textContent = client.open || client.status === "retrying" ? "Stop" : "Watch keys";
    // An armed test ticks on its own clock: the elapsed time and the WPM have to move while nobody is typing,
    // and a finish has to be noticed even if the last key came ten seconds ago.
    if (testArmed && typing.stats(now()).done) {
      testArmed = false;
      stopTypingClock();
    }
  }

  function stopTypingClock() {
    if (typingTimer == null) return;
    clearInterval(typingTimer);
    typingTimer = null;
  }

  function startTest() {
    typing.reset();
    testArmed = true;
    if (typingTimer == null && typeof setInterval === "function") typingTimer = setInterval(() => painter.schedule(), 250);
    painter.schedule();
  }

  function resetTest() {
    typing.reset();
    testArmed = false;
    stopTypingClock();
    painter.schedule();
  }

  function toggle() {
    if (client.open || client.status === "retrying") {
      client.stop();
      return false;
    }
    return start();
  }

  function start() {
    if (noMatrix) {
      say("This keyboard's matrix does not fit in one 32-byte report, so it has no matrix tester", "err");
      painter.schedule();
      return false;
    }
    if (mockOnly) {
      say("Live keys need a connected keyboard; the pane is showing a mock", "err");
      painter.schedule();
      return false;
    }
    const started = client.start();
    painter.schedule();
    return started;
  }

  const unsubscribe = typeof store?.subscribe === "function"
    ? store.subscribe((reason) => { if (reason === "layer") painter.schedule(); })
    : () => {};

  render();
  if (autoStart) start();

  return {
    element,
    model,
    client,
    start,
    stop() { return client.stop(); },
    toggle,
    // What the grid should paint, recomputed on demand: `view.cells[].id` is its `data-cell`.
    marks: () => matrixView(model, { layer: store?.layer ?? 0, labelOf: label }),
    feed,
    typing: () => typing.stats(now()),
    startTest,
    resetTest,
    get status() { return client.status; },
    paint() { painter.schedule(); },
    destroy() {
      dead = true;
      client.stop();
      painter.destroy();
      unsubscribe?.();
      stopTypingClock();
      element.innerHTML = "";
    },
  };
}
