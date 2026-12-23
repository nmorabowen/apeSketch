/**
 * The "stroke" kind on the board: ink.
 *
 * Strokes are the one "ink" kind: board.js bakes runs of consecutive strokes
 * into cached layer canvases, indexes them spatially for the erasers, and
 * draws the live stroke with its brush engine (ink.js, tuned in brush.js).
 * Those hot paths stay direct in board.js; this module holds what every kind
 * has (geometry, hit test, selection behaviour, the local mirror of its ops,
 * undo inverses).
 */

import { answersChanged, linkAnswer, namedAnswer } from "./answers.js";
import { headPad, headSize, isDecorated, styleExtras } from "./linestyle.js";
import { isRibbon, ribbonRadius, ribbonReach } from "../ribbon.js";
import { erasable } from "./structure.js";

const DEFAULT_STYLE = { color: "#111111", width: 2, kind: "pen" };

/** The style fields set_stroke_style can change (the order the op lists them). */
const STYLE_FIELDS = ["color", "width", "dash", "head_start", "head_end", "closed", "fill"];
const STYLE_DEFAULTS = { color: "#111111", width: 2, dash: "solid", head_start: "none", head_end: "none", closed: false, fill: "none" };

// ---------------------------------------------------------------- geometry

export function dist2(ax, ay, bx, by) {
  const dx = ax - bx;
  const dy = ay - by;
  return dx * dx + dy * dy;
}

export function distPointSeg2(px, py, ax, ay, bx, by) {
  const abx = bx - ax;
  const aby = by - ay;
  const len2 = abx * abx + aby * aby;
  if (len2 < 1e-9) return dist2(px, py, ax, ay);
  let t = ((px - ax) * abx + (py - ay) * aby) / len2;
  t = Math.max(0, Math.min(1, t));
  return dist2(px, py, ax + t * abx, ay + t * aby);
}

export function bboxHitsCircle(bb, cx, cy, r) {
  const qx = Math.max(bb.minX, Math.min(cx, bb.maxX));
  const qy = Math.max(bb.minY, Math.min(cy, bb.maxY));
  return dist2(cx, cy, qx, qy) <= r * r;
}

export function xyOf(p) {
  return Array.isArray(p) ? { x: p[0], y: p[1] } : { x: p.x, y: p.y };
}

export function pointAsList(p) {
  if (Array.isArray(p)) return [p[0], p[1], p[2] ?? 0, p[3] ?? 0.5];
  return [p.x, p.y, p.t ?? 0, p.pressure ?? 0.5];
}

/** The points' box grown by `pad`, cached on the stroke until its points change. */
export function strokeBBox(stroke, pad) {
  if (stroke._bbox && stroke._bboxPad === pad) return stroke._bbox;
  const pts = stroke.points || [];
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i];
    const x = Array.isArray(p) ? p[0] : p.x;
    const y = Array.isArray(p) ? p[1] : p.y;
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  const bb = Number.isFinite(minX)
    ? { minX: minX - pad, minY: minY - pad, maxX: maxX + pad, maxY: maxY + pad }
    : { minX: 0, minY: 0, maxX: 0, maxY: 0 };
  stroke._bbox = bb;
  stroke._bboxPad = pad;
  return bb;
}

export function strokeHitsPoint(stroke, x, y, radius) {
  const pts = stroke.points || [];
  if (!pts.length) return false;
  if (!bboxHitsCircle(strokeBBox(stroke, radius), x, y, radius)) return false;
  const r2 = radius * radius;
  for (let i = 0; i < pts.length; i++) {
    const a = xyOf(pts[i]);
    if (dist2(x, y, a.x, a.y) <= r2) return true;
    if (i > 0) {
      const b = xyOf(pts[i - 1]);
      if (distPointSeg2(x, y, b.x, b.y, a.x, a.y) <= r2) return true;
    }
  }
  return false;
}

// ------------------------------------------------- the host's box (geometry.bbox)

// kinds/stroke.py: PRESSURE_VARIES, CHALK_WIDTH_FACTOR, width_at_pressure.
const PRESSURE_VARIES = 0.02;
const CHALK_WIDTH_FACTOR = 1.6;

function pressureOf(p) {
  return Array.isArray(p) ? (p[3] ?? 0.5) : (p.pressure ?? 0.5);
}

function tipOf(style) {
  const tip = style && style.tip;
  return tip === "square" || tip === "chisel" ? tip : "round";
}

function widthAtPressure(base, pressure, kind, tip) {
  const p = Math.max(0, Math.min(1, pressure));
  if (kind === "fountain") return base * (0.45 + p * 1.8);
  if (kind === "chalk") return base * (0.55 + p * 1.05) * 1.7;
  if (tip === "chisel") return base * (0.5 + p * 1.0);
  if (tip === "square") return base * (0.4 + p * 1.2);
  return base * (0.35 + p * 1.3);
}

function pressureVaries(stroke) {
  if (isDecorated(stroke.style)) return false;
  const pts = stroke.points || [];
  if (!pts.length) return false;
  const first = pressureOf(pts[0]);
  for (let i = 1; i < pts.length; i++) if (Math.abs(pressureOf(pts[i]) - first) > PRESSURE_VARIES) return true;
  return false;
}

/** Whether every sample is on one spot: a tap. */
function isDot(pts) {
  if (!pts.length) return false;
  const { x, y } = xyOf(pts[0]);
  return pts.every((p) => xyOf(p).x === x && xyOf(p).y === y);
}

function drawWidth(stroke) {
  const style = stroke.style || {};
  const base = style.width != null ? style.width : 2;
  const kind = style.kind || "pen";
  const tip = tipOf(style);
  const pts = stroke.points || [];
  if (!isDecorated(style) && isRibbon(pts, style)) return 2 * ribbonReach(base);
  if (!pressureVaries(stroke) || pts.length < 2) {
    if (kind === "chalk") return base * CHALK_WIDTH_FACTOR;
    let pressure = pts.length ? pressureOf(pts[0]) : 0.5;
    if (isDecorated(style) && pts.length) pressure = pts.reduce((sum, p) => sum + pressureOf(p), 0) / pts.length;
    if (isRibbon(pts, style)) return 2 * ribbonRadius(base, pressure);
    return widthAtPressure(base, pressure, kind, tip);
  }
  // A tap is a dot as wide as its hardest press.
  if (isDot(pts)) {
    return widthAtPressure(base, Math.max(...pts.map(pressureOf)), kind, tip);
  }
  let widest = 0;
  for (let i = 1; i < pts.length; i++) {
    widest = Math.max(widest, widthAtPressure(base, (pressureOf(pts[i - 1]) + pressureOf(pts[i])) * 0.5, kind, tip));
  }
  return widest;
}

/**
 * The stroke's box as the host computes it (kinds/stroke.py stroke_bbox:
 * points grown by the tip-aware half width, or the head size): what
 * reorder forward / backward tests overlaps with. null with no points.
 */
export function hostStrokeBox(stroke) {
  const pts = stroke.points || [];
  if (!pts.length) return null;
  const style = stroke.style || {};
  const width = drawWidth(stroke);
  const tip = tipOf(style);
  let pad = width / 2;
  if (tip === "square") pad = (width * Math.SQRT2) / 2;
  else if (tip === "chisel" && pressureVaries(stroke) && pts.length >= 2) pad = width * 0.55;
  const heads = (style.head_start && style.head_start !== "none") || (style.head_end && style.head_end !== "none");
  if (!style.closed && heads) pad = Math.max(pad, headSize(width) + width / 2);
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of pts) {
    const { x, y } = xyOf(p);
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x);
    maxY = Math.max(maxY, y);
  }
  return { minX: minX - pad, minY: minY - pad, maxX: maxX + pad, maxY: maxY + pad };
}

function halfWidth(stroke) {
  const width = (stroke.style && stroke.style.width) || 2;
  const half = isRibbon(stroke.points, stroke.style) ? ribbonReach(width) : width / 2;
  return Math.max(half, headPad(stroke.style, width));
}

/**
 * How far from its samples a tap still lands on the ink: for a real pen's
 * ribbon and for a dot, all of the drawn width; other ink is picked by its line.
 */
export function inkReach(stroke) {
  const pts = stroke.points || [];
  return isDot(pts) || isRibbon(pts, stroke.style) ? drawWidth(stroke) / 2 : 0;
}

function strokesOf(page) {
  return (page && page.strokes) || {};
}

// ---------------------------------------------------------------- undo

function strokeSnapshot(stroke, pageId) {
  const style = stroke.style || {};
  const op = {
    op: "add_stroke",
    stroke_id: stroke.stroke_id,
    page_id: pageId,
    points: (stroke.points || []).map(pointAsList),
    author: stroke.author || "",
    style: {
      color: style.color || "#111111",
      width: style.width != null ? style.width : 2,
      kind: style.kind || "pen",
      tip: style.tip || "round",
      ...styleExtras(style),
    },
  };
  if (stroke.layer) op.layer = stroke.layer;
  if (stroke.answer_of) op.answer_of = stroke.answer_of;
  return op;
}

/** The ops that bring a stroke back: add_stroke, and what an agent read in it (spec item 14). */
function strokeRestoreOps(stroke, pageId) {
  const ops = [strokeSnapshot(stroke, pageId)];
  if (stroke.recognised_text != null) {
    ops.push({ op: "set_recognised_text", ids: [stroke.stroke_id], text: stroke.recognised_text, page_id: pageId });
  }
  return ops;
}

// ---------------------------------------------------------------- the kind

export default {
  name: "stroke",
  collection: "strokes",
  idKey: "stroke_id",
  /** Schema v0 kept one order list per kind; a v0 page drew strokes last. */
  legacyOrderKey: "stroke_order",
  v0Rank: 2,
  ink: true,
  box: false,

  /** Ink is drawn by board.js (cached layers, brush engine), never here. */
  draw: null,

  /** The selection outline. */
  bounds(stroke) {
    return strokeBBox(stroke, halfWidth(stroke) + 2);
  },

  /** What a marquee or lasso tests. */
  pickBounds(stroke) {
    return strokeBBox(stroke, halfWidth(stroke));
  },

  /** What reorder forward / backward tests: the host's box, not the outline (structure.js). */
  orderBounds: hostStrokeBox,

  hit(stroke, x, y, radius) {
    return strokeHitsPoint(stroke, x, y, radius + inkReach(stroke));
  },

  eraseOp(id, pageId) {
    return { op: "erase_stroke", stroke_id: id, page_id: pageId };
  },

  styleOps(ids, partial, objs, pageId) {
    const ops = [];
    if (!ids.length) return ops;
    if (partial.color != null) {
      ops.push({ op: "set_stroke_style", stroke_ids: ids, color: partial.color, page_id: pageId });
    }
    if (partial.width != null) {
      ops.push({ op: "set_stroke_style", stroke_ids: ids, width: partial.width, page_id: pageId });
    }
    const rest = {};
    for (const key of ["dash", "head_start", "head_end", "closed", "fill"]) {
      if (partial[key] != null) rest[key] = partial[key];
    }
    if (Object.keys(rest).length) {
      ops.push({ op: "set_stroke_style", stroke_ids: ids, ...rest, page_id: pageId });
    }
    return ops;
  },

  move: {
    capture(stroke) {
      return (stroke.points || []).map((p) => pointAsList(p));
    },
    apply(stroke, points, dx, dy) {
      stroke.points = points.map((pt) => [pt[0] + dx, pt[1] + dy, pt[2], pt[3]]);
      stroke._bbox = null;
    },
    /**
     * One relative move_strokes for every stroke. The drag already moved the
     * board's copy and sendOps applies the op to it again, so the strokes go
     * back to the gesture's start first (ADR 0015, "Found while building").
     */
    commit(entries, objs, pageId, dx, dy) {
      if (!entries.length) return [];
      for (const [id, points] of entries) {
        const stroke = objs[id];
        if (stroke) this.apply(stroke, points, 0, 0);
      }
      return [{ op: "move_strokes", stroke_ids: entries.map(([id]) => id), dx, dy, page_id: pageId }];
    },
    before(points) {
      return { points };
    },
  },

  /** The board's mirror of the Document's handlers for this kind's ops. */
  ops: {
    begin_stroke(page, op, b) {
      b.pushZ(page, op.stroke_id, "stroke", {
        stroke_id: op.stroke_id,
        points: [],
        style: op.style || { ...DEFAULT_STYLE },
        author: op.author || "",
        layer: op.layer || "default",
        open: true,
      });
    },
    append_points(page, op) {
      const stroke = page.strokes[op.stroke_id];
      if (stroke && !stroke.locked) {
        stroke.points.push(...op.points);
        stroke._bbox = null;
      }
    },
    end_stroke(page, op) {
      const stroke = page.strokes[op.stroke_id];
      if (!stroke) return;
      stroke.open = false;
      // A person's stroke ending in an open question's zone answers it (answers.js).
      linkAnswer(page, "stroke", stroke);
    },
    erase_stroke(page, op, b) {
      // A locked stroke, or one a locked frame holds, refuses the erase (as the host).
      if (!strokesOf(page)[op.stroke_id] || !erasable(page, op.stroke_id)) return;
      delete page.strokes[op.stroke_id];
      b.dropZ(page, op.stroke_id);
      b.objectErased("stroke", op.stroke_id);
    },
    add_stroke(page, op, b) {
      const stroke = {
        stroke_id: op.stroke_id,
        points: op.points.slice(),
        style: op.style || { ...DEFAULT_STYLE },
        author: op.author || "",
        layer: op.layer || "default",
        open: false,
      };
      // Never linked by the zone rule: only the answer_of it names, while that
      // question is on the page (spec item 14, answers.js namedAnswer).
      const answerOf = namedAnswer(page, op.answer_of);
      if (answerOf) {
        stroke.answer_of = answerOf;
        answersChanged();
      }
      // "above": directly above that object instead of on top (a partial-erase
      // split piece stays under what was over the original stroke).
      if (op.above) b.insertZAbove(page, op.stroke_id, "stroke", stroke, op.above);
      else b.pushZ(page, op.stroke_id, "stroke", stroke);
    },
    replace_stroke_points(page, op, b) {
      const target = page.strokes[op.stroke_id];
      if (target && target.locked) {
        // Locked strokes refuse edits (the host refuses the op too).
      } else if (!op.points || op.points.length === 0) {
        // No points left removes the stroke: the erase rule (a locked frame keeps it).
        if (!target || !erasable(page, op.stroke_id)) return;
        delete page.strokes[op.stroke_id];
        b.dropZ(page, op.stroke_id);
      } else if (target) {
        target.points = op.points.slice();
        target.open = false;
        target._bbox = null;
      }
    },
    move_strokes(page, op) {
      // The host moves all or none (refused if any is unknown or locked); keeps z.
      const ids = op.stroke_ids || [];
      const movable = ids.every((sid) => page.strokes[sid] && !page.strokes[sid].locked);
      for (const sid of movable ? ids : []) {
        const stroke = page.strokes[sid];
        stroke.points = (stroke.points || []).map((p) => {
          const pt = pointAsList(p);
          return [pt[0] + op.dx, pt[1] + op.dy, pt[2], pt[3]];
        });
        stroke._bbox = null;
      }
    },
    set_stroke_style(page, op) {
      // All or none, as the host does; keeps z.
      const ids = op.stroke_ids || [];
      const editable = ids.every((sid) => page.strokes[sid] && !page.strokes[sid].locked);
      for (const sid of editable ? ids : []) {
        const stroke = page.strokes[sid];
        if (!stroke.style) stroke.style = { ...DEFAULT_STYLE };
        if (op.color != null) stroke.style.color = op.color;
        if (op.width != null) stroke.style.width = op.width;
        for (const key of ["dash", "head_start", "head_end", "closed"]) {
          if (op[key] != null) stroke.style[key] = op[key];
        }
        if (op.fill != null || "fill" in op) {
          if (op.fill == null || op.fill === "none") delete stroke.style.fill;
          else stroke.style.fill = op.fill;
        }
        stroke._bbox = null;
      }
    },
  },

  /** Undo (ADR 0015): ops that re-create an object, and each op's inverse. */
  undo: {
    snapshot: strokeRestoreOps,
    invert: {
      begin_stroke: (op, page, pageId) => [{ op: "erase_stroke", stroke_id: op.stroke_id, page_id: pageId }],
      add_stroke: (op, page, pageId) => [{ op: "erase_stroke", stroke_id: op.stroke_id, page_id: pageId }],
      append_points: () => [],
      end_stroke: () => [],
      erase_stroke(op, page, pageId) {
        const s = strokesOf(page)[op.stroke_id];
        return s ? strokeRestoreOps(s, pageId) : [];
      },
      replace_stroke_points(op, page, pageId) {
        const s = strokesOf(page)[op.stroke_id];
        if (!s) return [];
        if (!op.points || op.points.length === 0) return strokeRestoreOps(s, pageId);
        return [{
          op: "replace_stroke_points",
          stroke_id: op.stroke_id,
          page_id: pageId,
          points: (s.points || []).map(pointAsList),
        }];
      },
      move_strokes(op, page, pageId) {
        const strokes = strokesOf(page);
        const ids = (op.stroke_ids || []).filter((id) => strokes[id]);
        if (!ids.length) return [];
        return [{ op: "move_strokes", stroke_ids: ids, dx: -op.dx, dy: -op.dy, page_id: pageId }];
      },
      set_stroke_style(op, page, pageId) {
        const strokes = strokesOf(page);
        const out = [];
        for (const id of op.stroke_ids || []) {
          const s = strokes[id];
          if (!s) continue;
          const style = s.style || {};
          const back = { op: "set_stroke_style", stroke_ids: [id], page_id: pageId };
          // Only the fields the op changes go back, each to what it was.
          for (const key of STYLE_FIELDS) {
            if (!(key in op) || (op[key] == null && key !== "fill")) continue;
            const was = style[key];
            back[key] = was != null ? was : STYLE_DEFAULTS[key];
          }
          out.push(back);
        }
        return out;
      },
    },
    applicable: {
      add_stroke(op, page) {
        if (strokesOf(page)[op.stroke_id] || !(op.points && op.points.length)) return null;
        // The host refuses an `above` that is gone; the piece then goes on top.
        if (op.above && !(page.z_order || []).includes(op.above)) {
          const { above, ...rest } = op;
          return rest;
        }
        return op;
      },
      erase_stroke(op, page) {
        return strokesOf(page)[op.stroke_id] && erasable(page, op.stroke_id) ? op : null;
      },
      replace_stroke_points(op, page) {
        const s = strokesOf(page)[op.stroke_id];
        if (!s || s.locked) return null;
        if (!op.points || op.points.length === 0) return erasable(page, op.stroke_id) ? op : null;
        return op;
      },
      // The host moves / restyles all or none, so a locked stroke leaves the op.
      move_strokes(op, page) {
        const strokes = strokesOf(page);
        const ids = (op.stroke_ids || []).filter((id) => strokes[id] && !strokes[id].locked);
        return ids.length ? { ...op, stroke_ids: ids } : null;
      },
      set_stroke_style(op, page) {
        const strokes = strokesOf(page);
        const ids = (op.stroke_ids || []).filter((id) => strokes[id] && !strokes[id].locked);
        return ids.length ? { ...op, stroke_ids: ids } : null;
      },
    },
  },
};
