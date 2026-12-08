// A14/A15: card suppress actions cover whole collapsed rows and, on combined
// cards, target the combined entry id (the service expands it to every member).
import { test } from "node:test";
import assert from "node:assert/strict";
import { extractMethods } from "./_cardsrc.mjs";

const Stub = extractMethods([
  "_expandRows",
  "_suppressEntities",
  "_handleSuppressOffline",
  "_handleSuppressAll",
  "_handleToggleSuppress",
  "_handleUnsuppressAll",
]);
const ev = { stopPropagation() {} };

function card(attrs, groupId) {
  const calls = [];
  const c = new Stub({
    hass: { callService: async (_d, service, data) => calls.push({ service, ...data }) },
  });
  c._config = {};
  c._getGroupSummary = () => ({ attributes: attrs });
  c._resolveGroupId = () => groupId;
  return { c, calls };
}

// Backend shape: row key (rep) = d_b, but the offline list names d_a.
const collapsed = {
  offline_entities: ["sensor.d_a"],
  entities: ["sensor.d_b"],
  row_members: { "sensor.d_b": ["sensor.d_b", "sensor.d_a"] },
};

test("Suppress Offline covers every member of a collapsed row (A14)", async () => {
  const { c, calls } = card(collapsed, "E1");
  await c._handleSuppressOffline(ev);
  assert.deepEqual(calls.map((x) => x.entity_id).sort(), ["sensor.d_a", "sensor.d_b"]);
  assert.ok(calls.every((x) => x.group === "E1" && x.duration === 60));
});

test("row bell suppresses every member it is given (A14)", async () => {
  const { c, calls } = card(collapsed, "E1");
  await c._handleToggleSuppress(ev, ["sensor.d_b", "sensor.d_a"], false);
  assert.deepEqual(calls, [
    { service: "suppress_indefinitely", entity_id: "sensor.d_b", group: "E1" },
    { service: "suppress_indefinitely", entity_id: "sensor.d_a", group: "E1" },
  ]);
});

test("combined card targets the combined id for every action (A15)", async () => {
  const attrs = {
    entry_id: "CMB",
    offline_entities: ["switch.shared"],
    low_battery_entities: ["sensor.only_low"],
    entities: ["switch.shared", "sensor.only_low"],
  };
  const { c, calls } = card(attrs, "CMB");
  await c._handleSuppressAll(ev);
  await c._handleUnsuppressAll(ev);
  assert.equal(calls.length, 4);
  assert.ok(calls.every((x) => x.group === "CMB"), JSON.stringify(calls));
  assert.deepEqual(
    calls.filter((x) => x.service === "suppress").map((x) => x.entity_id),
    ["switch.shared", "sensor.only_low"],
  );
});

test("card source wires the row bell to the row's members", async () => {
  const { cardSource } = await import("./_cardsrc.mjs");
  assert.ok(cardSource.includes("this._handleToggleSuppress(e, item.members || [item.entityId], item.isSuppressed)"));
  assert.ok(!cardSource.includes("_buildEntityGroupMap"));
});
