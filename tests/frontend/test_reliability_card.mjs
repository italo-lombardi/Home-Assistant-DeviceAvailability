// Unit tests for the reliability companion card (0.8.2).
// Runs the REAL method bodies extracted from the shipped card source so the test
// can't drift from what ships. Only pure-logic methods are exercised here —
// render() uses Lit `html` which isn't available under node.

import test from "node:test";
import assert from "node:assert/strict";
import { cardSource, extractMethods } from "./_cardsrc.mjs";

test("new element + editor are registered in the shipped source", () => {
  assert.ok(
    cardSource.includes('customElements.define(\n  "entity-availability-reliability-card"'),
    "reliability card element not registered",
  );
  assert.ok(
    cardSource.includes('"entity-availability-reliability-card-editor"'),
    "reliability card editor not registered",
  );
  assert.ok(
    cardSource.includes('type: "entity-availability-reliability-card"'),
    "reliability card not in window.customCards",
  );
});

test("_windowKeys returns only present windows, in canonical order", () => {
  // AVAILABILITY_WINDOWS is referenced by the method; inject it on globalThis so
  // the Function-wrapped body resolves it (it's a module const in the real file).
  globalThis.AVAILABILITY_WINDOWS = [
    { key: "today", label: "Today" },
    { key: "24h", label: "24 Hours" },
    { key: "3d", label: "3 Days" },
    { key: "5d", label: "5 Days" },
    { key: "7d", label: "7 Days" },
  ];
  const Stub = extractMethods(["_windowKeys"]);
  const c = new Stub({});
  const rel = {
    "a.x": { availability: { today: 99.0, "7d": 98.0 } },
    "a.y": { availability: { today: 100.0 } },
  };
  assert.deepEqual(c._windowKeys(rel), ["today", "7d"]);
  assert.deepEqual(c._windowKeys({}), []);
  delete globalThis.AVAILABILITY_WINDOWS;
});

test("_availColor maps against thresholds", () => {
  const Stub = extractMethods(["_availColor"]);
  const c = new Stub({});
  c._config = {};
  assert.equal(c._availColor(99.5), "#4caf50"); // >= high(99)
  assert.equal(c._availColor(96), "#ff9800"); // >= mid(95)
  assert.equal(c._availColor(50), "#f44336"); // low
});

test("_shownWindows filters present windows by window_columns", () => {
  globalThis.AVAILABILITY_WINDOWS = [
    { key: "today", label: "Today" },
    { key: "7d", label: "7 Days" },
  ];
  const Stub = extractMethods(["_windowKeys", "_shownWindows"]);
  const rel = {
    "a.x": { availability: { today: 99.0, "7d": 98.0 } },
  };
  // No window_columns → all present windows shown.
  let c = new Stub({});
  c._config = {};
  assert.deepEqual(c._shownWindows(rel), ["today", "7d"]);
  // window_columns restricts, keeping canonical order.
  c = new Stub({});
  c._config = { window_columns: ["7d"] };
  assert.deepEqual(c._shownWindows(rel), ["7d"]);
  // An enabled window absent from data is ignored.
  c = new Stub({});
  c._config = { window_columns: ["today", "3d"] };
  assert.deepEqual(c._shownWindows(rel), ["today"]);
  delete globalThis.AVAILABILITY_WINDOWS;
});

test("_sortKeys: NE last, offline_desc worst-first, name tiebreak", () => {
  const Stub = extractMethods(["_sortKeys"]);
  const c = new Stub({});
  const rel = {
    "a.hi": { offline_events: 1, mtbf_hours: 50 },
    "a.lo": { offline_events: 9, mtbf_hours: 2 },
    "a.ne": { offline_events: 99, mtbf_hours: 0 },
    _names: { "a.hi": "Alpha", "a.lo": "Bravo", "a.ne": "NonEss" },
  };
  const keys = ["a.hi", "a.lo", "a.ne"];
  // status (default) = most failures first, but NE always after essential.
  c._config = { sort_by: "status" };
  assert.deepEqual(c._sortKeys(keys, rel, ["a.ne"]), ["a.lo", "a.hi", "a.ne"]);
  // name_asc
  c._config = { sort_by: "name_asc" };
  assert.deepEqual(c._sortKeys(keys, rel, ["a.ne"]), ["a.hi", "a.lo", "a.ne"]);
  // mtbf_desc = most reliable first (essential only, NE last)
  c._config = { sort_by: "mtbf_desc" };
  assert.deepEqual(c._sortKeys(keys, rel, ["a.ne"]), ["a.hi", "a.lo", "a.ne"]);
});

test("_colCount matches shown columns for every toggle combo", () => {
  const Stub = extractMethods(["_colCount"]);
  const c = new Stub({});
  // all metric columns + bell on, 2 windows → 1 name + 2 + 3 metrics + 1 bell = 7
  c._config = {
    show_offline_events: true, show_mtbf: true, show_mttr: true,
    show_suppress_toggle: true,
  };
  assert.equal(c._colCount(["today", "7d"]), 7);
  // all metrics off, no bell, no windows → just the name column
  c._config = {
    show_offline_events: false, show_mtbf: false, show_mttr: false,
    show_suppress_toggle: false,
  };
  assert.equal(c._colCount([]), 1);
  // bell only, no windows → name + bell
  c._config = { show_suppress_toggle: true };
  assert.equal(c._colCount([]), 2);
  // windows only (3), no metrics, no bell → name + 3
  c._config = {};
  assert.equal(c._colCount(["today", "24h", "7d"]), 4);
});

test("_REL_FMT formats nulls and units", () => {
  // _REL_FMT is a module-level object literal; eval the shipped literal directly
  // so the test tracks the real source.
  const m = cardSource.match(/const _REL_FMT = (\{[\s\S]*?\n\});/);
  assert.ok(m, "could not locate _REL_FMT in card source");
  // eslint-disable-next-line no-eval
  const fmt = eval(`(${m[1]})`);
  assert.equal(fmt.pct(null), "—");
  assert.equal(fmt.pct(99), "99.0 %");
  assert.equal(fmt.hours(null), "—");
  assert.equal(fmt.hours(12.34), "12.3 h");
  assert.equal(fmt.minutes(5), "5.0 min");
  assert.equal(fmt.count(null), "—");
  assert.equal(fmt.count(3), "3");
  // Unit auto-scaling: MTBF hours roll up to days at >= 48h.
  assert.equal(fmt.hours(47.9), "47.9 h");
  assert.equal(fmt.hours(48), "2.0 d");
  assert.equal(fmt.hours(283.1), "11.8 d");
  // MTTR minutes roll up to h at >= 60, to d at >= 1440.
  assert.equal(fmt.minutes(59.9), "59.9 min");
  assert.equal(fmt.minutes(60), "1.0 h");
  assert.equal(fmt.minutes(317.7), "5.3 h");
  assert.equal(fmt.minutes(1440), "1.0 d");
});

// A41: the reliability card re-renders only when something it shows changed.
// MUTATION: make _relShouldUpdate return true unconditionally, or drop a watched
// id source (summary / reliability keys / NE keys / row_members) -> red.
test("_relShouldUpdate skips unrelated hass updates, renders on watched ones", () => {
  const Stub = extractMethods(["_relShouldUpdate", "_relWatchedIds", "_summaryState"]);
  const S = "sensor.entity_availability_g_group_summary";
  const reg = { entities: {}, devices: {}, areas: {}, locale: {}, themes: {} };
  const summary = {
    attributes: {
      reliability: { "a.x": {} },
      reliability_non_essential: { "a.ne": {} },
      row_members: { "a.rep": ["a.m"] },
    },
  };
  const base = { [S]: summary, "a.x": {}, "a.ne": {}, "a.m": {}, "other.z": {} };
  const mk = (states, r = reg) => ({ ...r, states });
  const c = new Stub({});
  c._config = { group: "g" };
  c.hass = mk({ ...base });
  const changed = (old) => new Map([["hass", old]]);

  const old = mk({ ...base });
  c.hass = mk({ ...base, "other.z": { x: 1 } });
  assert.equal(c._relShouldUpdate(changed(old)), false, "unrelated entity re-rendered");

  for (const id of [S, "a.x", "a.ne", "a.m", "sensor.entity_availability_g_offline_entities"]) {
    c.hass = mk({ ...base, [id]: id === S ? { attributes: summary.attributes } : { x: 1 } });
    assert.equal(c._relShouldUpdate(changed(old)), true, `missed change to ${id}`);
  }
  for (const key of ["entities", "devices", "areas", "locale", "themes"]) {
    c.hass = mk({ ...base }, { ...reg, [key]: {} });
    assert.equal(c._relShouldUpdate(changed(mk({ ...base }))), true, `missed ${key} change`);
  }
  c.hass = mk({ ...base });
  assert.equal(c._relShouldUpdate(new Map([["hass", undefined]])), true, "first hass skipped");
  const noCfg = new Stub({});
  noCfg.hass = mk({ ...base });
  assert.doesNotThrow(() => noCfg._relWatchedIds(), "no-config deref");
  assert.equal(c._relShouldUpdate(new Map([["_config", {}]])), true, "config change skipped");
  assert.equal(c._relShouldUpdate(new Map()), true, "requestUpdate skipped");
});
