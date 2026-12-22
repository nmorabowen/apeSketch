/**
 * The ink engine: stroke samples to paint. Pure canvas 2D over raw
 * [x, y, t, pressure] points; the feel lives in brush.js (ADR 0010).
 */

import { dashArray, drawHeads, endDirection, headParts, isDecorated } from "./kinds/linestyle.js";

export function strokeLen(points) {
  if (!points) return 0;
  if (points.packed) return points.count | 0;
  return points.length;
}

const _ptA = { x: 0, y: 0, t: 0, pressure: 0.5 };
const _ptB = { x: 0, y: 0, t: 0, pressure: 0.5 };

function strokeAt(points, i, out) {
  if (points.packed) {
    const o = i * 4;
    out.x = points.packed[o];
    out.y = points.packed[o + 1];
    out.t = points.packed[o + 2];
    out.pressure = points.packed[o + 3];
    return out;
  }
  const p = points[i];
  if (Array.isArray(p)) {
    out.x = p[0];
    out.y = p[1];
    out.t = p[2] || 0;
    out.pressure = p.length > 3 ? p[3] : 0.5;
  } else {
    out.x = p.x;
    out.y = p.y;
    out.t = p.t || 0;
    out.pressure = typeof p.pressure === "number" ? p.pressure : 0.5;
  }
  return out;
}

function brushTable() {
  return globalThis.apeSketchBrush || {
    USE_INK_PREDICT: true,
    SPEED_REF: 3,
    SPLIT_PX: 3,
    STEP_PX: 1.5,
    MAX_SPLITS: 8,
    PREDICT_MS: 16,
    PREDICT_MAX_PX: 8,
    NATIVE_MAX_PX: 24,
    pen: {
      round: { pressure: [0.35, 1.3], velocity: -0.15, inertia: 1 },
      square: { pressure: [0.4, 1.2], velocity: -0.1, inertia: 1 },
      chisel: { pressure: [0.5, 1.0], velocity: -0.05, inertia: 1 },
    },
    fountain: {
      round: { pressure: [0.45, 1.8], velocity: -0.2, inertia: 0.35 },
      square: { pressure: [0.45, 1.8], velocity: -0.2, inertia: 0.35 },
      chisel: { pressure: [0.45, 1.8], velocity: -0.15, inertia: 0.35 },
    },
    chalk: {
      round: { pressure: [0.55, 1.05], velocity: -0.08, inertia: 1 },
      square: { pressure: [0.55, 1.05], velocity: -0.08, inertia: 1 },
      chisel: { pressure: [0.55, 1.05], velocity: -0.06, inertia: 1 },
    },
  };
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
const _cr = { x: 0, y: 0 };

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

function distPts(a, b) {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

const _mA1 = { x: 0, y: 0 };
const _mA2 = { x: 0, y: 0 };
const _mA3 = { x: 0, y: 0 };
const _mB1 = { x: 0, y: 0 };
const _mB2 = { x: 0, y: 0 };

function mix2(ax, ay, bx, by, ta, tb, tq, out) {
  if (Math.abs(tb - ta) < 1e-9) {
    out.x = ax;
    out.y = ay;
    return out;
  }
  const u = (tq - ta) / (tb - ta);
  out.x = ax + (bx - ax) * u;
  out.y = ay + (by - ay) * u;
  return out;
}

/** Centripetal Catmull-Rom between p1 and p2; t in [0,1]. Writes _cr. */
function catmullCentripetal(p0, p1, p2, p3, t) {
  const d01 = Math.pow(distPts(p0, p1), 0.5);
  const d12 = Math.pow(distPts(p1, p2), 0.5);
  const d23 = Math.pow(distPts(p2, p3), 0.5);
  const t0 = 0;
  const t1 = t0 + Math.max(d01, 1e-6);
  const t2 = t1 + Math.max(d12, 1e-6);
  const t3 = t2 + Math.max(d23, 1e-6);
  const tt = t1 + t * (t2 - t1);
  mix2(p0.x, p0.y, p1.x, p1.y, t0, t1, tt, _mA1);
  mix2(p1.x, p1.y, p2.x, p2.y, t1, t2, tt, _mA2);
  mix2(p2.x, p2.y, p3.x, p3.y, t2, t3, tt, _mA3);
  mix2(_mA1.x, _mA1.y, _mA2.x, _mA2.y, t0, t2, tt, _mB1);
  mix2(_mA2.x, _mA2.y, _mA3.x, _mA3.y, t1, t3, tt, _mB2);
  return mix2(_mB1.x, _mB1.y, _mB2.x, _mB2.y, t1, t2, tt, _cr);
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
      if (splits > 1) catmullCentripetal(_c0, _c1, _c2, _c3, u);
      const x = splits > 1 ? _cr.x : _c1.x + (_c2.x - _c1.x) * u;
      const y = splits > 1 ? _cr.y : _c1.y + (_c2.y - _c1.y) * u;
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
  const width = widthAtSample(style.width, sumP / n, 0, kind, tip);
  const alpha = kind === "chalk" ? 0.7 : 1;
  const closed = !!style.closed && n >= 3;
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

/** Paint a whole stroke. `opts.fast` is the plain look strokes have while drawn. */
export function paintStroke(target, points, style, opts) {
  const fast = !!(opts && opts.fast);
  if (!fast && isDecorated(style)) {
    drawDecoratedStroke(points, style, target);
    return;
  }
  const display = synthesizeDisplayPoints(points, { kind: style.kind, tip: style.tip });
  paintDisplay(target, display, style, fast);
}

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
    const passDefs = [
      { ox: 0, oy: 0, wMul: 1.7, a: 0.38 },
      { ox: 0.8, oy: -0.6, wMul: 1.1, a: 0.28 },
      { ox: -0.7, oy: 0.5, wMul: 0.9, a: 0.22 },
    ];
    for (const pass of passDefs) {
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

/**
 * The stroke being drawn, painted once per piece instead of whole every frame.
 *
 * A curve segment depends on the point after its end, so all but the last two
 * segments never change again: `settle` paints those onto a layer that keeps
 * them, and `tail` paints the rest, prediction included, where the caller can
 * wipe it next frame. Together they paint exactly what paintStroke would.
 */
export function createLiveInk() {
  let settled = 0; // segments already on the layer
  let pressure = null; // smoothed pressure where they end
  const piece = (points, style, to, next) =>
    synthesizeRange(points, { kind: style.kind, tip: style.tip, next }, settled, to, pressure);
  return {
    reset() {
      settled = 0;
      pressure = null;
    },
    /** Paint what became final since the last call; returns its bounds or null. */
    settle(target, points, style) {
      const to = strokeLen(points) - 2;
      if (to <= settled) return null;
      const display = piece(points, style, to, null);
      paintDisplay(target, display, style, true);
      settled = to;
      pressure = display.pressure;
      return boundsOf(display, style);
    },
    /** Paint the rest, up to the predicted point `next` if any; returns its bounds or null. */
    tail(target, points, style, next) {
      const n = strokeLen(points);
      if (n < 1) return null;
      const display = piece(points, style, n - 1 + (next ? 1 : 0), next);
      paintDisplay(target, display, style, true);
      return boundsOf(display, style);
    },
  };
}
