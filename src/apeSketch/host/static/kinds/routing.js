/**
 * Connector routing on the board (spec item 8): src/apeSketch/routing.py
 * written again, function for function, with boxes as {minX, minY, maxX,
 * maxY}. tests/fixtures/connector_cases.json (generated from the Python side)
 * holds the two together: tests/fixtures/connector_check.mjs runs every case
 * here and tests/test_connectors.py compares. Keep the arithmetic in the same
 * order as the Python: the fixture compares to 1e-9 and the side choices are
 * exact comparisons of products. The module doc of routing.py explains the
 * rules (sides, anchors, auto, center, elbow).
 *
 * Pure: no DOM, no page. An end is {point: [x, y]} (free), {box, side, anchor}
 * (bound) or {} (bound to an object that is gone: it sits on the other end).
 */

export const SIDES = Object.freeze(["top", "right", "bottom", "left", "center", "auto"]);
export const EDGES = Object.freeze(["top", "right", "bottom", "left"]);
export const ROUTES = Object.freeze(["straight", "elbow"]);
/** How far past the farther end an elbow goes out when both ends leave the same way. */
export const ELBOW_GAP = 24;

export function boxCenter(box) {
  return [(box.minX + box.maxX) / 2, (box.minY + box.maxY) / 2];
}

/** The point `anchor` of the way along `side` of `box` (the centre for others). */
export function sidePoint(box, side, anchor) {
  if (side === "top") return [box.minX + anchor * (box.maxX - box.minX), box.minY];
  if (side === "bottom") return [box.minX + anchor * (box.maxX - box.minX), box.maxY];
  if (side === "left") return [box.minX, box.minY + anchor * (box.maxY - box.minY)];
  if (side === "right") return [box.maxX, box.minY + anchor * (box.maxY - box.minY)];
  return boxCenter(box);
}

/** The edge the ray from the box centre to `toward` leaves through ("right" on a tie). */
export function facingSide(box, toward) {
  const [cx, cy] = boxCenter(box);
  const dx = toward[0] - cx;
  const dy = toward[1] - cy;
  const w = box.maxX - box.minX;
  const h = box.maxY - box.minY;
  if (Math.abs(dx) * h >= Math.abs(dy) * w) return dx >= 0 ? "right" : "left";
  return dy >= 0 ? "bottom" : "top";
}

/** Where the ray from the box centre to `toward` leaves the box; the centre when inside. */
export function clipPoint(box, toward) {
  const [cx, cy] = boxCenter(box);
  const dx = toward[0] - cx;
  const dy = toward[1] - cy;
  let t = Infinity;
  if (dx !== 0) t = ((box.maxX - box.minX) / 2) / Math.abs(dx);
  if (dy !== 0) t = Math.min(t, ((box.maxY - box.minY) / 2) / Math.abs(dy));
  if (t >= 1) return [cx, cy];
  return [cx + dx * t, cy + dy * t];
}

function hasBox(end) {
  return end && end.box != null;
}

function reference(end) {
  if (!hasBox(end)) return end && end.point ? end.point : null;
  if (EDGES.includes(end.side)) return sidePoint(end.box, end.side, anchorOf(end));
  return boxCenter(end.box);
}

function anchorOf(end) {
  return end.anchor == null ? 0.5 : end.anchor;
}

function sideOf(end) {
  return end.side || "auto";
}

/** [point, edge], or [null, null] for a straight `center` end (clipped later). */
function place(end, other, route) {
  if (!hasBox(end)) return [end && end.point ? end.point : null, null];
  const side = sideOf(end);
  if (EDGES.includes(side)) return [sidePoint(end.box, side, anchorOf(end)), side];
  if (side === "auto" || route === "elbow") {
    const facing = facingSide(end.box, other != null ? other : boxCenter(end.box));
    const anchor = side === "auto" ? anchorOf(end) : 0.5;
    return [sidePoint(end.box, facing, anchor), facing];
  }
  return [null, null];
}

/** The way an end leaves: its edge, or for a free end the dominant way towards `there`. */
function outward(side, here, there) {
  if (EDGES.includes(side)) return side;
  const dx = there[0] - here[0];
  const dy = there[1] - here[1];
  if (Math.abs(dx) >= Math.abs(dy)) return dx >= 0 ? "right" : "left";
  return dy >= 0 ? "bottom" : "top";
}

/** `points` without repeats and straight-through corners; two points at least. */
export function simplify(points) {
  const out = [];
  for (const p of points) {
    const last = out[out.length - 1];
    if (last && p[0] === last[0] && p[1] === last[1]) continue;
    if (out.length >= 2) {
      const a = out[out.length - 2];
      const b = last;
      if ((a[0] === b[0] && b[0] === p[0]) || (a[1] === b[1] && b[1] === p[1])) {
        out[out.length - 1] = p;
        continue;
      }
    }
    out.push(p);
  }
  if (out.length === 1) out.push(out[0]);
  return out;
}

/** Axis-aligned path from `a` to `b`, each leaving the way its edge faces (`outA`, `outB`). */
export function elbow(a, outA, b, outB) {
  const hA = outA === "left" || outA === "right";
  const hB = outB === "left" || outB === "right";
  if (hA && hB) {
    let x;
    if (outA !== outB) x = (a[0] + b[0]) / 2;
    else if (outA === "right") x = Math.max(a[0], b[0]) + ELBOW_GAP;
    else x = Math.min(a[0], b[0]) - ELBOW_GAP;
    return simplify([a, [x, a[1]], [x, b[1]], b]);
  }
  if (!hA && !hB) {
    let y;
    if (outA !== outB) y = (a[1] + b[1]) / 2;
    else if (outA === "bottom") y = Math.max(a[1], b[1]) + ELBOW_GAP;
    else y = Math.min(a[1], b[1]) - ELBOW_GAP;
    return simplify([a, [a[0], y], [b[0], y], b]);
  }
  if (hA) return simplify([a, [b[0], a[1]], b]);
  return simplify([a, [a[0], b[1]], b]);
}

/** Place both ends and route between them: {points, startSide, endSide}. */
export function route(start, end, kind = "straight") {
  const refA = reference(start);
  const refB = reference(end);
  let [pa, sa] = place(start, refB, kind);
  let [pb, sb] = place(end, refA, kind);
  // A straight `center` end aims at the other end as placed, or at its reference
  // when that end aims too (both read before either is clipped).
  const aimA = pb != null ? pb : refB;
  const aimB = pa != null ? pa : refA;
  if (pa == null && hasBox(start)) pa = clipPoint(start.box, aimA != null ? aimA : boxCenter(start.box));
  if (pb == null && hasBox(end)) pb = clipPoint(end.box, aimB != null ? aimB : boxCenter(end.box));
  if (pa == null && pb == null) {
    pa = [0, 0];
    pb = [0, 0];
  } else if (pa == null) pa = pb;
  else if (pb == null) pb = pa;
  const points =
    kind === "elbow" ? elbow(pa, outward(sa, pa, pb), pb, outward(sb, pb, pa)) : simplify([pa, pb]);
  return { points, startSide: sa, endSide: sb };
}

// ---------------------------------------------------------------- along the route

export function length(points) {
  let total = 0;
  for (let i = 1; i < points.length; i++) {
    const dx = points[i][0] - points[i - 1][0];
    const dy = points[i][1] - points[i - 1][1];
    total += Math.sqrt(dx * dx + dy * dy);
  }
  return total;
}

/** The point halfway along the polyline (where a label is centred). */
export function midpoint(points) {
  const total = length(points);
  if (total === 0) return points[0];
  const half = total / 2;
  let walked = 0;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const seg = Math.sqrt(dx * dx + dy * dy);
    if (seg > 0 && walked + seg >= half) {
      const t = (half - walked) / seg;
      return [a[0] + dx * t, a[1] + dy * t];
    }
    walked += seg;
  }
  return points[points.length - 1];
}

export function pointsBox(points) {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const [x, y] of points) {
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  return { minX, minY, maxX, maxY };
}

/** Distance from (x, y) to the segment a-b. */
export function segmentDistance(x, y, a, b) {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const len2 = dx * dx + dy * dy;
  let t = len2 > 0 ? ((x - a[0]) * dx + (y - a[1]) * dy) / len2 : 0;
  t = Math.max(0, Math.min(1, t));
  const px = a[0] + dx * t - x;
  const py = a[1] + dy * t - y;
  return Math.sqrt(px * px + py * py);
}

export default { SIDES, EDGES, ROUTES, route, midpoint, length, pointsBox, simplify, elbow };
