// Writes the cases of tests/fixtures/brush_cases.json to stdout: what ink.js
// paints for a set of strokes, for the Android port to match (ADR 0017 §5).
//   node tests/js/brush_cases.mjs src/apeSketch/host/static > tests/fixtures/brush_cases.json

import { pathToFileURL } from "node:url";
import path from "node:path";

globalThis.window = globalThis; // brush.js is a plain script
await import(pathToFileURL(path.join(process.argv[2], "brush.js")).href);
const { createLiveInk, trustNext } = await import(pathToFileURL(path.join(process.argv[2], "ink.js")).href);

const r = (v) => Math.round(v * 1e4) / 1e4;

/** A canvas context that keeps each line as x0, y0, x1, y1, width, alpha. */
function recorder() {
  const pieces = [];
  let at = [];
  const ctx = {
    globalAlpha: 1,
    lineWidth: 1,
    beginPath: () => (at = []),
    moveTo: (x, y) => at.push(x, y),
    lineTo: (x, y) => at.push(x, y),
    stroke: () => pieces.push([...at, ctx.lineWidth, ctx.globalAlpha].map(r)),
  };
  return { ctx, pieces };
}

const packed = (points) => ({ packed: new Float32Array(points.flat()), count: points.length });
const curve = (n, step) =>
  Array.from({ length: n }, (_, i) => [
    300 + 120 * Math.cos(i / step),
    200 + 60 * Math.sin((i / step) * 1.7),
    i * 4,
    0.1 + 0.8 * Math.abs(Math.sin(i / 11)),
  ].map(r));

const strokes = {
  curve: curve(40, 9), // long, fast segments: the spline splits them
  slow: curve(40, 90), // under SPLIT_PX: straight pieces
  corner: [[10, 10, 0, 0.5], [40, 10, 8, 0.6], [12, 14, 16, 0.7], [44, 18, 24, 0.4]], // turns back
  still: [[10, 10, 0, 0.5], [10, 10, 4, 0.6], [10, 10, 4, 0.6], [30, 25, 12, 0.7]], // repeated samples
  dot: [[10, 10, 0, 0.5]],
  two: [[10, 10, 0, 0], [20, 14, 8, 1]],
};
const ahead = { curve: [420, 260, 172, 0.5], two: [27, 17, 16, 1] };

const cases = [];
for (const [stroke, points] of Object.entries(strokes)) {
  for (const kind of ["pen", "fountain"]) {
    for (const tip of ["round", "square"]) {
      for (const next of ahead[stroke] ? [null, ahead[stroke]] : [null]) {
        const { ctx, pieces } = recorder();
        const extra = next && { x: next[0], y: next[1], t: next[2], pressure: next[3] };
        createLiveInk().tail(ctx, packed(points), { color: "#111111", width: 3, kind, tip }, extra);
        cases.push({ name: `${stroke} ${kind} ${tip}${next ? " predicted" : ""}`, width: 3, kind, tip, points, next, pieces });
      }
    }
  }
}

const line = [[0, 0, 0, 0.5], [10, 0, 8, 0.7]];
const trust = [];
for (const [predicted, scale] of [[[15, 0, 16], 1], [[90, 30, 16], 1], [[90, 30, 16], 2.5], [[10.1, 0, 16], 1], [[12, 0, 8], 2]]) {
  const got = trustNext(packed(line), { x: predicted[0], y: predicted[1], t: predicted[2] }, scale);
  trust.push({ points: line, predicted, scale, next: got && [got.x, got.y, got.t, got.pressure].map(r) });
}

process.stdout.write(JSON.stringify({ cases, trust }).replaceAll('{"name"', '\n{"name"').replaceAll('{"points":[[0', '\n{"points":[[0') + "\n");
