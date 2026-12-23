/**
 * The smooth brush: a round pen stroke as one ribbon, a line of circles whose
 * hull is filled as one shape. Geometry only; ink.js paints it, its numbers are
 * in brush.js, and kinds/_ribbon.py is the same arithmetic for the exports.
 *
 * - Smoothing adds no lag: a sample is averaged with as many after it as before
 *   it, so the last one, under the pen, stays where the pen is.
 * - It keeps the writing's shape: no sample moves more than MAX_SHIFT_PX.
 * - The ends follow the hand: a slow stop ends round, a flick runs out long and
 *   fine. The start is shaped while drawing, the end when the pen lifts.
 */

import "./brush.js";
import { catmullCentripetal, distPts, strokeAt, strokeLen } from "./samples.js";

const numbers = () => globalThis.apeSketchBrush.ribbon;

/** Whether the samples' pressures differ at all: the mark of a real pen. */
export function pressureDiffers(points) {
  const n = strokeLen(points);
  if (n < 2) return false;
  const p = {};
  const first = strokeAt(points, 0, p).pressure;
  for (let i = 1; i < n; i++) if (strokeAt(points, i, p).pressure !== first) return true;
  return false;
}

/** Whether a style is the smooth brush's, given a real pen. */
export function ribbonStyle(style) {
  return ((style && style.kind) || "pen") === "pen" && ((style && style.tip) || "round") === "round";
}

export function isRibbon(points, style) {
  return ribbonStyle(style) && pressureDiffers(points);
}

/** Radius at `pressure`, away from the ends. */
export function ribbonRadius(width, pressure) {
  const { FULL_PRESSURE, CURVE, WIDTH } = numbers();
  const q = Math.pow(Math.min(1, Math.max(pressure, 0) / FULL_PRESSURE), CURVE);
  return (width / 2) * (WIDTH[0] + WIDTH[1] * q);
}

/** The widest radius a ribbon of this width can have. */
export function ribbonReach(width) {
  return Math.max(ribbonRadius(width, 1), numbers().MIN_RADIUS);
}

/** How an end the pen passed at `speed` narrows: the share of the width at a distance from it. */
function taper(speed, room) {
  const { SLOW, FAST, TAPER_PX, TAPER_TIP } = numbers();
  const flick = Math.sqrt(Math.max(0, Math.min(1, (speed - SLOW) / (FAST - SLOW))));
  const length = Math.min(TAPER_PX[0] + (TAPER_PX[1] - TAPER_PX[0]) * flick, room);
  const thin = TAPER_TIP[0] + (TAPER_TIP[1] - TAPER_TIP[0]) * flick;
  return (distance) =>
    length < 0.5 || distance >= length
      ? 1
      : thin + (1 - thin) * Math.sin(((Math.PI / 2) * Math.max(distance, 0)) / length);
}

/**
 * A ribbon that grows with its stroke. `data` holds x, y, radius per circle;
 * `update` rewrites it from circle `settled` on, and those before never change.
 */
export function createRibbon() {
  const data = [];
  let done = 0; // samples whose circles are final
  let doneLength = 0; // length of the ribbon up to the last of those
  const s = {};
  const ribbon = { data, count: 0, settled: 0, update };
  return ribbon;

  /** Take in `points`, up to the predicted sample `next` if any; `lifted` shapes the end. */
  function update(points, width, next = null, lifted = false) {
    const { WINDOW, MAX_SHIFT_PX, SPEED_SAMPLES, START_SHARE, STEP_PX, MAX_SPLITS, MIN_RADIUS, MARGIN_PX, TAPER_PX } =
      numbers();
    const longest = TAPER_PX[1];
    data.length = ribbon.settled * 3;
    const real = strokeLen(points);
    if (real < 1) return;
    const n = real + (next ? 1 : 0);

    function raw(i) {
      if (i >= real) return next;
      // The pen's last report before the lift has almost no pressure: a needle on the tip.
      const before = lifted && i > 0 && i === real - 1 ? strokeAt(points, i - 1, s).pressure : -Infinity;
      strokeAt(points, i, s);
      s.pressure = Math.max(s.pressure, before);
      return s;
    }

    /** Sample `i` averaged with its neighbours, the same number on each side. */
    function knot(i) {
      const reach = Math.min(WINDOW, i, n - 1 - i);
      let x = 0;
      let y = 0;
      let p = 0;
      let sum = 0;
      for (let j = -reach; j <= reach; j++) {
        const w = reach + 1 - Math.abs(j);
        const at = raw(i + j);
        x += at.x * w;
        y += at.y * w;
        p += at.pressure * w;
        sum += w;
      }
      const at = raw(i);
      const dx = x / sum - at.x;
      const dy = y / sum - at.y;
      const k = Math.min(1, MAX_SHIFT_PX / Math.max(Math.hypot(dx, dy), 1e-9));
      return { x: at.x + dx * k, y: at.y + dy * k, pressure: p / sum };
    }

    /** Page px a millisecond between two samples; 0 when their times say nothing. */
    function speed(from, to) {
      const span = raw(to).t - raw(from).t;
      if (!(span > 0)) return 0;
      let length = 0;
      let { x, y } = raw(from);
      for (let i = from + 1; i <= to; i++) {
        const b = raw(i);
        length += Math.hypot(b.x - x, b.y - y);
        ({ x, y } = b);
      }
      return length / Math.max(span, 1);
    }

    // The smoothed samples still open, with two before them for the curve.
    const from = Math.max(done - 2, 0);
    const knots = [];
    for (let i = from; i < n; i++) knots.push(knot(i));
    const at = (i) => knots[Math.max(0, Math.min(n - 1, i)) - from];

    const lengths = new Array(n - from).fill(0);
    const start = Math.max(done - 1, from);
    lengths[start - from] = doneLength;
    for (let i = start + 1; i < n; i++) lengths[i - from] = lengths[i - 1 - from] + distPts(at(i - 1), at(i));
    const total = lengths[real - 1 - from]; // without the prediction: it may be taken back
    // The start's speed is fixed by its first samples, before anything settles.
    const head = taper(speed(0, Math.min(SPEED_SAMPLES, real - 1)) * START_SHARE, total / 3);
    const foot = lifted ? taper(speed(Math.max(real - 1 - SPEED_SAMPLES, 0), real - 1), total / 3) : () => 1;

    // Final: its whole window is in, and a lift can no longer taper it.
    let last = done;
    if (total > 3 * longest + MARGIN_PX) {
      while (last + WINDOW + 2 < real && total - lengths[last - from] > longest + MARGIN_PX) last++;
    }

    function push(x, y, pressure, along) {
      const share = Math.min(head(along), foot(total - along));
      data.push(x, y, Math.max(ribbonRadius(width, pressure) * share, MIN_RADIUS));
    }

    let settled = ribbon.settled;
    for (let i = done; i < n; i++) {
      const b = at(i);
      if (i > 0) {
        const a = at(i - 1);
        const len = distPts(a, b);
        const splits = Math.min(MAX_SPLITS, Math.max(1, Math.ceil(len / STEP_PX)));
        for (let k = 1; k < splits; k++) {
          const u = k / splits;
          const c = catmullCentripetal(at(Math.max(i - 2, 0)), a, b, at(i + 1), u);
          push(c.x, c.y, a.pressure + (b.pressure - a.pressure) * u, lengths[i - 1 - from] + len * u);
        }
      }
      push(b.x, b.y, b.pressure, lengths[i - from]);
      if (i === last - 1) {
        settled = data.length / 3;
        doneLength = lengths[i - from];
      }
    }
    ribbon.count = data.length / 3;
    ribbon.settled = settled;
    done = last;
  }
}

/** The circles of a finished stroke, flat: x, y, radius of each. */
export function ribbonCircles(points, width) {
  const ribbon = createRibbon();
  ribbon.update(points, width, null, true);
  return ribbon.data;
}
