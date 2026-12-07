// Guards audit A4: with show_non_essential_stats off, a collapsed NE row must be
// hidden even when the backend lists a different member than the row key.
import test from "node:test";
import assert from "node:assert/strict";
import { cardSource, extractMethods } from "./_cardsrc.mjs";

const Stub = extractMethods(["_isNERow"]);
const c = new Stub({});

test("collapsed NE row hidden when listed member is not the row key", () => {
  // Real backend shape (repro): rep sensor.x_b, NE list names sensor.x_a.
  const rowMembers = { "sensor.x_b": ["sensor.x_b", "sensor.x_a"] };
  assert.equal(c._isNERow("sensor.x_b", ["sensor.x_a"], rowMembers), true);
});

test("essential and plain rows are unaffected", () => {
  assert.equal(c._isNERow("binary_sensor.door", ["sensor.x_a"], {}), false);
  assert.equal(c._isNERow("sensor.x_a", ["sensor.x_a"], {}), true);
});

test("combined split row key resolves through row_entity_ids", () => {
  const rowEntityIds = { "sensor.s_ne::entry_a": "sensor.s_ne" };
  assert.equal(c._isNERow("sensor.s_ne::entry_a", ["sensor.s_ne"], {}, rowEntityIds), true);
});

test("both entity-list filters use _isNERow (single + combined card paths)", () => {
  assert.ok(cardSource.includes("!this._isNERow(e, nonEssentialEntities, rowMembers, rowEntityIds)"));
  assert.ok(cardSource.includes("!this._isNERow(e, nonEssentialEntities, rowMembers))"));
  assert.ok(!cardSource.includes("!nonEssentialEntities.includes(e)"), "old rep-only filter is back");
});

// Review follow-up: an entity NE in one member group and essential in another
// splits into two combined rows sharing one entity_id. NE + suppression must be
// decided per ROW KEY, or the essential row is hidden / shown as suppressed.
const S = extractMethods(["_isNERow", "_isSuppressed"]);

test("combined: NE decided by non_essential_rows row keys, not entity id", () => {
  const c2 = new S({});
  c2._neRows = ["binary_sensor.x"]; // GA's row is NE
  const rowEntityIds = { "binary_sensor.x::gb": "binary_sensor.x" };
  assert.equal(c2._isNERow("binary_sensor.x", ["binary_sensor.x"], {}, rowEntityIds), true);
  assert.equal(c2._isNERow("binary_sensor.x::gb", ["binary_sensor.x"], {}, rowEntityIds), false);
});

test("split row is not suppressed by the bare-eid row's suppression", () => {
  const c2 = new S({});
  const until = { "binary_sensor.x": null }; // GA row suppressed indefinitely
  assert.equal(c2._isSuppressed({ rowKey: "binary_sensor.x::gb", entityId: "binary_sensor.x" }, until), false);
  assert.equal(c2._isSuppressed({ rowKey: "binary_sensor.x", entityId: "binary_sensor.x" }, until), true);
  assert.equal(c2._isSuppressed({ entityId: "binary_sensor.x" }, until), true); // no rowKey
});

test("_buildEntityItems uses row-key NE + row-key suppression", () => {
  assert.ok(cardSource.includes("const isSuppressed = rowKey in suppressedUntil;"));
  assert.ok(cardSource.includes("const isNonEssential = this._neRows ? this._neRows.includes(rowKey) : inAny(nonEssentialEntities);"));
  assert.ok(cardSource.includes("this._neRows = Array.isArray(attrs.non_essential_rows) ? attrs.non_essential_rows : null;"));
  assert.ok(cardSource.includes("    this._neRows = null;"), "single-group render must clear combined row set");
});
