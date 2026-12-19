/**
 * The "scale" kind on the board (spec item 18): a drawing scale, N px = 1 m,
 * shown as a small scale bar. src/apeSketch/kinds/scale.py is the other half;
 * the arithmetic is kinds/measure.js.
 *
 * Bound to an image (a plan), px_per_m holds at the image's size when it was
 * set (ref_width x ref_height): resizing the image resizes the scale with it,
 * and the bar (x, y) and the calibration line (ref_points) are kept in the
 * image's frame, so they move and stretch with it. Ops speak page
 * coordinates; the object stores the frame (as the host does).
 *
 * Erasing the image frees the scale at the value it had, pulled into the
 * range a scale stores (pin / release, as a connector's end: structure.js
 * pinErased / releaseBindings). Undo re-creates a scale free and binds it
 * again (bindOps), like a connector: a set_scale with px_per_m, ref_width and
 * ref_height, so the scale comes back exactly (a stretched plan's too).
 *
 * As the host: a frame that is not finite and positive counts as none, and a
 * position stored in the frame stays inside ±COORD_MAX.
 *
 * With bar false the board draws a faint handle so it can still be selected;
 * exports draw nothing for it.
 */

import { prepareTextContext, textFontCss } from "../textwrap.js";
import * as M from "./measure.js";
import { homeOf, noteHome } from "./structure.js";

export const BAR_COLOR = "#111111";

function scalesOf(page) {
  return (page && page.scales) || {};
}

export function pageOfScale(scale) {
  return homeOf(scale, "scales", "scale_id");
}

// ---------------------------------------------------------------- the frame

/** The image a scale is bound to on `page`, or null. */
export function boundImage(scale, page) {
  if (!scale || scale.image_id == null || !page || !page.images) return null;
  return page.images[scale.image_id] || null;
}

/** {ox, oy, kx, ky}: page = (ox + lx * kx, oy + ly * ky) (kinds/scale.py frame_of). */
export function frameOf(scale, page) {
  const image = boundImage(scale, page);
  if (!image || !scale.ref_width || !scale.ref_height) return { ox: 0, oy: 0, kx: 1, ky: 1 };
  const kx = image.width / scale.ref_width;
  const ky = image.height / scale.ref_height;
  if (!(kx > 0 && kx < Infinity && ky > 0 && ky < Infinity)) return { ox: 0, oy: 0, kx: 1, ky: 1 };
  return { ox: image.x, oy: image.y, kx, ky };
}

export function toPage(frame, p) {
  return [frame.ox + p[0] * frame.kx, frame.oy + p[1] * frame.ky];
}

/** A page point in the frame, held inside ±COORD_MAX (what a scale stores). */
export function toFrame(frame, p) {
  return [M.clampCoord((p[0] - frame.ox) / frame.kx), M.clampCoord((p[1] - frame.oy) / frame.ky)];
}

/** Page px per metre along x and y now. */
export function factors(scale, page) {
  const f = frameOf(scale, page);
  return [scale.px_per_m * f.kx, scale.px_per_m * f.ky];
}

/** One number for the scale now: the geometric mean of its x and y scales. */
export function effectivePxPerM(scale, page) {
  const [sx, sy] = factors(scale, page);
  return sx === sy ? sx : Math.sqrt(sx * sy);
}

/** The value a scale keeps when it is freed or rebound (kinds/scale.py kept_px_per_m). */
export function keptPxPerM(scale, page) {
  return M.clampPxPerM(effectivePxPerM(scale, page));
}

export function barOrigin(scale, page) {
  return toPage(frameOf(scale, page), [scale.x, scale.y]);
}

export function pageRefPoints(scale, page) {
  if (!scale.ref_points) return null;
  const f = frameOf(scale, page);
  return [toPage(f, scale.ref_points[0]), toPage(f, scale.ref_points[1])];
}

// ---------------------------------------------------------------- the bar

let probeCtx = null;

/** Width of a plain string in the board font; a fair guess where there is no canvas (node). */
export function plainTextWidth(text, size) {
  if (typeof document === "undefined") return 0.5 * size * text.length;
  if (!probeCtx) probeCtx = prepareTextContext(document.createElement("canvas").getContext("2d"));
  probeCtx.font = textFontCss(size, false, false);
  return probeCtx.measureText(text).width;
}

export function barOf(scale, page) {
  return M.niceBar(factors(scale, page)[0], scale.units || "m");
}

export function scaleBounds(scale, page = pageOfScale(scale)) {
  const [x, y] = barOrigin(scale, page);
  const bar = barOf(scale, page);
  const width = bar.lengthPx + M.BAR_TEXT_GAP + plainTextWidth(bar.label, M.BAR_TEXT_SIZE);
  return { minX: x, minY: y, maxX: x + width, maxY: y + M.BAR_HEIGHT };
}

function drawScale(ctx, scale, b, page = pageOfScale(scale)) {
  const [x0, y] = barOrigin(scale, page);
  const bar = barOf(scale, page);
  const lineY = y + M.BAR_LINE_Y;
  const x1 = x0 + bar.lengthPx;
  const mid = (x0 + x1) / 2;
  ctx.save();
  ctx.globalAlpha = scale.bar === false ? 0.35 : 1;
  ctx.strokeStyle = BAR_COLOR;
  ctx.fillStyle = BAR_COLOR;
  ctx.lineWidth = 1;
  if (scale.bar === false) ctx.setLineDash([3, 3]);
  ctx.fillRect(x0, lineY - 4, mid - x0, 4);
  ctx.strokeRect(x0, lineY - 4, x1 - x0, 4);
  ctx.beginPath();
  for (const t of [x0, mid, x1]) {
    ctx.moveTo(t, lineY);
    ctx.lineTo(t, lineY - M.BAR_TICK);
  }
  ctx.stroke();
  ctx.setLineDash([]);
  if (!b || b.textFontsReady !== false) {
    prepareTextContext(ctx);
    ctx.font = textFontCss(M.BAR_TEXT_SIZE, false, false);
    ctx.textBaseline = "alphabetic";
    ctx.fillText(bar.label, x1 + M.BAR_TEXT_GAP, lineY);
  }
  ctx.restore();
}

// ---------------------------------------------------------------- the ops on the board's copy

function imageFree(page, imageId, scaleId) {
  const image = page && page.images ? page.images[imageId] : null;
  if (!image) return false;
  return !Object.values(scalesOf(page)).some((s) => s.image_id === imageId && s.scale_id !== scaleId);
}

function derivedPxPerM(refPoints, refLength) {
  if (!refPoints || refLength == null) return null;
  const px = M.pageLength(refPoints[0], refPoints[1]);
  return px > 0 ? px / refLength : null;
}

/** The px_per_m an add_scale / set_scale carries (given, or derived from its reference line). */
export function opPxPerM(op) {
  if (op.px_per_m != null) return op.px_per_m;
  return derivedPxPerM(op.ref_points, op.ref_length);
}

function addScale(page, op, b) {
  if (b.pageObjectOf(page, op.scale_id)) return;
  const pxPerM = opPxPerM(op);
  if (pxPerM == null || !M.pxPerMOk(pxPerM)) return; // the host refuses it
  let frame = { ox: 0, oy: 0, kx: 1, ky: 1 };
  let refWidth = null;
  let refHeight = null;
  let at;
  if (op.image_id != null) {
    if (!imageFree(page, op.image_id, op.scale_id)) return; // the host refuses it
    const image = page.images[op.image_id];
    frame = { ox: image.x, oy: image.y, kx: 1, ky: 1 };
    refWidth = image.width;
    refHeight = image.height;
    at = [image.x, image.y + image.height + 8];
  } else if (op.ref_points) {
    const [[x1, y1], [x2, y2]] = op.ref_points;
    at = [Math.min(x1, x2), Math.max(y1, y2) + 8];
  } else {
    at = [40, 40];
  }
  if (op.x != null) at[0] = op.x;
  if (op.y != null) at[1] = op.y;
  const [x, y] = toFrame(frame, at);
  const scale = {
    scale_id: op.scale_id,
    px_per_m: pxPerM,
    image_id: op.image_id == null ? null : op.image_id,
    ref_width: refWidth,
    ref_height: refHeight,
    x,
    y,
    ref_points: op.ref_points ? op.ref_points.map((p) => toFrame(frame, p)) : null,
    ref_length: op.ref_length == null ? null : op.ref_length,
    units: op.units || "m",
    precision: op.precision == null ? M.DEFAULT_PRECISION : op.precision,
    bar: op.bar !== false,
    author: op.author || "",
    layer: op.layer || "scales",
    locked: false,
  };
  noteHome(scale, page);
  b.pushZ(page, op.scale_id, "scale", scale);
}

function setScale(page, op) {
  const scale = scalesOf(page)[op.scale_id];
  if (!scale || scale.locked || !scaleApplicable(op, page)) return;
  const before = frameOf(scale, page);
  let barAt = toPage(before, [scale.x, scale.y]);
  let refsAt = pageRefPoints(scale, page);
  let rebased = false;
  const pxPerM = opPxPerM(op);
  if (op.image_id !== undefined && (op.image_id || null) !== (scale.image_id || null)) {
    const kept = keptPxPerM(scale, page);
    if (op.image_id == null) {
      scale.image_id = null;
      scale.ref_width = null;
      scale.ref_height = null;
    } else {
      const image = page.images[op.image_id];
      scale.image_id = op.image_id;
      scale.ref_width = image.width;
      scale.ref_height = image.height;
    }
    scale.px_per_m = kept;
    rebased = true;
  }
  if (pxPerM != null) {
    scale.px_per_m = pxPerM;
    const image = boundImage(scale, page);
    // ref_width / ref_height: the size px_per_m holds at (an undo's exact state); else now.
    const exact = op.ref_width != null && op.ref_height != null;
    const w = image && exact ? op.ref_width : image && image.width;
    const h = image && exact ? op.ref_height : image && image.height;
    if (image && (scale.ref_width !== w || scale.ref_height !== h)) {
      scale.ref_width = w;
      scale.ref_height = h;
      rebased = true;
    }
  }
  const after = frameOf(scale, page);
  if (rebased || op.x != null || op.y != null) {
    barAt = [op.x == null ? barAt[0] : op.x, op.y == null ? barAt[1] : op.y];
    [scale.x, scale.y] = toFrame(after, barAt);
  }
  if (op.ref_points !== undefined) refsAt = op.ref_points;
  if (rebased || op.ref_points !== undefined) {
    scale.ref_points = refsAt ? refsAt.map((p) => toFrame(after, p)) : null;
  }
  if (op.ref_length !== undefined) scale.ref_length = op.ref_length;
  if (op.units != null) scale.units = op.units;
  if (op.precision != null) scale.precision = op.precision;
  if (op.bar != null) scale.bar = !!op.bar;
}

function scaleApplicable(op, page) {
  const scale = scalesOf(page)[op.scale_id];
  if (!scale || scale.locked) return null;
  if (op.image_id != null && !imageFree(page, op.image_id, op.scale_id)) return null;
  const pxPerM = opPxPerM(op);
  if (pxPerM != null && !M.pxPerMOk(pxPerM)) return null;
  if (op.ref_width != null || op.ref_height != null) {
    // As the host: both, with px_per_m, on a scale bound to an image after the op.
    const target = op.image_id !== undefined ? op.image_id : scale.image_id;
    if (op.ref_width == null || op.ref_height == null || op.px_per_m == null) return null;
    if (target == null || !(page.images && page.images[target])) return null;
  }
  return op;
}

// ---------------------------------------------------------------- undo

/**
 * The add_scale that re-creates `scale`, free, at the value and positions it
 * has now on `page`; bindOps binds it to its image again once that exists.
 */
function addOpFor(scale, pageId, page) {
  const op = {
    op: "add_scale",
    scale_id: scale.scale_id,
    px_per_m: keptPxPerM(scale, page),
    image_id: null,
    units: scale.units || "m",
    precision: scale.precision == null ? M.DEFAULT_PRECISION : scale.precision,
    bar: scale.bar !== false,
    author: scale.author || "",
    layer: scale.layer || "scales",
    page_id: pageId,
  };
  const [x, y] = barOrigin(scale, page);
  op.x = x;
  op.y = y;
  const refs = pageRefPoints(scale, page);
  if (refs) op.ref_points = refs;
  if (scale.ref_length != null) op.ref_length = scale.ref_length;
  return op;
}

/**
 * Ops that bind `scale` to its image again (undo of an erase, or of a re-create),
 * at the exact value it has now: px_per_m at ref_width x ref_height, so a scale
 * on a plan stretched along one axis comes back stretched (not at the mean).
 */
export function bindOps(scale, pageId, recreated) {
  if (scale.image_id == null) return [];
  const op = { op: "set_scale", scale_id: scale.scale_id, image_id: scale.image_id, page_id: pageId };
  if (scale.ref_width && scale.ref_height && M.pxPerMOk(scale.px_per_m)) {
    op.px_per_m = scale.px_per_m;
    op.ref_width = scale.ref_width;
    op.ref_height = scale.ref_height;
  }
  if (scale.locked && !recreated) {
    const ids = [scale.scale_id];
    return [
      { op: "set_lock", ids, locked: false, page_id: pageId },
      op,
      { op: "set_lock", ids, locked: true, page_id: pageId },
    ];
  }
  return [op];
}

/** The set_scale that puts back what `op` changes, read from the page before it applies. */
function invertSet(op, page, pageId) {
  const scale = scalesOf(page)[op.scale_id];
  if (!scale || scale.locked) return [];
  const back = { op: "set_scale", scale_id: op.scale_id, page_id: pageId };
  const image = boundImage(scale, page);
  if (op.image_id !== undefined) back.image_id = scale.image_id == null ? null : scale.image_id;
  if (opPxPerM(op) != null || op.image_id !== undefined) {
    if (image && scale.ref_width && scale.ref_height) {
      // Bound: px_per_m at its reference size, exactly (a stretched plan's scale too).
      back.px_per_m = scale.px_per_m;
      back.ref_width = scale.ref_width;
      back.ref_height = scale.ref_height;
    } else {
      back.px_per_m = keptPxPerM(scale, page);
    }
  }
  if (op.x != null || op.y != null) {
    const [x, y] = barOrigin(scale, page);
    back.x = x;
    back.y = y;
  }
  if (op.ref_points !== undefined) back.ref_points = pageRefPoints(scale, page);
  if (op.ref_length !== undefined) back.ref_length = scale.ref_length == null ? null : scale.ref_length;
  for (const key of ["units", "precision", "bar"]) if (op[key] != null) back[key] = scale[key];
  return [back];
}

// ---------------------------------------------------------------- move

function translate(scale, dx, dy, page = pageOfScale(scale)) {
  const f = frameOf(scale, page);
  scale.x = M.clampCoord(scale.x + dx / f.kx);
  scale.y = M.clampCoord(scale.y + dy / f.ky);
}

export default {
  name: "scale",
  collection: "scales",
  idKey: "scale_id",
  ink: false,
  box: false,

  draw: (ctx, scale, b) => drawScale(ctx, scale, b),
  bounds: (scale) => scaleBounds(scale),
  pickBounds: (scale) => scaleBounds(scale),
  hit(scale, x, y, radius) {
    const box = scaleBounds(scale);
    const r = radius || 0;
    return x >= box.minX - r && x <= box.maxX + r && y >= box.minY - r && y <= box.maxY + r;
  },

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  styleOps() {
    return [];
  },

  /** A selection drag moves the bar and commits one generic `move`. */
  move: {
    capture(scale) {
      return scale && !scale.locked ? { x: scale.x, y: scale.y } : null;
    },
    apply(scale, snap, dx, dy) {
      if (!scale || scale.locked) return;
      scale.x = snap.x;
      scale.y = snap.y;
      translate(scale, dx, dy);
    },
    commit(entries, objs, pageId, dx, dy) {
      const ids = [];
      for (const [id, snap] of entries) {
        const scale = objs[id];
        if (!scale || scale.locked) continue;
        scale.x = snap.x; // a relative op: put the board's copy back first
        scale.y = snap.y;
        ids.push(id);
      }
      return ids.length && (dx || dy) ? [{ op: "move", ids, dx, dy, page_id: pageId }] : [];
    },
    before: (snap) => ({ ...snap }),
  },

  translate: (scale, dx, dy) => translate(scale, dx, dy),

  binds: (scale) => (scale.image_id == null ? [] : [scale.image_id]),
  bindOps,
  pin(scale, page) {
    if (scale.image_id == null) return null;
    const held = (p) => [M.clampCoord(p[0]), M.clampCoord(p[1])]; // what a free scale stores
    const refs = pageRefPoints(scale, page);
    return {
      px_per_m: keptPxPerM(scale, page),
      bar: held(barOrigin(scale, page)),
      ref_points: refs ? refs.map(held) : null,
    };
  },
  release(scale, pinned, page) {
    if (scale.image_id == null || !pinned || boundImage(scale, page)) return;
    scale.px_per_m = pinned.px_per_m;
    [scale.x, scale.y] = pinned.bar;
    scale.ref_points = pinned.ref_points;
    scale.image_id = null;
    scale.ref_width = null;
    scale.ref_height = null;
  },

  ops: {
    add_scale(page, op, b) {
      addScale(page, op, b);
    },
    set_scale(page, op) {
      setScale(page, op);
    },
  },

  undo: {
    snapshot: (scale, pageId, page) => [addOpFor(scale, pageId, page || pageOfScale(scale))],
    invert: {
      add_scale: (op, page, pageId) => [{ op: "erase", ids: [op.scale_id], page_id: pageId }],
      set_scale: invertSet,
    },
    applicable: {
      add_scale(op, page) {
        if (Object.prototype.hasOwnProperty.call(scalesOf(page), op.scale_id)) return null;
        if (op.image_id != null && !imageFree(page, op.image_id, op.scale_id)) return null;
        return op;
      },
      set_scale: scaleApplicable,
    },
  },
};

