/**
 * The ink engine: stroke samples to paint. Pure canvas 2D over raw
 * [x, y, t, pressure] points; the feel lives in brush.js (ADR 0010).
 */

import { dashArray, drawHeads, endDirection, headParts, isDecorated } from "./kinds/linestyle.js";
import { createRibbon, isRibbon, ribbonRadius, ribbonStyle } from "./ribbon.js";
import { catmullCentripetal, distPts, strokeAt, strokeLen } from "./samples.js";

const _ptA = { x: 0, y: 0, t: 0, pressure: 0.5 };
const _ptB = { x: 0, y: 0, t: 0, pressure: 0.5 };

function brushTable() {
  return globalThis.apeSketchBrush;
}

function brushConfig(kind, tip) {
  const table = brushTable();
  const group = table[kind] || table.pen;
  return (group && (group[tip] || group.round)) || table.pen.round;
}

/** Map stylus pressure + speed to line width. */
export function widthAtSample(baseWidth, pressure, speed, kind, tip) {
  const cfg = brushConfig(kind, tip);
  const p = Math.max(0, Math.min(1, pressure));
  const lo = cfg.pressure[0];
  const span = cfg.pressure[1];
  let w = baseWidth * (lo + p * span);
  const ref = brushTable().SPEED_REF || 3;
  const sat = Math.min(Math.max(speed, 0) / ref, 1);
  w *= 1 + (cfg.velocity || 0) * sat;
  return w;
}

function segmentSpeed(a, b) {
  const dt = Math.max(b.t - a.t, 0.5);
  return Math.hypot(b.x - a.x, b.y - a.y) / dt;
}

const synth = { packed: new Float32Array(1024), count: 0, predicted: 0, pressure: 0.5 };
const _c0 = { x: 0, y: 0, t: 0, pressure: 0.5 };
const _c1 = { x: 0, y: 0, t: 0, pressure: 0.5 };
const _c2 = { x: 0, y: 0, t: 0, pressure: 0.5 };
const _c3 = { x: 0, y: 0, t: 0, pressure: 0.5 };

function synthPush(x, y, t, pressure) {
  const need = (synth.count + 1) * 4;
  if (need > synth.packed.length) {
    const next = new Float32Array(Math.max(need, synth.packed.length * 2));
    next.set(synth.packed);
    synth.packed = next;
  }
  const o = synth.count * 4;
  synth.packed[o] = x;
  synth.packed[o + 1] = y;
  synth.packed[o + 2] = t;
  synth.packed[o + 3] = pressure;
  synth.count += 1;
}

function controlAt(points, i, n, extra, out) {
  if (i < 0) return strokeAt(points, 0, out);
  if (i >= n) {
    if (extra) {
      out.x = extra.x;
      out.y = extra.y;
      out.t = extra.t;
      out.pressure = extra.pressure;
      return out;
    }
    return strokeAt(points, n - 1, out);
  }
  return strokeAt(points, i, out);
}

/**
 * Where the pen will be about a frame from now, going straight on from the
 * last two samples. Used when the browser offers no prediction of its own.
 * `scale` is screen px per page px: the cap is what the eye sees.
 */
export function guessNext(points, scale = 1) {
  const table = brushTable();
  const n = strokeLen(points);
  if (n < 2) return null;
  strokeAt(points, n - 2, _c0);
  strokeAt(points, n - 1, _c1);
  const ahead = table.PREDICT_MS || 16;
  const dt = Math.max(_c1.t - _c0.t, 1);
  return capAhead(
    _c1,
    _c1.x + ((_c1.x - _c0.x) / dt) * ahead,
    _c1.y + ((_c1.y - _c0.y) / dt) * ahead,
    ahead,
    (table.PREDICT_MAX_PX || 8) / scale,
    0.4 / scale
  );
}

/** The browser's own prediction `p` as the next point, or null if it says nothing. */
export function trustNext(points, p, scale = 1) {
  const n = strokeLen(points);
  if (!p || n < 1) return null;
  strokeAt(points, n - 1, _c1);
  return capAhead(_c1, p.x, p.y, Math.max(p.t - _c1.t, 1), (brushTable().NATIVE_MAX_PX || 24) / scale, 0.4 / scale);
}

function capAhead(from, x, y, ms, cap, least) {
  const dx = x - from.x;
  const dy = y - from.y;
  const mag = Math.hypot(dx, dy);
  if (!(mag >= least)) return null;
  const k = mag > cap ? cap / mag : 1;
  return { x: from.x + dx * k, y: from.y + dy * k, t: from.t + ms, pressure: from.pressure };
}

/**
 * Display-only densification: inertia on pressure, centripetal spline,
 * optional predicted tip. Does not mutate Document points.
 */
export function synthesizeDisplayPoints(points, opts) {
  const n = strokeLen(points);
  const extra = (opts && opts.next) || null;
  return synthesizeRange(points, opts, 0, n - 1 + (extra ? 1 : 0), null);
}

/**
 * The same for segments `from` .. `to - 1` only, where segment i runs from
 * point i to i + 1. `pressure` is the smoothed pressure at `from` (null at the
 * start of the stroke); the result's `pressure` is the one at `to`.
 */
function synthesizeRange(points, opts, from, to, pressure) {
  const n = strokeLen(points);
  synth.count = 0;
  synth.predicted = 0;
  if (n < 1) return synth;
  const kind = (opts && opts.kind) || "pen";
  const tip = (opts && opts.tip) || "round";
  const extra = (opts && opts.next) || null;
  const cfg = brushConfig(kind, tip);
  const table = brushTable();
  const alpha = cfg.inertia == null ? 1 : cfg.inertia;
  const splitPx = table.SPLIT_PX || 3;
  const stepPx = table.STEP_PX || 1.5;
  const maxSplits = table.MAX_SPLITS || 8;

  strokeAt(points, from, _c1);
  let pDisp = pressure == null ? _c1.pressure : pressure;
  synthPush(_c1.x, _c1.y, _c1.t, pDisp);

  for (let i = from; i < to; i++) {
    controlAt(points, i - 1, n, extra, _c0);
    controlAt(points, i, n, extra, _c1);
    controlAt(points, i + 1, n, extra, _c2);
    controlAt(points, i + 2, n, extra, _c3);
    const rawP = _c2.pressure;
    pDisp = pDisp + (rawP - pDisp) * alpha;
    const len = distPts(_c1, _c2);
    const sharp =
      (_c1.x - _c0.x) * (_c2.x - _c1.x) + (_c1.y - _c0.y) * (_c2.y - _c1.y) < 0;
    let splits = 1;
    if (!sharp && len > splitPx) {
      splits = Math.min(maxSplits, Math.max(1, Math.ceil(len / stepPx)));
    }
    for (let s = 1; s <= splits; s++) {
      const u = s / splits;
      const c = splits > 1 ? catmullCentripetal(_c0, _c1, _c2, _c3, u) : null;
      const x = c ? c.x : _c1.x + (_c2.x - _c1.x) * u;
      const y = c ? c.y : _c1.y + (_c2.y - _c1.y) * u;
      const t = _c1.t + (_c2.t - _c1.t) * u;
      const pr = pDisp;
      if (s === splits) {
        synthPush(_c2.x, _c2.y, _c2.t, pr);
      } else {
        synthPush(x, y, t, pr);
      }
    }
  }
  synth.pressure = pDisp;
  if (extra && to === n) synth.predicted = 1;
  return synth;
}

function drawPressureSegments(points, style, target, kind, tip, alpha) {
  const n = strokeLen(points);
  const pred = (points && points.predicted) || 0;
  applyTipCaps(target, tip);
  target.strokeStyle = style.color;
  const baseA = alpha == null ? 1 : alpha;
  for (let i = 1; i < n; i++) {
    const a = strokeAt(points, i - 1, _ptA);
    const b = strokeAt(points, i, _ptB);
    target.globalAlpha = pred && i === n - 1 ? baseA * 0.6 : baseA;
    target.beginPath();
    target.lineWidth = widthAtSample(
      style.width,
      (a.pressure + b.pressure) * 0.5,
      segmentSpeed(a, b),
      kind,
      tip
    );
    target.moveTo(a.x, a.y);
    target.lineTo(b.x, b.y);
    target.stroke();
  }
  target.globalAlpha = 1;
}

function applyTipCaps(target, tip) {
  if (tip === "square") {
    target.lineCap = "square";
    target.lineJoin = "miter";
  } else if (tip === "chisel") {
    target.lineCap = "butt";
    target.lineJoin = "bevel";
  } else {
    target.lineCap = "round";
    target.lineJoin = "round";
  }
}

/**
 * A committed stroke with a dash, heads or a closed outline: one continuous
 * path at its mean pressure (so the pattern runs on), then fill, heads. Never
 * used for the live stroke (opts.fast), so drawing costs nothing extra.
 */
function drawDecoratedStroke(points, style, target) {
  const kind = style.kind || "pen";
  const tip = style.tip || "round";
  const display = synthesizeDisplayPoints(points, { kind, tip });
  const n = strokeLen(display);
  if (!n) return;
  const xy = [];
  let sumP = 0;
  for (let i = 0; i < n; i++) {
    const p = strokeAt(display, i, _ptA);
    xy.push([p.x, p.y]);
    sumP += p.pressure;
  }
  // A real pen's line is as wide as its ribbon, so a head does not thin it.
  const width = isRibbon(points, style)
    ? 2 * ribbonRadius(style.width, meanPressure(points))
    : widthAtSample(style.width, sumP / n, 0, kind, tip);
  const alpha = kind === "chalk" ? 0.7 : 1;
  const closed = !!style.closed && n >= 3;
  if (onOneSpot(points)) {
    dot(target, xy[0][0], xy[0][1], width / 2, style.color, alpha);
    return;
  }
  target.save();
  target.globalAlpha = alpha;
  applyTipCaps(target, tip);
  if (style.dash === "dotted" || style.dash === "dashdot") target.lineCap = "round";
  target.lineWidth = width;
  target.strokeStyle = style.color;
  target.setLineDash(dashArray(style.dash, width));
  target.beginPath();
  target.moveTo(xy[0][0], xy[0][1]);
  for (let i = 1; i < n; i++) target.lineTo(xy[i][0], xy[i][1]);
  if (closed) {
    target.closePath();
    if (style.fill) {
      target.fillStyle = style.fill;
      target.fill();
    }
  }
  target.stroke();
  target.restore();
  if (!style.closed) {
    target.save();
    target.globalAlpha = alpha;
    for (const [name, atStart] of [[style.head_start, true], [style.head_end, false]]) {
      const end = name && name !== "none" ? endDirection(xy, atStart) : null;
      if (end) drawHeads(target, headParts(name, end[0], end[1], end[2], end[3], width), style.color, width);
    }
    target.restore();
  }
}

function meanPressure(points) {
  const n = strokeLen(points);
  let sum = 0;
  for (let i = 0; i < n; i++) sum += strokeAt(points, i, _ptA).pressure;
  return sum / n;
}

/** Whether every sample from `from` on is where the first one is. */
function onOneSpot(points, from = 1) {
  const { x, y } = strokeAt(points, 0, _ptA);
  for (let i = from; i < strokeLen(points); i++) {
    const p = strokeAt(points, i, _ptA);
    if (p.x !== x || p.y !== y) return false;
  }
  return true;
}

function dot(target, x, y, r, color, alpha) {
  target.fillStyle = color;
  target.globalAlpha = alpha;
  target.beginPath();
  target.arc(x, y, r, 0, Math.PI * 2);
  target.fill();
  target.globalAlpha = 1;
}

/** A tap: a dot as wide as the brush at its hardest press (a line would paint nothing). */
function paintDot(target, points, style, fast) {
  const n = strokeLen(points);
  let press = 0;
  for (let i = 0; i < n; i++) press = Math.max(press, strokeAt(points, i, _ptA).pressure);
  const { x, y } = _ptA;
  const kind = fast && style.kind === "chalk" ? "pen" : style.kind || "pen";
  const w = widthAtSample(style.width, press, 0, kind, style.tip || "round");
  if (kind === "chalk") {
    for (const pass of CHALK_PASSES) dot(target, x + pass.ox, y + pass.oy, (w * pass.wMul) / 2, style.color, pass.a);
  } else {
    dot(target, x, y, w / 2, style.color, kind === "fountain" ? 0.92 : 1);
  }
  return { minX: x - w, minY: y - w, maxX: x + w, maxY: y + w };
}

/** Hulls filled as one path: the cost of filling a path grows with its square. */
const HULLS_PER_FILL = 64;

/**
 * Fill the ribbon through circles `from` .. `to - 1` of `data`; returns its
 * bounds or null. Every piece winds the same way, so overlaps add up under the
 * nonzero rule and leave no holes; neighbouring paths share a circle, and as the
 * ink is opaque only an edge pixel or two darkens there. Circles that differ less than
 * `slack` px from the last one drawn are passed over: a pen held still piles up
 * thousands on one spot, too slow to fill in every live frame.
 */
function paintRibbon(target, data, from, to, color, slack = 0) {
  if (from >= to) return null;
  target.fillStyle = color;
  target.globalAlpha = 1;
  target.beginPath();
  if (to - from === 1) circle(target, data, from * 3);
  let a = from * 3;
  let hulls = 0;
  const end = (to - 1) * 3;
  for (let o = a + 3; o <= end; o += 3) {
    const change = slack && Math.hypot(data[o] - data[a], data[o + 1] - data[a + 1]) + Math.abs(data[o + 2] - data[a + 2]);
    if (change < slack && o < end) continue;
    if (hulls === HULLS_PER_FILL) {
      target.fill();
      target.beginPath();
      hulls = 0;
    }
    hull(target, data, a, o);
    hulls += 1;
    a = o;
  }
  target.fill();
  const box = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
  for (let o = from * 3; o < to * 3; o += 3) {
    const r = data[o + 2];
    box.minX = Math.min(box.minX, data[o] - r);
    box.minY = Math.min(box.minY, data[o + 1] - r);
    box.maxX = Math.max(box.maxX, data[o] + r);
    box.maxY = Math.max(box.maxY, data[o + 1] + r);
  }
  return box;
}

function circle(target, data, o) {
  target.moveTo(data[o] + data[o + 2], data[o + 1]);
  target.arc(data[o], data[o + 1], data[o + 2], 0, Math.PI * 2);
  target.closePath();
}

/** The outline around the circles at `a` and `b`: an arc on each and their common tangents. */
function hull(target, data, a, b) {
  const dx = data[b] - data[a];
  const dy = data[b + 1] - data[a + 1];
  const ra = data[a + 2];
  const rb = data[b + 2];
  const d = Math.hypot(dx, dy);
  if (d <= Math.abs(ra - rb) + 1e-4) {
    circle(target, data, ra > rb ? a : b);
    return;
  }
  const along = Math.atan2(dy, dx);
  const open = Math.acos((ra - rb) / d);
  target.moveTo(data[b] + rb * Math.cos(along - open), data[b + 1] + rb * Math.sin(along - open));
  target.arc(data[b], data[b + 1], rb, along - open, along + open);
  target.arc(data[a], data[a + 1], ra, along + open, along - open + Math.PI * 2);
  target.closePath();
}

/**
 * Paint a whole stroke. `opts.fast` is the plain look strokes have while drawn;
 * `opts.open` says that its pen has not lifted yet (someone else's live ink).
 */
export function paintStroke(target, points, style, opts) {
  const fast = !!(opts && opts.fast);
  if (!strokeLen(points)) return;
  if (!fast && isDecorated(style)) {
    drawDecoratedStroke(points, style, target);
  } else if (isRibbon(points, style)) {
    const ribbon = createRibbon();
    ribbon.update(points, style.width, null, !(opts && opts.open));
    paintRibbon(target, ribbon.data, 0, ribbon.count, style.color);
  } else if (onOneSpot(points)) {
    paintDot(target, points, style, fast);
  } else {
    paintDisplay(target, synthesizeDisplayPoints(points, { kind: style.kind, tip: style.tip }), style, fast);
  }
}

const CHALK_PASSES = [
  { ox: 0, oy: 0, wMul: 1.7, a: 0.38 },
  { ox: 0.8, oy: -0.6, wMul: 1.1, a: 0.28 },
  { ox: -0.7, oy: 0.5, wMul: 0.9, a: 0.22 },
];

function paintDisplay(target, display, style, fast) {
  const kind = style.kind || "pen";
  const tip = style.tip || "round";
  const n = strokeLen(display);
  if (!n) return;
  const renderKind = fast && kind === "chalk" ? "pen" : kind;
  const pred = display.predicted || 0;

  if (renderKind === "fountain") {
    drawPressureSegments(display, style, target, "fountain", tip, 0.92);
    return;
  }
  if (renderKind === "chalk") {
    applyTipCaps(target, tip);
    target.strokeStyle = style.color;
    for (const pass of CHALK_PASSES) {
      for (let i = 1; i < n; i++) {
        const a = strokeAt(display, i - 1, _ptA);
        const b = strokeAt(display, i, _ptB);
        const segP = (a.pressure + b.pressure) * 0.5;
        const baseW = widthAtSample(style.width, segP, segmentSpeed(a, b), "chalk", tip);
        target.globalAlpha = (pred && i === n - 1 ? 0.6 : 1) * pass.a;
        target.beginPath();
        target.lineWidth = baseW * pass.wMul;
        const j0 = ((i - 1) % 3) - 1;
        const j1 = (i % 3) - 1;
        target.moveTo(a.x + pass.ox + j0 * 0.35, a.y + pass.oy + j1 * 0.35);
        target.lineTo(b.x + pass.ox + j1 * 0.35, b.y + pass.oy + ((i + 1) % 3 - 1) * 0.35);
        target.stroke();
      }
    }
    target.globalAlpha = 1;
    return;
  }
  if (tip === "chisel") {
    target.strokeStyle = style.color;
    applyTipCaps(target, "chisel");
    for (let i = 1; i < n; i++) {
      const a = strokeAt(display, i - 1, _ptA);
      const b = strokeAt(display, i, _ptB);
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const len = Math.hypot(dx, dy) || 1;
      const w = widthAtSample(
        style.width,
        (a.pressure + b.pressure) * 0.5,
        segmentSpeed(a, b),
        "pen",
        "chisel"
      );
      const nx = (-dy / len) * w * 0.55;
      const ny = (dx / len) * w * 0.55;
      target.globalAlpha = pred && i === n - 1 ? 0.6 : 1;
      target.beginPath();
      target.lineWidth = w * 0.35;
      target.moveTo(a.x - nx, a.y - ny);
      target.lineTo(a.x + nx, a.y + ny);
      target.lineTo(b.x + nx, b.y + ny);
      target.lineTo(b.x - nx, b.y - ny);
      target.closePath();
      target.fillStyle = style.color;
      target.fill();
    }
    target.globalAlpha = 1;
    return;
  }
  drawPressureSegments(display, style, target, "pen", tip, 1);
}

/** Page px around `display` that its paint can reach, or null. */
function boundsOf(display, style) {
  if (display.count < 2) return null;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (let i = 0; i < display.count; i++) {
    const x = display.packed[i * 4];
    const y = display.packed[i * 4 + 1];
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  }
  // The widest a tip gets (full pressure), as a radius with room for square
  // caps' corners and the chisel's side.
  const pad = widthAtSample(style.width, 1, 0, style.kind || "pen", style.tip || "round");
  return { minX: minX - pad, minY: minY - pad, maxX: maxX + pad, maxY: maxY + pad };
}

/** How much a live ribbon may differ from the finished one (page px). */
const LIVE_SLACK_PX = 0.1;

/** The box around two boxes, either of which may be null. */
export function joinBoxes(a, b) {
  if (!a || !b) return a || b;
  return {
    minX: Math.min(a.minX, b.minX),
    minY: Math.min(a.minY, b.minY),
    maxX: Math.max(a.maxX, b.maxX),
    maxY: Math.max(a.maxY, b.maxY),
  };
}

/**
 * The stroke being drawn, painted once per piece instead of whole every frame.
 *
 * A curve segment depends on the point after its end, so all but the last two
 * segments never change again: `settle` paints those onto a layer that keeps
 * them, and then `tail` paints the rest, prediction included, where the caller
 * can wipe it next frame. Together they paint what paintStroke would.
 *
 * A stroke is a ribbon (ribbon.js) from the first sample whose pressure
 * differs. What the plain brush settled before that comes off the layer.
 */
export function createLiveInk() {
  let settled; // segments already on the layer; circles, for a ribbon
  let pressure; // smoothed pressure where they end
  let ribbon;
  let seen; // samples looked at so far
  let still; // they are all on one spot
  let inked; // bounds of the plain pieces on the layer
  const reset = () => {
    settled = 0;
    pressure = null;
    ribbon = null;
    seen = 0;
    still = true;
    inked = null;
  };
  reset();
  const piece = (points, style, to, next) =>
    synthesizeRange(points, { kind: style.kind, tip: style.tip, next }, settled, to, pressure);

  function look(target, points, style) {
    const n = strokeLen(points);
    if (still) still = onOneSpot(points, seen);
    if (!ribbon && ribbonStyle(style)) {
      const first = strokeAt(points, 0, _ptA).pressure;
      for (let i = seen; i < n && !ribbon; i++) {
        if (strokeAt(points, i, _ptA).pressure !== first) ribbon = createRibbon();
      }
      if (ribbon && settled) {
        target.save();
        target.setTransform(1, 0, 0, 1, 0, 0);
        target.clearRect(0, 0, target.canvas.width, target.canvas.height);
        target.restore();
        settled = 0;
      }
    }
    seen = n;
  }

  return {
    reset,
    /** Paint what became final since the last call; returns the bounds of what changed or null. */
    settle(target, points, style) {
      if (!strokeLen(points)) return null;
      const plain = !ribbon;
      look(target, points, style);
      if (ribbon) {
        ribbon.update(points, style.width);
        const wiped = plain ? inked : null;
        if (ribbon.settled <= settled) return wiped;
        const box = paintRibbon(target, ribbon.data, Math.max(settled - 1, 0), ribbon.settled, style.color, LIVE_SLACK_PX);
        settled = ribbon.settled;
        return joinBoxes(wiped, box);
      }
      const to = strokeLen(points) - 2;
      if (still || to <= settled) return null;
      const display = piece(points, style, to, null);
      paintDisplay(target, display, style, true);
      settled = to;
      pressure = display.pressure;
      const box = boundsOf(display, style);
      inked = joinBoxes(inked, box);
      return box;
    },
    /** Paint the rest, up to the predicted point `next` if any; returns its bounds or null. */
    tail(target, points, style, next) {
      const n = strokeLen(points);
      if (n < 1) return null;
      if (ribbon) {
        ribbon.update(points, style.width, next);
        return paintRibbon(target, ribbon.data, Math.max(settled - 1, 0), ribbon.count, style.color, LIVE_SLACK_PX);
      }
      if (still && !next) return paintDot(target, points, style, true);
      const display = piece(points, style, n - 1 + (next ? 1 : 0), next);
      paintDisplay(target, display, style, true);
      return boundsOf(display, style);
    },
  };
}
