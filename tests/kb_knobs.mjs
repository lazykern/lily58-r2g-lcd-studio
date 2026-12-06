// Knobs and layout options: the two editor surfaces the keycap grid cannot express, without a browser.
//   node tests/kb_knobs.mjs          exits non-zero if any check fails
//
// Everything asserted here is a pure function or a DOM-free controller -- the knob model, the layout
// option bitfield (checked against studio/vial/definition.py's pack_options/unpack_options rule), the
// shift preview, and the two state machines that must never report success before the API answers. The
// mounts are only checked for existing: rendering them is tests/test_ui.mjs's job.

import { mockState, MOCK_CATALOG } from "../studio/web/kb/mock.js";
import { codeIndex } from "../studio/web/kb/tray.js";
import { validateState } from "../studio/web/kb/api.js";
import { KC_NO } from "../studio/web/kb/store.js";
import {
  DIR_CCW, DIR_CW, KNOB_DIRECTIONS, createKnobsApi, createKnobsController, defaultLabelOf, directionModel,
  encoderCellKey, encoderCells, encoderIndices, knobCards, knobModel, mountKnobs, rawKeycode, resolveKnobsApi,
} from "../studio/web/kb/knobs.js";
import {
  choiceText, clampChoice, createOptionsApi, createOptionsController, layoutOptionState, layoutPreview,
  mountOptions, normalizeOption, optionModel, packOptions, previewRect, resolveOptionsApi, unpackOptions,
  withChoice,
} from "../studio/web/kb/options.js";

let failures = 0, checks = 0;
function ok(cond, msg) {
  checks++;
  if (cond) { console.log(`OK   ${msg}`); return; }
  failures++;
  console.log(`FAIL ${msg}`);
}
function eq(actual, expected, msg) {
  const same = JSON.stringify(actual) === JSON.stringify(expected);
  ok(same, `${msg}${same ? "" : ` (got ${JSON.stringify(actual)}, wanted ${JSON.stringify(expected)})`}`);
}
function throws(fn, msg) {
  try { fn(); ok(false, `${msg} (it did not throw)`); } catch { ok(true, msg); }
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const codes = codeIndex(MOCK_CATALOG);
const labelOf = (code) => {
  const hit = codes.get(code);
  return hit ? hit.label : defaultLabelOf(code);
};

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# knobs: geometry, cells and the two directions");
eq([DIR_CW, DIR_CCW], [0, 1], "direction 0 is clockwise, 1 is counter-clockwise, as the firmware takes them");
eq(KNOB_DIRECTIONS.map((entry) => [entry.direction, entry.key]), [[0, "cw"], [1, "ccw"]], "the direction table keys the map's own order");
ok(KNOB_DIRECTIONS.every((entry) => entry.label.length > 4), "every direction has a label a human can read");
ok(typeof mountKnobs === "function" && typeof mountOptions === "function", "both mounts are exported functions");

const state = mockState();
eq(validateState(state), [], "the mock snapshot still satisfies the state contract these panels read");
eq(encoderIndices(state), [0, 1], "the two knob indices come from geometry and the encoder count");
const cells = encoderCells(state);
eq([...cells.keys()], [0, 1], "one cell per knob, not one per direction entry");
ok(cells.get(0).x < cells.get(1).x, "the cells keep their geometry, so the panel can name where a knob is");
eq(encoderIndices({ encoders: 3 }), [0, 1, 2], "a snapshot that only carries the count still yields cards");
eq(encoderIndices({ geometry: { keys: [{ encoder: 2, index: 2 }] } }), [2], "and geometry without a count does too");
eq(encoderIndices({}), [], "no encoders means no cards");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# knobs: unassigned is not KC_NO");
eq([rawKeycode(state.encoder_map, 0, 0, 0), rawKeycode(state.encoder_map, 0, 0, 1)], [0xa8, 0xa9], "the mock map reads back");
eq(rawKeycode(state.encoder_map, 0, 1, 0), null, "a knob the map never listed is absent, not zero");
eq(rawKeycode(state.encoder_map, 3, 0, 0), null, "so is a layer the map never filled");
eq(rawKeycode([[[0, 0xa9], [0x28, null]]], 0, 1, 1), null, "a null half of a pair is absent too");

const unassigned = directionModel(null, { direction: DIR_CCW, labelOf });
const assignedNo = directionModel(KC_NO, { direction: DIR_CCW, labelOf });
eq([unassigned.assigned, unassigned.label, unassigned.state], [false, "unassigned", "unassigned"], "an absent cell says unassigned");
eq([assignedNo.assigned, assignedNo.label, assignedNo.isNo], [true, "None", true], "KC_NO is assigned, and reads as None");
ok(unassigned.label !== assignedNo.label, "the two are visibly different, which is the whole point");
eq(directionModel(0xa8, { direction: DIR_CW, labelOf, pending: true }).state, "pending", "pending rides on top of an assignment");
eq(directionModel(0xa8, { direction: DIR_CW, labelOf, pending: true }).label, "Mute", "without changing the keycode on screen");
eq(directionModel(0xa8, { direction: DIR_CW, labelOf, error: "refused" }).state, "error", "an error outranks pending");
eq(defaultLabelOf(0x1234), "0x1234", "an unnamed keycode still has a label");
eq(defaultLabelOf(0x0001), "Transparent", "KC_TRNS is named");
eq(defaultLabelOf(0x0000), "None", "and KC_NO is None, never unassigned");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# knobs: one card per knob, both directions of the current layer");
const layer0 = knobModel(state, { layer: 0, labelOf });
eq(layer0.count, 2, "two knobs");
eq(layer0.cards.map((card) => card.title), ["Knob 1", "Knob 2"], "cards are named in index order");
eq(layer0.cards[0].directions.map((entry) => [entry.direction, entry.keycode, entry.label]),
  [[0, 0xa8, "Mute"], [1, 0xa9, "Volume up"]], "knob 1 lists clockwise then counter-clockwise");
eq(layer0.cards[1].directions.map((entry) => entry.assigned), [false, false], "knob 2 is unassigned: the mock map only filled one pair");
eq(layer0.unassigned, 2, "the panel can say how many directions have no assignment");
ok(validateState({ ...state, layers: 4 }), "sanity: the snapshot still has four layers to page through");
eq(knobModel(state, { layer: 2, labelOf }).unassigned, 4, "a layer the map never filled is entirely unassigned");
eq(knobModel(state, { layer: 2, labelOf }).cards[0].directions[0].state, "unassigned", "and says so per direction");
const mixed = knobCards({ ...state, encoder_map: [[[KC_NO, 0x28], [0x29, null]]] }, { layer: 0, labelOf });
eq(mixed[0].directions.map((entry) => [entry.label, entry.isNo, entry.assigned]),
  [["None", true, true], ["Enter", false, true]], "KC_NO and a real keycode are both assignments");
eq(mixed[1].directions[1].label, "unassigned", "a missing half stays unassigned next to an assigned one");
const named = knobCards(state, { layer: 0, labelOf: defaultLabelOf });
eq(named[0].directions[0].label, "0x00a8", "with no catalogue the label falls back to hex, not to a crash");
eq(knobCards(state, { layer: 0, labelOf, pending: new Set([encoderCellKey(0, 0, 1)]) })[0].directions[1].state,
  "pending", "a pending cell can be handed in as a set, which is what the controller keeps");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# knobs: a write is pending until the keyboard answers");
const sent = [];
const gates = [];
const scripted = { setEncoder: (args) => { sent.push(args); const gate = deferred(); gates.push(gate); return gate.promise; } };
const controller = createKnobsController({ api: scripted, state });
eq(controller.raw(0, 0, 0), 0xa8, "the controller starts from the snapshot's map");
const inflight = controller.assign(0, 0, 0, 0x04);
eq(sent, [{ layer: 0, index: 0, direction: 0, keycode: 0x04 }], "one request, addressed by layer/index/direction");
ok(controller.isPending(0, 0, 0), "the cell is pending while the answer is in flight");
eq(controller.raw(0, 0, 0), 0xa8, "the old keycode stays on screen until the keyboard answers");
eq(controller.notice(0, 0, 0), null, "and nothing claims success");
eq(controller.model({ layer: 0, labelOf }).cards[0].directions[0].state, "pending", "the model shows the pending state");
const overlapping = await controller.assign(0, 0, 0, 0x05);
eq([overlapping.ok, sent.length], [false, 1], "a second write to the same direction is refused, not stacked");
const parallel = controller.assign(0, 1, 0, 0x06);
ok(controller.isPending(0, 0, 0) && controller.isPending(0, 1, 0), "a different cell may be written while one is in flight");

gates[0].resolve({ ok: true, applied: 1, skipped: 0, rejected: [], value: 0x04 });
gates[1].resolve({ ok: true, applied: 1, skipped: 0, rejected: [], value: 0x06 });
const answer = await inflight;
const parallelAnswer = await parallel;
eq([answer.ok, answer.value], [true, 4], "the answer reports the read-back value");
eq([parallelAnswer.ok, parallelAnswer.value], [true, 6], "each answer belongs to the cell it was sent for");
eq([controller.raw(0, 1, 0), controller.raw(0, 0, 0)], [6, 4], "and lands there, both at once");
eq(controller.raw(0, 0, 0), 4, "and only now does the model change");
eq(controller.notice(0, 0, 0).kind, "ok", "with the success notice the row shows");

const kept = deferred();
const keeper = createKnobsController({ api: { setEncoder: () => kept.promise }, state });
const keptRun = keeper.assign(0, 0, 0, 0x04);
kept.resolve({ ok: true, applied: 1, value: 0x29, rejected: [] });
const keptAnswer = await keptRun;
eq(keeper.raw(0, 0, 0), 0x29, "a firmware that keeps a different keycode wins the argument");
eq(keptAnswer.ok, false, "and the write is not reported as success");
eq(keptAnswer.error, "the keyboard kept a different keycode", "the row says why");

const refused = createKnobsController({
  api: { setEncoder: async () => ({ ok: false, applied: 0, rejected: [{ layer: 0, index: 0, direction: 0, keycode: 0x04, read: 0x33, reason: "the keyboard did not keep this value" }] }) },
  state,
});
const refusedAnswer = await refused.assign(0, 0, 0, 0x04);
eq(refused.raw(0, 0, 0), 0x33, "a refusal adopts the read-back the session reported");
eq(refusedAnswer.error, "the keyboard did not keep this value", "and carries the session's reason, not prose of our own");

const broken = createKnobsController({ api: { setEncoder: async () => ({ ok: false, error: "the keyboard is locked" }) }, state });
const brokenAnswer = await broken.assign(0, 0, 0, 0x04);
eq(broken.raw(0, 0, 0), 0xa8, "a failed request leaves the map alone");
eq([brokenAnswer.ok, brokenAnswer.error], [false, "the keyboard is locked"], "and the locked sentence reaches the row");

const throwing = createKnobsController({ api: { setEncoder: async () => { throw new Error("boom"); } }, state });
eq((await throwing.assign(0, 0, 0, 0x04)).error, "boom", "a throwing writer becomes an error, not an unhandled rejection");

const guardCalls = [];
const guard = createKnobsController({ api: { setEncoder: async (args) => { guardCalls.push(args); return { ok: true, value: args.keycode }; } }, state });
eq((await guard.assign(0, 0, 0, 0x10000)).ok, false, "a keycode wider than 16 bits is refused before any request");
eq((await guard.assign(0, 0, 2, 0x04)).ok, false, "so is a direction that is neither 0 nor 1");
eq((await guard.assign(9, 0, 0, 0x04)).ok, false, "so is a layer outside the keyboard");
eq((await guard.assign(0, 0, 0, "KC_A")).ok, false, "and a keycode that is not a number");
eq(guardCalls.length, 0, "none of those reached the wire");

// The map is per layer: writing layer 2 must not touch layer 0.
const layered = createKnobsController({ api: { setEncoder: async ({ keycode }) => ({ ok: true, applied: 1, value: keycode }) }, state });
const layerMap = await layered.assign(2, 1, 1, 0x2c);
eq(layerMap.ok, true, "a write to an empty layer is accepted");
eq(layered.raw(2, 1, 1), 0x2c, "and lands on that layer's encoder");
eq(layered.raw(0, 0, 0), 0xa8, "leaving layer 0 exactly as it was");
eq(layered.raw(2, 1, 0), null, "the other direction of that knob is still unassigned, not KC_NO");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# knobs: the client speaks POST /api/kb/encoder");
const posted = [];
const live = createKnobsApi({
  fetchImpl: async (url, init = {}) => {
    posted.push([init.method, url, JSON.parse(init.body || "null")]);
    return { ok: true, status: 200, json: async () => ({ ok: true, applied: 1, skipped: 0, rejected: [], value: 0x04 }) };
  },
});
eq(live.mode, "live", "a fetch implementation means live mode");
eq((await live.setEncoder({ layer: 1, index: 0, direction: 1, keycode: 4 })).value, 4, "the answer is passed through");
eq(posted, [["POST", "/api/kb/encoder", { layer: 1, index: 0, direction: 1, keycode: 4 }]],
  "the body is exactly the four arguments the session's set_encoder takes");

const locked = createKnobsApi({
  fetchImpl: async () => ({ ok: false, status: 409, json: async () => ({ ok: false, error: "hold these keys to unlock", detail: [[1, 2]] }) }),
});
const lockedAnswer = await locked.setEncoder({ layer: 0, index: 0, direction: 0, keycode: 4 });
eq([lockedAnswer.ok, lockedAnswer.error, lockedAnswer.detail], [false, "hold these keys to unlock", [[1, 2]]],
  "a 409 keeps the session's sentence and its machine-readable detail");

const offline = createKnobsApi({ live: false, state });
const offlineAnswer = await offline.setEncoder({ layer: 0, index: 0, direction: 0, keycode: 0x04 });
eq([offlineAnswer.ok, offlineAnswer.value, offlineAnswer.mock], [true, 4, true], "mock mode answers as if a keyboard did");
eq(offline.map[0][0], [4, 0xa9], "and remembers the write, so a redraw agrees with itself");
eq(offline.mode, "mock", "and says it is mock");
eq(resolveKnobsApi({ mode: "live" }).mode, "live", "a pane api in live mode gets a live writer");
eq(resolveKnobsApi({ mode: "mock" }).mode, "mock", "a pane api in mock mode gets a mock one");
const own = { setEncoder: async () => ({ ok: true, value: 1 }) };
ok(resolveKnobsApi(own) === own, "a caller that already has an encoder writer keeps it");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# options: the bitfield is VIA's (MSB-first, first option highest)");
const mockOptions = layoutOptionState(state).options;
eq(mockOptions.map((option) => [option.index, option.type, option.bits]), [[0, "bool", 1], [1, "select", 1]],
  "a bool is one bit, a two-choice select is one bit, and the index is the packing position");
eq(mockOptions[1].choices, ["ANSI", "ISO"], "select choices are the labels vial.json gives");
eq(layoutOptionState(state).packed, 1, "the snapshot's packed integer is the starting point");
eq(unpackOptions(1, mockOptions), [0, 1], "0x01 is 'Left Encoder off, Split Backspace ISO'");
eq(packOptions([0, 1], mockOptions), 1, "and packing it back gives the same integer (the round trip VIA relies on)");
eq(packOptions([1, 0], mockOptions), 2, "the first option is the high bit, not the low one");
eq(packOptions([true, true], mockOptions), 3, "a UI checkbox boolean packs like the integer it means");
eq(unpackOptions(0, mockOptions), [0, 0], "zero is the default choice of every option");

// definition.py: bits = (choices - 1).bit_length(); pack(values) = shift the accumulator left per option.
const wide = [
  { index: 0, type: "bool", title: "Case", bits: 1 },
  { index: 1, type: "select", title: "Number of rows", choices: ["4", "5", "6", "7"], bits: 2 },
  { index: 2, type: "select", title: "Caps", choices: ["Normal", "Stepped"], bits: 1 },
];
eq(wide.map((option) => normalizeOption(option).bits), [1, 2, 1], "bits come from the definition when it is there");
eq(normalizeOption({ type: "select", choices: ["a", "b", "c", "d", "e"], title: "5" }).bits, 3,
  "(choices - 1).bit_length() for five choices is three bits");
eq(normalizeOption({ type: "select", choices: ["only"], title: "one" }).bits, 0, "a select with one choice occupies no bits, as definition.py says");
eq(packOptions([1, 3, 1], wide), 15, "pack_options([1, 3, 1]) is 15 in definition.py, and here");
eq(unpackOptions(15, wide), [1, 3, 1], "unpacking walks the list backwards from the low bits");
eq(unpackOptions(packOptions([0, 0, 0], wide), wide), [0, 0, 0], "the all-zero bitfield round trips");
eq(unpackOptions(0xffffffff, wide), [1, 3, 1], "bits above the last option are ignored, not mistaken for choices");
eq(unpackOptions(0, []), [], "a keyboard with no options unpacks to no choices");
eq(packOptions([], []), 0, "and packs to zero");
throws(() => packOptions([1], wide), "a short value list is a programming error");
throws(() => packOptions([1, 4, 1], wide), "a choice that does not fit its bits is refused");
throws(() => packOptions([1, 3, 1.5], wide), "a fractional choice is refused");
throws(() => unpackOptions(-1, wide), "a negative bitfield is refused");
eq(withChoice([0, 1, 0], wide[1], 2), [0, 2, 0], "withChoice sets one position and leaves the rest");
eq(withChoice([0, 1, 0], wide[1], 9), [0, 3, 0], "a select clamps to its last choice");
eq(withChoice([0, 1, 0], wide[1], -3), [0, 0, 0], "and to its first");
eq(clampChoice({ type: "bool" }, true), 1, "a bool clamps to 0 or 1");
eq(clampChoice({ type: "bool" }, 7), 1, "whatever a stray value says");
eq(choiceText(wide[1], 2), "6", "a select's value reads as its label");
eq(choiceText({ type: "bool" }, 0), "off", "and a bool as on/off, which no screen reader has to infer");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# options: the rows come from the packed integer");
const rows = optionModel({ options: state.geometry.options, packed: 1 });
eq(rows.map((option) => [option.title, option.value, option.valueText]), [["Left Encoder", 0, "off"], ["Split Backspace", 1, "ISO"]],
  "one row per option, with the current choice already resolved");
eq(rows.map((option) => option.status), ["idle", "idle"], "nothing is pending on a fresh model");
eq(optionModel({ options: state.geometry.options, packed: 1, pending: new Set([1]) })[1].status, "pending",
  "a pending option is reported per option, not per panel");
eq(optionModel({ options: state.geometry.options, packed: 1, errors: new Map([[1, "refused"]]) })[1].status, "error",
  "so is a refused one");
eq(optionModel({ options: state.geometry.options, packed: 1, busy: true }).map((option) => option.disabled), [true, true],
  "while a write is in flight every control is disabled: the bitfield is one cell on the wire");
eq(optionModel({ options: [], packed: 0 }), [], "a keyboard with no options has no rows");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# options: where keys move (Vial's shift, applied to the chosen variant)");
const geometry = {
  options: [
    { index: 0, type: "bool", title: "Left Encoder", bits: 1, shifts: [[0, 0], [0, 0]] },
    { index: 1, type: "select", title: "Split Backspace", choices: ["ANSI", "ISO"], bits: 1, shifts: [[0, 0], [0.5, 0]] },
    { index: 2, type: "select", title: "Case", choices: ["Open", "Closed", "Tented", "Flat"], bits: 2, shifts: [[0, 0], [0.25, 0], [0.5, 0.125], [0.75, 0]] },
  ],
  keys: [
    { row: 0, col: 0, x: 0, y: 0, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: [], alt: [], encoder: null },
    {
      row: 1, col: 1, x: 3, y: 1, w: 2, h: 1, rot: 0, rx: 0, ry: 0, labels: [], encoder: null,
      alt: [[1, 1]],
      variants: [
        { x: 3, y: 1, w: 2, h: 1, rot: 0, rx: 0, ry: 0, layout: [1, 0] },
        { x: 4, y: 1, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: [1, 1] },
      ],
    },
    {
      row: 2, col: 2, x: 6, y: 2, w: 1, h: 1, rot: 0, rx: 0, ry: 0, labels: [], encoder: null,
      variants: [{ x: 6, y: 2, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: [2, 2] }],
    },
    {
      row: null, col: null, encoder: 0, index: 0, direction: 0, x: 8, y: 0.5, w: 1, h: 1,
      rot: 0, rx: 0, ry: 0, labels: [], alt: [],
      variants: [{ x: 8, y: 0.5, w: 1, h: 1, rot: 0, rx: 0, ry: 0, layout: [2, 1] }],
    },
  ],
};
const plain = geometry.keys[0];
eq(previewRect(plain, [0, 0, 0], geometry.options), {
  x: 0, y: 0, dx: 0, dy: 0, w: 1, h: 1, x2: 0, y2: 0, w2: 1, h2: 1, rot: 0, rx: 0, ry: 0,
  layout: null, drawn: true, decal: false, moved: false,
}, "a key with no variants is its own rectangle");
const ansi = previewRect(geometry.keys[1], [0, 0, 0], geometry.options);
const iso = previewRect(geometry.keys[1], [0, 1, 0], geometry.options);
eq([ansi.w, ansi.dx, ansi.moved], [2, 0, false], "the ANSI 2u backspace sits where the definition drew it");
eq([iso.x, iso.w, iso.dx, iso.moved], [4.5, 1, 0.5, true], "ISO draws the second 1u key, moved by the option's shift");
eq([iso.layout, iso.drawn], [[1, 1], true], "and says which variant it picked");
const hidden = previewRect(geometry.keys[2], [0, 0, 0], geometry.options);
eq([hidden.drawn, hidden.x, hidden.moved], [false, 6, false], "a key whose only variant belongs to another choice is not drawn, and is not shifted");
eq(previewRect(geometry.keys[2], [0, 0, 2], geometry.options).drawn, true, "and appears once its own choice is current");
eq([previewRect(geometry.keys[2], [0, 0, 2], geometry.options).dx, previewRect(geometry.keys[2], [0, 0, 2], geometry.options).dy],
  [0.5, 0.125], "the shift of the chosen variant is added, in both axes");
eq([previewRect(geometry.keys[3], [0, 0, 1], geometry.options).x, previewRect(geometry.keys[3], [0, 0, 1], geometry.options).dy],
  [8.25, 0], "a knob moves the same way a key does");
eq(previewRect(geometry.keys[1], [], geometry.options).layout, [1, 0],
  "an empty choice list means choice 0 everywhere, which is what the grid draws by default");

const preview = layoutPreview(geometry, [0, 1, 1]);
eq(preview.moved.map((key) => [key.row, key.col, key.dx]), [[1, 1, 0.5], [null, null, 0.25]], "the preview lists what moves");
eq(preview.moved[1].encoder, 0, "and names the knob it belongs to");
eq(preview.hidden.map((key) => [key.row, key.col]), [[2, 2]], "and what the choice hides");
eq(layoutPreview(geometry, [0, 0, 0]).moved, [], "the default choices move nothing here");
eq(layoutPreview(geometry, [0, 0, 0]).hidden.map((key) => [key.row, key.col]), [[2, 2], [null, null]],
  "except the key and the knob that only exist under another choice");
eq(layoutPreview(state.geometry, unpackOptions(state.layout_options, mockOptions), mockOptions).moved, [],
  "the mock snapshot has no variants, so nothing moves: the grid keeps drawing what it always drew");
eq(layoutPreview({ keys: [] }, []), { moved: [], hidden: [] }, "empty geometry is not a crash");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# options: a toggle is written immediately and is pending until the answer");
const optionCalls = [];
const optionGate = deferred();
const optionsController = createOptionsController({
  api: { setOptions: (args) => { optionCalls.push(args); return optionGate.promise; } },
  state,
});
eq(optionsController.choices, [0, 1], "the controller starts from the snapshot's bitfield");
eq(optionsController.value, 1, "as a packed integer");
const events = [];
const watched = createOptionsController({
  api: { setOptions: (args) => { optionCalls.push(args); return optionGate.promise; } },
  state,
  onChange: (event) => events.push(event),
});
const writing = watched.choose(1, 0);
eq(optionCalls.at(-1), { choices: [0, 0], value: 0 }, "the request carries the choices, packed, with no save button involved");
eq(watched.pending.has(1), true, "the option is pending while the answer is in flight");
eq(watched.value, 1, "the bitfield on screen is still the keyboard's until it answers");
eq(watched.choices, [0, 1], "so the select still shows the old choice");
eq(watched.notices.size, 0, "and nothing claims success");
eq(events.map((event) => [event.reason, event.value]), [["pending", 1]], "the pending event carries the old value, deliberately");
const busyAnswer = await watched.choose(0, 1);
eq([busyAnswer.ok, busyAnswer.error], [false, "the keyboard is still answering the last change"],
  "a second toggle waits instead of racing the first answer");
eq(optionCalls.length, 1, "so only one request is on the wire");

optionGate.resolve({ ok: true, applied: 1, skipped: 0, rejected: [], value: 0 });
const optionAnswer = await writing;
eq([optionAnswer.ok, optionAnswer.value, optionAnswer.choices], [true, 0, [0, 0]], "the answer settles the bitfield");
eq(watched.pending.size, 0, "and clears the pending flag");
eq(watched.notice(1).kind, "ok", "only now is there a success notice");

const keptGate = deferred();
const keeper2 = createOptionsController({ api: { setOptions: () => keptGate.promise }, state });
const keptWriting = keeper2.choose(1, 0);
keptGate.resolve({ ok: true, applied: 1, value: 1, rejected: [] });
const keptOption = await keptWriting;
eq([keptOption.ok, keeper2.value], [false, 1], "a firmware that kept the old bitfield wins the argument");
eq(keptOption.error, "the keyboard kept a different value (0x00000001)", "and the row says what it kept");

const refusedOptions = createOptionsController({
  api: { setOptions: async () => ({ ok: false, applied: 0, rejected: [{ value: 0, read: 1, reason: "the keyboard did not keep the layout options" }] }) },
  state,
});
const refusedOption = await refusedOptions.choose(1, 0);
eq(refusedOptions.value, 1, "a refusal leaves the bitfield where the keyboard reports it");
eq(refusedOption.error, "the keyboard did not keep the layout options", "with the session's reason");

const lockedOptions = createOptionsController({ api: { setOptions: async () => ({ ok: false, error: "the keyboard is locked" }) }, state });
const lockedOption = await lockedOptions.choose(1, 0);
eq([lockedOption.ok, lockedOptions.value, lockedOptions.error(1)], [false, 1, "the keyboard is locked"],
  "a failed request changes nothing and is reported");

const noop = createOptionsController({ api: { setOptions: async () => { throw new Error("should not be called"); } }, state });
const noopAnswer = await noop.choose(1, 1);
eq([noopAnswer.ok, noopAnswer.unchanged], [true, true], "choosing the current value is a no-op, not a request");
eq(noop.choose(7, 0).then ? true : false, true, "and an unknown option index is handled, not thrown");
eq((await noop.choose(7, 0)).ok, false, "an unknown option is refused");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# options: the client speaks POST /api/kb/options");
const optionPosts = [];
const liveOptions = createOptionsApi({
  fetchImpl: async (url, init = {}) => {
    optionPosts.push([init.method, url, JSON.parse(init.body || "null")]);
    return { ok: true, status: 200, json: async () => ({ ok: true, applied: 1, skipped: 0, rejected: [], value: 1 }) };
  },
});
eq((await liveOptions.setOptions({ choices: [0, 1], value: 1 })).value, 1, "the answer is passed through");
eq(optionPosts, [["POST", "/api/kb/options", { options: [0, 1] }]],
  "the choices go on the wire, so the session packs them with definition.py's own rule");
const refusedHttp = createOptionsApi({
  fetchImpl: async () => ({ ok: false, status: 400, json: async () => ({ ok: false, error: "2 values for 3 layout options" }) }),
});
eq((await refusedHttp.setOptions({ choices: [0, 1] })).error, "2 values for 3 layout options",
  "a 400 keeps the server's sentence");
const offlineOptions = createOptionsApi({ live: false, packed: 3 });
eq([offlineOptions.mode, offlineOptions.value], ["mock", 3], "mock mode starts from the packed value it was given");
eq((await offlineOptions.setOptions({ choices: [1, 1], value: 3 })).mock, true, "and reports that it answered locally");
eq(resolveOptionsApi({ mode: "live" }).mode, "live", "a pane api in live mode gets a live writer");
eq(resolveOptionsApi({ mode: "mock" }).mode, "mock", "a pane api in mock mode gets a mock one");
const ownOptions = { setOptions: async () => ({ ok: true, value: 0 }) };
ok(resolveOptionsApi(ownOptions) === ownOptions, "a caller that already has an options writer keeps it");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the two models keep the contracts the mounts rely on");
ok(typeof mountKnobs === "function" && typeof mountOptions === "function", "one call wires each panel");
for (const [name, value] of [
  ["KNOB_DIRECTIONS", KNOB_DIRECTIONS], ["encoderIndices", encoderIndices], ["knobModel", knobModel],
  ["packOptions", packOptions], ["unpackOptions", unpackOptions], ["previewRect", previewRect],
]) {
  ok(value != null, `${name} is exported for the maintainer to wire and for tests to drive`);
}
eq(knobModel(state, { layer: 0, labelOf }).cards.length, state.encoders, "one card per encoder the snapshot reports");
ok(validateState(state).length === 0, "and the snapshot under test is a valid state, not a hand-rolled stub");

console.log(`\n${failures ? `${failures} of ${checks} checks FAILED` : `all ${checks} checks passed`}`);
process.exit(failures ? 1 : 0);
