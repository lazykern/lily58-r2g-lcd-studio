// The only place the pane talks to the server. Two endpoints, both specified in CONTRACTS.md:
//   GET  /api/kb/state   -> the state snapshot
//   POST /api/kb/keymap  {"changes":[{layer,row,col,keycode}]} -> {"ok","applied","rejected"}
// The server side lands in wave 4, so this falls back to mock.js and says so (`api.mode`), and the pane
// renders identically either way. Nothing here is required for the UI to work, which is the point: the
// browser half of the contract can be built, reviewed and tested before the device half exists.

import { createMockApi, mockState } from "./mock.js";

const CAPABILITIES = ["keymap", "macros", "dynamic", "settings", "matrix", "bootloader", "definition"];

// The snapshot is what every module downstream assumes; a shape check beats a random TypeError deep in the
// grid. Returns a list of problems (empty means fine) so the test can assert the mock satisfies the contract.
export function validateState(s) {
  const bad = [];
  const need = (cond, what) => { if (!cond) bad.push(what); };
  need(s && typeof s === "object", "state is an object");
  if (!s || typeof s !== "object") return bad;
  for (const k of ["connected", "locked"]) need(typeof s[k] === "boolean", `${k} is a boolean`);
  need(typeof s.half === "string" && s.half.length > 0, "half is a non-empty string");
  need(s.protocol && Number.isInteger(s.protocol.via) && Number.isInteger(s.protocol.vial), "protocol {via, vial}");
  need(typeof s.uid === "string", "uid is a string");
  need(s.capabilities && typeof s.capabilities === "object", "capabilities is an object");
  if (s.capabilities) {
    for (const k of CAPABILITIES) need(typeof s.capabilities[k] === "boolean", `capabilities.${k} is a boolean`);
    need(typeof s.capabilities.lighting === "string", "capabilities.lighting is a string");
  }
  for (const k of ["layers", "rows", "cols", "encoders", "layout_options"]) need(Number.isInteger(s[k]), `${k} is an integer`);
  need(s.geometry && Array.isArray(s.geometry.keys) && s.geometry.keys.length > 0, "geometry.keys is a non-empty array");
  if (s.geometry) {
    need(typeof s.geometry.width === "number" && typeof s.geometry.height === "number", "geometry.width/height are numbers");
    for (const k of s.geometry.keys || []) {
      // a knob has no matrix position: row/col are null and index/direction say which it is
      if (k.encoder != null) {
        need(Number.isInteger(k.index) && Number.isInteger(k.direction), "encoder key has index/direction");
      } else {
        need(Number.isInteger(k.row) && Number.isInteger(k.col), "geometry key has row/col");
      }
      need(typeof k.x === "number" && typeof k.y === "number" && typeof k.w === "number" && typeof k.h === "number", "geometry key has x/y/w/h");
      need(typeof k.rot === "number" && typeof k.rx === "number" && typeof k.ry === "number", "geometry key has rot/rx/ry");
      need(Array.isArray(k.labels), "geometry key has labels");
      need(Array.isArray(k.alt), "geometry key has alt");
    }
    need(Array.isArray(s.geometry.encoders) && Number.isInteger(s.geometry.rows) && Number.isInteger(s.geometry.cols), "geometry rows/cols/encoders");
    need(Array.isArray(s.geometry.options), "geometry.options is an array");
  }
  const dims = (l, r, c) => l === s.layers && r === s.rows && c === s.cols;
  need(Array.isArray(s.keymap), "keymap is an array");
  if (Array.isArray(s.keymap)) {
    need(dims(s.keymap.length, s.keymap[0]?.length, s.keymap[0]?.[0]?.length), "keymap matches layers/rows/cols");
    need(s.keymap.every((l) => Array.isArray(l) && l.every((row) => Array.isArray(row) && row.every(Number.isInteger))), "keymap holds u16s");
  }
  need(Array.isArray(s.encoder_map) && s.encoder_map.every((l) => l.every((e) => e.length === 2)), "encoder_map is [layer][encoder][cw,ccw]");
  for (const k of ["dirty", "rejected"]) need(Array.isArray(s[k]), `${k} is an array`);
  need(typeof s.catalogRev === "string", "catalogRev is a string");
  return bad;
}

export function createApi({ base = "", fetchImpl = null, mock = null, header = "1" } = {}) {
  const doFetch = fetchImpl || (typeof fetch === "function" ? fetch.bind(globalThis) : null);
  const fallback = mock || createMockApi();
  const api = {
    mode: "mock",
    lastError: null,
    connectError: null,  // why the keyboard did not answer, when one was expected to
    catalog: null,  // the preview carries one, so the tray shows the real keycodes without a keyboard
    state: mockState,
    async loadState() {
      if (!doFetch) return api._fallback("no fetch in this environment");
      try {
        const r = await doFetch(`${base}/api/kb/state`, { method: "GET", headers: { "X-Studio": header, Accept: "application/json" } });
        // 409 is "no session yet", which is not the same as "no keyboard": the board can be sitting on USB
        // with nothing having asked to talk to it. Vial connects the moment it opens; the pane does too.
        if (r.status === 409) {
          const connected = await api.connect();
          if (connected) return connected;
        }
        if (!r.ok) throw new Error(`GET /api/kb/state -> ${r.status} ${r.statusText || ""}`.trim());
        const data = await r.json();
        const problems = validateState(data);
        if (problems.length) throw new Error(`GET /api/kb/state is not a state snapshot: ${problems.slice(0, 3).join("; ")}`);
        api.mode = "live";
        api.lastError = null;
        return data;
      } catch (e) {
        const preview = await api.loadPreview();
        if (preview) return preview;
        return api._fallback(e.message);
      }
    },
    // Open the session. One request, no retry loop: a locked or absent keyboard leaves `connectError` for
    // the status line, and the preview still draws the board, so a failure costs nothing but a sentence.
    async connect() {
      if (!doFetch) return null;
      try {
        const r = await doFetch(`${base}/api/kb/connect`, {
          method: "POST",
          headers: { "X-Studio": header, "Content-Type": "application/json" },
          body: "{}",
        });
        const data = await r.json().catch(() => null);
        if (!r.ok || !data || !data.state) {
          api.connectError = (data && data.error) || `POST /api/kb/connect -> ${r.status}`;
          return null;
        }
        const problems = validateState(data.state);
        if (problems.length) {
          api.connectError = `the keyboard's snapshot is not usable: ${problems.slice(0, 3).join("; ")}`;
          return null;
        }
        api.mode = "live";
        api.lastError = null;
        api.connectError = null;
        return data.state;
      } catch (e) {
        api.connectError = e.message;
        return null;
      }
    },
    // No keyboard on USB is the normal case, not an error: the definition on disk still knows the real
    // geometry and catalogue, and drawing that beats drawing an invented board.
    async loadPreview() {
      if (!doFetch) return null;
      try {
        const r = await doFetch(`${base}/api/kb/preview`, { method: "GET", headers: { "X-Studio": header, Accept: "application/json" } });
        if (!r.ok) return null;
        const data = await r.json();
        const problems = validateState(data.state);
        if (problems.length) throw new Error(`GET /api/kb/preview is not a state snapshot: ${problems.slice(0, 3).join("; ")}`);
        api.mode = "preview";
        api.lastError = null;
        api.catalog = data.catalog || null;
        return data.state;
      } catch {
        return null;
      }
    },
    _fallback(reason) {
      api.mode = "mock";
      api.lastError = String(reason || "unavailable");
      return fallback.loadState();
    },
    // One request per push, never per keystroke: the store collects every dirty cell first.
    async pushKeymap(changes) {
      if (!changes.length) return { ok: true, applied: 0, rejected: [] };
      if (api.mode !== "live" || !doFetch) return fallback.pushKeymap(changes);
      try {
        const r = await doFetch(`${base}/api/kb/keymap`, {
          method: "POST",
          headers: { "X-Studio": header, "Content-Type": "application/json" },
          body: JSON.stringify({ changes }),
        });
        const data = await r.json().catch(() => null);
        if (!r.ok || !data) throw new Error(`POST /api/kb/keymap -> ${r.status}`);
        return { ok: !!data.ok, applied: data.applied | 0, rejected: Array.isArray(data.rejected) ? data.rejected : [] };
      } catch (e) {
        api.lastError = e.message;
        return { ok: false, applied: 0, rejected: [], error: e.message };
      }
    },
  };
  return api;
}
