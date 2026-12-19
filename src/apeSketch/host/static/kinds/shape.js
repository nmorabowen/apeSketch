/**
 * The "shape" kind on the board: a rectangle, rounded rectangle, ellipse,
 * diamond or pill with a text body, wrapped by textwrap.js in the shape's inner
 * rectangle. src/apeSketch/kinds/shape.py is the other half: the geometry
 * functions below (innerRect, heightForText, roundUp, cornerRadius, dashArray)
 * and the auto-grow rule are written twice, and tests/fixtures/shape_cases.json
 * holds them together (tests/test_shapes.py runs both).
 *
 * The geometry functions are pure (no DOM), so node can import this module.
 * The text editor and the shape tool stay in board.js; this module draws,
 * hit-tests, mirrors the ops and builds their undo.
 */

import {
  DEFAULT_TEXT_FONT,
  INDENT_PX,
  LINE_HEIGHT,
  MARKER_PX,
  blockMaxWidth,
  ensureTextBlocks,
  measureContext,
  prepareTextContext,
  textFontCss,
  wrapBlockRuns,
} from "../textwrap.js";
import { boxBounds, boxMove } from "./box.js";
import { erasable } from "./structure.js";
import { flattenBlocksPlain } from "./text.js";

export const SHAPES = Object.freeze(["rect", "round_rect", "ellipse", "diamond", "pill"]);
export const DASHES = Object.freeze(["solid", "dashed", "dotted", "dashdot"]);
export const SHAPE_PADDING = 6;
export const ROUND_RECT_RATIO = 0.2;
export const DEFAULT_SHAPE_FONT = 20;
export const MARKER_SCALE = 0.9;
/** Text box padding (textlayout.BOX_PADDING): 4 px a side. */
const TEXT_PAD = 8;
const BLOCK_GAP = 2;

const DASH_UNITS = {
  solid: [],
  dashed: [4, 3],
  dotted: [1, 2],
  dashdot: [4, 2, 1, 2],
};

const INSCRIBED = {
  rect: 1,
  round_rect: 1,
  pill: 1,
  ellipse: 1 / Math.SQRT2,
  diamond: 0.5,
};

// ---------------------------------------------------------------- geometry

/** [x, y, width, height] the shape's text is laid out in (kinds/shape.py inner_rect). */
export function innerRect(shape, x, y, width, height) {
  const k = INSCRIBED[shape];
  const iw = width * k;
  const ih = height * k;
  return [
    x + (width - iw) / 2 + SHAPE_PADDING,
    y + (height - ih) / 2 + SHAPE_PADDING,
    Math.max(0, iw - 2 * SHAPE_PADDING),
    Math.max(0, ih - 2 * SHAPE_PADDING),
  ];
}

/** The box height whose inner rectangle is `textHeight` tall. */
export function heightForText(shape, textHeight) {
  return (textHeight + 2 * SHAPE_PADDING) / INSCRIBED[shape];
}

/** Round up to 1/100 px, so the board and the host agree on a grown height. */
export function roundUp(value) {
  return Math.ceil(value * 100 - 1e-6) / 100;
}

export function cornerRadius(shape, width, height) {
  const short = Math.min(width, height);
  if (shape === "pill") return short / 2;
  if (shape === "round_rect") return short * ROUND_RECT_RATIO;
  return 0;
}

export function dashArray(dash, strokeWidth) {
  return (DASH_UNITS[dash] || []).map((unit) => unit * strokeWidth);
}

export function diamondPoints(x, y, w, h) {
  return [
    [x + w / 2, y],
    [x + w, y + h / 2],
    [x + w / 2, y + h],
    [x, y + h / 2],
  ];
}

/** The inner rectangle of a board object, at its stored box. */
export function innerOf(shape) {
  return innerRect(shape.shape || "rect", shape.x, shape.y, shape.width, shape.height);
}

export function hasText(shape) {
  return ensureTextBlocks({ blocks: shape.blocks, content: shape.content }).some((block) =>
    (block.runs || []).some((run) => (run.text || "").trim() !== "")
  );
}

// ---------------------------------------------------------------- layout

/** What textwrap needs as the "box" of the text: the shape's text defaults. */
function textDefaults(shape) {
  return {
    font_size: shape.font_size || DEFAULT_SHAPE_FONT,
    bold: !!shape.bold,
    italic: !!shape.italic,
    color: shape.text_color || "#111111",
  };
}

/** Width of a line's glyphs, trailing whitespace not counted (textlayout.py ink_width). */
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
 * The shape's body wrapped in its inner rectangle: per block its max width and
 * lines {runs, width, ink, height}, and the text height (textlayout.py
 * `layout_shape(...).text_height`: 8 + line heights + 2 per block).
 */
export function layoutShape(shape, ctx = measureContext()) {
  prepareTextContext(ctx);
  const defaults = textDefaults(shape);
  const innerWidth = innerOf(shape)[2];
  let textHeight = TEXT_PAD;
  const blocks = [];
  for (const block of ensureTextBlocks({ blocks: shape.blocks, content: shape.content })) {
    const maxWidth = blockMaxWidth(block, innerWidth);
    const lines = wrapBlockRuns(ctx, block, defaults, maxWidth).map((line) => ({
      runs: line.runs,
      width: line.width,
      ink: inkWidth(ctx, line),
      height: line.height,
    }));
    for (const line of lines) textHeight += line.height;
    textHeight += BLOCK_GAP;
    blocks.push({ block, maxWidth, lines });
  }
  return { blocks, textHeight, innerWidth };
}

/** The height the text needs; 0 for a shape with no text (kinds/shape.py via textlayout.py). */
export function requiredHeight(shape, ctx = measureContext()) {
  if (!hasText(shape)) return 0;
  return roundUp(heightForText(shape.shape || "rect", layoutShape(shape, ctx).textHeight));
}

/** The auto_grow rule: raise the height to what the text needs, never lower it. */
export function growShape(shape, ctx = measureContext()) {
  if (shape.auto_grow === false) return;
  const need = requiredHeight(shape, ctx);
  if (need > shape.height) shape.height = need;
}

const ALIGN_FACTOR = { left: 0, center: 0.5, right: 1 };

/**
 * Where each line is painted (textlayout.py shape_draw_lines): [{top, x, runs
 * (each with its x), marker: {text, x, size} | null}]. `layout` from layoutShape.
 */
export function placeShapeLines(shape, layout) {
  const [ix, iy, , ih] = innerOf(shape);
  const room = Math.max(0, ih - layout.textHeight);
  const valign = shape.valign || "middle";
  const offset = valign === "top" ? 0 : valign === "bottom" ? room : room / 2;
  const factor = ALIGN_FACTOR[shape.align || "center"];
  const bottom = shape.y + shape.height;
  const boxSize = shape.font_size || DEFAULT_SHAPE_FONT;
  const out = [];
  const counters = {};
  let y = iy + offset + TEXT_PAD / 2;
  for (const { block, maxWidth, lines } of layout.blocks) {
    let marker = "";
    if (block.kind === "ul") marker = "\u2022";
    else if (block.kind === "ol") {
      const indent = block.indent || 0;
      counters[indent] = (counters[indent] || 0) + 1;
      for (const k of Object.keys(counters)) if (Number(k) > indent) delete counters[k];
      marker = `${counters[indent]}.`;
    }
    const x0 = ix + TEXT_PAD / 2 + INDENT_PX * (block.indent || 0);
    for (const line of lines) {
      if (y > bottom) break;
      let x = x0 + factor * Math.max(0, maxWidth - line.ink);
      let markerAt = null;
      if (marker) {
        markerAt = { text: marker, x, size: boxSize * MARKER_SCALE };
        x += MARKER_PX;
        marker = "";
      }
      out.push({ top: y, x, runs: line.runs, marker: markerAt, height: line.height });
      y += line.height;
    }
    y += BLOCK_GAP;
  }
  return out;
}

// ---------------------------------------------------------------- drawing

/** Per object: the layout of its text, until the box, the text or a default changes. */
const layoutCache = new WeakMap();

function cachedLayout(shape) {
  const key = [
    shape.shape,
    shape.width,
    shape.font_size,
    shape.bold,
    shape.italic,
    shape.text_color,
  ].join("|");
  const hit = layoutCache.get(shape);
  if (hit && hit.key === key && hit.blocks === shape.blocks && hit.content === shape.content) {
    return hit.layout;
  }
  const layout = layoutShape(shape);
  layoutCache.set(shape, { key, blocks: shape.blocks, content: shape.content, layout });
  return layout;
}

export function outlinePath(ctx, s) {
  const { x, y, width: w, height: h } = s;
  ctx.beginPath();
  if (s.shape === "ellipse") {
    ctx.ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
  } else if (s.shape === "diamond") {
    const pts = diamondPoints(x, y, w, h);
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.closePath();
  } else {
    const r = cornerRadius(s.shape, w, h);
    if (r > 0) {
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + w, y, x + w, y + h, r);
      ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r);
      ctx.arcTo(x, y, x + w, y, r);
      ctx.closePath();
    } else {
      ctx.rect(x, y, w, h);
    }
  }
}

function drawShape(ctx, s, b) {
  ctx.save();
  if (s.fill || s.stroke) {
    ctx.globalAlpha = s.opacity == null ? 1 : s.opacity;
    outlinePath(ctx, s);
    if (s.fill) {
      ctx.fillStyle = s.fill;
      ctx.fill();
    }
    if (s.stroke) {
      ctx.strokeStyle = s.stroke;
      ctx.lineWidth = s.stroke_width || 2;
      ctx.lineJoin = "round";
      ctx.setLineDash(dashArray(s.dash || "solid", s.stroke_width || 2));
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.globalAlpha = 1;
  }
  const editing = s.shape_id === b.editingTextId;
  if (!editing && b.textFontsReady && hasText(s)) {
    prepareTextContext(ctx);
    ctx.beginPath();
    ctx.rect(s.x, s.y, s.width, s.height);
    ctx.clip();
    ctx.textBaseline = "top";
    for (const line of placeShapeLines(s, cachedLayout(s))) {
      let x = line.x;
      if (line.marker) {
        ctx.font = textFontCss(line.marker.size, false, false);
        ctx.fillStyle = s.text_color || "#111111";
        ctx.fillText(line.marker.text, line.marker.x, line.top);
      }
      for (const run of line.runs) {
        ctx.font = textFontCss(run.font_size, run.bold, run.italic);
        ctx.fillStyle = run.color;
        ctx.fillText(run.text, x, line.top);
        x += ctx.measureText(run.text).width;
      }
    }
  }
  ctx.restore();
}

// ---------------------------------------------------------------- hit test

/** Whether (x, y) is inside the outline, the box grown by `pad` on every side. */
function contains(s, x, y, pad) {
  const w = s.width / 2 + pad;
  const h = s.height / 2 + pad;
  if (w <= 0 || h <= 0) return false;
  const dx = Math.abs(x - (s.x + s.width / 2));
  const dy = Math.abs(y - (s.y + s.height / 2));
  if (s.shape === "ellipse") return (dx / w) ** 2 + (dy / h) ** 2 <= 1;
  if (s.shape === "diamond") return dx / w + dy / h <= 1;
  return dx <= w && dy <= h;
}

/** Whether (x, y) is anywhere inside the shape, filled or not (a double tap there edits its text). */
export function insideShape(s, x, y) {
  return contains(s, x, y, 0);
}

/**
 * A tap or the eraser at (x, y): a shape with a fill or text is hit anywhere
 * inside; an open outline only near its line, so it does not hide what it frames.
 */
function hitShape(s, x, y, radius) {
  const reach = Math.max(radius || 0, 4) + (s.stroke ? (s.stroke_width || 2) / 2 : 0);
  if (!contains(s, x, y, reach)) return false;
  if (s.fill || !s.stroke || hasText(s)) return true;
  return !contains(s, x, y, -reach);
}

// ---------------------------------------------------------------- ops

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

function shapesOf(page) {
  return (page && page.shapes) || {};
}

function transformOp(id, s, pageId) {
  return {
    op: "transform_shape",
    shape_id: id,
    x: s.x,
    y: s.y,
    width: s.width,
    height: s.height,
    page_id: pageId,
  };
}

/** The fields an add_shape op carries, read off a board object. */
function addOpFor(s, pageId) {
  return {
    op: "add_shape",
    shape_id: s.shape_id,
    page_id: pageId,
    shape: s.shape,
    x: s.x,
    y: s.y,
    width: s.width,
    height: s.height,
    fill: s.fill == null ? null : s.fill,
    stroke: s.stroke == null ? null : s.stroke,
    stroke_width: s.stroke_width,
    dash: s.dash,
    opacity: s.opacity,
    content: s.content || "",
    blocks: clone(s.blocks),
    font_size: s.font_size,
    text_color: s.text_color,
    bold: !!s.bold,
    italic: !!s.italic,
    align: s.align,
    valign: s.valign,
    auto_grow: s.auto_grow !== false,
    author: s.author || "",
    layer: s.layer || "shapes",
  };
}

/** Board object from an add_shape op (defaults as ops/shape.py). */
function shapeFromOp(op) {
  const blocks =
    Array.isArray(op.blocks) && op.blocks.length
      ? clone(op.blocks)
      : ensureTextBlocks({ content: op.content || "" });
  return {
    shape_id: op.shape_id,
    shape: op.shape || "rect",
    x: op.x || 0,
    y: op.y || 0,
    width: op.width,
    height: op.height,
    fill: op.fill == null ? null : op.fill,
    stroke: op.stroke === undefined ? "#111111" : op.stroke,
    stroke_width: op.stroke_width == null ? 2 : op.stroke_width,
    dash: op.dash || "solid",
    opacity: op.opacity == null ? 1 : op.opacity,
    content: op.content || flattenBlocksPlain(blocks),
    blocks,
    font_size: op.font_size || DEFAULT_SHAPE_FONT,
    text_color: op.text_color || "#111111",
    bold: !!op.bold,
    italic: !!op.italic,
    align: op.align || "center",
    valign: op.valign || "middle",
    auto_grow: op.auto_grow !== false,
    author: op.author || "",
    layer: op.layer || "shapes",
    locked: false,
  };
}

function editable(op, page) {
  const s = shapesOf(page)[op.shape_id];
  return s && !s.locked ? op : null;
}

/** The ops that put the shape's box back (auto_grow may have raised its height). */
function boxBack(s, pageId) {
  return transformOp(s.shape_id, s, pageId);
}

/** Grow once the fonts are in, as the host does on every write that can change the text height. */
function grow(s, b) {
  if (b.textFontsReady) growShape(s);
}

const STYLE_KEYS = ["shape", "fill", "stroke", "stroke_width", "dash", "opacity"];
const TEXT_KEYS = ["font_size", "text_color", "bold", "italic", "align", "valign", "auto_grow"];

export default {
  name: "shape",
  collection: "shapes",
  idKey: "shape_id",
  ink: false,
  box: true,

  draw: drawShape,

  bounds: boxBounds,
  pickBounds: boxBounds,
  hit: hitShape,

  eraseOp(id, pageId) {
    return { op: "erase_shape", shape_id: id, page_id: pageId };
  },

  transformOp,

  /** The generic lock (spec item 10, kinds/structure.js). */
  lockOp(id, locked, pageId) {
    return { op: "set_lock", ids: [id], locked, page_id: pageId };
  },

  /**
   * A selection recolour: the ink colour is the outline's, the width its width.
   * (The shape dock sets every paint field.)
   */
  styleOps(ids, partial, objs, pageId) {
    const ops = [];
    if (partial.color == null && partial.width == null) return ops;
    for (const id of ids) {
      const s = objs[id];
      if (!s || s.locked) continue;
      const op = { op: "set_shape_style", shape_id: id, page_id: pageId };
      if (partial.color != null) op.stroke = partial.color;
      if (partial.width != null) op.stroke_width = partial.width;
      ops.push(op);
    }
    return ops;
  },

  move: boxMove(transformOp),

  ops: {
    add_shape(page, op, b) {
      if (b.pageObjectOf(page, op.shape_id)) return;
      const s = shapeFromOp(op);
      grow(s, b);
      b.pushZ(page, op.shape_id, "shape", s);
    },
    set_shape_style(page, op, b) {
      const s = shapesOf(page)[op.shape_id];
      if (!s || s.locked) return;
      for (const key of STYLE_KEYS) if (key in op) s[key] = op[key];
      grow(s, b);
    },
    set_shape_text(page, op, b) {
      const s = shapesOf(page)[op.shape_id];
      if (!s || s.locked) return;
      if (Array.isArray(op.blocks) || typeof op.content === "string") {
        const blocks =
          Array.isArray(op.blocks) && op.blocks.length
            ? clone(op.blocks)
            : ensureTextBlocks({ content: op.content || "" });
        s.blocks = blocks;
        s.content = op.content || flattenBlocksPlain(blocks);
      }
      for (const key of TEXT_KEYS) if (op[key] != null) s[key] = op[key];
      grow(s, b);
    },
    transform_shape(page, op, b) {
      const s = shapesOf(page)[op.shape_id];
      if (!s || s.locked) return;
      s.x = op.x;
      s.y = op.y;
      s.width = op.width;
      s.height = op.height;
      grow(s, b);
    },
    erase_shape(page, op, b) {
      // A locked shape, or one a locked frame holds, refuses an erase (spec item 10).
      if (!shapesOf(page)[op.shape_id] || !erasable(page, op.shape_id)) return;
      delete page.shapes[op.shape_id];
      b.dropZ(page, op.shape_id);
      b.objectErased("shape", op.shape_id);
    },
  },

  undo: {
    snapshot: (s, pageId) => [addOpFor(s, pageId)],
    invert: {
      add_shape: (op, page, pageId) => [{ op: "erase_shape", shape_id: op.shape_id, page_id: pageId }],
      erase_shape(op, page, pageId) {
        const s = shapesOf(page)[op.shape_id];
        return s ? [addOpFor(s, pageId)] : [];
      },
      set_shape_style(op, page, pageId) {
        const s = shapesOf(page)[op.shape_id];
        if (!s || s.locked) return [];
        const back = { op: "set_shape_style", shape_id: op.shape_id, page_id: pageId };
        for (const key of STYLE_KEYS) if (key in op) back[key] = s[key] === undefined ? null : s[key];
        // A new shape can change the inner rectangle, so auto_grow may have raised the height.
        return "shape" in op ? [back, boxBack(s, pageId)] : [back];
      },
      set_shape_text(op, page, pageId) {
        const s = shapesOf(page)[op.shape_id];
        if (!s || s.locked) return [];
        const back = { op: "set_shape_text", shape_id: op.shape_id, page_id: pageId };
        if (Array.isArray(op.blocks) || typeof op.content === "string") {
          back.content = s.content || "";
          back.blocks = clone(s.blocks);
        }
        for (const key of TEXT_KEYS) if (op[key] != null) back[key] = s[key];
        return [back, boxBack(s, pageId)];
      },
      transform_shape(op, page, pageId) {
        const s = shapesOf(page)[op.shape_id];
        return s && !s.locked ? [boxBack(s, pageId)] : [];
      },
    },
    applicable: {
      add_shape: (op, page) => (shapesOf(page)[op.shape_id] ? null : op),
      erase_shape: (op, page) => (shapesOf(page)[op.shape_id] && erasable(page, op.shape_id) ? op : null),
      set_shape_style: editable,
      set_shape_text: editable,
      transform_shape: editable,
    },
  },
};
