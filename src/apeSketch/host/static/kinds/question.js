/**
 * The "question" kind on the board (spec item 14): a card with the prompt in a
 * band on top and the answer zone below it, where the person writes or types.
 * Mirrors src/apeSketch/kinds/question.py and ops/question.py; the linking
 * rule (which stroke or text box answers which question) is in answers.js.
 *
 * The card is a box kind: moved by the generic `move` op, resized by
 * set_question (its band keeps its height; the zone takes the rest), locked by
 * set_lock, erased by erase. Its hit area is the band and the card's border,
 * so a tap inside the zone writes there instead of picking the card.
 *
 * set_answer_of and set_recognised_text change strokes and text boxes; they
 * live here because they are question ops (one board handler per op).
 */

import { prepareTextContext, textFontCss } from "../textwrap.js";
import { answerEpoch, answerIds, answersChanged, questionsOf, zoneOf } from "./answers.js";
import { boxBounds, boxMove } from "./box.js";
import textKind from "./text.js";

const PAD = 6;
const DEFAULT_WIDTH = 480;
const DEFAULT_ZONE_HEIGHT = 200;
const DEFAULT_PROMPT = 48;
const DEFAULT_FONT = 22;
const DEFAULT_COLOR = "#111111";
const MIN_WIDTH = 40;
const MIN_PROMPT = 16;
const MIN_ZONE = 20;
const OPEN_COLOR = "#2b5c8a";
const ANSWERED_COLOR = "#2f7d4f";
const BAND_ALPHA = 0.1;
const LABEL_SIZE = 13;
const HINT = "Write or type your answer here";

const QUESTION_FIELDS = ["content", "blocks", "x", "y", "width", "height", "prompt_height",
  "font_size", "color", "status"];

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

function accent(q) {
  return q.status === "answered" ? ANSWERED_COLOR : OPEN_COLOR;
}

/** The host's geometry rule (check_geometry): false when it would refuse. */
export function geometryOk(width, height, band, fontSize) {
  return width >= MIN_WIDTH && band >= MIN_PROMPT && height - band >= MIN_ZONE && fontSize > 0;
}

/** The prompt as the text box it is drawn as (question.py prompt_text). */
function promptText(q) {
  return {
    text_id: `question:${q.question_id}`,
    content: q.content || "",
    blocks: q.blocks,
    x: q.x + PAD,
    y: q.y + PAD,
    width: Math.max(1, q.width - 2 * PAD),
    height: Math.max(1, (q.prompt_height || 0) - 2 * PAD),
    font_size: q.font_size || DEFAULT_FONT,
    color: q.color || DEFAULT_COLOR,
    bold: false,
    italic: false,
  };
}

// The number of answers each card shows, kept until an answer link or the
// z_order changes (not counted again on every redraw).
const countCache = new WeakMap();

function answerCount(page, q, b) {
  const version = b && typeof b.zVersion === "number" ? b.zVersion : null;
  const key = `${version}:${answerEpoch()}`;
  let byPage = countCache.get(page);
  if (!byPage) {
    byPage = new Map();
    countCache.set(page, byPage);
  }
  const hit = byPage.get(q.question_id);
  if (version != null && hit && hit.key === key) return hit.count;
  const count = answerIds(page, q.question_id).length;
  byPage.set(q.question_id, { key, count });
  return count;
}

/** The zone's label (question.py card_label). */
export function cardLabel(q, count) {
  if (q.status === "answered") return count ? `Answered (${count})` : "Answered";
  if (count) return count === 1 ? "1 answer" : `${count} answers`;
  return HINT;
}

function draw(ctx, q, b) {
  if (!q) return;
  const color = accent(q);
  const band = q.prompt_height || 0;
  ctx.save();
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(q.x, q.y, q.width, q.height);
  ctx.globalAlpha = BAND_ALPHA;
  ctx.fillStyle = color;
  ctx.fillRect(q.x, q.y, q.width, band);
  ctx.globalAlpha = 1;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.strokeRect(q.x, q.y, q.width, q.height);
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(q.x, q.y + band);
  ctx.lineTo(q.x + q.width, q.y + band);
  ctx.stroke();
  const zone = zoneOf(q);
  if (zone.width > 4 * PAD && zone.height > 4 * PAD) {
    const ox = zone.x + PAD;
    const oy = zone.y + PAD;
    ctx.globalAlpha = 0.55;
    ctx.lineWidth = 1;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(ox, oy, zone.width - 2 * PAD, zone.height - 2 * PAD);
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    const page = b && typeof b.currentPage === "function" ? b.currentPage() : null;
    if (b && b.textFontsReady && page) {
      prepareTextContext(ctx);
      ctx.font = textFontCss(LABEL_SIZE, false, true);
      ctx.fillStyle = color;
      ctx.textBaseline = "alphabetic";
      ctx.fillText(cardLabel(q, answerCount(page, q, b)), ox + PAD, oy + PAD + LABEL_SIZE * 0.9);
    }
  }
  ctx.restore();
  textKind.draw(ctx, promptText(q), b);
}

function transformOp(id, q, pageId) {
  // The band keeps its height; the card cannot shrink past the smallest zone.
  return {
    op: "set_question",
    question_id: id,
    x: q.x,
    y: q.y,
    width: Math.max(MIN_WIDTH, q.width),
    height: Math.max((q.prompt_height || 0) + MIN_ZONE, q.height),
    page_id: pageId,
  };
}

function addOpFor(q, pageId) {
  return {
    op: "add_question",
    question_id: q.question_id,
    content: q.content || "",
    blocks: clone(q.blocks),
    x: q.x,
    y: q.y,
    width: q.width,
    height: q.height,
    prompt_height: q.prompt_height,
    font_size: q.font_size || DEFAULT_FONT,
    color: q.color || DEFAULT_COLOR,
    status: q.status || "open",
    author: q.author || "",
    layer: q.layer || "questions",
    page_id: pageId,
  };
}

function questionSnapshot(q, pageId) {
  const ops = [addOpFor(q, pageId)];
  if (q.locked) ops.push({ op: "set_lock", ids: [q.question_id], locked: true, page_id: pageId });
  return ops;
}

/** The answer candidates `ids` on `page` ({id: obj}), or null if one is missing, locked or no answer. */
function candidates(page, ids, kinds) {
  const out = Object.create(null); // keyed by wire ids (kinds/index.js safeMap)
  for (const id of ids || []) {
    let obj = null;
    for (const coll of kinds) {
      const map = page && page[coll];
      if (map && map[id] && Object.prototype.hasOwnProperty.call(map, id)) obj = map[id];
    }
    if (!obj || obj.locked) return null;
    out[id] = obj;
  }
  return out;
}

/** One op per previous value of `field` among `objs`, each with `make(ids, value)`. */
function byPrevious(objs, field, make) {
  const groups = new Map();
  for (const [id, obj] of Object.entries(objs)) {
    const was = obj[field] == null ? null : obj[field];
    if (!groups.has(was)) groups.set(was, []);
    groups.get(was).push(id);
  }
  return [...groups].map(([was, ids]) => make(ids, was));
}

export default {
  name: "question",
  collection: "questions",
  idKey: "question_id",
  ink: false,
  box: true,

  draw,

  bounds: boxBounds,
  pickBounds: boxBounds,

  /** The band, or the card's border: the zone's inside is where the person writes. */
  hit(q, x, y, radius) {
    const r = Math.max(radius || 0, 4);
    const inOuter = x >= q.x - r && x <= q.x + q.width + r && y >= q.y - r && y <= q.y + q.height + r;
    if (!inOuter) return false;
    if (y <= q.y + (q.prompt_height || 0) + r) return true;
    const inInner = x > q.x + r && x < q.x + q.width - r && y > q.y + r && y < q.y + q.height - r;
    return !inInner;
  },

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  transformOp,

  lockOp(id, locked, pageId) {
    return { op: "set_lock", ids: [id], locked, page_id: pageId };
  },

  styleOps() {
    return [];
  },

  move: boxMove(transformOp),

  ops: {
    add_question(page, op, b) {
      const fontSize = op.font_size || DEFAULT_FONT;
      const band = op.prompt_height != null ? op.prompt_height : DEFAULT_PROMPT;
      const blocks = Array.isArray(op.blocks) && op.blocks.length ? op.blocks : null;
      const q = {
        question_id: op.question_id,
        content: op.content || "",
        x: op.x || 0,
        y: op.y || 0,
        width: op.width != null ? op.width : DEFAULT_WIDTH,
        height: op.height != null ? op.height : band + DEFAULT_ZONE_HEIGHT,
        prompt_height: band,
        font_size: fontSize,
        color: op.color || DEFAULT_COLOR,
        status: op.status || "open",
        author: op.author || "",
        layer: op.layer || "questions",
        locked: false,
      };
      if (blocks) q.blocks = blocks;
      if (!geometryOk(q.width, q.height, q.prompt_height, q.font_size)) return;
      b.pushZ(page, op.question_id, "question", q);
      answersChanged();
    },
    set_question(page, op) {
      const q = questionsOf(page)[op.question_id];
      if (!q || q.locked) return;
      const width = op.width != null ? op.width : q.width;
      const height = op.height != null ? op.height : q.height;
      const band = op.prompt_height != null ? op.prompt_height : q.prompt_height;
      const fontSize = op.font_size != null ? op.font_size : q.font_size;
      if (!geometryOk(width, height, band, fontSize)) return;
      if (op.content != null || op.blocks != null) {
        q.content = op.content || "";
        if (Array.isArray(op.blocks) && op.blocks.length) q.blocks = op.blocks;
        else delete q.blocks;
      }
      if (op.x != null) q.x = op.x;
      if (op.y != null) q.y = op.y;
      q.width = width;
      q.height = height;
      q.prompt_height = band;
      q.font_size = fontSize;
      if (op.color != null) q.color = op.color;
      if (op.status != null) q.status = op.status;
      answersChanged();
    },
    set_answer_of(page, op) {
      const qid = op.question_id == null ? null : op.question_id;
      if (qid != null && !questionsOf(page)[qid]) return;
      const objs = candidates(page, op.ids, ["strokes", "texts"]);
      if (!objs) return;
      for (const obj of Object.values(objs)) {
        if (qid == null) delete obj.answer_of;
        else obj.answer_of = qid;
      }
      answersChanged();
    },
    set_recognised_text(page, op) {
      const objs = candidates(page, op.ids, ["strokes"]);
      if (!objs) return;
      for (const obj of Object.values(objs)) {
        if (op.text == null) delete obj.recognised_text;
        else obj.recognised_text = op.text;
      }
    },
  },

  undo: {
    snapshot: questionSnapshot,
    invert: {
      add_question: (op, page, pageId) => [{ op: "erase", ids: [op.question_id], page_id: pageId }],
      set_question(op, page, pageId) {
        const q = questionsOf(page)[op.question_id];
        if (!q || q.locked) return [];
        const back = { op: "set_question", question_id: op.question_id, page_id: pageId };
        for (const key of QUESTION_FIELDS) {
          if (key === "blocks") back.blocks = clone(q.blocks || []);
          else if (q[key] != null) back[key] = q[key];
        }
        return [back];
      },
      set_answer_of(op, page, pageId) {
        const objs = candidates(page, op.ids, ["strokes", "texts"]);
        if (!objs) return [];
        return byPrevious(objs, "answer_of", (ids, was) => ({
          op: "set_answer_of", ids, question_id: was, page_id: pageId,
        }));
      },
      set_recognised_text(op, page, pageId) {
        const objs = candidates(page, op.ids, ["strokes"]);
        if (!objs) return [];
        return byPrevious(objs, "recognised_text", (ids, was) => ({
          op: "set_recognised_text", ids, text: was, page_id: pageId,
        }));
      },
    },
    applicable: {
      add_question: (op, page) => (questionsOf(page)[op.question_id] ? null : op),
      set_question(op, page) {
        const q = questionsOf(page)[op.question_id];
        return q && !q.locked ? op : null;
      },
      set_answer_of(op, page) {
        if (op.question_id != null && !questionsOf(page)[op.question_id]) return null;
        return candidates(page, op.ids, ["strokes", "texts"]) ? op : null;
      },
      set_recognised_text(op, page) {
        return candidates(page, op.ids, ["strokes"]) ? op : null;
      },
    },
  },
};
