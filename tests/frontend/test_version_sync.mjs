// Guards release bumps: the card's CARD_VERSION must match manifest.json, or
// the Lovelace resource cache-bust (?v=) and the card's console banner drift.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { cardSource } from "./_cardsrc.mjs";

test("CARD_VERSION matches manifest.json version", () => {
  const manifest = JSON.parse(
    readFileSync(new URL("../../custom_components/entity_availability/manifest.json", import.meta.url), "utf8"),
  );
  const m = cardSource.match(/const CARD_VERSION = "([^"]+)";/);
  assert.ok(m, "CARD_VERSION not found");
  assert.equal(m[1], manifest.version);
});
