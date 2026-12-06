// Ranking shared by the keycode tray and the command palette, kept pure so it is testable under node.
// Prefix first, then substring, then subsequence: typing "ent" must put KC_ENT at the top rather than
// everything whose description happens to contain those three letters in order.

const WORD_BREAK = /[\s_\-.,:;(){}[\]]/;

function subsequenceScore(needle, hay) {
  let i = 0, first = -1, last = -1;
  for (let h = 0; h < hay.length && i < needle.length; h++) {
    if (hay[h] === needle[i]) { if (first < 0) first = h; last = h; i++; }
  }
  if (i < needle.length) return null;
  // tight runs of matches rank higher; a long gap means the letters were incidental
  return 400 - Math.min(200, (last - first) - needle.length) * 2;
}

export function scoreText(query, text) {
  if (!query) return 0;
  const q = query.toLowerCase(), t = String(text ?? "").toLowerCase();
  if (!t) return null;
  if (t === q) return 1000;
  if (t.startsWith(q)) return 800 + Math.min(99, 100 - t.length);
  for (let i = 0; i < t.length; i++) {
    if (i > 0 && WORD_BREAK.test(t[i - 1]) && t.startsWith(q, i)) return 700 - Math.min(99, i);
  }
  const at = t.indexOf(q);
  if (at >= 0) return 600 - Math.min(199, at);
  return subsequenceScore(q, t);
}

const FIELDS = [["id", 1], ["label", 1], ["title", 0.85]];

function entryScore(entry, query) {
  let best = null;
  for (const [field, weight] of FIELDS) {
    const s = scoreText(query, entry[field]);
    if (s == null) continue;
    const weighted = Math.round(s * weight);
    if (best == null || weighted > best) best = weighted;
  }
  return best;
}

// `recents` is most-recent-first, `pins` a set of ids. Both are hints, not filters: a pinned entry still has
// to match the query, otherwise the list would stop being a search result.
export function rankEntries(entries, query, { recents = [], pins = new Set() } = {}) {
  const pinSet = pins instanceof Set ? pins : new Set(pins);
  const recentRank = new Map(recents.map((id, i) => [id, i]));
  const out = [];
  entries.forEach((entry, order) => {
    const base = query ? entryScore(entry, query) : 0;
    if (base == null) return;
    const pinBonus = pinSet.has(entry.id) ? 60 : 0;
    const recentBonus = recentRank.has(entry.id) ? Math.max(10, 50 - recentRank.get(entry.id) * 4) : 0;
    out.push({ entry, order, score: base + pinBonus + recentBonus });
  });
  // Ties keep catalogue order (sort is stable): an unsearched category must look like the keyboard, not like
  // an alphabetised copy of it.
  out.sort((a, b) => b.score - a.score || a.order - b.order);
  return out;
}

export function rankKeycodes(catalog, query, opts = {}) {
  const entries = catalog.groups.flatMap((g) => g.entries.map((e) => ({ ...e, group: g.id })));
  return rankEntries(entries, query, opts).map((hit) => hit.entry);
}

export function searchGroups(catalog, query) {
  // Keep the tab structure while searching: groups with no hit disappear, hits stay in their tab.
  if (!query) return catalog.groups.map((g) => ({ group: g, entries: g.entries }));
  return catalog.groups
    .map((g) => ({ group: g, entries: rankEntries(g.entries, query).map((h) => h.entry) }))
    .filter((s) => s.entries.length > 0);
}
