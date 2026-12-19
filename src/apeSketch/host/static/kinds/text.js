/**
 * The "text" kind on the board: a box of rich blocks, wrapped by textwrap.js
 * (the rule textlayout.py mirrors). The editor (HTML <-> blocks) and the text
 * dock stay in board.js; this module draws, hit-tests, mirrors the ops and
 * builds their undo.
 */

import {
  DEFAULT_TEXT_FONT,
  drawLineRuns,
  ensureTextBlocks,
  prepareTextContext,
  textFontCss,
  wrapBlockRuns,
} from "../textwrap.js";
import { answersChanged, linkAnswer, namedAnswer } from "./answers.js";
import { boxBounds, boxMove, pointInBox } from "./box.js";
import { erasable } from "./structure.js";

/** Blocks as plain text (textlayout's flatten_blocks): inline math as `$source$`. */
export function flattenBlocksPlain(blocks) {
  return (blocks || [])
    .map((b) => (b.runs || []).map((r) => (r.math ? "$" + (r.text || "") + "$" : r.text || "")).join(""))
    .join("\n");
}

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

function textsOf(page) {
  return (page && page.texts) || {};
}

function transformOp(id, text, pageId) {
  return {
    op: "transform_text",
    text_id: id,
    x: text.x,
    y: text.y,
    width: text.width,
    height: text.height,
    page_id: pageId,
  };
}

function textSnapshot(text, pageId) {
  const ops = [
    {
      op: "add_text",
      text_id: text.text_id,
      page_id: pageId,
      content: text.content || "",
      blocks: clone(text.blocks),
      x: text.x,
      y: text.y,
      width: text.width,
      height: text.height,
      font_size: text.font_size,
      color: text.color,
      bold: !!text.bold,
      italic: !!text.italic,
      author: text.author || "",
      layer: text.layer || "text",
      // Restored as it was: "" keeps a box that answered nothing from being linked (spec 14).
      answer_of: text.answer_of || "",
    },
  ];
  if (text.locked) {
    ops.push({ op: "set_text_lock", text_id: text.text_id, locked: true, page_id: pageId });
  }
  return ops;
}

/** Draw one text box (the paint textlayout.draw_lines mirrors). */
function drawText(ctx, text, b) {
  if (!text || text.text_id === b.editingTextId || !b.textFontsReady) return;
  ctx.save();
  prepareTextContext(ctx);
  ctx.beginPath();
  ctx.rect(text.x, text.y, text.width, text.height);
  ctx.clip();

  const blocks = ensureTextBlocks(text);
  let y = text.y + 4;
  const olCounters = {};
  for (const block of blocks) {
    const indentPx = 18 * (block.indent || 0);
    let marker = "";
    if (block.kind === "ul") marker = "•";
    else if (block.kind === "ol") {
      olCounters[block.indent || 0] = (olCounters[block.indent || 0] || 0) + 1;
      for (const k of Object.keys(olCounters)) {
        if (Number(k) > (block.indent || 0)) delete olCounters[k];
      }
      marker = `${olCounters[block.indent || 0]}.`;
    }
    const markerW = marker ? 18 : 0;
    const maxW = Math.max(8, text.width - 8 - indentPx - markerW);
    const lines = wrapBlockRuns(ctx, block, text, maxW);
    for (const line of lines) {
      if (y > text.y + text.height) break;
      let x = text.x + 4 + indentPx;
      if (marker) {
        const fs = text.font_size || DEFAULT_TEXT_FONT;
        ctx.font = textFontCss(fs * 0.9, false, false);
        ctx.fillStyle = text.color || "#111111";
        ctx.textBaseline = "top";
        ctx.fillText(marker, x, y + (line.rise || 0));
        x += markerW;
        marker = ""; // only first line of block
      }
      drawLineRuns(ctx, line.runs, x, y, line.rise, b.mathImage);
      y += line.height;
    }
    y += 2;
  }
  ctx.restore();
}

export default {
  name: "text",
  collection: "texts",
  idKey: "text_id",
  legacyOrderKey: "text_order",
  v0Rank: 1,
  ink: false,
  box: true,

  draw: drawText,

  bounds: boxBounds,
  pickBounds: boxBounds,

  hit(text, x, y) {
    return pointInBox(text, x, y);
  },

  eraseOp(id, pageId) {
    return { op: "erase_text", text_id: id, page_id: pageId };
  },

  transformOp,

  lockOp(id, locked, pageId) {
    return { op: "set_text_lock", text_id: id, locked, page_id: pageId };
  },

  /** A selection recolour reaches every unlocked text box. */
  styleOps(ids, partial, objs, pageId) {
    const ops = [];
    if (partial.color == null) return ops;
    for (const id of ids) {
      const text = objs[id];
      if (!text || text.locked) continue;
      ops.push({ op: "set_text_style", text_id: id, color: partial.color, page_id: pageId });
    }
    return ops;
  },

  move: boxMove(transformOp),

  ops: {
    add_text(page, op, b) {
      if (b.pageObjectOf(page, op.text_id)) return;
      // Plain content splits into one paragraph per line, as Document does.
      const blocks =
        Array.isArray(op.blocks) && op.blocks.length
          ? op.blocks
          : ensureTextBlocks({ content: op.content || "" });
      const text = {
        text_id: op.text_id,
        content: op.content || flattenBlocksPlain(blocks),
        x: op.x,
        y: op.y,
        width: op.width,
        height: op.height,
        font_size: op.font_size || DEFAULT_TEXT_FONT,
        color: op.color || "#111111",
        bold: !!op.bold,
        italic: !!op.italic,
        author: op.author || "",
        layer: op.layer || "text",
        locked: false,
        blocks,
      };
      if (!b.pushZ(page, op.text_id, "text", text)) return;
      // No answer_of: the zone rule links a person's box (answers.js); "" or null: none.
      if (op.answer_of === undefined) linkAnswer(page, "text", text);
      else if (namedAnswer(page, op.answer_of)) {
        text.answer_of = op.answer_of;
        answersChanged();
      }
    },
    set_text_content(page, op) {
      const text = page.texts && page.texts[op.text_id];
      if (text && !text.locked) {
        text.content = op.content || "";
        if (Array.isArray(op.blocks) && op.blocks.length) text.blocks = op.blocks;
        else text.blocks = ensureTextBlocks({ content: text.content });
        // A typed answer counts once it holds text (answers.js countsAsAnswer).
        if (text.answer_of != null) answersChanged();
      }
    },
    set_text_style(page, op, b) {
      const text = page.texts && page.texts[op.text_id];
      if (text && !text.locked) {
        if (op.font_size != null) text.font_size = op.font_size;
        if (op.color != null) text.color = op.color;
        if (op.bold != null) text.bold = !!op.bold;
        if (op.italic != null) text.italic = !!op.italic;
        b.textStyleChanged(op.text_id, text);
      }
    },
    transform_text(page, op) {
      const text = page.texts && page.texts[op.text_id];
      if (text && !text.locked) {
        text.x = op.x;
        text.y = op.y;
        text.width = op.width;
        text.height = op.height;
        if (op.font_size) text.font_size = op.font_size;
      }
    },
    erase_text(page, op, b) {
      // A locked text, or one a locked frame holds, refuses the erase (as the host).
      if (!textsOf(page)[op.text_id] || !erasable(page, op.text_id)) return;
      delete page.texts[op.text_id];
      b.dropZ(page, op.text_id);
      b.objectErased("text", op.text_id);
    },
    set_text_lock(page, op) {
      const text = page.texts && page.texts[op.text_id];
      if (text) text.locked = !!op.locked;
    },
  },

  undo: {
    snapshot: textSnapshot,
    invert: {
      add_text: (op, page, pageId) => [{ op: "erase_text", text_id: op.text_id, page_id: pageId }],
      erase_text(op, page, pageId) {
        const t = textsOf(page)[op.text_id];
        return t ? textSnapshot(t, pageId) : [];
      },
      set_text_content(op, page, pageId) {
        const t = textsOf(page)[op.text_id];
        if (!t || t.locked) return [];
        return [{
          op: "set_text_content",
          text_id: op.text_id,
          page_id: pageId,
          content: t.content || "",
          blocks: clone(t.blocks),
        }];
      },
      set_text_style(op, page, pageId) {
        const t = textsOf(page)[op.text_id];
        if (!t || t.locked) return [];
        const back = { op: "set_text_style", text_id: op.text_id, page_id: pageId };
        if (op.font_size != null) back.font_size = t.font_size;
        if (op.color != null) back.color = t.color;
        if (op.bold != null) back.bold = !!t.bold;
        if (op.italic != null) back.italic = !!t.italic;
        return [back];
      },
      transform_text(op, page, pageId) {
        const t = textsOf(page)[op.text_id];
        if (!t || t.locked) return [];
        const back = {
          op: "transform_text",
          text_id: op.text_id,
          page_id: pageId,
          x: t.x,
          y: t.y,
          width: t.width,
          height: t.height,
        };
        if (op.font_size) back.font_size = t.font_size;
        return [back];
      },
      set_text_lock(op, page, pageId) {
        const t = textsOf(page)[op.text_id];
        return t ? [{ op: "set_text_lock", text_id: op.text_id, locked: !!t.locked, page_id: pageId }] : [];
      },
    },
    applicable: {
      add_text: (op, page) => (textsOf(page)[op.text_id] ? null : op),
      erase_text: (op, page) => (textsOf(page)[op.text_id] && erasable(page, op.text_id) ? op : null),
      set_text_lock: (op, page) => (textsOf(page)[op.text_id] ? op : null),
      set_text_content: editable,
      set_text_style: editable,
      transform_text: editable,
    },
  },
};

function editable(op, page) {
  const t = textsOf(page)[op.text_id];
  return t && !t.locked ? op : null;
}
