// Runs the board's shape geometry (static/kinds/shape.js) over tests/fixtures/shape_cases.json
// and prints {"checked": n, "mismatches": [...]} as JSON. Used by tests/test_shapes.py.
//   node shape_check.mjs <path to shape.js> <path to shape_cases.json>
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [, , modulePath, fixturePath] = process.argv;
const shape = await import(pathToFileURL(modulePath).href);
const fixture = JSON.parse(readFileSync(fixturePath, "utf-8"));
const bad = [];
let checked = 0;
const close = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));

for (const c of fixture.cases) {
  const [x, y, w, h] = c.box;
  const inner = shape.innerRect(c.shape, x, y, w, h);
  checked++;
  if (!inner.every((v, i) => close(v, c.inner[i]))) bad.push({ what: "inner", case: c, got: inner });
  const r = shape.cornerRadius(c.shape, w, h);
  checked++;
  if (!close(r, c.radius)) bad.push({ what: "radius", case: c, got: r });
  for (const [t, want] of Object.entries(c.height_for_text)) {
    const got = shape.roundUp(shape.heightForText(c.shape, Number(t)));
    checked++;
    if (!close(got, want)) bad.push({ what: "height_for_text", shape: c.shape, t, want, got });
  }
}
for (const [dash, byWidth] of Object.entries(fixture.dashes)) {
  for (const [width, want] of Object.entries(byWidth)) {
    const got = shape.dashArray(dash, Number(width));
    checked++;
    if (got.length !== want.length || !got.every((v, i) => close(v, want[i]))) {
      bad.push({ what: "dash", dash, width, want, got });
    }
  }
}
console.log(JSON.stringify({ checked, mismatches: bad }));
