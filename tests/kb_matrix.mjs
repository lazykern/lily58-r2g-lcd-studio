// WS7: the live matrix, without a browser.
//   node tests/kb_matrix.mjs          exits non-zero if any check fails
//
// Everything under test is pure or injected: the SSE decoder, the framing over raw text, the hold set and the
// ring of last keys, the highlight view, the typing test, the reconnect policy, the frame coalescer, and the
// stream client driven through a fake EventSource and a fake fetch. No jsdom, no DOM, no timers: the client
// takes its scheduler, so a reconnect is a function the test calls, not a 500 ms wait.

import { layoutCells } from "../studio/web/kb/grid.js";
import { mockState } from "../studio/web/kb/mock.js";
import { createStore } from "../studio/web/kb/store.js";
import {
  DEFAULT_TYPING_WINDOW_MS, FRAME_EVENTS, HELD_CLASS, HISTORY_LIMIT, LAST_CLASS, RECONNECT, cellId,
  classifyFailure, createCoalescer, createMatrixClient, createMatrixModel, createRing, createTypingTest,
  decodeFrame, holdKeys, matrixView, mountMatrix, parseFrame, parseSseChunk, reconnectDelay, storeKeycodeAt,
  wpmFrom,
} from "../studio/web/kb/matrix.js";

let failures = 0, checks = 0;
function ok(cond, msg) {
  checks++;
  if (cond) { console.log(`OK   ${msg}`); return; }
  failures++;
  console.log(`FAIL ${msg}`);
}
const eq = (actual, expected, msg) => {
  const same = JSON.stringify(actual) === JSON.stringify(expected);
  ok(same, `${msg}${same ? "" : ` (got ${JSON.stringify(actual)}, wanted ${JSON.stringify(expected)})`}`);
};
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const frame = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# cell ids are the grid's own ids");
const state = mockState();
const cells = layoutCells(state.geometry);
ok(cells.length > 0, `the mock board has cells to mark (${cells.length})`);
for (const cell of cells) {
  eq(cellId(cell.row, cell.col, 0), `${cell.row}:${cell.col}`, `cellId(${cell.row},${cell.col}) is the grid's data-cell`);
}
eq(new Set(cells.map((cell) => cellId(cell.row, cell.col))).size, cells.length, "one id per cell, so a mark cannot hit two keys");
eq(cellId(3, 4), "3:4", "the layer defaults to 0");
eq(cellId(3, 4, 2), "3:4", "the grid paints one layer, so the id stays layer-free");
eq(cellId(-1, 0), null, "a negative row is not a cell");
eq(cellId(1.5, 2), null, "a fractional column is not a cell");
eq(cellId(1, 2, -1), null, "a negative layer is not a paint");
eq(cellId("1", 2), null, "a string is not a row");
eq(holdKeys([[4, 5], [2, 3]]), [{ row: 2, col: 3, id: "2:3" }, { row: 4, col: 5, id: "4:5" }], "hold keys sort and carry ids");
eq(holdKeys("2,3"), [], "a non-array detail is no keys");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# SSE frames: one decoder for the wire");
const hello = decodeFrame("hello", JSON.stringify({ rows: 10, cols: 6, hz: 30, interval: 0.0333, pressed: [[0, 1], [2, 3]] }));
eq([hello.type, hello.rows, hello.cols, hello.hz], ["hello", 10, 6, 30], "hello carries the geometry and the rate");
eq(hello.pressed, [[0, 1], [2, 3]], "hello's `pressed` is the snapshot as [row, col] pairs");
eq(decodeFrame("hello", JSON.stringify({ rows: 10, cols: 6, pressed: [[0, 1], "nope", [1]] })).pressed, [[0, 1]],
  "malformed cells in a snapshot are dropped, not thrown");

// The trap: `pressed` is an array only in hello. Every later frame uses it as a count.
const press = decodeFrame("press", JSON.stringify({ event: "press", row: 3, col: 1, t: 1700, seq: 7, pressed: 2 }));
eq([press.type, press.row, press.col, press.t, press.seq, press.held], ["press", 3, 1, 1700, 7, 2], "a press edge decodes with its count");
eq(decodeFrame("release", JSON.stringify({ row: 3, col: 1, t: 1701, seq: 8, pressed: 1 })).type, "release", "a release edge decodes");
eq(decodeFrame("press", JSON.stringify({ row: 1 })), null, "a press without a column is not a frame");
eq(decodeFrame("ping", JSON.stringify({ t: 99, seq: 4, pressed: 0 })).type, "ping", "a heartbeat decodes");
const err = decodeFrame("error", JSON.stringify({ ok: false, error: "locked", status: 409, detail: [[2, 3]] }));
eq([err.type, err.status, err.error], ["error", 409, "locked"], "an error frame keeps the status and the sentence");
eq(err.keys, [{ row: 2, col: 3, id: "2:3" }], "an error frame's detail becomes hold keys");
eq(err.detail, [[2, 3]], "and the raw detail is kept for re-classification");
eq(decodeFrame("ping", "not json"), null, "a frame that is not JSON is dropped");
eq(decodeFrame("future-thing", JSON.stringify({ t: 1 })), null, "an unknown event is not mistaken for a key");
eq(decodeFrame("message", JSON.stringify({ row: 0, col: 0 })), null, "a nameless frame is ignored");

eq(parseFrame(frame("press", { row: 1, col: 2, t: 5, seq: 1, pressed: 1 })).row, 1, "parseFrame reads one frame of text");
eq(parseFrame(": keep-alive"), null, "an SSE comment is not a frame");
eq(parseFrame("data: {\"row\":1,\"col\":2}"), null, "data without an event name is not a frame");
eq(parseFrame("event: press\r\ndata: {\"row\":1,\"col\":2}\r\n\r\n").col, 2, "CRLF framing works");
eq(parseFrame('event: press\ndata: {"row":1,\ndata: "col":2}\n\n').col, 2, "repeated data lines are joined with a newline");
eq(parseFrame('event:hello\ndata:{"rows":10,"cols":6,"pressed":[]}').rows, 10, "one optional space after the colon is the rule");
eq(FRAME_EVENTS, ["hello", "press", "release", "ping", "error"], "the client listens for exactly the server's events");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# framing across chunks");
const stream = frame("hello", { rows: 10, cols: 6, hz: 30, pressed: [] })
  + frame("press", { row: 1, col: 2, t: 10, seq: 1, pressed: 1 })
  + frame("release", { row: 1, col: 2, t: 20, seq: 2, pressed: 0 });
const cut = stream.indexOf('"cols"');
const firstHalf = parseSseChunk("", stream.slice(0, cut));
eq(firstHalf.frames.map((f) => f.type), [], "a frame split across chunks is not emitted early");
ok(firstHalf.rest.startsWith("event: hello"), "the partial frame stays in the buffer");
const secondHalf = parseSseChunk(firstHalf.rest, stream.slice(cut));
eq(secondHalf.frames.map((f) => f.type), ["hello", "press", "release"], "the rest of the stream arrives once the chunk does");
eq(secondHalf.rest, "", "a stream that ends on a blank line leaves nothing behind");
eq(parseSseChunk("", "event: ping\ndata: {\"t\":1}").frames.length, 0, "an unterminated frame is held, not guessed");
eq(parseSseChunk("", frame("ping", { t: 1 })).frames.length, 1, "a terminated frame is emitted immediately");
eq(parseSseChunk("", frame("ping", { t: 1 }).replace(/\n/g, "\r\n")).frames.length, 1, "CRLF streams frame the same way");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the last-key ring is bounded");
const ring = createRing(3);
eq([ring.capacity, ring.size], [3, 0], "a fresh ring is empty");
for (const n of [1, 2, 3, 4, 5]) ring.push(n);
eq(ring.size, 3, "the ring stops growing at its capacity");
eq(ring.newest(), [5, 4, 3], "newest first, oldest overwritten");
eq(ring.newest(2), [5, 4], "newest takes a limit");
ring.push(6);
eq(ring.newest(), [6, 5, 4], "a full ring overwrites in place");
ring.clear();
eq([ring.size, ring.newest()], [0, []], "clear empties it");
eq(createRing(0).capacity, 1, "a zero capacity is not a division by zero");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the model: held cells and the key each one sends");
const store = createStore(state, { api: null });
const model = createMatrixModel({ rows: state.rows, cols: state.cols, historyLimit: 3, keycodeAt: storeKeycodeAt(store) });
eq(model.apply(decodeFrame("hello", JSON.stringify({ rows: 10, cols: 6, hz: 30, pressed: [[0, 0], [0, 1]] }))).count, 2,
  "hello seeds the hold set from the snapshot");
eq(model.held.map((cell) => cell.id), ["0:0", "0:1"], "the hold set is sorted by cell");
eq(model.history.length, 0, "cells that were already down are not history: nothing was seen to arrive");
eq(model.isHeld(0, 1), true, "isHeld reads the hold set");

const pressChange = model.apply(decodeFrame("press", JSON.stringify({ row: 1, col: 0, t: 100, seq: 1, pressed: 3 })));
eq(pressChange, { type: "press", row: 1, col: 0, changed: true, count: 3 }, "a press reports the change and the new count");
eq(model.history.length, 1, "a press enters the history");
const firstKey = model.history[0];
eq([firstKey.id, firstKey.code, firstKey.layer, firstKey.transparent], ["1:0", state.keymap[0][1][0], 0, false],
  "history carries the keycode the store says this cell sends");
eq(model.apply(decodeFrame("press", JSON.stringify({ row: 1, col: 0, t: 101, seq: 2, pressed: 3 }))).changed, false,
  "a repeated press for a cell already down is not a second strike");
eq(model.history.length, 1, "so it does not double the history either");

store.setLayer(1);
model.apply(decodeFrame("press", JSON.stringify({ row: 1, col: 1, t: 200, seq: 3, pressed: 4 })));
const through = model.history[0];
eq([through.id, through.transparent, through.layer, through.code], ["1:1", true, 0, state.keymap[0][1][1]],
  "a transparent key records what it actually sends, and the layer that answered");
eq(store.layer, 1, "resolving a pressed key does not move the editor's layer");
store.setLayer(0);

eq(model.apply(decodeFrame("release", JSON.stringify({ row: 1, col: 0, t: 300, seq: 4, pressed: 3 }))),
  { type: "release", row: 1, col: 0, changed: true, count: 3 }, "a release leaves the hold set");
eq(model.isHeld(1, 0), false, "and is no longer down");
eq(model.apply(decodeFrame("release", JSON.stringify({ row: 5, col: 5, t: 301, seq: 5, pressed: 3 }))).changed, false,
  "a release for a cell that was not down changes nothing");
eq([model.lastSeq, model.count], [5, 3], "the model tracks the stream's sequence and the count");
eq(model.apply(decodeFrame("ping", JSON.stringify({ t: 400, seq: 6, pressed: 3 }))).type, "ping", "a ping is a no-op frame");
eq(model.apply(null), null, "an unknown input is ignored");

const pressed = [];
for (const col of [2, 3, 4, 5]) pressed.push(model.apply(decodeFrame("press", JSON.stringify({ row: 2, col, t: 500 + col, seq: 10 + col, pressed: 4 }))).count);
eq(pressed, [4, 5, 6, 7], "the count follows the hold set");
eq(model.history.length, 3, "the history stays inside its limit");
eq(model.history.map((entry) => entry.id), ["2:5", "2:4", "2:3"], "the newest key is first and the oldest is gone");

model.apply(decodeFrame("hello", JSON.stringify({ rows: 10, cols: 6, hz: 25, pressed: [[9, 0]] })));
eq([model.count, model.isHeld(9, 0), model.isHeld(0, 0)], [1, true, false], "a reconnect's hello replaces the hold set");
eq([model.history.length, model.hz], [3, 25], "history survives a reconnect and the rate is updated");

const blind = createMatrixModel();
blind.apply(decodeFrame("press", JSON.stringify({ row: 0, col: 0, t: 1, seq: 1, pressed: 1 })));
eq([blind.held[0].code, blind.held[0].layer], [null, null], "a model with no keycode source still holds cells");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# matrixView: what the DOM should mark");
const labels = (code) => (code === state.keymap[0][1][0] ? "Q" : `0x${Number(code).toString(16).padStart(4, "0")}`);
const view = matrixView(model, { layer: 0, labelOf: labels });
eq(view.ids, ["9:0"], "only the cells down right now are marked");
eq(view.mark, HELD_CLASS, "the view names the class to add");
eq(view.lastMark, LAST_CLASS, "and the class for the newest strike");
eq(view.status, "1 key down", "the status line is singular for one key");
eq(view.empty, false, "a view with marks is not empty");
eq(view.cells[0].id, `${9}:${0}`, "a cell carries its data-cell id");
eq(view.cells.every((cell) => cells.some((board) => `${board.row}:${board.col}` === cell.id)), true,
  "every marked id belongs to a cell the grid renders");

const busy = matrixView({ held: model.held, history: model.history }, { labelOf: labels, historyLimit: 2 });
eq(busy.history.length, 2, "the history limit is the view's, not the model's");
eq(busy.history[0].id, "2:5", "history is newest first");
eq(busy.last, "2:5", "the last key is the newest press");
eq(busy.lastHeld, "2:5", "with nothing from the history still down, lastHeld falls back to the newest press");
const releasedTop = matrixView({
  held: [{ row: 1, col: 1, code: 0x04, t: 2 }],
  history: [{ row: 0, col: 0, code: 0x05, t: 3 }, { row: 1, col: 1, code: 0x04, t: 2 }],
});
eq([releasedTop.last, releasedTop.lastHeld], ["0:0", "1:1"], "the last key pressed and the last one still down can differ");
eq(busy.history.map((entry) => entry.state), ["released", "released"], "a released entry says so");
eq(busy.cells[0].state, "held", "a live cell says held");

const many = matrixView({
  held: [{ row: 1, col: 1, code: state.keymap[0][1][0], layer: 0, transparent: false, t: 1 },
    { row: 0, col: 0, code: 0x0001, layer: 1, transparent: true, t: 2 }],
  history: [],
}, { labelOf: labels });
eq(many.ids, ["0:0", "1:1"], "held cells are sorted by cell, not by arrival");
eq(many.status, "2 keys down", "the status line is plural for two");
eq(many.cells[1].label, "Q", "the caller's labelOf names the key");
eq(many.cells[0].transparent, true, "transparency is carried through for styling");
eq(matrixView({ held: [], history: [] }).status, "No keys down", "an idle board says nothing is down");
eq(matrixView({ held: [], history: [] }, { labelOf: labels }).empty, true, "and is empty");
eq(matrixView({ held: [{ row: 0, col: 0, code: null, layer: null, transparent: false }], history: [] }).cells[0].label, "",
  "a cell with no keycode has no label");
eq(matrixView(null).cells, [], "a missing input is an empty view");
eq(HISTORY_LIMIT >= 12, true, `the default history is long enough to be useful (${HISTORY_LIMIT})`);

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the typing test");
eq(wpmFrom(5, 60000), 1, "5 characters in a minute is 1 WPM (5 chars = 1 word)");
eq(wpmFrom(10, 3000), 40, "10 keystrokes in 3 s is 40 WPM");
eq(wpmFrom(250, 60000), 50, "250 keystrokes in a minute is 50 WPM");
eq(wpmFrom(0, 1000), 0, "no keystrokes is no speed");
eq(wpmFrom(5, 0), 0, "zero elapsed time cannot divide by zero");
eq(wpmFrom(5, -1), 0, "negative time is not a speed");

let clock = 1000;
const typing = createTypingTest({ windowMs: 6000, now: () => clock });
eq(typing.stats(), { running: false, done: false, startedAt: null, keys: 0, elapsedMs: 0, wpm: 0, remainingMs: 6000, windowMs: 6000 },
  "an untouched test reports nothing");
eq(typing.record(clock), true, "the first keystroke starts the clock");
for (let i = 1; i < 10; i++) typing.record(clock + i * 300);
eq([typing.keys, typing.startedAt], [10, 1000], "every keystroke inside the window counts");
const midway = typing.stats(1000 + 3000);
eq([midway.keys, midway.elapsedMs, midway.wpm, midway.running], [10, 3000, 40, true], "WPM follows the elapsed window");
eq(midway.remainingMs, 3000, "and the time left is reported");
const ended = typing.stats(1000 + 6000);
eq([ended.done, ended.running, ended.elapsedMs, ended.wpm], [true, false, 6000, 20], "the window closes on its own");
eq(typing.record(1000 + 6001), false, "a keystroke after the window is not counted");
eq(typing.keys, 10, "so the count stays where it was");
typing.reset();
eq([typing.keys, typing.startedAt, typing.stats(2000).running], [0, null, false], "reset clears the run");

const short = createTypingTest({ windowMs: 2000, now: () => clock });
clock = 5000;
short.record(clock);
clock = 5500;
short.record(clock);
eq(short.finish(clock).wpm, 48, "finishing early scores the window that was actually typed");
eq([short.done, short.running], [true, false], "a finished test is done, not running");
eq(createTypingTest({ windowMs: 0 }).windowMs, DEFAULT_TYPING_WINDOW_MS, "a nonsense window falls back to the default");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the reconnect policy");
eq(reconnectDelay(0, { random: () => 0.5 }), RECONNECT.base, "the first retry waits the base delay");
eq(reconnectDelay(1, { random: () => 0.5 }), RECONNECT.base * 2, "and then doubles");
eq(reconnectDelay(2, { random: () => 0.5 }), RECONNECT.base * 4, "and doubles again");
ok(reconnectDelay(3, { random: () => 0.5 }) > reconnectDelay(2, { random: () => 0.5 }), "the delay grows with each attempt");
eq(reconnectDelay(40, { random: () => 0.5 }), RECONNECT.max, "a long outage is capped, not exponential forever");
const low = reconnectDelay(4, { random: () => 0 });
const high = reconnectDelay(4, { random: () => 1 });
ok(low < high, "jitter spreads simultaneous retries apart");
ok(low >= RECONNECT.base && high <= RECONNECT.max, "jitter never leaves the policy's bounds");
eq(reconnectDelay(-3, { random: () => 0.5 }), RECONNECT.base, "a negative attempt is treated as the first");
eq(reconnectDelay(0, { base: 100, random: () => 0.5 }), 100, "the base is configurable");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# classifyFailure: what stops and what retries");
const locked = classifyFailure({ status: 409, payload: { error: "reading the matrix needs an unlocked keyboard", detail: [[2, 3], [4, 5]] } });
eq([locked.retry, locked.reason, locked.keys.map((k) => k.id)], [false, "locked", ["2:3", "4:5"]],
  "a locked 409 stops the loop and carries the keys to hold");
ok(locked.message.includes("unlocked keyboard"), "and keeps the server's sentence");
const missing = classifyFailure({ status: 409, payload: { error: "no keyboard session" } });
eq([missing.retry, missing.reason], [true, "unavailable"], "a 409 without keys is a missing keyboard, which can come back");
eq(classifyFailure({ status: 429 }).reason, "limited", "too many streams is a retry, not a stop");
eq(classifyFailure({ status: 429 }).retry, true, "and it does retry");
eq(classifyFailure({ status: 0 }).reason, "down", "no answer at all is a network failure");
eq(classifyFailure({ status: 503 }).retry, true, "a server error retries");
eq(classifyFailure({ status: 404 }).retry, false, "a request the server will never accept does not");
eq(classifyFailure({ status: 200 }).reason, "closed", "a 200 from the state probe means the stream was cut, so retry");
eq(classifyFailure({ status: 200 }).message.length > 0, true, "every verdict has a sentence to show");
eq(classifyFailure().retry, true, "an empty verdict is still a retry");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# frames arriving faster than a paint coalesce into one");
const queued = [];
let paints = 0;
const coalescer = createCoalescer({
  paint: () => { paints++; },
  raf: (fn) => { queued.push(fn); return queued.length; },
  cancel: () => {},
});
eq(coalescer.schedule(), true, "the first frame asks for a paint");
for (let i = 0; i < 24; i++) coalescer.schedule();
eq(queued.length, 1, "25 frames ask for exactly one animation frame");
eq(paints, 0, "nothing paints before the frame runs");
eq(coalescer.pending, true, "the view is dirty");
queued[0]();
eq(paints, 1, "the paint reads the model once, with every frame already in it");
eq([coalescer.pending, coalescer.runs], [false, 1], "and clears the dirty flag");
coalescer.schedule();
eq(queued.length, 2, "the next frame schedules again");
coalescer.flush();
eq(paints, 2, "flush paints now");
queued[1]();
eq(paints, 2, "and the frame that was cancelled does not paint twice");
coalescer.schedule();
coalescer.destroy();
queued[2]?.();
eq(paints, 2, "a destroyed coalescer paints nothing");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the stream client, through a fake EventSource");
class FakeEventSource {
  constructor(url) { this.url = url; this.handlers = new Map(); this.closed = false; FakeEventSource.made.push(this); }
  addEventListener(name, fn) {
    if (!this.handlers.has(name)) this.handlers.set(name, []);
    this.handlers.get(name).push(fn);
  }
  emit(name, data) {
    const text = typeof data === "string" ? data : JSON.stringify(data);
    for (const fn of this.handlers.get(name) || []) fn({ type: name, data: text });
  }
  fail() { this.onerror?.({ type: "error" }); }
  close() { this.closed = true; }
}
FakeEventSource.made = [];
const reply = (status, payload) => ({ ok: status >= 200 && status < 300, status, json: async () => payload });
const retries = () => {
  const calls = [];
  return { calls, schedule: (fn, ms) => { calls.push({ fn, ms }); return calls.length; }, cancel: () => {} };
};

const frames = [];
const statuses = [];
const sched = retries();
const client = createMatrixClient({
  EventSourceImpl: FakeEventSource, fetchImpl: async () => reply(200, { rows: 10, cols: 6, pressed: [] }),
  onFrame: (f) => frames.push(f), onStatus: (s) => statuses.push(s),
  schedule: sched.schedule, cancel: sched.cancel, random: () => 0.5,
});
eq(client.status, "idle", "a fresh client is idle");
eq(client.url(), "/api/kb/matrix/stream", "the stream URL is the contract's");
client.start();
const stream1 = FakeEventSource.made.at(-1);
eq(stream1.url, "/api/kb/matrix/stream", "start opens the stream");
eq(client.status, "connecting", "and says it is connecting");
for (const name of FRAME_EVENTS) ok((stream1.handlers.get(name) || []).length === 1, `the client listens for ${name}`);
stream1.emit("hello", { rows: 10, cols: 6, hz: 30, interval: 0.0333, pressed: [] });
eq(client.status, "open", "hello means the stream is open");
eq(statuses.at(-1).status, "open", "and the pane hears about it");
stream1.emit("press", { row: 1, col: 2, t: 10, seq: 1, pressed: 1 });
stream1.emit("ping", { t: 11, seq: 2, pressed: 1 });
eq(frames.map((f) => f.type), ["hello", "press", "ping"], "every frame reaches onFrame");
stream1.emit("press", "{not json");
eq(frames.length, 3, "a corrupt frame is dropped instead of throwing");
eq(createMatrixClient({ hz: 40 }).url(), "/api/kb/matrix/stream?hz=40", "the rate is passed as a query parameter");

client.stop();
eq([stream1.closed, client.status], [true, "idle"], "stop closes the source and goes quiet");

// The lock: EventSource cannot see the 409, so the state endpoint is what turns it into a sentence.
FakeEventSource.made = [];
const lockedSched = retries();
let probes = 0;
const lockedClient = createMatrixClient({
  EventSourceImpl: FakeEventSource,
  fetchImpl: async () => { probes++; return reply(409, { ok: false, error: "reading the matrix needs an unlocked keyboard", detail: [[2, 3], [4, 5]] }); },
  onStatus: () => {}, schedule: lockedSched.schedule, cancel: lockedSched.cancel, random: () => 0.5,
});
lockedClient.start();
const lockedStream = FakeEventSource.made.at(-1);
lockedStream.fail();
await tick();
eq([lockedClient.status, lockedClient.reason], ["locked", "locked"], "a locked keyboard stops the client");
eq(lockedClient.keys.map((k) => k.id), ["2:3", "4:5"], "and carries the keys to hold, so the dialog needs no prose");
eq(lockedStream.closed, true, "the source is closed, so EventSource does not retry behind our back");
eq(lockedSched.calls.length, 0, "a locked keyboard is not retried");
eq(probes, 1, "the reason came from exactly one state probe");
eq(lockedClient.start(), true, "a lock can still be retried by hand once the keys are held");
eq(FakeEventSource.made.length, 2, "and that opens a fresh stream");

// Everything else backs off.
FakeEventSource.made = [];
const retrySched = retries();
const retryClient = createMatrixClient({
  EventSourceImpl: FakeEventSource, fetchImpl: async () => reply(200, { rows: 10, cols: 6, pressed: [] }),
  onStatus: () => {}, schedule: retrySched.schedule, cancel: retrySched.cancel, random: () => 0.5,
});
retryClient.start();
FakeEventSource.made.at(-1).fail();
await tick();
eq([retryClient.status, retryClient.reason], ["retrying", "closed"], "a cut stream retries");
eq(retrySched.calls.length, 1, "with one scheduled attempt");
eq(retrySched.calls[0].ms, RECONNECT.base, "after the base delay");
retrySched.calls[0].fn();
eq([FakeEventSource.made.length, retryClient.status], [2, "connecting"], "the retry opens a new stream");
FakeEventSource.made.at(-1).emit("hello", { rows: 10, cols: 6, hz: 30, pressed: [] });
eq([retryClient.status, retryClient.attempt], ["open", 0], "a successful reconnect resets the backoff");

// An error frame is a verdict the server already gave: no probe needed.
FakeEventSource.made = [];
const frameSched = retries();
let frameProbes = 0;
const frameClient = createMatrixClient({
  EventSourceImpl: FakeEventSource,
  fetchImpl: async () => { frameProbes++; return reply(200, {}); },
  onStatus: () => {}, schedule: frameSched.schedule, cancel: frameSched.cancel, random: () => 0.5,
});
frameClient.start();
const frameStream = FakeEventSource.made.at(-1);
frameStream.emit("error", { ok: false, error: "reading the matrix needs an unlocked keyboard", status: 409, detail: [[1, 1]] });
eq([frameClient.status, frameClient.keys.map((k) => k.id)], ["locked", ["1:1"]], "an error frame stops the loop with its keys");
eq(frameProbes, 0, "and costs no probe, because the frame already said why");
eq(frameStream.closed, true, "the stream the server ended is closed on our side too");

FakeEventSource.made = [];
const limitedSched = retries();
const limitedClient = createMatrixClient({
  EventSourceImpl: FakeEventSource, fetchImpl: async () => reply(200, {}),
  onStatus: () => {}, schedule: limitedSched.schedule, cancel: limitedSched.cancel, random: () => 0.5,
});
limitedClient.start();
FakeEventSource.made.at(-1).emit("error", { ok: false, error: "too many matrix streams are open", status: 429 });
eq([limitedClient.status, limitedSched.calls.length], ["retrying", 1], "429 is a retry, not a dead end");

// A cap on attempts is what turns a permanent failure into a sentence instead of a busy loop.
FakeEventSource.made = [];
const cappedSched = retries();
const cappedClient = createMatrixClient({
  EventSourceImpl: FakeEventSource, fetchImpl: async () => reply(200, {}), retry: { maxAttempts: 2 },
  schedule: cappedSched.schedule, cancel: cappedSched.cancel, random: () => 0.5,
});
cappedClient.start();
FakeEventSource.made.at(-1).fail();
await tick();
cappedSched.calls.at(-1).fn();
FakeEventSource.made.at(-1).fail();
await tick();
cappedSched.calls.at(-1).fn();
FakeEventSource.made.at(-1).fail();
await tick();
eq(cappedClient.status, "stopped", "after maxAttempts the client stops retrying");
ok(cappedClient.message.includes("gave up"), "and says it gave up rather than pretending to be live");
eq(cappedSched.calls.length, 2, "exactly maxAttempts retries were scheduled");

const noSource = createMatrixClient({ EventSourceImpl: false, fetchImpl: null });
eq(noSource.start(), false, "without EventSource there is no stream");
eq([noSource.status, noSource.reason], ["unsupported", "unsupported"], "and the pane is told why");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the mount is a wiring step, not a rewrite");
ok(typeof mountMatrix === "function", "mountMatrix is exported");
eq(mountMatrix.length, 1, "it takes an options object (and tolerates a positional root)");
ok(typeof globalThis.document === "undefined", "importing matrix.js needed no DOM, so the pane and the test load it the same way");

// ---------------------------------------------------------------------------------------------------------------
console.log(`\n${failures ? `${failures} of ${checks} checks FAILED` : `all ${checks} checks passed`}`);
process.exit(failures ? 1 : 0);
