// Real-source extractor for card JS unit tests.
//
// The card file touches global `customElements`/`LitElement` at load, so it can't
// be imported under node. Instead we pull the EXACT source text of the pieces
// under test out of the shipped card and eval only those — so a test can never
// drift from the shipped card (the whole point: PR-#36-class regressions stay
// guarded against the real code, not a hand-copied stub).

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const cardPath = fileURLToPath(
  new URL(
    "../../custom_components/entity_availability/frontend/entity-availability-card.js",
    import.meta.url,
  ),
);

export const cardSource = readFileSync(cardPath, "utf8");

// Extract a top-level arrow `const NAME = (...) => {...};` and eval it.
// ponytail: regex, not a parser — anchors the end on a line that is exactly `});`.
// Throws loudly (CI red) if the shape shifts; never silently extracts the wrong
// thing. Current card helper (_collapsedCounts) matches; harden only when a real
// second helper needs it.
export function extractConst(name) {
  const re = new RegExp(`const ${name} = (\\(.*?\\n\\});`, "s");
  const m = cardSource.match(re);
  if (!m) throw new Error(`could not locate const ${name} in card source`);
  // eslint-disable-next-line no-eval
  return eval(`(${m[1]})`);
}

// Extract class methods `_name(args) { ... }` by name and assemble a stub class
// that runs the REAL method bodies (with working `this`). Brace-matched so nested
// `{}` in the body don't truncate the capture.
export function extractMethods(names) {
  const proto = {};
  for (const name of names) {
    let start = cardSource.indexOf(`\n  ${name}(`);
    const isAsync = start < 0 && cardSource.includes(`\n  async ${name}(`);
    if (isAsync) start = cardSource.indexOf(`\n  async ${name}(`);
    if (start < 0) throw new Error(`could not locate method ${name} in card source`);
    // Find the method's opening brace, then brace-match to its close.
    const open = cardSource.indexOf("{", start);
    let depth = 0;
    let end = -1;
    for (let i = open; i < cardSource.length; i++) {
      const c = cardSource[i];
      if (c === "{") depth++;
      else if (c === "}") {
        depth--;
        if (depth === 0) {
          end = i + 1;
          break;
        }
      }
    }
    if (end < 0) throw new Error(`unbalanced braces extracting ${name}`);
    // ponytail: naive brace-count ignores braces in strings/regex. A stray `}`
    // there can close early into valid JS (false green); assert we landed on a
    // real method/class boundary (blank line, next `  _method(`, or class `}`).
    const after = cardSource.slice(end).replace(/^[ \t]*\r?\n/, "");
    if (!/^(\r?\n|  [A-Za-z_]|})/.test(after)) {
      throw new Error(
        `suspicious extraction of ${name}: body may be truncated by a brace inside a string/regex — add a real tokenizer`,
      );
    }
    const block = cardSource.slice(start, end); // "_name(args) {...}"
    const sig = block.slice(0, block.indexOf("{")).trim(); // "_name(args)"
    const argStr = sig.slice(sig.indexOf("(") + 1, sig.lastIndexOf(")"));
    const body = block.slice(block.indexOf("{") + 1, block.lastIndexOf("}"));
    // eslint-disable-next-line no-new-func
    proto[name] = isAsync
      ? new (Object.getPrototypeOf(async () => {}).constructor)(argStr, body)
      : new Function(argStr, body);
  }
  class CardStub {
    constructor({ hass = null } = {}) {
      this.hass = hass;
    }
  }
  Object.assign(CardStub.prototype, proto);
  return CardStub;
}
