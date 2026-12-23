// The stroke being drawn, painted piece by piece (ink.js), run by
// tests/test_live_ink.py under node. Prints one JSON object.

import { pathToFileURL } from "node:url";
import path from "node:path";

const load = (name) => import(pathToFileURL(path.join(process.argv[2], name)).href);
const { createLiveInk, guessNext, paintStroke, trustNext } = await load("ink.js");
const { createRibbon, ribbonCircles, ribbonReach } = await load("ribbon.js");
const Stroke = await load("kinds/stroke.js");
const out = {};

/** A canvas context that writes down every piece it paints, state included. */
function recorder() {
  const log = [];
  let at = [];
  const ctx = {
    globalAlpha: 1,
    lineWidth: 1,
    canvas: { width: 1, height: 1 },
    save() {},
    restore() {},
    setTransform() {},
    setLineDash() {},
    clearRect: () => (log.length = 0),
    beginPath: () => (at = []),
    moveTo: (x, y) => at.push(["M", x, y]),
    lineTo: (x, y) => at.push(["L", x, y]),
    arc: (x, y, r, a0, a1) => at.push(["A", x, y, r, a0, a1]),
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
const packed = (n, at = sample) => {
  const view = { packed: new Float32Array(n * 4), count: n };
  for (let i = 0; i < n; i++) view.packed.set(at(i), i * 4);
  return view;
};
const mouse = (i) => [...sample(i).slice(0, 3), 0.5];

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
      const points = packed(n, kind === "pen" && tip === "round" ? mouse : sample);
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
  const cost = (at, start) => {
    const live = createLiveInk();
    live.settle(recorder().ctx, packed(start, at), style);
    const frame = recorder();
    const points = packed(start + 6, at);
    live.settle(frame.ctx, points, style);
    live.tail(frame.ctx, points, style, null);
    return frame.log.reduce((sum, l) => sum + JSON.parse(l)[1].filter((op) => op[0] === "M").length, 0);
  };
  // Filling one path costs the square of its pieces, so a long stroke takes several.
  const long = recorder();
  paintStroke(long.ctx, packed(1500), style);
  const fills = long.log.map((l) => JSON.parse(l)[1].filter((op) => op[0] === "M").length);
  out.long_fills = [Math.max(...fills), fills.reduce((a, b) => a + b, 0)];
  out.pieces_per_frame = [cost(mouse, 100), cost(mouse, 5000)];
  out.ribbon_pieces_per_frame = [cost(sample, 100), cost(sample, 5000)];
  // A pen held still settles nothing, and must not make each frame dearer.
  const held = (i) => [Math.min(i, 200) + 0.02 * Math.sin(i), 9 + 0.02 * Math.cos(i * 1.7), i * 4, 0.3 + 0.01 * Math.sin(i / 50)];
  out.held_pieces = cost(held, 3000);
}
{
  // A predicted tip is faint, never settles, and stays in the tail's bounds.
  const style = { color: "#111111", width: 3, kind: "pen", tip: "round" };
  const live = createLiveInk();
  const layer = recorder();
  const points = packed(20, mouse);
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

// ---------------------------------------------------------------- the smooth brush

const PEN = { color: "#111111", width: 2.5, kind: "pen", tip: "round" };
/** Every path piece of a log, whatever fills they came in. */
const pieces = (log) => log.flatMap((l) => JSON.parse(l)[1]);
const close = (a, b) =>
  a.length === b.length && a.every((op, i) => op[0] === b[i][0] && op.slice(1).every((v, k) => Math.abs(v - b[i][k + 1]) < 1e-6));
const inside = (box, log) =>
  pieces(log).every((op) => op[0] !== "A" || (op[1] - op[3] >= box.minX - 1e-9 && op[1] + op[3] <= box.maxX + 1e-9
    && op[2] - op[3] >= box.minY - 1e-9 && op[2] + op[3] <= box.maxY + 1e-9));

/** Settled ink plus tail against the whole stroke, after each frame. */
function drawLive(live, layer, at, frames) {
  const seen = { same: true, boxed: true };
  for (const n of frames) {
    const points = packed(n, at);
    const had = layer.log.length;
    const fresh = live.settle(layer.ctx, points, PEN);
    if (layer.log.length > had && !inside(fresh, layer.log.slice(had))) seen.boxed = false;
    // A frame with a prediction must leave nothing behind.
    const [x, y, t] = at(n + 2);
    const guessed = recorder();
    if (!inside(live.tail(guessed.ctx, points, PEN, { x, y, t, pressure: 0.3 }), guessed.log)) seen.boxed = false;
    const tail = recorder();
    live.tail(tail.ctx, points, PEN, null);
    const whole = recorder();
    paintStroke(whole.ctx, points, PEN, { open: true });
    if (!close(pieces([...layer.log, ...tail.log]), pieces(whole.log))) seen.same = false;
  }
  seen.settles = layer.log.length > 1 && pieces(layer.log).filter((op) => op[0] === "M").length > 300;
  return seen;
}
{
  out.ribbon_live = drawLive(createLiveInk(), recorder(), sample, FRAMES);
  // The pressure holds still for 40 samples: the plain pieces settled then must go.
  const late = (i) => (i < 40 ? mouse(i) : sample(i));
  const live = createLiveInk();
  const layer = recorder();
  let old = null;
  for (const n of [5, 20, 40]) {
    const box = live.settle(layer.ctx, packed(n, late), PEN);
    old = old ? { minX: Math.min(old.minX, box.minX), maxX: Math.max(old.maxX, box.maxX) } : box;
  }
  const plain = layer.log.filter((l) => l.startsWith('["stroke"')).length;
  const box = live.settle(layer.ctx, packed(41, late), PEN);
  out.ribbon_late = {
    plain_first: plain > 30,
    wiped: layer.log.every((l) => l.startsWith('["fill"')),
    old_ink_boxed: box.minX <= old.minX && box.maxX >= old.maxX,
    ...drawLive(live, layer, late, [42, 60, 200, 300]),
  };
}
{
  // Settled circles never change, and drawing in steps gives the finished stroke.
  let kept = [];
  let changed = 0;
  let off = 0;
  for (const n of [1, 2, 3, 7, 20, 45, 300]) {
    const ribbon = createRibbon();
    kept = [];
    for (let i = 1; i <= n; i++) {
      const [x, y, t] = sample(i + 2);
      ribbon.update(packed(i), 2.5, i % 2 ? { x, y, t, pressure: 0.3 } : null);
      changed += kept.filter((v, k) => v !== ribbon.data[k]).length;
      kept = ribbon.data.slice(0, ribbon.settled * 3);
    }
    ribbon.update(packed(n), 2.5, null, true);
    const whole = ribbonCircles(packed(n), 2.5);
    if (whole.length !== ribbon.data.length) off = Infinity;
    whole.forEach((v, k) => (off = Math.max(off, Math.abs(v - ribbon.data[k]))));
  }
  out.ribbon_steps = { changed, same: off < 1e-6, settled: kept.length > 600 };
}
{
  const zigzag = Array.from({ length: 12 }, (_, i) => [i * 20, i % 2 ? 70 : 0, i * 4, 0.3]);
  const c = ribbonCircles(zigzag, 2.5);
  const near = zigzag.map(([x, y]) => {
    let d = Infinity;
    for (let o = 0; o < c.length; o += 3) d = Math.min(d, Math.hypot(c[o] - x, c[o + 1] - y));
    return d;
  });
  out.ribbon_corners = Math.max(...near) <= 0.51;

  /** Width at the end as a share of the middle's; the last report has almost no pressure. */
  const end = (step, ms) => {
    const points = [];
    for (let i = 0, x = 0; i < 60; i++, x += i <= 50 ? 1.5 : step) points.push([x, 0, i * ms, i === 59 ? 0.03 : 0.3]);
    const r = ribbonCircles(points, 2.5);
    return r.at(-1) / r[Math.floor(r.length / 6) * 3 + 2];
  };
  out.ribbon_ends = { careful: end(0.3, 4) > 0.7, flick: end(3, 4) < 0.4, no_time: end(3, 0) > 0.7 };

  const reach = ribbonReach(2.5);
  const hard = ribbonCircles(zigzag.map(([x, y, t]) => [x, y, t, 1]), 2.5);
  const stroke = { points: zigzag.map(([x, y, t], i) => [x, y, t, i ? 1 : 0.4]), style: PEN };
  const box = Stroke.hostStrokeBox(stroke);
  const outline = Stroke.default.pickBounds({ ...stroke });
  out.ribbon_reach = {
    widest: Math.abs(reach - 1.4375) < 1e-9 && Math.max(...hard.filter((_, k) => k % 3 === 2)) <= reach + 1e-9,
    picks: [zigzag.map(([x, y, t], i) => [x, y, t, 0.3 + i / 100]), [[0, 0, 0, 0.5]], [[0, 0, 0, 0.5], [0, 0, 4, 0.5]]].map((points) => {
      const wide = { points, style: { ...PEN, width: 24 } };
      return [-15, -18].map((y) => Stroke.default.hit(wide, 0, y, 3));
    }),
    mouse_picks: [-3, -4].map((y) => Stroke.default.hit({ points: [[0, 0, 0, 0.5], [9, 0, 9, 0.5]], style: { ...PEN, width: 24 } }, 0, y, 3)),
    boxes: Math.abs(box.maxY - 70 - reach) < 1e-9 && Math.abs(outline.maxY - 70 - reach) < 1e-9,
  };
}
{
  // An arrow head does not thin a real pen's line; a mouse line keeps its width.
  const lineWidth = (at) => {
    const whole = recorder();
    paintStroke(whole.ctx, packed(20, at), { ...PEN, dash: "dashed" });
    return JSON.parse(whole.log[0])[2];
  };
  const full = (i) => [...sample(i).slice(0, 3), 0.6 + 0.01 * (i % 2)];
  out.decorated = { pen: Math.abs(lineWidth(full) - 2.5 * 1.15) < 1e-6, mouse: Math.abs(lineWidth(mouse) - 2.5) < 1e-6 };
}
{
  // A tap is a dot in every brush, while the pen is down and after.
  const one = [[5, 6, 0, 0.4]];
  const pressed = [[5, 6, 0, 0.1], [5, 6, 4, 0.4], [5, 6, 8, 0.05]];
  const dots = (log) => log.length > 0 && log.every((l) => l.startsWith('["fill"') && l.includes('"A"'));
  out.dots = {};
  for (const kind of ["pen", "fountain", "chalk"]) {
    for (const tip of ["round", "square", "chisel"]) {
      out.dots[`${kind} ${tip}`] = [one, pressed].every((points) =>
        [{ kind, tip }, { kind, tip, head_end: "arrow" }].every((more) => {
          const style = { color: "#111111", width: 3, ...more };
          const whole = recorder();
          paintStroke(whole.ctx, points, style);
          const live = createLiveInk();
          const layer = recorder();
          live.settle(layer.ctx, points, style);
          const box = live.tail(layer.ctx, points, style, null);
          return dots(whole.log) && dots(layer.log) && inside(box, layer.log);
        }));
    }
  }
}

console.log(JSON.stringify(out));
