// Runs the board's measurement (static/kinds/measure.js) over tests/fixtures/dimension_cases.json
// and prints {"checked": n, "mismatches": [...], "count": n} as JSON. Used by
// tests/test_dimensions.py. Text must match exactly; numbers to 1e-9.
//   node dimension_check.mjs <path to measure.js> <path to dimension_cases.json>
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [, , modulePath, fixturePath] = process.argv;
const m = await import(pathToFileURL(modulePath).href);
const fixture = JSON.parse(readFileSync(fixturePath, "utf-8"));
const bad = [];
let checked = 0;
const close = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));
const samePoint = (p, q) => close(p[0], q[0]) && close(p[1], q[1]);
const check = (ok, what, c, got) => {
  checked++;
  if (!ok) bad.push({ what, case: c, got });
};

for (const c of fixture.formats) {
  const got = m.formatLength(c.metres, c.units, c.precision);
  check(got === c.text, "format", c, got);
}
for (const c of fixture.px) {
  const got = m.formatPx(c.px, c.precision);
  check(got === c.text, "px", c, got);
}
for (const c of fixture.shown) {
  const got = m.shownText(c.override, c.measured);
  check(got === c.text, "shown", c, got);
}
for (const c of fixture.lengths) {
  const got = m.measuredText(c.p1, c.p2, c.factors, c.units, c.precision);
  check(got.text === c.text, "length text", c, got);
  check(c.metres === null ? got.metres === null : close(got.metres, c.metres), "metres", c, got);
}
for (const c of fixture.geometry) {
  const g = m.dimensionGeometry(c.p1, c.p2, c.offset);
  check(samePoint(g.a, c.a) && samePoint(g.b, c.b), "line", c, g);
  check(
    g.ext.length === c.ext.length &&
      g.ext.every((pair, i) => samePoint(pair[0], c.ext[i][0]) && samePoint(pair[1], c.ext[i][1])),
    "ext",
    c,
    g.ext
  );
  check(close(g.ux, c.u[0]) && close(g.uy, c.u[1]) && close(g.nx, c.n[0]) && close(g.ny, c.n[1]), "dirs", c, g);
  check(samePoint(g.mid, c.mid) && close(g.angle, c.angle), "text anchor", c, g);
  const corners = m.textCorners(g, 48.5, 14);
  check(corners.every((p, i) => samePoint(p, c.corners[i])), "corners", c, corners);
  const marks = m.endMarks(c.style, c.width, g);
  check(
    marks.length === c.marks.length &&
      marks.every(
        (mk, i) =>
          mk.shape === c.marks[i].shape &&
          close(mk.r, c.marks[i].r) &&
          mk.points.every((p, j) => samePoint(p, c.marks[i].points[j]))
      ),
    "marks",
    c,
    marks
  );
}
for (const c of fixture.bars) {
  const got = m.niceBar(c.px_per_m, c.units);
  check(got.label === c.label && close(got.lengthPx, c.length_px) && close(got.value, c.value), "bar", c, got);
}
for (const c of fixture.box_points) {
  const [minX, minY, maxX, maxY] = c.box;
  const got = m.boxPoint({ minX, minY, maxX, maxY }, c.u, c.v);
  check(samePoint(got, c.point), "box point", c, got);
}
// The extremes: lengths no float shows digit for digit, non-numbers ("inf", "-inf", "nan"
// in the JSON), and scales far out of range. Text exactly; numbers equal or both non-finite.
const num = (v) => (v === "inf" ? Infinity : v === "-inf" ? -Infinity : v === "nan" ? NaN : v);
const same = (a, b) => (Number.isFinite(a) && Number.isFinite(b) ? close(a, b) : Object.is(a, b));
for (const c of fixture.extremes) {
  const got = m.formatLength(num(c.metres), c.units, c.precision);
  check(got === c.text, "extreme format", c, got);
}
for (const c of fixture.extremes_px) {
  const got = m.formatPx(num(c.px), c.precision);
  check(got === c.text, "extreme px", c, got);
}
for (const c of fixture.extreme_bars) {
  const got = m.niceBar(num(c.px_per_m), c.units);
  check(
    got.label === c.label && same(got.lengthPx, num(c.length_px)) && same(got.value, num(c.value)),
    "extreme bar",
    c,
    got
  );
}
for (const c of fixture.extreme_lengths) {
  const got = m.measuredText(c.p1, c.p2, c.factors, c.units, c.precision);
  check(got.text === c.text && same(got.metres, num(c.metres)), "extreme length", c, got);
}
console.log(JSON.stringify({ checked, mismatches: bad.slice(0, 20), count: bad.length }));
