// The stroke being drawn, painted piece by piece (ink.js), run by
// tests/test_live_ink.py under node. Prints one JSON object.

import { pathToFileURL } from "node:url";
import path from "node:path";

globalThis.window = globalThis; // brush.js is a plain script
await import(pathToFileURL(path.join(process.argv[2], "brush.js")).href);
const { createLiveInk, guessNext, paintStroke, trustNext } = await import(
  pathToFileURL(path.join(process.argv[2], "ink.js")).href
);
const out = {};

/** A canvas context that writes down every piece it paints, state included. */
function recorder() {
  const log = [];
  let at = [];
  const ctx = {
    globalAlpha: 1,
    lineWidth: 1,
    beginPath: () => (at = []),
    moveTo: (x, y) => at.push(["M", x, y]),
    lineTo: (x, y) => at.push(["L", x, y]),
    closePath: () => at.push(["Z"]),
    stroke: () => log.push(JSON.stringify(["stroke", at, ctx.lineWidth, ctx.globalAlpha, ctx.lineCap, ctx.strokeStyle])),
    fill: () => log.push(JSON.stringify(["fill", at, ctx.globalAlpha, ctx.fillStyle])),
  };
  return { ctx, log };
}

const sample = (i) => [
  300 + 200 * Math.cos(i / 9) + (i % 7 === 0 ? 1.5 : 0),
  200 + 90 * Math.sin(i / 5),
  1000 + i * 4,
  0.2 + 0.6 * Math.abs(Math.sin(i / 11)),
];
const packed = (n) => {
  const view = { packed: new Float32Array(n * 4), count: n };
  for (let i = 0; i < n; i++) view.packed.set(sample(i), i * 4);
  return view;
};

// Frames of uneven size. After each one the settled ink plus the tail must be
// the pieces, in order, that painting the whole stroke at once gives.
const FRAMES = [1, 2, 3, 4, 4, 9, 30, 31, 60, 200];
out.same = {};
for (const kind of ["pen", "fountain", "chalk"]) {
  for (const tip of ["round", "square", "chisel"]) {
    const style = { color: "#111111", width: 3, kind, tip };
    const live = createLiveInk();
    const layer = recorder();
    let same = true;
    for (const n of FRAMES) {
      const points = packed(n);
      live.settle(layer.ctx, points, style);
      const tail = recorder();
      live.tail(tail.ctx, points, style, null);
      const whole = recorder();
      paintStroke(whole.ctx, points, style, { fast: true });
      if (JSON.stringify([...layer.log, ...tail.log]) !== JSON.stringify(whole.log)) same = false;
    }
    out.same[`${kind} ${tip}`] = same && layer.log.length > 100;
  }
}

{
  const style = { color: "#111111", width: 3, kind: "pen", tip: "round" };
  const costs = [];
  for (const start of [100, 5000]) {
    const live = createLiveInk();
    live.settle(recorder().ctx, packed(start), style);
    const frame = recorder();
    const points = packed(start + 6);
    live.settle(frame.ctx, points, style);
    live.tail(frame.ctx, points, style, null);
    costs.push(frame.log.length);
  }
  out.pieces_per_frame = costs;
}
{
  // A predicted tip is faint, never settles, and stays in the tail's bounds.
  const style = { color: "#111111", width: 3, kind: "pen", tip: "round" };
  const live = createLiveInk();
  const layer = recorder();
  const points = packed(20);
  const next = { x: 900, y: 900, t: 1100, pressure: 0.5 };
  live.settle(layer.ctx, points, style);
  const tail = recorder();
  const box = live.tail(tail.ctx, points, style, next);
  out.predicted = {
    faint: JSON.parse(tail.log.at(-1))[3],
    settled: layer.log.some((l) => l.includes("900,900")),
    boxed: box.maxX > 900 && box.maxY > 900,
  };
}
{
  const line = [[0, 0, 0, 0.5], [10, 0, 4, 0.5]]; // fast: 40 px per frame
  const round = (p) => p && [Math.round(p.x * 100) / 100, p.y];
  out.next = {
    guess: round(guessNext(line)),
    guess_zoomed_in: round(guessNext(line, 4)),
    browser: round(trustNext(line, { x: 25, y: 0, t: 12 })),
    browser_capped: round(trustNext(line, { x: 500, y: 0, t: 12 })),
    browser_silent: trustNext(line, null),
    at_rest: guessNext([[5, 5, 0, 0.5], [5, 5, 4, 0.5]]),
    first_point: guessNext([[5, 5, 0, 0.5]]),
  };
}

console.log(JSON.stringify(out));
