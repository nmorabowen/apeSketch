/**
 * The "connector" kind on the board (spec item 8): a line between two ends,
 * each bound to an object ({object_id, side, anchor}) or free ({x, y}).
 * src/apeSketch/kinds/connector.py is the other half; the routing is
 * kinds/routing.js (routing.py written again, held together by
 * tests/fixtures/connector_cases.json).
 *
 * Geometry is derived, never stored: every draw routes from the bound objects'
 * boxes as they are now, so dragging a bound object moves the end live with
 * no write to the connector. A bound object's box is its kind's `orderBounds`
 * (or `bounds`): the host's geometry.bbox. A connector cannot be bound to a
 * connector or to itself.
 *
 * Erasing a bound object frees the end at the point it had (structure.js
 * pinErased / releaseBindings around every op that erases, as Document._dispatch does);
 * undoing the erase binds it again (structure.js structureOps -> bindOps).
 *
 * The kind interface hands draw / bounds / hit only the object, so the module
 * finds the page a connector is on itself (usePages, set by board.js; an
 * add_connector here notes it too). Geometry functions take the page.
 */

import {
  INDENT_PX,
  MARKER_PX,
  blockMaxWidth,
  drawLineRuns,
  ensureTextBlocks,
  mathGeneration,
  measureContext,
  prepareTextContext,
  textFontCss,
  wrapBlockRuns,
} from "../textwrap.js";
import { dashArray, drawHeads, endDirection, headParts, headSize } from "./linestyle.js";
import { midpoint, pointsBox, route, segmentDistance, SIDES } from "./routing.js";
import { erasable, objectBounds } from "./structure.js";
import { flattenBlocksPlain } from "./text.js";

export const DEFAULT_COLOR = "#111111";
export const DEFAULT_WIDTH = 2;
export const LABEL_SIZE = 16;
export const LABEL_WIDTH = 200;
export const LABEL_COLOR = "#111111";
export const DEFAULT_BACKGROUND = "#f4f0e6";
const BOX_PADDING = 8;
const BLOCK_GAP = 2;
const MARKER_SCALE = 0.9;

const STYLE_KEYS = [
  "route",
  "color",
  "width",
  "dash",
  "head_start",
  "head_end",
  "opacity",
  "label_size",
  "label_color",
  "label_width",
];

// ---------------------------------------------------------------- the page a connector is on

const homes = new WeakMap();
let pageSource = null;

/** board.js: `() => pages` the board holds, where a connector's page is looked up. */
export function usePages(source) {
  pageSource = source;
}

function holds(page, conn) {
  return !!page && !!page.connectors && page.connectors[conn.connector_id] === conn;
}

/** The page `conn` is on, or null. */
export function pageFor(conn) {
  const known = homes.get(conn);
  if (holds(known, conn)) return known;
  if (pageSource) {
    for (const page of pageSource() || []) {
      if (holds(page, conn)) {
        homes.set(conn, page);
        return page;
      }
    }
  }
  return known || null;
}

// ---------------------------------------------------------------- binding and routing

export function isBound(end) {
  return !!end && typeof end.object_id === "string";
}

/** Why object `id` on `page` cannot take an end, or null when it can (kinds/connector.py bindable). */
export function unbindable(page, id) {
  if (page && page.connectors && page.connectors[id]) return "a connector cannot be bound to another connector";
  if (!objectBounds(page, id)) return "no such object";
  return null;
}

/** The box of the object an end is bound to; null when it is gone or is a connector. */
export function targetBox(page, id) {
  if (!page || (page.connectors && page.connectors[id])) return null;
  return objectBounds(page, id);
}

function endGeom(page, end) {
  if (!end) return {};
  if (!isBound(end)) return { point: [Number(end.x) || 0, Number(end.y) || 0] };
  const box = targetBox(page, end.object_id);
  if (!box) return {};
  return { box, side: end.side || "auto", anchor: end.anchor == null ? 0.5 : end.anchor };
}

/** {points, startSide, endSide}: where `conn` runs on `page` now. */
export function routed(conn, page = pageFor(conn)) {
  return route(endGeom(page, conn.start), endGeom(page, conn.end), conn.route || "straight");
}

/** Where each bound end is now ({start?: [x, y], end?: [x, y]}), or null when none is bound. */
export function pinEnds(conn, page) {
  if (!isBound(conn.start) && !isBound(conn.end)) return null;
  const { points } = routed(conn, page);
  const out = {};
  if (isBound(conn.start)) out.start = points[0];
  if (isBound(conn.end)) out.end = points[points.length - 1];
  return out;
}

/** Free each end whose object left `page` at its pinned point. */
export function releaseEnds(conn, pinned, page) {
  for (const name of ["start", "end"]) {
    const end = conn[name];
    const point = pinned[name];
    // Still on the page (objectBounds is null only for a missing object): stays bound.
    if (!point || !isBound(end) || objectBounds(page, end.object_id)) continue;
    conn[name] = { x: point[0], y: point[1] };
  }
}

/** A free copy of `conn`'s ends at their routed points (bound ends resolved on `page`). */
export function resolvedEnds(conn, page) {
  const { points } = routed(conn, page);
  return {
    start: { x: points[0][0], y: points[0][1] },
    end: { x: points[points.length - 1][0], y: points[points.length - 1][1] },
  };
}

// ---------------------------------------------------------------- label

export function labelBlocks(conn) {
  return ensureTextBlocks({ blocks: conn.label_blocks, content: conn.label || "" });
}

export function hasLabel(conn) {
  return labelBlocks(conn).some((block) =>
    (block.runs || []).some((run) => (run.text || "").trim() !== "")
  );
}

function labelDefaults(conn) {
  return {
    font_size: conn.label_size || LABEL_SIZE,
    bold: false,
    italic: false,
    color: conn.label_color || LABEL_COLOR,
  };
}

function inset(block) {
  const marker = block.kind === "ul" || block.kind === "ol" ? MARKER_PX : 0;
  return BOX_PADDING / 2 + INDENT_PX * (block.indent || 0) + marker;
}

function inkWidth(ctx, line) {
  let w = line.width;
  for (let i = line.runs.length - 1; i >= 0; i--) {
    const run = line.runs[i];
    if (!/^\s+$/.test(run.text)) break;
    ctx.font = textFontCss(run.font_size, run.bold, run.italic);
    w -= ctx.measureText(run.text).width;
  }
  return w;
}

/**
 * The label wrapped at label_width (textlayout.layout_blocks): per block its
 * lines {runs, width, ink, height, rise}, the text width and height (padding
 * in). Inline math is one part as wide as the host's render (textwrap.js's
 * math table); until the render comes it is measured as its source text.
 */
export function layoutLabel(conn, ctx = measureContext()) {
  prepareTextContext(ctx);
  const defaults = labelDefaults(conn);
  const wrapAt = conn.label_width || LABEL_WIDTH;
  let height = BOX_PADDING;
  let width = 0;
  const blocks = [];
  for (const block of labelBlocks(conn)) {
    const lines = wrapBlockRuns(ctx, block, defaults, blockMaxWidth(block, wrapAt)).map((line) => ({
      runs: line.runs,
      width: line.width,
      ink: inkWidth(ctx, line),
      height: line.height,
      rise: line.rise || 0,
    }));
    for (const line of lines) {
      height += line.height;
      width = Math.max(width, inset(block) + line.ink + BOX_PADDING / 2);
    }
    height += BLOCK_GAP;
    blocks.push({ block, lines });
  }
  return { blocks, width, height };
}

/** The label's box centred on the route's midpoint, {minX, minY, maxX, maxY}. */
export function labelBox(points, layout) {
  if (!layout) return null;
  const [mx, my] = midpoint(points);
  return {
    minX: mx - layout.width / 2,
    minY: my - layout.height / 2,
    maxX: mx + layout.width / 2,
    maxY: my + layout.height / 2,
  };
}

/** Where each label line is painted (textlayout.label_draw_lines): centred in the box. */
export function placeLabelLines(conn, layout, box) {
  const out = [];
  const counters = {};
  const boxWidth = box.maxX - box.minX;
  const boxSize = conn.label_size || LABEL_SIZE;
  let y = box.minY + BOX_PADDING / 2;
  for (const { block, lines } of layout.blocks) {
    let marker = "";
    if (block.kind === "ul") marker = "\u2022";
    else if (block.kind === "ol") {
      const indent = block.indent || 0;
      counters[indent] = (counters[indent] || 0) + 1;
      for (const k of Object.keys(counters)) if (Number(k) > indent) delete counters[k];
      marker = `${counters[indent]}.`;
    }
    const maxWidth = Math.max(8, boxWidth - inset(block) - BOX_PADDING / 2);
    const x0 = box.minX + BOX_PADDING / 2 + INDENT_PX * (block.indent || 0);
    for (const line of lines) {
      let x = x0 + 0.5 * Math.max(0, maxWidth - line.ink);
      let markerAt = null;
      if (marker) {
        markerAt = { text: marker, x, size: boxSize * MARKER_SCALE };
        x += MARKER_PX;
        marker = "";
      }
      out.push({ top: y, x, runs: line.runs, marker: markerAt, rise: line.rise || 0 });
      y += line.height;
    }
    y += BLOCK_GAP;
  }
  return out;
}

const layoutCache = new WeakMap();

function cachedLayout(conn) {
  if (!hasLabel(conn)) return null;
  // A math render arriving re-wraps the label (the table's generation is in the key).
  const key = [conn.label_size, conn.label_color, conn.label_width, mathGeneration()].join("|");
  const hit = layoutCache.get(conn);
  if (hit && hit.key === key && hit.blocks === conn.label_blocks && hit.label === conn.label) {
    return hit.layout;
  }
  const layout = layoutLabel(conn);
  layoutCache.set(conn, { key, blocks: conn.label_blocks, label: conn.label, layout });
  return layout;
}

// ---------------------------------------------------------------- bounds and drawing

function linePad(conn) {
  const width = conn.width || DEFAULT_WIDTH;
  let pad = width / 2;
  if ((conn.head_start || "none") !== "none" || (conn.head_end || "none") !== "none") {
    pad = Math.max(pad, headSize(width) + width / 2);
  }
  return pad;
}

/** The route grown by the line and heads, with the label (kinds/connector.py connector_bbox). */
export function connectorBounds(conn, page = pageFor(conn)) {
  const { points } = routed(conn, page);
  const box = pointsBox(points);
  const pad = linePad(conn);
  const out = { minX: box.minX - pad, minY: box.minY - pad, maxX: box.maxX + pad, maxY: box.maxY + pad };
  const label = labelBox(points, cachedLayout(conn));
  if (label) {
    out.minX = Math.min(out.minX, label.minX);
    out.minY = Math.min(out.minY, label.minY);
    out.maxX = Math.max(out.maxX, label.maxX);
    out.maxY = Math.max(out.maxY, label.maxY);
  }
  return out;
}

function heads(conn, points) {
  const out = [];
  const width = conn.width || DEFAULT_WIDTH;
  for (const [name, atStart] of [[conn.head_start, true], [conn.head_end, false]]) {
    if (!name || name === "none") continue;
    const end = endDirection(points, atStart);
    if (end) out.push(...headParts(name, end[0], end[1], end[2], end[3], width));
  }
  return out;
}

/** Paint the route, heads and label of `conn` (page space). `b.editingTextId` hides the label. */
export function drawConnector(ctx, conn, b, page = pageFor(conn)) {
  const { points } = routed(conn, page);
  const width = conn.width || DEFAULT_WIDTH;
  const color = conn.color || DEFAULT_COLOR;
  ctx.save();
  ctx.globalAlpha = conn.opacity == null ? 1 : conn.opacity;
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.setLineDash(dashArray(conn.dash || "solid", width));
  ctx.beginPath();
  ctx.moveTo(points[0][0], points[0][1]);
  for (let i = 1; i < points.length; i++) ctx.lineTo(points[i][0], points[i][1]);
  ctx.stroke();
  ctx.setLineDash([]);
  drawHeads(ctx, heads(conn, points), color, width);
  ctx.globalAlpha = 1;
  const editing = b && conn.connector_id === b.editingTextId;
  const layout = cachedLayout(conn);
  const box = labelBox(points, layout);
  if (box && !editing) {
    ctx.fillStyle = (page && page.background) || DEFAULT_BACKGROUND;
    ctx.fillRect(box.minX, box.minY, box.maxX - box.minX, box.maxY - box.minY);
    if (!b || b.textFontsReady !== false) {
      prepareTextContext(ctx);
      ctx.textBaseline = "top";
      for (const line of placeLabelLines(conn, layout, box)) {
        if (line.marker) {
          ctx.font = textFontCss(line.marker.size, false, false);
          ctx.fillStyle = conn.label_color || LABEL_COLOR;
          ctx.fillText(line.marker.text, line.marker.x, line.top + line.rise);
        }
        drawLineRuns(ctx, line.runs, line.x, line.top, line.rise, b && b.mathImage);
      }
    }
  }
  ctx.restore();
}

/** The label box as drawn now (where a double tap edits the label), or null. */
export function labelBoxOf(conn, page = pageFor(conn)) {
  const layout = cachedLayout(conn);
  if (!layout) return null;
  return labelBox(routed(conn, page).points, layout);
}

/** A tap or the eraser at (x, y): near the line, or on the label. */
export function hitConnector(conn, x, y, radius, page = pageFor(conn)) {
  const { points } = routed(conn, page);
  const reach = Math.max(radius || 0, 4) + (conn.width || DEFAULT_WIDTH) / 2;
  for (let i = 1; i < points.length; i++) {
    if (segmentDistance(x, y, points[i - 1], points[i]) <= reach) return true;
  }
  if (points.length === 2 && points[0][0] === points[1][0] && points[0][1] === points[1][1]) {
    if (Math.hypot(x - points[0][0], y - points[0][1]) <= reach) return true;
  }
  const label = labelBox(points, cachedLayout(conn));
  return !!label && x >= label.minX && x <= label.maxX && y >= label.minY && y <= label.maxY;
}

/** Which end of `conn` is within `reach` of (x, y): "start", "end" or null. */
export function endAt(conn, x, y, reach, page = pageFor(conn)) {
  const { points } = routed(conn, page);
  const a = points[0];
  const z = points[points.length - 1];
  const da = Math.hypot(x - a[0], y - a[1]);
  const dz = Math.hypot(x - z[0], y - z[1]);
  if (dz <= reach && dz <= da) return "end";
  if (da <= reach) return "start";
  return null;
}

// ---------------------------------------------------------------- side anchors (the tool's hover)

/**
 * The binding the connector tool offers at (x, y) over a box: the nearest
 * side's anchor (snapped to quarters) when near an edge, else auto.
 * Returns {side, anchor, point}.
 */
export function anchorAt(box, x, y, snap = 0.25) {
  const w = box.maxX - box.minX;
  const h = box.maxY - box.minY;
  const near = Math.max(8, Math.min(w, h) * 0.25);
  const sides = [
    ["top", Math.abs(y - box.minY), (x - box.minX) / (w || 1)],
    ["bottom", Math.abs(y - box.maxY), (x - box.minX) / (w || 1)],
    ["left", Math.abs(x - box.minX), (y - box.minY) / (h || 1)],
    ["right", Math.abs(x - box.maxX), (y - box.minY) / (h || 1)],
  ];
  sides.sort((p, q) => p[1] - q[1]);
  const [side, dist, along] = sides[0];
  if (dist > near) return { side: "auto", anchor: 0.5, point: null };
  const clamped = Math.max(0, Math.min(1, along));
  const anchor = snap > 0 ? Math.round(clamped / snap) * snap : clamped;
  return { side, anchor, point: sideAnchorPoints(box, side, [anchor])[0] };
}

/** Points along `side` of `box` at the anchors. */
export function sideAnchorPoints(box, side, anchors) {
  return anchors.map((t) => {
    if (side === "top") return [box.minX + t * (box.maxX - box.minX), box.minY];
    if (side === "bottom") return [box.minX + t * (box.maxX - box.minX), box.maxY];
    if (side === "left") return [box.minX, box.minY + t * (box.maxY - box.minY)];
    return [box.maxX, box.minY + t * (box.maxY - box.minY)];
  });
}

// ---------------------------------------------------------------- ops

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

function connectorsOf(page) {
  return (page && page.connectors) || {};
}

function endDict(end) {
  if (isBound(end)) {
    return { object_id: end.object_id, side: end.side || "auto", anchor: end.anchor == null ? 0.5 : end.anchor };
  }
  return { x: Number(end && end.x) || 0, y: Number(end && end.y) || 0 };
}

/** An end from an op (defaults as kinds/connector.py parse_end). */
function endFromOp(raw) {
  if (raw && typeof raw.object_id === "string") {
    return {
      object_id: raw.object_id,
      side: SIDES.includes(raw.side) ? raw.side : "auto",
      anchor: raw.anchor == null ? 0.5 : raw.anchor,
    };
  }
  return { x: Number(raw && raw.x) || 0, y: Number(raw && raw.y) || 0 };
}

/** True when `raw` may be an end of connector `id` on `page` (the host's refusals). */
export function endAllowed(page, raw, id) {
  if (!raw) return false;
  if (typeof raw.object_id !== "string") return true;
  if (raw.object_id === id) return false;
  return unbindable(page, raw.object_id) == null;
}

function connectorFromOp(op) {
  const blocks =
    Array.isArray(op.label_blocks) && op.label_blocks.length
      ? clone(op.label_blocks)
      : ensureTextBlocks({ content: op.label || "" });
  return {
    connector_id: op.connector_id,
    start: endFromOp(op.start),
    end: endFromOp(op.end),
    route: op.route || "straight",
    color: op.color || DEFAULT_COLOR,
    width: op.width == null ? DEFAULT_WIDTH : op.width,
    dash: op.dash || "solid",
    head_start: op.head_start || "none",
    head_end: op.head_end || "arrow",
    opacity: op.opacity == null ? 1 : op.opacity,
    label: op.label || flattenBlocksPlain(blocks),
    label_blocks: blocks,
    label_size: op.label_size || LABEL_SIZE,
    label_color: op.label_color || LABEL_COLOR,
    label_width: op.label_width || LABEL_WIDTH,
    author: op.author || "",
    layer: op.layer || "connectors",
    locked: false,
  };
}

/**
 * The add_connector op that re-creates `conn`. Bound ends go out free at
 * their routed points on `page` (an undo re-creates bottom first, so the
 * object may not exist yet); structure.js structureOps binds them after.
 */
function addOpFor(conn, pageId, page) {
  const ends = page ? resolvedEnds(conn, page) : { start: endDict(conn.start), end: endDict(conn.end) };
  return {
    op: "add_connector",
    connector_id: conn.connector_id,
    page_id: pageId,
    start: isBound(conn.start) ? ends.start : endDict(conn.start),
    end: isBound(conn.end) ? ends.end : endDict(conn.end),
    route: conn.route || "straight",
    color: conn.color || DEFAULT_COLOR,
    width: conn.width || DEFAULT_WIDTH,
    dash: conn.dash || "solid",
    head_start: conn.head_start || "none",
    head_end: conn.head_end || "arrow",
    opacity: conn.opacity == null ? 1 : conn.opacity,
    label: conn.label || "",
    label_blocks: clone(labelBlocks(conn)),
    label_size: conn.label_size || LABEL_SIZE,
    label_color: conn.label_color || LABEL_COLOR,
    label_width: conn.label_width || LABEL_WIDTH,
    author: conn.author || "",
    layer: conn.layer || "connectors",
  };
}

/**
 * Ops that bind `conn`'s bound ends again as they are now (undo of an erase
 * that freed them, or that re-created it free). A locked connector that was
 * not re-created is unlocked around the change and locked again.
 */
export function bindOps(conn, pageId, recreated) {
  const op = { op: "set_connector_ends", connector_id: conn.connector_id, page_id: pageId };
  if (isBound(conn.start)) op.start = endDict(conn.start);
  if (isBound(conn.end)) op.end = endDict(conn.end);
  if (!op.start && !op.end) return [];
  if (conn.locked && !recreated) {
    const ids = [conn.connector_id];
    return [
      { op: "set_lock", ids, locked: false, page_id: pageId },
      op,
      { op: "set_lock", ids, locked: true, page_id: pageId },
    ];
  }
  return [op];
}

function editable(op, page) {
  const conn = connectorsOf(page)[op.connector_id];
  return conn && !conn.locked ? op : null;
}

function endsApplicable(op, page) {
  if (!editable(op, page)) return null;
  for (const name of ["start", "end"]) {
    if (op[name] && !endAllowed(page, op[name], op.connector_id)) return null;
  }
  return op;
}

/** Shift the free ends (the generic `move`); bound ends follow their objects. */
function translate(conn, dx, dy) {
  for (const name of ["start", "end"]) {
    const end = conn[name];
    if (end && !isBound(end)) conn[name] = { x: end.x + dx, y: end.y + dy };
  }
}

function hasFreeEnd(conn) {
  return !isBound(conn.start) || !isBound(conn.end);
}

export default {
  name: "connector",
  collection: "connectors",
  idKey: "connector_id",
  ink: false,
  box: false,

  draw: (ctx, conn, b) => drawConnector(ctx, conn, b),

  bounds: (conn) => connectorBounds(conn),
  pickBounds: (conn) => connectorBounds(conn),
  hit: (conn, x, y, radius) => hitConnector(conn, x, y, radius),

  eraseOp(id, pageId) {
    return { op: "erase_connector", connector_id: id, page_id: pageId };
  },

  /** A selection recolour / width (the connector dock sets the rest). */
  styleOps(ids, partial, objs, pageId) {
    const ops = [];
    if (partial.color == null && partial.width == null) return ops;
    for (const id of ids) {
      const conn = objs[id];
      if (!conn || conn.locked) continue;
      const op = { op: "set_connector_style", connector_id: id, page_id: pageId };
      if (partial.color != null) op.color = partial.color;
      if (partial.width != null) op.width = partial.width;
      ops.push(op);
    }
    return ops;
  },

  /** A selection drag moves the free ends and commits one generic `move`. */
  move: {
    capture(conn) {
      return conn && !conn.locked && hasFreeEnd(conn)
        ? { start: endDict(conn.start), end: endDict(conn.end) }
        : null;
    },
    apply(conn, snap, dx, dy) {
      if (!conn || conn.locked) return;
      conn.start = endDict(snap.start);
      conn.end = endDict(snap.end);
      translate(conn, dx, dy);
    },
    commit(entries, objs, pageId, dx, dy) {
      const ids = [];
      for (const [id, snap] of entries) {
        const conn = objs[id];
        if (!conn || conn.locked) continue;
        // A relative op: put the board's copy back first, or it would move twice.
        conn.start = endDict(snap.start);
        conn.end = endDict(snap.end);
        ids.push(id);
      }
      return ids.length && (dx || dy) ? [{ op: "move", ids, dx, dy, page_id: pageId }] : [];
    },
    before(snap) {
      return { start: endDict(snap.start), end: endDict(snap.end) };
    },
  },

  translate,

  /** Ids it is bound to (structure.js: the undo of an erase binds them again). */
  binds(conn) {
    return ["start", "end"].filter((n) => isBound(conn[n])).map((n) => conn[n].object_id);
  },
  bindOps,
  pin: pinEnds,
  release: releaseEnds,

  ops: {
    add_connector(page, op, b) {
      if (b.pageObjectOf(page, op.connector_id)) return;
      // The host refuses an end bound to a missing object, a connector or itself.
      if (!endAllowed(page, op.start, op.connector_id) || !endAllowed(page, op.end, op.connector_id)) return;
      const conn = connectorFromOp(op);
      homes.set(conn, page);
      b.pushZ(page, op.connector_id, "connector", conn);
    },
    set_connector_ends(page, op) {
      const conn = connectorsOf(page)[op.connector_id];
      if (!conn || conn.locked || !endsApplicable(op, page)) return;
      if (op.start) conn.start = endFromOp(op.start);
      if (op.end) conn.end = endFromOp(op.end);
    },
    set_connector_style(page, op) {
      const conn = connectorsOf(page)[op.connector_id];
      if (!conn || conn.locked) return;
      for (const key of STYLE_KEYS) if (op[key] != null) conn[key] = op[key];
      if (typeof op.label === "string" || Array.isArray(op.label_blocks)) {
        const blocks =
          Array.isArray(op.label_blocks) && op.label_blocks.length
            ? clone(op.label_blocks)
            : ensureTextBlocks({ content: op.label || "" });
        conn.label_blocks = blocks;
        conn.label = op.label || flattenBlocksPlain(blocks);
      }
    },
    erase_connector(page, op, b) {
      if (!connectorsOf(page)[op.connector_id] || !erasable(page, op.connector_id)) return;
      delete page.connectors[op.connector_id];
      b.dropZ(page, op.connector_id);
      b.objectErased("connector", op.connector_id);
    },
  },

  undo: {
    snapshot: (conn, pageId, page) => [addOpFor(conn, pageId, page || pageFor(conn))],
    invert: {
      add_connector: (op, page, pageId) => [
        { op: "erase_connector", connector_id: op.connector_id, page_id: pageId },
      ],
      erase_connector(op, page, pageId) {
        const conn = connectorsOf(page)[op.connector_id];
        return conn ? [addOpFor(conn, pageId, page)] : [];
      },
      set_connector_ends(op, page, pageId) {
        const conn = connectorsOf(page)[op.connector_id];
        if (!conn || conn.locked) return [];
        const back = { op: "set_connector_ends", connector_id: op.connector_id, page_id: pageId };
        if (op.start) back.start = endDict(conn.start);
        if (op.end) back.end = endDict(conn.end);
        return [back];
      },
      set_connector_style(op, page, pageId) {
        const conn = connectorsOf(page)[op.connector_id];
        if (!conn || conn.locked) return [];
        const back = { op: "set_connector_style", connector_id: op.connector_id, page_id: pageId };
        for (const key of STYLE_KEYS) if (op[key] != null) back[key] = conn[key];
        if (typeof op.label === "string" || Array.isArray(op.label_blocks)) {
          back.label = conn.label || "";
          back.label_blocks = clone(labelBlocks(conn));
        }
        return [back];
      },
    },
    applicable: {
      add_connector(op, page) {
        if (connectorsOf(page)[op.connector_id]) return null;
        return endAllowed(page, op.start, op.connector_id) && endAllowed(page, op.end, op.connector_id)
          ? op
          : null;
      },
      erase_connector: (op, page) =>
        connectorsOf(page)[op.connector_id] && erasable(page, op.connector_id) ? op : null,
      set_connector_ends: endsApplicable,
      set_connector_style: editable,
    },
  },
};
