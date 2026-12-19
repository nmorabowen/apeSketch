/**
 * The "equation" kind on the board: a display equation, Typst math rendered by
 * the host (spec item 11, kinds/equation.py).
 *
 * The board never renders math itself. It asks the host for the render of
 * (source, font size, colour) through the math table in textwrap.js (filled
 * from POST /api/math/render) and draws the SVG asset from an <img>, stretched
 * to the box, as pictures are drawn. A source the host cannot render (no
 * [math] extra, a source Typst refuses), or one whose render has not arrived
 * yet, is drawn as its source text from the box's top left, as export draws it.
 *
 * The box: add_equation and set_equation_source arrive with width/height filled
 * in by the host when it renders them; a set_equation_source that changes the
 * source or size without a box (an agent's) takes the render's size once the
 * board has it (`pendingNatural`).
 */

import { lookupMath, prepareTextContext, textFontCss } from "../textwrap.js";
import { boxBounds, boxMove, pointInBox } from "./box.js";

const DEFAULT_FONT = 28;
const DEFAULT_COLOR = "#111111";

function equationsOf(page) {
  return (page && page.equations) || {};
}

/** The render's metrics for this equation (display style), or null. */
export function equationMath(eq) {
  return lookupMath(eq.source, eq.font_size || DEFAULT_FONT, eq.color || DEFAULT_COLOR, true);
}

function transformOp(id, eq, pageId) {
  return {
    op: "set_equation_source",
    equation_id: id,
    x: eq.x,
    y: eq.y,
    width: eq.width,
    height: eq.height,
    page_id: pageId,
  };
}

function addOpFor(eq, pageId) {
  return {
    op: "add_equation",
    equation_id: eq.equation_id,
    source: eq.source,
    x: eq.x,
    y: eq.y,
    font_size: eq.font_size,
    color: eq.color,
    width: eq.width,
    height: eq.height,
    author: eq.author || "",
    layer: eq.layer || "equations",
    page_id: pageId,
  };
}

function equationSnapshot(eq, pageId) {
  const ops = [addOpFor(eq, pageId)];
  if (eq.locked) ops.push({ op: "set_lock", ids: [eq.equation_id], locked: true, page_id: pageId });
  return ops;
}

/** The box a source takes before its render is known: its text, one line. */
function sourceBox(eq) {
  const fs = eq.font_size || DEFAULT_FONT;
  return { width: Math.max(8, 0.55 * fs * String(eq.source || "").length), height: fs * 1.25 };
}

function draw(ctx, eq, b) {
  if (!eq) return;
  const info = equationMath(eq);
  if (info && eq.pendingNatural) {
    // An agent changed the source or size without a box: the render's size, as the host.
    eq.width = info.width;
    eq.height = info.height;
    eq.pendingNatural = false;
  }
  const img = info ? b.mathImage(info.asset_id) : null;
  if (img) {
    ctx.drawImage(img, eq.x, eq.y, eq.width, eq.height);
    return;
  }
  if (!b.textFontsReady) return;
  ctx.save();
  prepareTextContext(ctx);
  ctx.font = textFontCss(eq.font_size || DEFAULT_FONT, false, false);
  ctx.fillStyle = eq.color || DEFAULT_COLOR;
  ctx.textBaseline = "top";
  ctx.fillText(eq.source || "", eq.x, eq.y);
  ctx.restore();
}

export default {
  name: "equation",
  collection: "equations",
  idKey: "equation_id",
  ink: false,
  box: true,

  draw,

  /** A snapshot brought it in: ask for its render now. */
  onLoad(eq) {
    if (eq) equationMath(eq);
  },

  bounds: boxBounds,
  pickBounds: boxBounds,

  hit(eq, x, y) {
    return pointInBox(eq, x, y);
  },

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  transformOp,

  lockOp(id, locked, pageId) {
    return { op: "set_lock", ids: [id], locked, page_id: pageId };
  },

  /** A selection recolour reaches every unlocked equation (the host renders the colour). */
  styleOps(ids, partial, objs, pageId) {
    if (!partial || typeof partial.color !== "string") return [];
    const ops = [];
    for (const id of ids) {
      const eq = objs[id];
      if (!eq || eq.locked || eq.color === partial.color) continue;
      ops.push({ op: "set_equation_source", equation_id: id, color: partial.color, page_id: pageId });
    }
    return ops;
  },

  move: boxMove(transformOp),

  ops: {
    add_equation(page, op, b) {
      const eq = {
        equation_id: op.equation_id,
        source: op.source,
        x: op.x || 0,
        y: op.y || 0,
        font_size: op.font_size || DEFAULT_FONT,
        color: op.color || DEFAULT_COLOR,
        author: op.author || "",
        layer: op.layer || "equations",
        locked: false,
      };
      if (op.width != null && op.height != null) {
        eq.width = op.width;
        eq.height = op.height;
      } else {
        Object.assign(eq, sourceBox(eq));
        eq.pendingNatural = true;
      }
      b.pushZ(page, op.equation_id, "equation", eq);
      equationMath(eq);
    },
    set_equation_source(page, op) {
      const eq = equationsOf(page)[op.equation_id];
      if (!eq || eq.locked) return;
      if (op.source != null) eq.source = op.source;
      if (op.font_size != null) eq.font_size = op.font_size;
      if (op.color != null) eq.color = op.color;
      if (op.x != null) eq.x = op.x;
      if (op.y != null) eq.y = op.y;
      if (op.width != null && op.height != null) {
        eq.width = op.width;
        eq.height = op.height;
        eq.pendingNatural = false;
      } else if (op.source != null || op.font_size != null) {
        const info = equationMath(eq);
        if (info) {
          eq.width = info.width;
          eq.height = info.height;
          eq.pendingNatural = false;
        } else {
          eq.pendingNatural = true;
        }
      }
    },
  },

  undo: {
    snapshot: equationSnapshot,
    invert: {
      add_equation: (op, page, pageId) => [{ op: "erase", ids: [op.equation_id], page_id: pageId }],
      set_equation_source(op, page, pageId) {
        const eq = equationsOf(page)[op.equation_id];
        if (!eq || eq.locked) return [];
        return [{
          op: "set_equation_source",
          equation_id: op.equation_id,
          source: eq.source,
          font_size: eq.font_size,
          color: eq.color,
          x: eq.x,
          y: eq.y,
          width: eq.width,
          height: eq.height,
          page_id: pageId,
        }];
      },
    },
    applicable: {
      add_equation: (op, page) => (equationsOf(page)[op.equation_id] ? null : op),
      set_equation_source(op, page) {
        const eq = equationsOf(page)[op.equation_id];
        return eq && !eq.locked ? op : null;
      },
    },
  },
};
