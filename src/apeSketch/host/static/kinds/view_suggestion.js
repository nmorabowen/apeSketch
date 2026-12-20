/**
 * The "view_suggestion" kind on the board (spec item 19, kinds/viewsuggestion.py):
 * "look here", a region of the page offered to the person, drawn as a small chip
 * at the region's top left and a faint dashed outline of the region.
 *
 * Nothing here moves the camera. The camera is the client's own (ADR 0006): no op
 * carries one, and the board animates its view only when the person clicks the
 * chip or an entry of the suggestion list (viewsuggestions.js). A dismissed
 * suggestion is hidden for everyone (it stays in the Document); it is not drawn
 * and cannot be hit.
 *
 * Not drawing: it never enters an export, and it is not draggable (a suggestion
 * is repositioned by erasing and suggesting again).
 */

const CHIP_FONT_PX = 12;
const CHIP_MAX_PX = 220;
const FALLBACK_CHIP = 24;

function suggestionsOf(page) {
  return (page && page.view_suggestions) || {};
}

/** The chip's label: the reason, or a plain default. */
export function chipText(obj) {
  const text = String(obj.label || "").trim();
  return text || "Look here";
}

/** The chip's box in page units as last drawn (it keeps one screen size), or a small default. */
export function chipBox(obj) {
  const c = obj._chip;
  return c ? { x: obj.x, y: obj.y, width: c.width, height: c.height }
    : { x: obj.x, y: obj.y, width: FALLBACK_CHIP, height: FALLBACK_CHIP };
}

export function chipHit(obj, x, y) {
  if (!obj || obj.dismissed) return false;
  const c = chipBox(obj);
  return x >= c.x && x <= c.x + c.width && y >= c.y && y <= c.y + c.height;
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function draw(ctx, obj, b) {
  if (!obj || obj.dismissed) return;
  const s = 1 / Math.max(b.viewScale || 1, 1e-6);
  ctx.save();
  // The region, faint: where the suggestion points.
  ctx.globalAlpha = 0.35;
  ctx.strokeStyle = "#c64a1a";
  ctx.lineWidth = 1 * s;
  ctx.setLineDash([6 * s, 5 * s]);
  ctx.strokeRect(obj.x, obj.y, obj.width, obj.height);
  ctx.setLineDash([]);
  // The chip, at the region's top left, one screen size at any zoom.
  const fontPx = CHIP_FONT_PX * s;
  const pad = 6 * s;
  ctx.font = `${fontPx}px "Segoe UI", system-ui, sans-serif`;
  ctx.textBaseline = "middle";
  const arrow = "\u2192 ";
  let text = arrow + chipText(obj);
  const maxW = CHIP_MAX_PX * s - 2 * pad;
  if (ctx.measureText(text).width > maxW) {
    while (text.length > 4 && ctx.measureText(text + "\u2026").width > maxW) text = text.slice(0, -1);
    text += "\u2026";
  }
  const w = ctx.measureText(text).width + 2 * pad;
  const h = fontPx + 2 * pad * 0.7;
  obj._chip = { width: w, height: h };
  ctx.globalAlpha = 0.88;
  roundRect(ctx, obj.x, obj.y, w, h, h / 2);
  ctx.fillStyle = "#fbe9df";
  ctx.fill();
  ctx.strokeStyle = "#c64a1a";
  ctx.lineWidth = 1 * s;
  ctx.stroke();
  ctx.globalAlpha = 1;
  ctx.fillStyle = "#7a2d0e";
  ctx.fillText(text, obj.x + pad, obj.y + h / 2);
  ctx.restore();
}

function addOpFor(obj, pageId) {
  return {
    op: "add_view_suggestion",
    suggestion_id: obj.suggestion_id,
    x: obj.x,
    y: obj.y,
    width: obj.width,
    height: obj.height,
    label: obj.label || "",
    created: obj.created || 0,
    author: obj.author || "",
    layer: obj.layer || "suggestions",
    page_id: pageId,
  };
}

function snapshot(obj, pageId) {
  const ops = [addOpFor(obj, pageId)];
  if (obj.dismissed) {
    ops.push({ op: "dismiss_view_suggestion", suggestion_id: obj.suggestion_id, dismissed: true, page_id: pageId });
  }
  if (obj.locked) ops.push({ op: "set_lock", ids: [obj.suggestion_id], locked: true, page_id: pageId });
  return ops;
}

export default {
  name: "view_suggestion",
  collection: "view_suggestions",
  idKey: "suggestion_id",
  ink: false,

  draw,

  bounds(obj) {
    return { minX: obj.x, minY: obj.y, maxX: obj.x + obj.width, maxY: obj.y + obj.height };
  },
  pickBounds(obj) {
    const c = chipBox(obj);
    return { minX: c.x, minY: c.y, maxX: c.x + c.width, maxY: c.y + c.height };
  },

  hit(obj, x, y) {
    return chipHit(obj, x, y);
  },

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  styleOps() {
    return [];
  },

  /** Not draggable: nothing to capture, so a selection drag skips it. */
  move: {
    capture: () => null,
    apply() {},
    commit: () => [],
    before: (snap) => snap,
  },

  ops: {
    add_view_suggestion(page, op, b) {
      b.pushZ(page, op.suggestion_id, "view_suggestion", {
        suggestion_id: op.suggestion_id,
        x: op.x,
        y: op.y,
        width: op.width,
        height: op.height,
        label: op.label || "",
        author: op.author || "",
        created: op.created || 0,
        dismissed: false,
        layer: op.layer || "suggestions",
        locked: false,
      });
    },
    dismiss_view_suggestion(page, op) {
      const obj = suggestionsOf(page)[op.suggestion_id];
      if (!obj || obj.locked) return;
      obj.dismissed = op.dismissed !== false;
    },
  },

  undo: {
    snapshot,
    invert: {
      add_view_suggestion: (op, page, pageId) => [
        { op: "erase", ids: [op.suggestion_id], page_id: pageId },
      ],
      dismiss_view_suggestion(op, page, pageId) {
        const obj = suggestionsOf(page)[op.suggestion_id];
        if (!obj || obj.locked) return [];
        return [{
          op: "dismiss_view_suggestion",
          suggestion_id: op.suggestion_id,
          dismissed: !!obj.dismissed,
          page_id: pageId,
        }];
      },
    },
    applicable: {
      add_view_suggestion: (op, page) => (suggestionsOf(page)[op.suggestion_id] ? null : op),
      dismiss_view_suggestion(op, page) {
        const obj = suggestionsOf(page)[op.suggestion_id];
        return obj && !obj.locked ? op : null;
      },
    },
  },
};
