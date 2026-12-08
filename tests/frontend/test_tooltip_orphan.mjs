// A32: a tooltip whose hovered row was removed by a re-render (no mouseleave fires on
// a detached node) must not stay on document.body.
// MUTATION: delete the `updated()` hook (or its isConnected check) -> red.
import { test } from "node:test";
import assert from "node:assert/strict";
import { extractMethods } from "./_cardsrc.mjs";

const body = new Set();
const mk = () => ({
  style: {},
  children: [],
  isConnected: false,
  appendChild(c) {
    this.children.push(c);
  },
  getBoundingClientRect() {
    return { top: 0, bottom: 10, left: 0 };
  },
  offsetHeight: 20,
  offsetWidth: 100,
  remove() {
    body.delete(this);
    this.isConnected = false;
  },
});
globalThis.document = {
  createElement: mk,
  body: {
    appendChild(c) {
      body.add(c);
      c.isConnected = true;
    },
  },
};
globalThis.window = { innerHeight: 800, innerWidth: 1200 };

const Card = extractMethods(["_positionTooltip", "_hideTooltip", "updated"]);

function shown() {
  const card = new Card();
  card._config = { entity_detail: "tooltip" };
  card._buildDetailRows = () => [{ label: "Entity", value: "sensor.a" }];
  const row = mk();
  row.isConnected = true;
  card._positionTooltip({ currentTarget: row }, {}, {});
  return { card, row };
}

test("tooltip is removed after a re-render drops its row", () => {
  body.clear();
  const { card, row } = shown();
  assert.equal(body.size, 1);
  row.remove();
  card.updated(new Map());
  assert.equal(body.size, 0);
  assert.equal(card._activeTooltip, null);
});

test("tooltip stays while its row is still connected", () => {
  body.clear();
  const { card } = shown();
  card.updated(new Map());
  assert.equal(body.size, 1);
});
