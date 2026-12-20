/**
 * Agent cursors on the board (spec item 15, ADR 0016 §9).
 *
 * The host broadcasts `{type: "presence", cursors: [{actor, label, page_id, x,
 * y, expires_in}]}` whenever an agent shows or moves its cursor, and once to
 * a board that joins. A cursor is display only: it lives here, in memory, and
 * is painted on the overlay canvas, never on the board canvas, so it can not
 * reach an export, a recording or the Document. It lapses `expires_in`
 * seconds after the message arrives unless the agent sends it again (the
 * host's clock is never compared with this device's).
 *
 * An agent's "working here" region is a claim (board.js draws those); this
 * file draws the cursor, in the colour of its actor, so a person can tell
 * two agents apart. The pill always names the actor ("claude#1 · reading"),
 * never the label alone, and the label loses control and bidi characters
 * here too (the host strips them, presence.py): a label cannot pass for a
 * person or another agent.
 *
 * Kept apart from board.js so the state and the drawing run under node
 * (tests/js/presence_board.mjs).
 */

/** Agent colours, dark enough to read on every page background. */
export const PALETTE = Object.freeze([
  "#b06a00",
  "#7a3fb0",
  "#0b7a75",
  "#b0306a",
  "#3a6ab0",
  "#5f7d1c",
]);

// Controls, bidi embeddings / overrides / isolates and marks, zero-width characters,
// line and paragraph separators, the BOM and interlinear annotation characters.
const STRIPPED = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/g;

/** "claude#1" for "agent:claude#1" (presence.py short_actor). */
export function shortActor(actor) {
  return actor.startsWith("agent:") ? actor.slice("agent:".length) : actor;
}

/** What the cursor's pill says: the actor, then its label when it has its own. */
export function cursorText(actor, label) {
  const who = shortActor(actor).replace(STRIPPED, "");
  const said = typeof label === "string" ? label.replace(STRIPPED, "").trim() : "";
  if (!said || said === actor || said === who) return who;
  return `${who} \u00b7 ${said}`;
}

/** A colour for `actor`, the same on every board and every run. */
export function colorFor(actor) {
  let hash = 0;
  for (let i = 0; i < actor.length; i++) hash = (hash * 31 + actor.charCodeAt(i)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}

/**
 * The cursor store of one board.
 *
 * @param {() => number} [clock]  milliseconds, monotonic (performance.now)
 */
export function createPresence(clock = () => performance.now()) {
  let cursors = [];

  function prune(now) {
    cursors = cursors.filter((c) => c.until > now);
  }

  return {
    /** A `presence` message arrived: these are the live cursors now. */
    set(list) {
      const now = clock();
      cursors = (Array.isArray(list) ? list : [])
        .filter(
          (c) =>
            c &&
            typeof c.actor === "string" &&
            Number.isFinite(c.x) &&
            Number.isFinite(c.y) &&
            Number(c.expires_in) > 0
        )
        .map((c) => ({
          actor: c.actor,
          label: typeof c.label === "string" && c.label ? c.label : c.actor,
          text: cursorText(c.actor, c.label),
          page_id: c.page_id,
          x: c.x,
          y: c.y,
          until: now + 1000 * Number(c.expires_in),
        }));
    },

    /** The cursors on `pageId` that have not lapsed. */
    live(pageId) {
      const now = clock();
      prune(now);
      return cursors.filter((c) => c.page_id === pageId);
    },

    /** Milliseconds until the first cursor lapses, or null when there is none. */
    nextExpiry() {
      const now = clock();
      prune(now);
      if (!cursors.length) return null;
      return Math.max(0, Math.min(...cursors.map((c) => c.until)) - now);
    },

    get size() {
      return cursors.length;
    },

    clear() {
      cursors = [];
    },
  };
}

/**
 * Paint `list` on `ctx`, which is already in page space (the overlay's world
 * transform). `scale` is the view's zoom: sizes are screen pixels.
 *
 * @param {CanvasRenderingContext2D} ctx
 * @param {Array} list        what `live()` returned
 * @param {number} scale
 * @param {(size: number) => string} fontCss  the board's font for a size in page px
 */
export function drawCursors(ctx, list, scale, fontCss) {
  const px = 1 / scale;
  ctx.save();
  ctx.font = fontCss(12 * px);
  ctx.textBaseline = "middle";
  ctx.direction = "ltr"; // the actor stays first, whatever script the label is in
  ctx.setLineDash([]);
  for (const c of list) {
    const text = typeof c.text === "string" ? c.text : cursorText(c.actor, c.label);
    const color = colorFor(c.actor);
    // An arrow whose tip is the point, 14 x 20 screen px.
    ctx.beginPath();
    ctx.moveTo(c.x, c.y);
    ctx.lineTo(c.x, c.y + 18 * px);
    ctx.lineTo(c.x + 4.5 * px, c.y + 13.5 * px);
    ctx.lineTo(c.x + 9 * px, c.y + 21 * px);
    ctx.lineTo(c.x + 12 * px, c.y + 19.5 * px);
    ctx.lineTo(c.x + 7.5 * px, c.y + 12 * px);
    ctx.lineTo(c.x + 13 * px, c.y + 12 * px);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 1.5 * px;
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.fill();
    // The label, in a pill to the lower right of the arrow.
    const w = ctx.measureText(text).width + 10 * px;
    const h = 16 * px;
    const x = c.x + 14 * px;
    const y = c.y + 20 * px;
    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);
    ctx.fillStyle = "#ffffff";
    ctx.fillText(text, x + 5 * px, y + h / 2);
  }
  ctx.restore();
}
