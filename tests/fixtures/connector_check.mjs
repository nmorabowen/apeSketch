// Runs the board's connector routing (static/kinds/routing.js) over tests/fixtures/connector_cases.json
// and prints {"checked": n, "mismatches": [...]} as JSON. Used by tests/test_connectors.py.
//   node connector_check.mjs <path to routing.js> <path to connector_cases.json>
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [, , modulePath, fixturePath] = process.argv;
const routing = await import(pathToFileURL(modulePath).href);
const fixture = JSON.parse(readFileSync(fixturePath, "utf-8"));
const bad = [];
let checked = 0;
const close = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));

function end(raw) {
  if (raw.box) {
    const [minX, minY, maxX, maxY] = raw.box;
    return { box: { minX, minY, maxX, maxY }, side: raw.side, anchor: raw.anchor };
  }
  if (raw.point) return { point: raw.point };
  return {};
}

for (const c of fixture.cases) {
  const got = routing.route(end(c.start), end(c.end), c.route);
  checked++;
  const samePoints =
    got.points.length === c.points.length &&
    got.points.every((p, i) => close(p[0], c.points[i][0]) && close(p[1], c.points[i][1]));
  if (!samePoints) bad.push({ what: "points", case: c, got: got.points });
  checked++;
  if (got.startSide !== c.start_side || got.endSide !== c.end_side) {
    bad.push({ what: "sides", case: c, got: [got.startSide, got.endSide] });
  }
  checked++;
  if (!close(routing.length(c.points), c.length)) bad.push({ what: "length", case: c });
  checked++;
  const mid = routing.midpoint(c.points);
  if (!close(mid[0], c.midpoint[0]) || !close(mid[1], c.midpoint[1])) {
    bad.push({ what: "midpoint", case: c, got: mid });
  }
}
console.log(JSON.stringify({ checked, mismatches: bad.slice(0, 20), count: bad.length }));
