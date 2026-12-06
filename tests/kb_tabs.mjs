// Wave 3 WS6: the tabs beside the keymap grid, without a browser.
//   node tests/kb_tabs.mjs          exits non-zero on the first failing assertion
//
// Everything asserted here is a pure function -- the tab model, the macro action model and its codec, the size
// meter, the QMK settings model, the lighting model and the four dynamic-entry layouts -- so there is no jsdom
// and no DOM in the way. What is *not* tested here is rendering; tests/test_ui.mjs drives that in Chromium.

import { mockState } from "../studio/web/kb/mock.js";
import { REGISTRY, reservedCombos, comboStrings, resolve } from "../studio/web/kb/shortcuts.js";
import {
  TAB_LABEL, TAB_ORDER, createTabsApi, defaultTab, tabById, tabModel, visibleTabs,
} from "../studio/web/kb/tabs.js";
import {
  DELAY_MAX, MACRO_KINDS, actionBytes, actionsToTags, addAction, bufferUse, copyAction, decodeMacro,
  delayAction, encodeActions, firstFreeSlot, fromTag, keyAction, keycode, mockMacros, moveAction,
  removeAction, replaceAction, slotUse, slotView, summarise, tagsToActions, textAction, toTag,
} from "../studio/web/kb/macros.js";
import {
  applyEdit, changeList, clampInt, controlBit, draftFrom, mockSettings, resetPlan, settingControls, settingsModel,
  withBit,
} from "../studio/web/kb/settings.js";
import {
  MOCK_EFFECTS, effectOptions, hsvToHex, hsvToRgb, lightingChanges, lightingDraft, lightingModel, lightingPayload,
  parseModeBytes, wireBytes,
} from "../studio/web/kb/lighting.js";
import {
  ALL_LAYERS, ALT_REPEAT_OPTIONS, DEFAULT_ALT_REPEAT_OPTIONS, DEFAULT_KEY_OVERRIDE_OPTIONS, KEY_OVERRIDE_OPTIONS,
  KIND_INFO, MOD_BITS, entryBytes, entryDefined, entryEnabled, entryFields, entryFromArray, entrySummary,
  entryToArray, emptyEntry, mockDynamic, optionNames, setEntryEnabled, slotOverview, toggleBit, toggleMask,
} from "../studio/web/kb/dynamic.js";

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
const key = (k, mods = {}) => ({ key: k, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...mods });
const throws = (fn, msg) => {
  try { fn(); ok(false, `${msg} (it did not throw)`); } catch { ok(true, msg); }
};

// A keycode table small enough to read: what the tray would hand over as {id, code}.
const CODES = { KC_NO: 0, KC_A: 4, KC_B: 5, KC_C: 6, KC_ENT: 0x28, KC_ESC: 0x29, KC_LSFT: 0xe1, KC_COMM: 0x36, KC_SLSH: 0x37, "MO(1)": 0x5221 };
const codeOf = (id) => CODES[id] ?? null;
const LABELS = { 0: "None", 4: "A", 5: "B", 6: "C", 0x28: "Enter", 0x29: "Esc", 0x36: ",", 0x37: "/", 0xe1: "LShift" };
const labelOf = (code) => LABELS[code] ?? `0x${Number(code).toString(16).padStart(4, "0")}`;

const CAPS_FULL = {
  keymap: true, macros: true, dynamic: true, settings: true, lighting: "vialrgb",
  matrix: true, bootloader: true, definition: true,
};
const keyboard = (over = {}) => ({
  ...mockState(),
  protocol: { via: 9, vial: 6 },
  capabilities: { ...CAPS_FULL, ...over },
});

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# tabs: Vial's order, and what hides a tab");
eq(TAB_ORDER, ["keymap", "knobs", "layout", "macros", "lighting", "settings", "tap_dance", "combo",
  "key_override", "alt_repeat"], "the tabs are in Vial's order, plus knobs and layout up front");
eq(TAB_ORDER.map((id) => TAB_LABEL[id]), ["Keymap", "Knobs", "Layout", "Macros", "Lighting", "Settings",
  "Tap Dance", "Combos", "Key Overrides", "Alt Repeat"], "every tab has a label");

const full = tabModel(keyboard());
eq(visibleTabs(full), TAB_ORDER, "a fully capable keyboard shows every tab");
ok(full.every((tab) => tab.hidden === false && tab.reason === ""), "and none of them carries a reason");
eq(defaultTab(full), "keymap", "the pane opens on the keymap");

const bare = tabModel(keyboard({ macros: false, dynamic: false, settings: false, lighting: "" }));
eq(visibleTabs(bare), ["keymap", "knobs", "layout"],
  "a keyboard with nothing hides everything but the keymap, and knobs and layout stay because it has both");
eq(tabById(bare, "macros").reason, "the firmware reports no macro slots (MACRO_COUNT is 0)", "the macro reason names MACRO_COUNT");
eq(tabById(bare, "lighting").reason, "this keyboard's vial.json reports no lighting", "the lighting reason names vial.json");
eq(tabById(bare, "settings").reason, "the firmware reports no QMK settings (needs Vial protocol 4 or newer)", "the settings reason names the protocol version");
eq(tabById(bare, "combo").reason, "dynamic entries need Vial protocol 4 or newer", "the dynamic reason names the protocol version");
eq(tabById(tabModel(keyboard({ lighting: "monochrome" })), "lighting").hidden, true, "an unknown lighting kind hides the tab too");
eq(defaultTab(bare), "keymap");
eq(defaultTab(tabModel(keyboard({ keymap: false }))), "knobs", "with no keymap the first visible tab is the default");

// Slot counts gate a single kind, and only when the caller actually knows them.
const counts = { tap_dance: 0, combo: 32, key_override: 0, alt_repeat: 0 };
const gated = tabModel(keyboard(), { counts });
eq(visibleTabs(gated), ["keymap", "knobs", "layout", "macros", "lighting", "settings", "combo"],
  "a kind with no slots hides its own tab");
eq(tabById(gated, "alt_repeat").reason, "the firmware reports no alt-repeat slots", "and says so");
eq(tabById(tabModel(keyboard()), "alt_repeat").hidden, false, "an unknown count keeps the tab: capabilities.dynamic is the firmware's answer");
eq(tabById(gated, "tap_dance").reason, "the firmware reports no tap-dance slots", "the tap-dance reason is per kind");

const older = tabModel({ ...keyboard(), protocol: { via: 9, vial: 4 } });
eq(tabById(older, "key_override").reason, "key overrides need Vial protocol 5 or newer", "key overrides need protocol 5, not just 4");
eq(tabById(older, "combo").hidden, false, "combos only need protocol 4");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# tabs: every tab and every macro verb is a palette command");
for (const id of TAB_ORDER) {
  const entry = REGISTRY.find((e) => e.id === `tab.${id}`);
  ok(!!entry && entry.when === "editor", `tab.${id} is a registry entry`);
}
eq(resolve(REGISTRY, key("2", { ctrlKey: true, altKey: true }), { scope: "editor" })?.id, "tab.knobs", "Ctrl+Alt+2 opens Knobs");
eq(resolve(REGISTRY, key("4", { ctrlKey: true, altKey: true }), { scope: "editor" })?.id, "tab.macros", "Ctrl+Alt+4 opens Macros");
eq(resolve(REGISTRY, key("2", { metaKey: true, altKey: true }), { scope: "editor", isMac: true })?.id, "tab.knobs", "Cmd+Alt+2 opens Knobs on macOS");
eq(resolve(REGISTRY, key("5", { ctrlKey: true, altKey: true }), { scope: "editor" })?.id, "tab.lighting", "Ctrl+Alt+5 opens Lighting");
for (const id of ["tab.save", "tab.reset", "macro.addAction", "macro.copyAction", "macro.deleteAction", "macro.moveActionUp", "macro.moveActionDown"]) {
  const entry = REGISTRY.find((e) => e.id === id);
  ok(!!entry && typeof entry.run === "function", `${id} is a palette command`);
  ok(!!entry && entry.label.length > 6, `${id} has a label the palette can show`);
}
const reserved = reservedCombos();
const waves = REGISTRY.filter((entry) => entry.id.startsWith("tab.") || entry.id.startsWith("macro."));
eq(waves.filter((entry) => comboStrings(entry, false).some((combo) => reserved.has(combo))), [],
  "none of the tab or macro bindings is a browser shortcut");
ok(new Set(waves.map((entry) => entry.keys[0])).size === waves.length, "each new binding is used once");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# macros: the action model and the tag form");
eq(MACRO_KINDS, ["text", "tap", "down", "up", "delay"], "the four action kinds plus delay, in Vial's order");
const tapA = keyAction("tap", ["KC_A"], codeOf);
eq(toTag(textAction("hi")), ["text", "hi"], "text serialises to its tag");
eq(toTag(tapA), ["tap", "KC_A"], "a tap serialises to its keycode ids");
eq(toTag(delayAction(120)), ["delay", 120], "a delay serialises to its milliseconds");
eq(toTag(keyAction("down", ["KC_LSFT", "KC_A"], codeOf)), ["down", "KC_LSFT", "KC_A"], "a down/up action keeps its whole sequence");
eq(toTag({ kind: "tap", keys: [{ id: "MO(1)", code: 0x5221 }] }), ["tap", "MO(1)"], "a named 2-byte keycode keeps its name");
eq(toTag({ kind: "tap", keys: [{ id: 0x5c00, code: 0x5c00 }] }), ["tap", 0x5c00], "an unnamed keycode stays a number");
eq(toTag({ kind: "nope" }), null, "an unknown kind has no tag");
eq(fromTag(["delay", -1]), null, "a negative delay is refused on the way in");

const mixed = [keyAction("down", ["KC_LSFT"], codeOf), textAction("hello"), tapA, delayAction(300)];
const roundTrip = tagsToActions(actionsToTags(mixed), { codeOf });
eq(roundTrip, mixed, "actions survive a round trip through the tag form");
eq(actionsToTags(mixed), [["down", "KC_LSFT"], ["text", "hello"], ["tap", "KC_A"], ["delay", 300]], "and the tags are the ones a .vil would carry");
eq(tagsToActions([["tap", "NOT_A_KEYCODE"]], { codeOf })[0].keys[0].code, null, "an unknown id resolves to no code, not to zero");

const three = [textAction("a"), delayAction(10), tapA];
eq(addAction(three, textAction("z")).length, 4, "add appends");
eq(addAction(three, textAction("z"), 1)[1], textAction("z"), "add inserts where it is told to");
eq(addAction(three, textAction("z"), 99).length, 4, "add clamps past the end instead of making a hole");
eq(removeAction(three, 0), [delayAction(10), tapA], "delete removes exactly one action (vial-gui #250)");
eq(removeAction(three, 7), three, "deleting past the end is a no-op");
eq(moveAction(three, 0, 2).map((a) => a.kind), ["delay", "tap", "text"], "reorder moves one action, not the list");
eq(moveAction(three, 2, 99).map((a) => a.kind), ["text", "delay", "tap"], "reorder clamps to the end");
eq(copyAction(three, 0)[1], textAction("a"), "copy lands right after the original (vial-gui #386)");
eq(copyAction(three, 0).length, 4, "copy adds one action");
eq(replaceAction(three, 1, textAction("b"))[1], textAction("b"), "replace swaps in place");
eq(three.length, 3, "none of the edits mutates the list it was given");
eq(summarise(mixed), 'Down KC_LSFT \u00b7 "hello" \u00b7 Tap KC_A \u00b7 +1 more', "a slot preview is the first actions, in order");
eq(summarise(mixed, { labelOf }), 'Down LShift \u00b7 "hello" \u00b7 Tap A \u00b7 +1 more', "and uses the keyboard's own keycode names when it has them");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# macros: the codec and the size meter");
eq(actionBytes(textAction("hi")).size, 2, "text is its UTF-8 bytes");
eq(actionBytes(textAction("hé")).size, 3, "and UTF-8 means two bytes for an accented character");
eq(actionBytes(textAction("")).ok, false, "an empty text action would be a slot terminator, so it is refused");
eq(actionBytes(tapA).bytes, [1, 1, 4], "a tap is 0x01 prefix, 0x01 tap, keycode");
eq(actionBytes(keyAction("down", ["KC_LSFT"], codeOf)).bytes, [1, 2, 0xe1], "down is prefix 2");
eq(actionBytes(keyAction("up", ["KC_LSFT"], codeOf)).bytes, [1, 3, 0xe1], "up is prefix 3");
eq(actionBytes(delayAction(120)).bytes, [1, 4, 121, 1], "a delay is (d % 255) + 1, (d // 255) + 1");
eq(actionBytes(delayAction(300)).bytes, [1, 4, 46, 2], "a delay above 255 spills into the second byte");
eq(actionBytes(delayAction(DELAY_MAX + 1)).ok, false, "the longest delay the wire can carry is refused beyond it");
eq(actionBytes({ kind: "tap", keys: [{ id: "MO(1)", code: 0x5221 }] }).bytes, [1, 5, 0x21, 0x52],
  "a 2-byte keycode uses the ext prefix and little-endian");
eq(actionBytes({ kind: "tap", keys: [{ id: 0x5200, code: 0x5200 }] }).bytes, [1, 5, 0x52, 0xff],
  "an exact 0xFF00-page keycode is packed backwards, as QMK's decode_keycode expects");
eq(actionBytes({ kind: "tap", keys: [{ id: "KC_X", code: null }] }).ok, false, "a keycode the catalogue cannot name blocks the write");
ok(!actionBytes(delayAction(10), { protocol: 1 }).ok, "Vial protocol 1 has no delays");
ok(!actionBytes({ kind: "tap", keys: [{ id: "MO(1)", code: 0x5221 }] }, { protocol: 1 }).ok, "nor 2-byte keycodes");
eq(actionBytes(tapA, { protocol: 1 }).bytes, [1, 4], "protocol 1 drops the action prefix");

const slots = [{ actions: [textAction("ab")] }, { actions: [] }, { actions: [delayAction(10)] }];
const use = bufferUse(slots, { capacity: 100, protocol: 6 });
eq([use.used, use.free, use.fits], [9, 91, true], "two terminated slots plus the validity byte is 9 bytes");
eq(bufferUse([{ actions: [] }], { capacity: 10 }).used, 1, "an all-empty buffer costs one byte: the validity flag");
eq(bufferUse([], { capacity: 10 }).used, 1, "and so does no slot at all");
const tight = bufferUse(slots, { capacity: 5 });
eq([tight.fits, tight.over], [false, 4], "over capacity the meter says by how much and turns Save off");
const broken = bufferUse([{ actions: [textAction("")] }, { actions: [textAction("ok")] }], { capacity: 100 });
eq([broken.fits, broken.invalid.length, broken.invalid[0].index], [false, 1, 0], "one broken action blocks the whole write");
eq(slotUse([textAction("hi")]).bytes, 3, "a slot costs its payload and its terminator");
eq(firstFreeSlot(slots), 1, "the first free slot is reported");
const encoded = encodeActions([textAction("hi"), tapA]);
eq(slotUse([textAction("hi"), tapA]).bytes + 1, bufferUse([{ actions: [textAction("hi"), tapA] }], { capacity: 100 }).used,
  "the meter and the encoder agree byte for byte (the slot terminator plus the validity byte)");
eq(encoded.bytes, [0x68, 0x69, 1, 1, 4], "and the bytes are the buffer's");

const nameOf = (code) => Object.keys(CODES).find((id) => CODES[id] === code) ?? null;
eq(decodeMacro(encoded.bytes, { nameOf }).map(toTag), [["text", "hi"], ["tap", "KC_A"]], "the codec decodes what it encodes");
eq(decodeMacro(encodeActions(mixed).bytes, { nameOf }).map(toTag), actionsToTags(mixed), "a mixed macro survives encode + decode");
eq(decodeMacro([1, 4, 46, 2]).map(toTag), [["delay", 300]], "a delay decodes back to milliseconds");
eq(decodeMacro([1, 5, 0x21, 0x52]).map(toTag), [["tap", 0x5221]], "and a 2-byte keycode to its code");
eq(decodeMacro([1, 5, 0x21, 0x52], { nameOf }).map(toTag), [["tap", "MO(1)"]], "named when the caller can name it");
eq(decodeMacro(textAction("hé") && encodeActions([textAction("hé")]).bytes).map(toTag), [["text", "hé"]],
  "text decodes as UTF-8, which is what the encoder writes");
eq(decodeMacro([1, 1, 4, 0]).map(toTag), [["tap", "KC_A"]] && [["tap", 0x04]], "the slot terminator ends the macro");

const mock = mockMacros();
eq([mock.count, mock.capacity, mock.protocol], [16, 2351, 6], "the mock buffer is VIA's 16 slots of 2351 bytes");
ok(bufferUse(mock.slots, { capacity: mock.capacity }).fits, "and the seeded macros fit in it");
const named = slotView(mock.slots, { names: { 1: "Mail" }, capacity: mock.capacity });
eq(named[1].label, "Mail", "host-side names rename a slot");
eq(named[0].defined, true, "a seeded slot is defined");
eq(named[3].defined, false, "an empty one is not");
ok(slotView(mock.slots, { labelOf, capacity: mock.capacity })[1].summary.startsWith("Down LShift"),
  "a slot shows what it does, with labels when the catalogue can name the keycodes");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# settings: bool, bit field and int, and what goes on the wire");
const catalog = mockSettings();
const model = settingsModel(catalog);
const byQsid = (qsid) => model.controls.find((control) => control.qsid === qsid);
const magic = byQsid(21);
eq(magic.kind, "bits", "ten flags in one qsid are a checkbox group");
eq(magic.bits.length, 10, "all ten bits are there");
eq(magic.value, (1 << 5) | (1 << 7), "the raw value is the whole qsid, not one bit");
eq(magic.width, 4, "the qsid is a u32");
eq(byQsid(22).kind, "bool", "a one-bit qsid is a single checkbox");
eq(byQsid(22).value, 1, "and carries its bit");
const term = byQsid(7);
eq([term.kind, term.value, term.min, term.max, term.step], ["int", 200, 0, 10000, 1], "an int carries its schema range");
eq(byQsid(8).supported, false, "a setting this firmware does not report is still listed");
eq(byQsid(8).reason, "the firmware does not report QMK setting 8", "with the reason the panel shows");
eq(model.hidden.map((tab) => tab.id), ["mouse-keys"], "a group with nothing supported is hidden, not empty");
ok(model.supported, "and the tab as a whole is supported");
eq(settingControls({ fields: [] }), [], "a tab with no fields makes no controls");
eq(draftFrom(model)[21], (1 << 5) | (1 << 7), "the draft starts from what the keyboard reported");

let draft = draftFrom(model);
eq(changeList(model, draft), [], "a fresh draft has nothing to write");
draft = applyEdit(draft, magic, { bit: 0, on: true });
eq(draft[21], (1 << 5) | (1 << 7) | 1, "toggling one bit keeps its neighbours");
eq(changeList(model, draft), [{ qsid: 21, value: (1 << 5) | (1 << 7) | 1 }], "and the whole qsid goes on the wire");
draft = applyEdit(draft, byQsid(22), { bit: 0, on: false });
eq(changeList(model, draft).find((change) => change.qsid === 22).value, 0, "clearing a single-bit qsid writes 0");
draft = applyEdit(draft, term, { value: 99999 });
eq(draft[7], 10000, "an int is clamped to the schema's maximum");
eq(applyEdit(draft, term, { value: -5 })[7], 0, "and to its minimum");
eq(clampInt({ min: 0, max: 10000, step: 10 }, 137), 140, "a stepper snaps to its step");
eq(clampInt({ min: 5, max: 25, step: 10 }, 12), 15, "and snaps relative to the minimum");
eq(changeList(model, { ...draftFrom(model), 8: 0xff }).filter((change) => change.qsid === 8), [],
  "an unsupported setting is never posted, whatever the draft says");
eq(controlBit(magic, (1 << 5) | (1 << 7))[5], true, "a bit reads back out of the raw value");
eq(controlBit(magic, 0)[7], false, "and a clear bit reads false");
eq(withBit(0, 7, true), 0x80, "withBit sets");
eq(withBit(0x80, 7, false), 0, "withBit clears");

const noDefaults = resetPlan(model);
eq(noDefaults.ok, false, "reset-to-defaults is offered only when defaults exist");
ok(noDefaults.reason.includes("defaults"), "and it says what is missing");
const plan = resetPlan(model, { defaults: { 7: 175, 21: 0, 22: 1, 8: 0xf } });
eq(plan.ok, true, "with defaults the plan is a change set");
eq(plan.changes, [{ qsid: 21, value: 0 }, { qsid: 7, value: 175 }, { qsid: 22, value: 1 }],
  "only supported settings, one entry per qsid");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# lighting: effect filtering, HSV and the wire form");
const vial = lightingModel({
  lighting: "vialrgb", served: MOCK_EFFECTS, supported: [0, 1, 2, 4, 5, 6, 13, 14, 15, 19, 20],
  current: { on: true, mode: 2, speed: 128, hsv: { h: 0, s: 255, v: 200 } },
});
eq(vial.kind, "vialrgb", "the kind comes from the capabilities, not a build flag");
eq(vial.effects.map((effect) => effect.id), [0, 1, 2, 4, 5, 6, 13, 14, 15, 19, 20], "only effects the firmware reports are offered");
eq(vial.effects[0].name, "Off (no effect)", "mode 0 is off, and it says so");
ok(!vial.effects.some((effect) => effect.id === 3), "an effect the firmware lacks is not in the list");
ok(vial.effects.every((effect) => effect.available), "and every offered effect is available");
eq(vial.effects[1], { id: 1, name: "Solid Color", available: true }, "names come from the served list");
eq(effectOptions({ served: [{ id: 1, name: "Solid" }], supported: [1, 99] }).map((effect) => [effect.id, effect.name]),
  [[1, "Solid"], [99, "Effect 99"]], "an id the list forgot still gets a row");
eq(effectOptions({ served: [{ id: 3, name: "Gradient" }], supported: [1] }).map((effect) => effect.id), [1],
  "a served id the firmware does not report is not offered");
eq(effectOptions({ served: [{ id: 3, name: "Gradient" }] }).map((effect) => [effect.id, effect.name]), [[3, "Gradient"]],
  "with no id list from the keyboard the served list is what we offer");
const stale = lightingModel({ lighting: "vialrgb", served: MOCK_EFFECTS, supported: [1, 2], current: { mode: 7 } });
eq(stale.effects[0], { id: 7, name: "Effect 7", available: false },
  "an effect the keyboard is on but does not report still gets a row, marked unavailable");

eq(hsvToRgb({ h: 0, s: 255, v: 255 }), { r: 255, g: 0, b: 0 }, "hue 0 is red");
eq(hsvToRgb({ h: 85, s: 255, v: 255 }), { r: 0, g: 255, b: 0 }, "hue 85 of 255 is green");
eq(hsvToRgb({ h: 170, s: 255, v: 255 }), { r: 0, g: 0, b: 255 }, "hue 170 is blue");
eq(hsvToRgb({ h: 0, s: 0, v: 255 }), { r: 255, g: 255, b: 255 }, "no saturation is white");
eq(hsvToHex({ h: 0, s: 255, v: 255 }), "#ff0000", "the swatch has a hex label, so colour is never the only signal");

eq(wireBytes(vial), [2, 0, 128, 0, 255, 200], "VialRGB writes mode little-endian, speed, then HSV");
eq(parseModeBytes(wireBytes(vial)), { mode: 2, speed: 128, hsv: { h: 0, s: 255, v: 200 }, on: true }, "and reads back the same");
const dark = lightingDraft(vial, { on: false });
eq(wireBytes(dark), [0, 0, 128, 0, 255, 200], "switching the LEDs off writes mode 0");
eq(parseModeBytes(wireBytes(dark)).on, false, "which reads back as off");
eq(lightingDraft(vial, { hsv: { h: 300 } }).hsv.h, 255, "an HSV channel is clamped to a byte");
eq(lightingChanges(dark, vial), true, "a changed model is pending");
eq(lightingChanges(structuredClone(vial), vial), false, "an unchanged one is not");
const payload = lightingPayload(vial);
eq(payload.persist, true, "the payload asks for a persist");
eq(payload.commands, [0x07, 0x09], "which is 0x07 to write and 0x09 to keep (Vial saves only on 0x09)");
eq(payload.mode, 2, "and carries the mode");
eq(lightingPayload(vial, { persist: false }).commands, [0x07], "a write without a persist sends only 0x07");

const backlight = lightingModel({ lighting: "backlight", served: [], supported: [1, 2] });
eq(backlight.fields.map((field) => field.id), ["brightness", "effect"], "a backlight has no speed and no colour");
eq(backlight.colour, false, "and no HSV");
eq(wireBytes(backlight), null, "so there is no VialRGB payload to write");
const rgblight = lightingModel({ lighting: "rgblight", served: [], supported: [1] });
eq(rgblight.fields.map((field) => field.id), ["brightness", "effect", "speed"], "rgblight has a speed");
eq(rgblight.colour, true, "and a colour");
eq(lightingModel({ lighting: "" }).supported, false, "no lighting in the definition means no tab");
ok(lightingModel({ lighting: "" }).reason.includes("vial.json"), "with a reason that names the file");

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# dynamic entries: four layouts, option bits included");
for (const kind of ["tap_dance", "combo", "key_override", "alt_repeat"]) {
  eq(entryBytes(kind, emptyEntry(kind)).bytes.length, KIND_INFO[kind].bytes, `${kind} is ${KIND_INFO[kind].bytes} bytes on the wire`);
  ok(entryFields(kind).length >= 2, `${kind} has fields to draw`);
  eq(entryToArray(kind, entryFromArray(kind, entryToArray(kind, emptyEntry(kind)), { codeOf })), entryToArray(kind, emptyEntry(kind)),
    `${kind} survives a round trip through the API form`);
  throws(() => entryFields("nope"), "an unknown kind is a programming error, not an empty form");
}
eq([KIND_INFO.tap_dance.bytes, KIND_INFO.combo.bytes, KIND_INFO.key_override.bytes, KIND_INFO.alt_repeat.bytes], [10, 10, 10, 6],
  "10/10/10/6 bytes, as the firmware's _Static_asserts say");

const dance = entryFromArray("tap_dance", ["KC_A", "KC_B", "KC_C", "KC_NO", 150], { codeOf });
eq(entryBytes("tap_dance", dance).bytes, [4, 0, 5, 0, 6, 0, 0, 0, 0x96, 0], "a tap dance is four u16 keycodes then the term");
eq(entryToArray("tap_dance", dance), ["KC_A", "KC_B", "KC_C", "KC_NO", 150], "and goes back to the API as keycode ids");
eq(entrySummary("tap_dance", dance, { labelOf }), "A/B/C, 150ms", "the slot list shows what it does");

const combo = entryFromArray("combo", ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"], { codeOf });
eq(entryBytes("combo", combo).bytes.slice(8), [0x29, 0], "a combo's output is the fifth u16, at offset 8");
eq(entryBytes("combo", combo).bytes.length, 10, "and the entry is ten bytes");

eq(ALL_LAYERS, 0xffff, "a key override's layer mask is a u16, so all layers is 0xFFFF");
const override = emptyEntry("key_override");
eq(entryToArray("key_override", override), ["KC_NO", "KC_NO", 0xffff, 0, 0, 0, DEFAULT_KEY_OVERRIDE_OPTIONS],
  "a new key override covers all layers with the three QMK default flags");
eq(DEFAULT_KEY_OVERRIDE_OPTIONS, 0x87, "plus the enabled bit (7)");
eq(entryEnabled("key_override", override), true, "so a new override is live");
eq(entryEnabled("key_override", setEntryEnabled("key_override", override, false)), false, "and can be switched off");
eq(entryDefined("key_override", setEntryEnabled("key_override", { ...override, trigger: { id: "KC_A", code: 4 } }, false)), false,
  "an override with the enabled bit clear is a free slot, whatever keycodes it holds");
eq(entryDefined("key_override", override), true, "the enabled bit alone defines it");
eq(optionNames("key_override"), KEY_OVERRIDE_OPTIONS, "the option bits are the firmware's six plus enabled");
eq(KEY_OVERRIDE_OPTIONS.filter((option) => option.bit === 7).length, 1, "there is exactly one enabled bit");
eq(KEY_OVERRIDE_OPTIONS.every((option) => option.bit !== 6), true, "bit 6 is unused by the firmware and stays out of the UI");

const altRepeat = emptyEntry("alt_repeat");
eq(entryToArray("alt_repeat", altRepeat), ["KC_NO", "KC_NO", 0, DEFAULT_ALT_REPEAT_OPTIONS], "an alt repeat is 2 keycodes and 2 bytes");
eq(DEFAULT_ALT_REPEAT_OPTIONS, 1 << 3, "and its enabled bit is 3");
eq(entryEnabled("alt_repeat", { options: 0 }), false, "bit 3 clear is a free slot");
eq(entryEnabled("alt_repeat", { options: 0x08 }), true, "bit 3 set is live");
eq(ALT_REPEAT_OPTIONS.map((option) => option.bit), [0, 1, 2, 3], "and it has four option bits");
eq(entryBytes("alt_repeat", entryFromArray("alt_repeat", ["KC_COMM", "KC_SLSH", 0x02, 0x08], { codeOf })).bytes,
  [0x36, 0, 0x37, 0, 2, 8], "the alt-repeat layout is keycode, alt keycode, allowed mods, options");

eq(toggleBit(0, 1, true), 2, "toggleBit sets one bit of a mask");
eq(toggleBit(3, 0, false), 2, "toggleBit clears one bit of a mask");
eq(toggleMask(0, MOD_BITS[3].bit, true), 8, "toggleMask takes QMK's MOD_BIT mask, not an index");
eq(toggleMask(0x0f, MOD_BITS[0].bit, false), 0x0e, "and clears only that modifier");
eq(toggleMask(0x02, MOD_BITS[1].bit, true), 0x02, "setting an already-set modifier changes nothing");
eq(MOD_BITS.map((mod) => mod.bit), [1, 2, 4, 8, 16, 32, 64, 128], "the eight modifier bits are all offered");
eq(entryDefined("tap_dance", emptyEntry("tap_dance")), false, "an all-KC_NO tap dance is free");
eq(entryDefined("tap_dance", dance), true, "one with a keycode is not");
eq(entryDefined("combo", emptyEntry("combo")), false, "a combo with no output is free");
eq(entryDefined("combo", combo), true, "and one with an output is defined");
eq(entryEnabled("tap_dance", emptyEntry("tap_dance")), null, "tap dances and combos have no enabled bit");

const overview = slotOverview("combo", [
  ["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"],
  ["KC_NO", "KC_NO", "KC_NO", "KC_NO", "KC_NO"],
  ["KC_C", "KC_NO", "KC_NO", "KC_NO", "KC_ENT"],
], { codeOf, labelOf });
eq(overview.slots.map((slot) => slot.defined), [true, false, true], "the slot strip knows which slots are used");
eq(overview.free, 1, "and how many are free");
eq(overview.firstFree, 1, "and which free slot is first");
eq(overview.slots[0].summary, "A+B \u2192 Esc", "with a summary per slot");

for (const kind of ["tap_dance", "combo", "key_override", "alt_repeat"]) {
  const seeded = mockDynamic({ kind });
  eq(seeded.entries.length, 32, `${kind} has 32 slots, like the firmware maximum`);
  eq(seeded.entries[0].length, entryToArray(kind, emptyEntry(kind)).length, `${kind} mock entries are the API form`);
  const freeSlots = slotOverview(kind, seeded.entries.map((entry) => entryFromArray(kind, entry, { codeOf }))).slots;
  ok(freeSlots.filter((slot) => !slot.defined).length >= 29, `${kind} mock leaves its unused slots free`);
}

// ---------------------------------------------------------------------------------------------------------------
console.log("\n# the tab API client: mock until the endpoint exists, live once it does");
const offline = createTabsApi({ fetchImpl: async () => { throw new Error("no server"); } });
const offlineMacros = await offline.loadMacros();
eq(offline.mode, "mock", "a missing endpoint leaves the client in mock mode");
ok(offline.lastError.includes("no server"), "and remembers why");
eq(offlineMacros.slots.length, 16, "the mock payload has the shape the panel expects");
eq((await offline.saveSettings([{ qsid: 7, value: 190 }])).ok, true, "a write in mock mode succeeds locally");
eq(offline.data.settings.tabs.find((tab) => tab.id === "tap-hold").fields.find((field) => field.qsid === 7).value, 190,
  "and lands in the mock catalogue, so a reload does not undo it");

const calls = [];
const live = createTabsApi({
  fetchImpl: async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push([init.method || "GET", url, body]);
    const answers = {
      "/api/kb/catalog": { settings: mockSettings() },
      "/api/kb/macros": mockMacros(),
      "/api/kb/lighting": { lighting: "vialrgb", protocol: 6, served: MOCK_EFFECTS, supported: [1, 2], current: { on: true, mode: 2, speed: 128, hsv: { h: 0, s: 255, v: 200 } } },
      "/api/kb/dynamic?kind=combo": { kind: "combo", count: 2, entries: [["KC_A", "KC_B", "KC_NO", "KC_NO", "KC_ESC"], ["KC_NO", "KC_NO", "KC_NO", "KC_NO", "KC_NO"]] },
    };
    const payload = answers[url] ?? { ok: true, applied: 1, rejected: [] };
    return { ok: true, status: 200, json: async () => payload };
  },
});
const liveCatalog = await live.loadSettings();
eq(live.mode, "live", "a working endpoint switches the client to live");
eq(liveCatalog.tabs.map((tab) => tab.id), ["magic", "tap-hold", "combo", "mouse-keys"], "the settings catalogue comes from the server");
await live.saveSettings([{ qsid: 7, value: 190 }]);
eq(calls.at(-1), ["POST", "/api/kb/settings", { changes: [{ qsid: 7, value: 190 }] }], "POST /api/kb/settings carries qsid + value");
const liveCombo = await live.loadDynamic("combo");
eq(calls.at(-1)[1], "/api/kb/dynamic?kind=combo", "the dynamic read is per kind");
eq(liveCombo.entries.length, 2, "and returns the entries");
await live.saveDynamic("combo", 1, ["KC_C", "KC_D", "KC_NO", "KC_NO", "KC_ENT"]);
eq(calls.at(-1), ["POST", "/api/kb/dynamic", { kind: "combo", index: 1, entry: ["KC_C", "KC_D", "KC_NO", "KC_NO", "KC_ENT"] }],
  "POST /api/kb/dynamic carries the entry in the session's own form");
await live.saveMacros({ slots: mockMacros().slots, protocol: 6 });
eq(calls.at(-1)[1], "/api/kb/macros", "macros go to /api/kb/macros");
eq(calls.at(-1)[2].protocol, 6, "with the Vial protocol the codec has to match");
await live.saveLighting(lightingPayload(vial));
eq(calls.at(-1)[2].persist, true, "lighting asks for the persist in the same request");

// ---------------------------------------------------------------------------------------------------------------
console.log(`\n${failures ? `${failures} of ${checks} checks FAILED` : `all ${checks} checks passed`}`);
process.exit(failures ? 1 : 0);
