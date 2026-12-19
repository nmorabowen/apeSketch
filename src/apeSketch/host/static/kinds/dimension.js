/**
 * The "dimension" kind on the board (spec item 18): a measured length between
 * two points, drawn as on a drawing. src/apeSketch/kinds/dimension.py is the
 * other half (its docstring holds the rules); the arithmetic is
 * kinds/measure.js, held to measure.py by tests/fixtures/dimension_cases.json.
 *
 * A point is bound ({object_id, u, v}: fractions of the object's box) or free
 * ({x, y}). A bound point follows its object with no op, through the same
 * machinery as a connector's end: binds / pin / release / bindOps, read by
 * structure.js boundTo / pinErased / releaseBindings / structureOps. Erasing
 * the object frees the point where it was drawn; undoing the erase binds it
 * again. Naming a scale (scale_id) binds the dimension to it the same way.
 *
 * Which scale governs: the named scale; the scale of the image a point is
 * bound to (start first); the scale of the topmost image holding both points;
 * the page scale (the lowest scale bound to no image); else page px.
 *
 * Nothing here runs per ink point: a dimension is measured when it is drawn.
 * Finding its scale reads the page's scales, never every object: the z_order
 * is only consulted to break a tie (two page scales, two images holding both
 * points), and its index is then kept per page until the board's z_order
 * version changes (useZVersion), so bounds / hit / draw stay O(1) amortised.
 */

import { prepareTextContext, textFontCss } from "../textwrap.js";
import * as M from "./measure.js";
import { boundImage, factors, plainTextWidth } from "./scale.js";
import { homeOf, noteHome, objectBounds } from "./structure.js";

export const DEFAULT_COLOR = "#111111";
export const DEFAULT_WIDTH = 1.25;
export const TEXT_SIZE = 14;
const UNBINDABLE = ["connectors", "scales", "dimensions"];
const STYLE_KEYS = ["offset", "text", "units", "style", "color", "width", "text_size"];

function dimensionsOf(page) {
  return (page && page.dimensions) || {};
}

function scalesOf(page) {
  return (page && page.scales) || {};
}

export function pageOfDimension(dim) {
  return homeOf(dim, "dimensions", "dimension_id");
}

export function isBound(end) {
  return !!end && typeof end.object_id === "string";
}

export function endDict(end) {
  if (!end) return { x: 0, y: 0 };
  if (isBound(end)) return { object_id: end.object_id, u: end.u == null ? 0.5 : end.u, v: end.v == null ? 0.5 : end.v };
  return { x: Number(end.x) || 0, y: Number(end.y) || 0 };
}

// ---------------------------------------------------------------- where it is

/** Why the object `id` cannot take a dimension's point on `page`, or null when it can. */
export function unbindable(page, id) {
  for (const collection of UNBINDABLE) {
    if (page && page[collection] && page[collection][id]) return `a dimension's point cannot be bound to that`;
  }
  return objectBounds(page, id) ? null : "no such object";
}

export function endAllowed(page, raw) {
  if (!raw) return false;
  if (typeof raw.object_id !== "string") return true;
  return unbindable(page, raw.object_id) == null;
}

/** The box a bound point reads, or null (gone, or a kind that cannot take one). */
export function targetBox(page, id) {
  if (!page) return null;
  for (const collection of UNBINDABLE) if (page[collection] && page[collection][id]) return null;
  return objectBounds(page, id);
}

function endPoint(page, end) {
  if (!end) return null;
  if (!isBound(end)) return [Number(end.x) || 0, Number(end.y) || 0];
  const box = targetBox(page, end.object_id);
  return box ? M.boxPoint(box, end.u == null ? 0.5 : end.u, end.v == null ? 0.5 : end.v) : null;
}

/** Both points on `page` now (a point whose object is gone sits on the other one). */
export function dimensionPoints(dim, page = pageOfDimension(dim)) {
  let p1 = endPoint(page, dim.start);
  let p2 = endPoint(page, dim.end);
  if (!p1) p1 = p2 || [0, 0];
  if (!p2) p2 = p1;
  return [p1, p2];
}

// The board's z_order version (board.js zVersion: bumped by every z_order change),
// or null where there is none (node tests): then an index is built per lookup.
let zVersionSource = null;

export function useZVersion(source) {
  zVersionSource = source;
}

const zIndexCache = new WeakMap(); // page -> {version, order, index}

/** id -> position in the page's z_order, kept while the z_order version holds. */
function zIndex(page) {
  const order = (page && page.z_order) || [];
  const version = zVersionSource ? zVersionSource() : null;
  if (version != null && page) {
    const hit = zIndexCache.get(page);
    if (hit && hit.version === version && hit.order === order) return hit.index;
  }
  const index = new Map();
  order.forEach((id, i) => index.set(id, i));
  if (version != null && page) zIndexCache.set(page, { version, order, index });
  return index;
}

/** A position lookup that reads the z_order only when first asked (a tie to break). */
function zLookup(page) {
  let index = null;
  return (id) => {
    if (!index) index = zIndex(page);
    return index.get(id) ?? 0;
  };
}

/** image id -> its scale (the lowest, should one have two). */
export function imageScales(page, z = zLookup(page)) {
  const out = new Map();
  for (const scale of Object.values(scalesOf(page))) {
    if (scale.image_id == null || !boundImage(scale, page)) continue;
    const held = out.get(scale.image_id);
    if (!held || z(scale.scale_id) < z(held.scale_id)) out.set(scale.image_id, scale);
  }
  return out;
}

/** The page's own scale: the lowest bound to no image. */
export function pageScale(page, z = zLookup(page)) {
  let found = null;
  for (const scale of Object.values(scalesOf(page))) {
    if (scale.image_id != null) continue;
    if (!found || z(scale.scale_id) < z(found.scale_id)) found = scale;
  }
  return found;
}

function inside(box, p) {
  return box.minX <= p[0] && p[0] <= box.maxX && box.minY <= p[1] && p[1] <= box.maxY;
}

/** The scale that measures `dim` on `page` (the module's rule), or null. */
export function governingScale(dim, page = pageOfDimension(dim)) {
  const scales = scalesOf(page);
  if (!Object.keys(scales).length) return null;
  if (dim.scale_id != null && scales[dim.scale_id]) return scales[dim.scale_id];
  const z = zLookup(page);
  const byImage = imageScales(page, z);
  for (const end of [dim.start, dim.end]) {
    if (isBound(end) && byImage.has(end.object_id)) return byImage.get(end.object_id);
  }
  if (byImage.size) {
    const [p1, p2] = dimensionPoints(dim, page);
    let best = null;
    let bestId = null;
    for (const [imageId, scale] of byImage) {
      const image = page.images[imageId];
      const box = { minX: image.x, minY: image.y, maxX: image.x + image.width, maxY: image.y + image.height };
      if (!inside(box, p1) || !inside(box, p2)) continue;
      if (!best || z(imageId) > z(bestId)) {
        best = scale;
        bestId = imageId;
      }
    }
    if (best) return best;
  }
  return pageScale(page, z);
}

/** {p1, p2, px, metres, measured, text, scaleId, units, precision}: `dim` measured now. */
export function measured(dim, page = pageOfDimension(dim)) {
  const [p1, p2] = dimensionPoints(dim, page);
  const scale = governingScale(dim, page);
  let units;
  let precision;
  let found = null;
  if (!scale) {
    units = "px";
    precision = dim.precision == null ? 0 : dim.precision;
  } else {
    units = dim.units && dim.units !== "auto" ? dim.units : scale.units || "m";
    precision = dim.precision == null ? (scale.precision == null ? M.DEFAULT_PRECISION : scale.precision) : dim.precision;
    found = factors(scale, page);
  }
  const { metres, text } = M.measuredText(p1, p2, found, units, precision);
  return {
    p1,
    p2,
    px: M.pageLength(p1, p2),
    metres,
    measured: text,
    text: M.shownText(dim.text || "", text),
    scaleId: scale ? scale.scale_id : null,
    units,
    precision,
  };
}

// ---------------------------------------------------------------- drawing

function layout(dim, page) {
  const found = measured(dim, page);
  const geom = M.dimensionGeometry(found.p1, found.p2, Number(dim.offset) || 0);
  const size = dim.text_size || TEXT_SIZE;
  const textWidth = found.text ? plainTextWidth(found.text, size) : 0;
  return { found, geom, textWidth, size };
}

export function dimensionBounds(dim, page = pageOfDimension(dim)) {
  const { found, geom, textWidth, size } = layout(dim, page);
  const pts = [found.p1, found.p2, geom.a, geom.b];
  for (const line of geom.ext) pts.push(...line);
  if (textWidth > 0) pts.push(...M.textCorners(geom, textWidth, size));
  const width = dim.width || DEFAULT_WIDTH;
  const pad = M.endSize(width) / 2 + width;
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => p[1]);
  return {
    minX: Math.min(...xs) - pad,
    minY: Math.min(...ys) - pad,
    maxX: Math.max(...xs) + pad,
    maxY: Math.max(...ys) + pad,
  };
}

function drawDimension(ctx, dim, b, page = pageOfDimension(dim)) {
  const { found, geom, textWidth, size } = layout(dim, page);
  const color = dim.color || DEFAULT_COLOR;
  const width = dim.width || DEFAULT_WIDTH;
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = "butt";
  ctx.beginPath();
  for (const [p, q] of [...geom.ext, [geom.a, geom.b]]) {
    ctx.moveTo(p[0], p[1]);
    ctx.lineTo(q[0], q[1]);
  }
  ctx.stroke();
  for (const mark of M.endMarks(dim.style || "arrow", width, geom)) {
    ctx.beginPath();
    if (mark.shape === "polygon") {
      ctx.moveTo(mark.points[0][0], mark.points[0][1]);
      for (const p of mark.points.slice(1)) ctx.lineTo(p[0], p[1]);
      ctx.closePath();
      ctx.fill();
    } else if (mark.shape === "line") {
      ctx.lineWidth = width * 1.5;
      ctx.moveTo(mark.points[0][0], mark.points[0][1]);
      ctx.lineTo(mark.points[1][0], mark.points[1][1]);
      ctx.stroke();
      ctx.lineWidth = width;
    } else {
      ctx.arc(mark.points[0][0], mark.points[0][1], mark.r, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (textWidth > 0 && (!b || b.textFontsReady !== false)) {
    ctx.translate(geom.mid[0], geom.mid[1]);
    ctx.rotate(geom.angle);
    prepareTextContext(ctx);
    ctx.font = textFontCss(size, false, false);
    ctx.textBaseline = "alphabetic";
    ctx.fillText(found.text, -textWidth / 2, -M.TEXT_GAP);
  }
  ctx.restore();
}

function segmentDistance(x, y, a, b) {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const len2 = dx * dx + dy * dy;
  let t = len2 > 0 ? ((x - a[0]) * dx + (y - a[1]) * dy) / len2 : 0;
  t = Math.max(0, Math.min(1, t));
  const px = a[0] + dx * t - x;
  const py = a[1] + dy * t - y;
  return Math.sqrt(px * px + py * py);
}

function inPolygon(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** On the dimension line, an extension line, or the text. */
export function hitDimension(dim, x, y, radius, page = pageOfDimension(dim)) {
  const { geom, textWidth, size } = layout(dim, page);
  const reach = (radius || 0) + (dim.width || DEFAULT_WIDTH) + 3;
  for (const [p, q] of [[geom.a, geom.b], ...geom.ext]) {
    if (segmentDistance(x, y, p, q) <= reach) return true;
  }
  return textWidth > 0 && inPolygon(x, y, M.textCorners(geom, textWidth, size));
}

// ---------------------------------------------------------------- ops on the board's copy

function dimensionFromOp(op) {
  return {
    dimension_id: op.dimension_id,
    start: endDict(op.start),
    end: endDict(op.end),
    offset: op.offset == null ? 0 : op.offset,
    text: op.text || "",
    units: op.units || "auto",
    precision: op.precision == null ? null : op.precision,
    style: op.style || "arrow",
    color: op.color || DEFAULT_COLOR,
    width: op.width || DEFAULT_WIDTH,
    text_size: op.text_size || TEXT_SIZE,
    scale_id: op.scale_id == null ? null : op.scale_id,
    author: op.author || "",
    layer: op.layer || "dimensions",
    locked: false,
  };
}

function scaleRefOk(page, scaleId) {
  return scaleId == null || !!scalesOf(page)[scaleId];
}

function addApplicable(op, page) {
  if (dimensionsOf(page)[op.dimension_id]) return null;
  if (!endAllowed(page, op.start) || !endAllowed(page, op.end)) return null;
  return scaleRefOk(page, op.scale_id) ? op : null;
}

function setApplicable(op, page) {
  const dim = dimensionsOf(page)[op.dimension_id];
  if (!dim || dim.locked) return null;
  for (const name of ["start", "end"]) if (op[name] && !endAllowed(page, op[name])) return null;
  if (op.scale_id !== undefined && !scaleRefOk(page, op.scale_id)) return null;
  return op;
}

/**
 * The add_dimension that re-creates `dim`. Bound points go out free where they
 * are drawn on `page` (an undo re-creates bottom first, so the object may not
 * exist yet), and so does a named scale; bindOps binds them again after.
 */
function addOpFor(dim, pageId, page) {
  const [p1, p2] = page ? dimensionPoints(dim, page) : [[0, 0], [0, 0]];
  const free = (end, p) => (isBound(end) && page ? { x: p[0], y: p[1] } : endDict(end));
  return {
    op: "add_dimension",
    dimension_id: dim.dimension_id,
    page_id: pageId,
    start: free(dim.start, p1),
    end: free(dim.end, p2),
    offset: dim.offset || 0,
    text: dim.text || "",
    units: dim.units || "auto",
    precision: dim.precision == null ? null : dim.precision,
    style: dim.style || "arrow",
    color: dim.color || DEFAULT_COLOR,
    width: dim.width || DEFAULT_WIDTH,
    text_size: dim.text_size || TEXT_SIZE,
    scale_id: null,
    author: dim.author || "",
    layer: dim.layer || "dimensions",
  };
}

/** Ops that bind `dim`'s bound points and its named scale again, as they are now. */
export function bindOps(dim, pageId, recreated) {
  const op = { op: "set_dimension", dimension_id: dim.dimension_id, page_id: pageId };
  if (isBound(dim.start)) op.start = endDict(dim.start);
  if (isBound(dim.end)) op.end = endDict(dim.end);
  if (dim.scale_id != null) op.scale_id = dim.scale_id;
  if (!op.start && !op.end && op.scale_id == null) return [];
  if (dim.locked && !recreated) {
    const ids = [dim.dimension_id];
    return [
      { op: "set_lock", ids, locked: false, page_id: pageId },
      op,
      { op: "set_lock", ids, locked: true, page_id: pageId },
    ];
  }
  return [op];
}

function invertSet(op, page, pageId) {
  const dim = dimensionsOf(page)[op.dimension_id];
  if (!dim || dim.locked) return [];
  const back = { op: "set_dimension", dimension_id: op.dimension_id, page_id: pageId };
  if (op.start) back.start = endDict(dim.start);
  if (op.end) back.end = endDict(dim.end);
  for (const key of STYLE_KEYS) if (op[key] != null) back[key] = dim[key];
  if (op.precision !== undefined) back.precision = dim.precision == null ? null : dim.precision;
  if (op.scale_id !== undefined) back.scale_id = dim.scale_id == null ? null : dim.scale_id;
  return [back];
}

function translate(dim, dx, dy) {
  for (const name of ["start", "end"]) {
    const end = dim[name];
    if (end && !isBound(end)) dim[name] = { x: end.x + dx, y: end.y + dy };
  }
}

function hasFreeEnd(dim) {
  return !isBound(dim.start) || !isBound(dim.end);
}

export default {
  name: "dimension",
  collection: "dimensions",
  idKey: "dimension_id",
  ink: false,
  box: false,

  draw: (ctx, dim, b) => drawDimension(ctx, dim, b),
  bounds: (dim) => dimensionBounds(dim),
  pickBounds: (dim) => dimensionBounds(dim),
  hit: (dim, x, y, radius) => hitDimension(dim, x, y, radius),

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  /** A selection recolour / width (the dimension dock sets the rest). */
  styleOps(ids, partial, objs, pageId) {
    const ops = [];
    if (partial.color == null && partial.width == null) return ops;
    for (const id of ids) {
      const dim = objs[id];
      if (!dim || dim.locked) continue;
      const op = { op: "set_dimension", dimension_id: id, page_id: pageId };
      if (partial.color != null) op.color = partial.color;
      if (partial.width != null) op.width = partial.width;
      ops.push(op);
    }
    return ops;
  },

  /** A selection drag moves the free points and commits one generic `move`. */
  move: {
    capture(dim) {
      return dim && !dim.locked && hasFreeEnd(dim) ? { start: endDict(dim.start), end: endDict(dim.end) } : null;
    },
    apply(dim, snap, dx, dy) {
      if (!dim || dim.locked) return;
      dim.start = endDict(snap.start);
      dim.end = endDict(snap.end);
      translate(dim, dx, dy);
    },
    commit(entries, objs, pageId, dx, dy) {
      const ids = [];
      for (const [id, snap] of entries) {
        const dim = objs[id];
        if (!dim || dim.locked) continue;
        dim.start = endDict(snap.start); // a relative op: put the board's copy back first
        dim.end = endDict(snap.end);
        ids.push(id);
      }
      return ids.length && (dx || dy) ? [{ op: "move", ids, dx, dy, page_id: pageId }] : [];
    },
    before: (snap) => ({ start: endDict(snap.start), end: endDict(snap.end) }),
  },

  translate,

  binds(dim) {
    const out = ["start", "end"].filter((n) => isBound(dim[n])).map((n) => dim[n].object_id);
    if (dim.scale_id != null) out.push(dim.scale_id);
    return out;
  },
  bindOps,
  pin(dim, page) {
    if (!isBound(dim.start) && !isBound(dim.end) && dim.scale_id == null) return null;
    const [p1, p2] = dimensionPoints(dim, page);
    const out = {};
    // Inside ±COORD_MAX, as the host's DimEnd.free clamps a freed end.
    if (isBound(dim.start)) out.start = [M.clampCoord(p1[0]), M.clampCoord(p1[1])];
    if (isBound(dim.end)) out.end = [M.clampCoord(p2[0]), M.clampCoord(p2[1])];
    if (dim.scale_id != null) out.scale_id = dim.scale_id;
    return out;
  },
  release(dim, pinned, page) {
    if (!dim || !pinned) return;
    for (const name of ["start", "end"]) {
      const point = pinned[name];
      if (!point || !isBound(dim[name]) || objectBounds(page, dim[name].object_id)) continue;
      dim[name] = { x: point[0], y: point[1] };
    }
    if (pinned.scale_id != null && dim.scale_id != null && !scalesOf(page)[dim.scale_id]) dim.scale_id = null;
  },

  ops: {
    add_dimension(page, op, b) {
      if (b.pageObjectOf(page, op.dimension_id)) return;
      if (!addApplicable(op, page)) return; // the host refuses it
      const dim = dimensionFromOp(op);
      noteHome(dim, page);
      b.pushZ(page, op.dimension_id, "dimension", dim);
    },
    set_dimension(page, op) {
      const dim = dimensionsOf(page)[op.dimension_id];
      if (!dim || dim.locked || !setApplicable(op, page)) return;
      if (op.start) dim.start = endDict(op.start);
      if (op.end) dim.end = endDict(op.end);
      for (const key of STYLE_KEYS) if (op[key] != null) dim[key] = op[key];
      if (op.precision !== undefined) dim.precision = op.precision == null ? null : op.precision;
      if (op.scale_id !== undefined) dim.scale_id = op.scale_id == null ? null : op.scale_id;
    },
  },

  undo: {
    snapshot: (dim, pageId, page) => [addOpFor(dim, pageId, page || pageOfDimension(dim))],
    invert: {
      add_dimension: (op, page, pageId) => [{ op: "erase", ids: [op.dimension_id], page_id: pageId }],
      set_dimension: invertSet,
    },
    applicable: {
      add_dimension: addApplicable,
      set_dimension: setApplicable,
    },
  },
};
