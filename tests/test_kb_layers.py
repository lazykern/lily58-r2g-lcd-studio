"""WS5: layer operations, and the index-rewrite pass that makes them safe.

    .venv/bin/python tests/test_kb_layers.py

Moving a layer is the one edit that changes what *other* keys mean: `MO(2)`, `LT(3,KC_A)`,
`LM(layer, mods)`, the six 0x52xx layer commands, a key override's layer mask, every encoder cell,
the four dynamic-entry tables and the keycodes inside a macro all carry a layer index. So this file
is split the way the bug would happen:

1. the pure pass (`layer_of` / `rewrite_keycode` / `rewrite_layer_mask` / `*_order`) over *every*
   form and every layer value each field can hold -- no device, no simulator, nothing to hide
   behind;
2. the same thing end to end on `FakeKeyboard`, in a keymap built to contain one of each form plus
   a combo, a tap dance, a key override, an alt-repeat entry, two encoder cells and a macro. After
   a reorder every reference must still resolve to the layer it used to, and no other bit of any
   keycode may have moved;
3. the write path: duplicate and clear, the rollback when the firmware drops a cell (the keyboard
   must be byte-identical afterwards), and the refusals (a bootloader keycode or a macro reference
   on a locked keyboard, an index the keyboard does not have);
4. the four `/api/kb/layers/*` endpoints over a real HTTP server.
"""
import json
import struct
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.vial.fake import FakeKeyboard  # noqa: E402 -- the sys.path line comes first
from studio.vial.session import (Invalid, KC_NO, KC_TRNS, Locked, Refused, Session,  # noqa: E402
                                layer_mapping, layer_of, move_order, rewrite_keycode,
                                rewrite_layer_mask, swap_order)

FAILS = []


def ok(condition, message):
    print(("OK   " if condition else "FAIL ") + message)
    if not condition:
        FAILS.append(message)


class Clock:
    """The session's clock; `sleep` advances it, so nothing waits in real time."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


def make(**kw):
    """A fresh fake keyboard and an open session on it."""

    clock = kw.pop("clock", None) or Clock()
    fake = FakeKeyboard(clock=clock, **kw)
    return Session(open_link=lambda: fake.send, clock=clock, sleep=clock.sleep).open(), fake


def hold_and_unlock(sess, fake):
    for key in sess.unlock_keys():
        fake.press(*key)
    result = sess.unlock()
    for key in sess.unlock_keys():
        fake.release(*key)
    return result


# ------------------------------------------------------------------ 1. the pure pass, exhaustively

# Every keycode form that carries a layer index: how to build one, the bits it does *not* own (so a
# rewrite can be held to "the layer moved and nothing else did"), and how many layer values fit.
LAYER_FORMS = {
    "MO(layer)": (lambda layer: 0x5220 | layer, 0xFFE0, 32),
    "TO(layer)": (lambda layer: 0x5200 | layer, 0xFFE0, 32),
    "DF(layer)": (lambda layer: 0x5240 | layer, 0xFFE0, 32),
    "TG(layer)": (lambda layer: 0x5260 | layer, 0xFFE0, 32),
    "OSL(layer)": (lambda layer: 0x5280 | layer, 0xFFE0, 32),
    "TT(layer)": (lambda layer: 0x52C0 | layer, 0xFFE0, 32),
    "LT(layer, KC_A)": (lambda layer: 0x4000 | (layer << 8) | 0x04, 0xF0FF, 16),
    "LM(layer, LSFT)": (lambda layer: 0x5000 | (layer << 5) | 0x02, 0xFE1F, 16),
}
def layer_bits(code):
    """The bits of `code` that hold the layer index, for the range it falls in."""

    if 0x4000 <= code <= 0x4FFF:
        return 0x0F00
    if 0x5000 <= code <= 0x51FF:
        return 0x01E0
    return 0x001F


def follows(before, after, mapping):
    """Does `after` still mean what `before` meant, with nothing but the layer index changed?"""

    was = layer_of(before)
    if was is None:
        return before == after
    if layer_of(after) != mapping.get(was, was):
        return False
    return (before & ~layer_bits(before)) == (after & ~layer_bits(after))


ok(layer_of(0x5223) == 3 and layer_of(0x4000 | (3 << 8) | 4) == 3,
   "layer_of reads MO(n) and LT(n, kc)")
ok(layer_of(0x5062) == 3, "layer_of reads LM(n, mod) out of bits 5-8, not bits 8-11")
ok(layer_of(0x52C3) == 3 and layer_of(0x5203) == 3,
   "layer_of reads the low five bits of the 0x52xx layer commands")
for plain, why in ((0x0004, "KC_A"), (0x0001, "KC_TRNS"), (0x7C00, "QK_BOOT"),
                   (0x52A0, "OSM, a mod in the middle of the layer-command range"),
                   (0x52BF, "OSM's last value"), (0x5300, "past the layer commands"),
                   (0x3FFF, "just below QK_LAYER_TAP"), (0x6000, "above QK_LAYER_MOD"),
                   (-1, "a negative keycode"), (0x10000, "a keycode wider than 16 bits")):
    ok(layer_of(plain) is None, f"layer_of says None for {why}: {plain!r}")

broken = []
checked = 0
for name, (build, spare_mask, limit) in LAYER_FORMS.items():
    for layer in range(limit):
        for new in range(limit):
            before, after = build(layer), rewrite_keycode(build(layer), {layer: new})
            checked += 1
            if layer_of(before) != layer or layer_of(after) != new \
                    or (after & spare_mask) != (before & spare_mask):
                broken.append(f"{name} {layer}->{new} 0x{before:04X} -> 0x{after:04X}")
ok(not broken, f"every form rewrites for every layer its field can hold ({checked} cases)")
for problem in broken[:4]:
    print("      " + problem)
ok(all(rewrite_keycode(build(layer), {}) == build(layer)
       for build, _mask, limit in LAYER_FORMS.values() for layer in range(limit)),
   "an empty mapping leaves every form alone")
ok(rewrite_keycode(0x5220, {2: 3}) == 0x5220,
   "a mapping that does not mention the layer leaves it alone")
ok(rewrite_keycode(0x0004, {0: 1}) == 0x0004 and rewrite_keycode(0x7C00, {0: 1}) == 0x7C00,
   "a keycode with no layer in it is returned untouched")

for guard, text in ((lambda: rewrite_keycode(0x4000, {0: 16}), "four bits"),
                    (lambda: rewrite_keycode(0x5000, {0: 16}), "four bits"),
                    (lambda: rewrite_keycode(0x5200, {0: 32}), "cannot name")):
    try:
        guard()
        raised = None
    except Invalid as exc:
        raised = exc
    ok(raised is not None and text in str(raised),
       f"an unrepresentable new index raises instead of wrapping: {text!r}")

ok(rewrite_layer_mask(0xFFFF, {0: 1, 1: 0}) == 0xFFFF,
   "'any layer' (0xFFFF) stays 'any layer' under a permutation")
ok(rewrite_layer_mask(0b1010, {1: 2, 3: 0}) == 0b0101,
   "a layer mask's bits follow the layers they name")
ok(rewrite_layer_mask(0b0001, {0: 3}) == 0b1000, "a mask bit moves to its layer's new index")
ok(rewrite_layer_mask(0x8000, {0: 1}) == 0x8000,
   "a mask bit for a layer the keyboard does not have is carried through, not reinterpreted")
try:
    rewrite_layer_mask(0x10000, {})
    bad_mask = None
except Invalid as exc:
    bad_mask = exc
ok(bad_mask is not None, "a 17-bit mask is a 400, not a silent truncation")

ok(move_order(4, 3, 0) == [3, 0, 1, 2], "move_order(3 -> 0) puts the old layer 3 first")
ok(move_order(4, 0, 3) == [1, 2, 3, 0], "move_order(0 -> 3) puts the old layer 0 last")
ok(move_order(4, 1, 2) == [0, 2, 1, 3], "move_order(1 -> 2) shifts one layer")
ok(swap_order(4, 0, 3) == [3, 1, 2, 0], "swap_order exchanges two layers")
ok(layer_mapping([3, 0, 1, 2]) == {3: 0, 0: 1, 1: 2, 2: 3},
   "layer_mapping turns an order into old-index -> new-index")
ok(all(sorted(layer_mapping(order).values()) == [0, 1, 2, 3]
       for order in (move_order(4, 3, 0), move_order(4, 0, 3), swap_order(4, 1, 2))),
   "every order is a permutation: no layer is lost or duplicated")

# ------------------------------------------------------------------ 2. one of each form, on a device

SPOTS = [  # (name, keycode, (layer, row, col)) -- one cell per form, all on layers 0 and 1
    ("MO(3)", 0x5223, (0, 0, 0)),
    ("LT(3, KC_A)", 0x4000 | (3 << 8) | 0x04, (0, 0, 1)),
    ("LM(1, LSFT)", 0x5000 | (1 << 5) | 0x02, (0, 0, 2)),
    ("TO(2)", 0x5200 | 2, (0, 0, 3)),
    ("TG(1)", 0x5260 | 1, (0, 0, 4)),
    ("OSL(2)", 0x5280 | 2, (0, 0, 5)),
    ("TT(3)", 0x52C0 | 3, (1, 1, 0)),
    ("DF(2)", 0x5240 | 2, (1, 1, 1)),
    ("LT(1, KC_B)", 0x4000 | (1 << 8) | 0x05, (1, 1, 2)),
    ("LM(3, LALT)", 0x5000 | (3 << 5) | 0x04, (1, 1, 3)),
]
PLAIN = [("KC_A", 0x0004, (0, 2, 0)), ("KC_TRNS", 0x0001, (0, 2, 1)), ("KC_NO", 0x0000, (2, 2, 2))]


def build(sess, fake):
    """A keyboard with every layer form, both encoder cells, all four dynamic tables and a macro."""

    changes = [{"layer": layer, "row": row, "col": col, "keycode": code}
               for _name, code, (layer, row, col) in SPOTS + PLAIN]
    changes.append({"layer": 3, "row": 9, "col": 5, "keycode": 0x0029})  # a key only layer 3 has
    result = sess.apply_keymap(changes)
    assert result["ok"] and not result["rejected"], result

    assert sess.set_encoder(0, 0, 0, 0x5220 | 2)["ok"]                  # MO(2), clockwise
    assert sess.set_encoder(1, 1, 1, 0x4000 | (1 << 8) | 0x04)["ok"]   # LT(1, KC_A), anticlockwise
    assert sess.set_dynamic("tap_dance", 0, ["KC_A", "TT(3)", "KC_C", "KC_D", 150])["ok"]
    assert sess.set_dynamic("combo", 0, ["KC_A", "MO(1)", "KC_NO", "KC_NO", "TO(2)"])["ok"]
    assert sess.set_dynamic("key_override", 0, ["KC_A", "KC_B", 0b1010, 0, 0, 0, 0x87])["ok"]
    assert sess.set_dynamic("alt_repeat", 0, ["KC_A", "LT(2,KC_A)", 0, 0])["ok"]
    assert sess.write_macros([[{"tap": "MO(1)"}, {"text": "layer"}], [{"delay": 20}]])["ok"]


def snapshot(fake):
    """Everything a layer index lives in, as the keyboard holds it right now."""

    return {
        "keymap": [[list(row) for row in layer] for layer in fake.keymap],
        "encoders": [[list(pair) for pair in layer] for layer in fake.encoder_map],
        "tap_dance": [bytes(entry) for entry in fake.tap_dance_entries],
        "combo": [bytes(entry) for entry in fake.combo_entries],
        "key_override": [bytes(entry) for entry in fake.key_override_entries],
        "alt_repeat": [bytes(entry) for entry in fake.alt_repeat_entries],
        "macros": bytes(fake.macros),
    }


def problems_after(before, after, mapping):
    """Every reference that did not follow its layer, named. Empty means the pass was correct."""

    problems = []
    for layer, rows in enumerate(before["keymap"]):
        for row, cells in enumerate(rows):
            for col, code in enumerate(cells):
                moved = after["keymap"][mapping[layer]][row][col]
                if not follows(code, moved, mapping):
                    problems.append(f"keymap[{layer}][{row}][{col}] 0x{code:04X} -> 0x{moved:04X}")
    for layer, pairs in enumerate(before["encoders"]):
        for index, pair in enumerate(pairs):
            for direction in (0, 1):
                moved = after["encoders"][mapping[layer]][index][direction]
                if not follows(pair[direction], moved, mapping):
                    problems.append(f"encoder[{layer}][{index}][{direction}] "
                                    f"0x{pair[direction]:04X} -> 0x{moved:04X}")
    for table, layout, fields in (("combo", "<HHHHH", 5), ("tap_dance", "<HHHHH", 4),
                                 ("alt_repeat", "<HHBB", 2)):
        for index, packet in enumerate(before[table]):
            keys = struct.unpack(layout, packet)[:fields]
            moved = struct.unpack(layout, after[table][index])[:fields]
            problems += [f"{table}[{index}] 0x{was:04X} -> 0x{now:04X}"
                         for was, now in zip(keys, moved) if not follows(was, now, mapping)]
    for index, packet in enumerate(before["key_override"]):
        trigger, replacement, mask, rest = (packet[0:2], packet[2:4], packet[4:6], packet[6:10])
        moved_trigger, moved_replacement, moved_mask, moved_rest = (
            after["key_override"][index][0:2], after["key_override"][index][2:4],
            after["key_override"][index][4:6], after["key_override"][index][6:10])
        for was, now in ((trigger, moved_trigger), (replacement, moved_replacement)):
            if not follows(int.from_bytes(was, "little"), int.from_bytes(now, "little"), mapping):
                problems.append(f"key_override[{index}] keycode {was.hex()} -> {now.hex()}")
        wants = {mapping.get(bit, bit) for bit in range(16)
                 if int.from_bytes(mask, "little") >> bit & 1}
        now_bits = {bit for bit in range(16) if int.from_bytes(moved_mask, "little") >> bit & 1}
        if wants != now_bits:
            problems.append(f"key_override[{index}] mask {mask.hex()} -> {moved_mask.hex()}")
        if rest != moved_rest:
            problems.append(f"key_override[{index}] lost a field that is not a layer")
    return problems


def macro_keycodes(sess, buffer):
    """The keycodes inside the macro actions, as numbers, through the vendored codec."""

    from studio.vial.session import _macro_slots
    from studio.vial.upstream.keycodes.keycodes import Keycode
    codes = []
    for slot in _macro_slots(buffer, sess.kb.macro_count):
        for action in sess.kb.macro_deserialize(slot):
            for item in getattr(action, "sequence", None) or ():
                codes.append(int(Keycode.deserialize(item)))
    return codes


sess, fake = make()
hold_and_unlock(sess, fake)
build(sess, fake)
before = snapshot(fake)

# ---- move -----------------------------------------------------------------------------------
out = sess.move_layer(3, 0)
ok(out["ok"] is True and out["order"] == [3, 0, 1, 2], "move_layer(3 -> 0) reports the new order")
problems = problems_after(before, snapshot(fake), layer_mapping(out["order"]))
ok(not problems, f"move_layer(3 -> 0): every reference follows its layer ({len(problems)} problems)")
for problem in problems[:6]:
    print("      " + problem)
ok(out["remapped"]["keymap"] == len(SPOTS),
   f"the answer counts the keymap references it rewrote ({out['remapped']['keymap']})")
ok((out["remapped"]["encoderMap"], out["remapped"]["combo"], out["remapped"]["tap_dance"],
    out["remapped"]["keyOverrideLayers"], out["remapped"]["alt_repeat"],
    out["remapped"]["macros"]) == (2, 2, 1, 1, 1, 1),
   f"and one count per table: {out['remapped']}")

after = snapshot(fake)
ok(after["keymap"][0][9][5] == 0x0029, "the layer body moved: the key that was on layer 3 is on 0")
ok(after["keymap"][1][0][0] == 0x5220,
   "MO(3), which was on layer 0, now sits on index 1 and names index 0 (0x5220)")
ok(layer_of(after["keymap"][1][0][1]) == 0 and (after["keymap"][1][0][1] & 0xFF) == 0x04,
   "LT(3, KC_A) followed too, with its keycode intact")
ok(layer_of(after["keymap"][1][0][2]) == 2 and (after["keymap"][1][0][2] & 0x1F) == 0x02,
   "LM(1, LSFT) followed 1 -> 2 and kept its mods")
ok(after["keymap"][2][1][0] == 0x52C0 and layer_of(after["keymap"][2][1][0]) == 0,
   "the old layer 1 body landed on index 2 with its TT(3) rewritten to TT(0)")
ok(layer_of(after["encoders"][1][0][0]) == 3, "the encoder cell's MO(2) became MO(3)")
ok(0x5220 | 2 in macro_keycodes(sess, after["macros"]),
   f"the macro's MO(1) became MO(2): "
   f"{[hex(c) for c in macro_keycodes(sess, after['macros'])]}")
ok(sess.state()["keymap"] == after["keymap"], "the session's snapshot agrees with the keyboard")
dirty_cells = {(entry["layer"], entry["row"], entry["col"]) for entry in sess.dirty()}
missing = [(layer, row, col)
           for layer, rows in enumerate(before["keymap"])
           for row, cells in enumerate(rows)
           for col, code in enumerate(cells)
           if code != after["keymap"][layer][row][col] and (layer, row, col) not in dirty_cells]
ok(not missing, f"every moved cell is in the undo journal ({len(missing)} missing)")

# ---- swap -----------------------------------------------------------------------------------
sess2, fake2 = make()
hold_and_unlock(sess2, fake2)
build(sess2, fake2)
before2 = snapshot(fake2)
out = sess2.swap_layers(0, 2)
ok(out["ok"] is True and out["order"] == [2, 1, 0, 3], "swap_layers(0, 2) reports the new order")
problems = problems_after(before2, snapshot(fake2), layer_mapping(out["order"]))
ok(not problems, f"swap_layers(0, 2): every reference follows its layer ({len(problems)} problems)")
ok(snapshot(fake2)["keymap"][2][2][0] == before2["keymap"][0][2][0] == 0x0004,
   "the layer 0 body is now layer 2 (KC_A came along)")
ok(layer_of(snapshot(fake2)["encoders"][2][0][0]) == 0,
   "and its encoder cells, with their references rewritten")
ok(macro_keycodes(sess2, snapshot(fake2)["macros"]) == macro_keycodes(sess2, before2["macros"]),
   "a macro that names layer 1 is untouched by a 0 <-> 2 swap")

# ---- duplicate: nothing moves, so nothing is rewritten --------------------------------------
sess3, fake3 = make()
hold_and_unlock(sess3, fake3)
build(sess3, fake3)
before3 = snapshot(fake3)
out = sess3.duplicate_layer(0, 3)
after3 = snapshot(fake3)
ok(out["ok"] is True and out["order"] == [0, 1, 2, 3], "duplicate_layer(0 -> 3) keeps the order")
ok(after3["keymap"][3] == before3["keymap"][0], "the whole layer body was copied")
ok(after3["encoders"][3] == before3["encoders"][0], "and its encoder entries")
ok(after3["keymap"][0] == before3["keymap"][0], "the source layer is untouched")
ok(out["remapped"]["keymap"] == 0,
   "a copy moves no index, so nothing is rewritten and the copied MO(3) still means layer 3")
ok(after3["macros"] == before3["macros"] and after3["combo"] == before3["combo"],
   "the dynamic tables and the macros are untouched by a copy")
try:
    sess3.duplicate_layer(1, 1)
    same = None
except Invalid as exc:
    same = exc
ok(same is not None and same.status == 400, "duplicating a layer onto itself is a 400")

# ---- clear ----------------------------------------------------------------------------------
out = sess3.clear_layer(1)
after4 = snapshot(fake3)
ok(out["ok"] is True and all(code == KC_TRNS for row in after4["keymap"][1] for code in row),
   "clear_layer(1) makes every cell transparent")
ok(all(pair == [KC_TRNS, KC_TRNS] for pair in after4["encoders"][1]),
   "and every encoder entry on that layer")
ok(after4["keymap"][0] == before3["keymap"][0], "and leaves the other layers alone")
clear_sess, clear_fake = make()
hold_and_unlock(clear_sess, clear_fake)
clear_sess.clear_layer(0)
ok(all(code == KC_NO for row in clear_fake.keymap[0] for code in row),
   "clear_layer(0) uses KC_NO: there is no layer below 0 to fall through to")

# ---- the refusals ---------------------------------------------------------------------------
sess6, fake6 = make()
for bad, why in (((9, 0), "a layer the keyboard does not have"),
                 ((-1, 0), "a negative layer"),
                 ((0, 9), "a destination past the end"),
                 ((0, 0), "its own index")):
    try:
        sess6.move_layer(*bad)
        raised = None
    except Invalid as exc:
        raised = exc
    ok(raised is not None and raised.status == 400, f"move_layer{bad} is a 400: {why}")
try:
    sess6.move_layer("0", 1)
    raised = None
except Invalid as exc:
    raised = exc
ok(raised is not None, "a layer index that is not an integer is a 400")

# Behind the API's back: pushing a bootloader keycode through /api/kb/keymap needs the very unlock
# this refusal is about, so the cell is planted in the simulator instead.
fake6._write_keycode(2, 0, 0, 0x7C00)
before6 = snapshot(fake6)
try:
    sess6.move_layer(2, 0)
    locked = None
except Locked as exc:
    locked = exc
ok(locked is not None and locked.status == 409 and "unlock" in str(locked),
   "a locked keyboard is refused when a reboot keycode is being moved")
ok(snapshot(fake6)["keymap"] == before6["keymap"], "and nothing was written")

sess7, fake7 = make()
hold_and_unlock(sess7, fake7)
sess7.write_macros([[{"tap": "MO(1)"}]])
sess7.lock()
before7 = snapshot(fake7)
try:
    sess7.move_layer(1, 0)
    locked = None
except Locked as exc:
    locked = exc
ok(locked is not None and "macros" in str(locked),
   "moving a layer a macro refers to needs an unlock (0x0F is dropped while locked)")
ok(snapshot(fake7)["keymap"] == before7["keymap"], "and nothing was written first")

# ------------------------------------------------------------------ 3. the rollback


class DroppingFake(FakeKeyboard):
    """A firmware that acknowledges a batched keymap write and quietly drops one cell."""

    def __init__(self, cell=(1, 0, 0), **kw):
        self.cell = cell
        super().__init__(**kw)

    def _buffer_write(self, msg, buffer, size, firewall=False):
        saved = bytes(buffer)
        super()._buffer_write(msg, buffer, size, firewall=firewall)
        if buffer is not self._keymap:
            return
        offset, count = (msg[1] << 8) | msg[2], msg[3]
        at = self._keymap_offset(*self.cell)
        if offset <= at < offset + count:
            buffer[at:at + 2] = saved[at:at + 2]


clock = Clock()
dropping = DroppingFake(cell=(1, 0, 0), clock=clock)
sess8 = Session(open_link=lambda: dropping.send, clock=clock, sleep=clock.sleep).open()
hold_and_unlock(sess8, dropping)
build(sess8, dropping)
before8 = snapshot(dropping)
journal8, dirty8 = len(sess8.journal), sess8.dirty()
try:
    sess8.move_layer(3, 0)
    refused = None
except Refused as exc:
    refused = exc
ok(refused is not None and refused.status == 409,
   f"a cell the firmware drops makes the whole operation a 409: {refused}")
ok("written back" in str(refused), "and the error says the previous state was put back")
ok(snapshot(dropping) == before8, "the keyboard is byte-identical to before the move")
ok(len(sess8.journal) == journal8, "the journal has no entries from the failed operation")
ok(sess8.dirty() == dirty8, "dirty is exactly what it was before the attempt")
ok(sess8.rejected == [], "and nothing is left marked rejected")


class DeafEntryFake(FakeKeyboard):
    """A firmware whose combo write is acknowledged and then ignored, once `deaf` is set."""

    deaf = False

    def _dynamic_entry(self, msg):
        if self.deaf and msg[2] == 0x04:  # DYNAMIC_VIAL_COMBO_SET
            msg[0] = 0
            return
        super()._dynamic_entry(msg)


clock = Clock()
deaf = DeafEntryFake(clock=clock)
sess9 = Session(open_link=lambda: deaf.send, clock=clock, sleep=clock.sleep).open()
hold_and_unlock(sess9, deaf)
build(sess9, deaf)
deaf.deaf = True
before9 = snapshot(deaf)
try:
    sess9.move_layer(3, 0)
    deaf_refused = None
except Refused as exc:
    deaf_refused = exc
ok(deaf_refused is not None, "a dynamic entry the firmware ignores also fails the operation")
ok(snapshot(deaf) == before9, "and everything it had written is put back")

# ------------------------------------------------------------------ 4. the HTTP endpoints

from studio import server  # noqa: E402 -- importing it is heavy, and only this part needs it
from studio.vial import transport  # noqa: E402

keyboard = FakeKeyboard()
transport.open_link = lambda: keyboard.send
server.KB_SESSION = None
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"


def call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Studio": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


try:
    code, connected = call("POST", "/api/kb/connect")
    ok(code == 200 and connected["ok"] is True, "the API connects to the simulated keyboard")

    code, moved = call("POST", "/api/kb/layers/move", {"from": 3, "to": 0})
    ok(code == 200 and moved["ok"] is True and moved["order"] == [3, 0, 1, 2],
       "POST /api/kb/layers/move answers with the new order")
    ok(moved["keymap"][1][0] == [4, 5, 6, 7, 8, 9],
       "and with the rebuilt keymap, so the grid redraws without a second request")
    ok(keyboard.keymap[1][0][:2] == [4, 5], "the simulated firmware has the old layer 0 on index 1")
    ok(moved["layers"] == 4 and isinstance(moved["dirty"], list) and moved["dirty"],
       "the answer carries the layer count and the undo journal")

    code, swapped = call("POST", "/api/kb/layers/swap", {"a": 1, "b": 3})
    ok(code == 200 and swapped["ok"] is True and swapped["order"] == [0, 3, 2, 1],
       "POST /api/kb/layers/swap exchanges two layers (its order is relative to what is on the board)")
    ok(keyboard.keymap[3][0][:2] == [4, 5], "and the device has them the new way round")

    code, cleared = call("POST", "/api/kb/layers/clear", {"layer": 2})
    ok(code == 200 and cleared["ok"] is True
       and all(cell == 1 for row in keyboard.keymap[2] for cell in row),
       "POST /api/kb/layers/clear empties a layer to transparent")

    code, duplicated = call("POST", "/api/kb/layers/duplicate", {"src": 3, "dst": 2})
    ok(code == 200 and duplicated["ok"] is True and keyboard.keymap[2] == keyboard.keymap[3],
       "POST /api/kb/layers/duplicate copies a layer over another")

    for path, body, expect in (
            ("/api/kb/layers/move", {"from": 0, "to": 9}, "to 9"),
            ("/api/kb/layers/move", {}, "is not a layer index"),
            ("/api/kb/layers/swap", {"a": 0, "b": 0}, "itself"),
            ("/api/kb/layers/duplicate", {"src": 0, "dst": 0}, "itself"),
            ("/api/kb/layers/clear", {"layer": 7}, "layer 7")):
        code, payload = call("POST", path, body)
        ok(code == 400 and isinstance(payload.get("error"), str) and expect in payload["error"],
           f"POST {path} {body} -> 400 naming the problem ({payload.get('error')})")

    # The bootloader key goes in behind the API's back: pushing one through /api/kb/keymap would
    # need the very unlock this refusal is about.
    keyboard._write_keycode(2, 0, 0, 0x7C00)
    code, payload = call("POST", "/api/kb/layers/move", {"from": 2, "to": 0})
    ok(code == 409 and "unlock" in payload["error"],
       "moving a layer with a reboot keycode on a locked keyboard is a 409 over HTTP too")
    ok(isinstance(payload.get("detail"), list) and payload["detail"] == [[0, 0], [1, 0]],
       f"and the 409 carries the keys to hold in 'detail': {payload.get('detail')}")
    ok(keyboard.keymap[2][0][0] == 0x7C00, "nothing was moved")

    ok(call("POST", "/api/kb/disconnect", {})[0] == 200, "cleanup")
finally:
    httpd.shutdown()

print(f"{len(FAILS)} failures" if FAILS else "OK   all layer checks passed")
