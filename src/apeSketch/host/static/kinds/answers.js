/**
 * Answers to questions (spec item 14): the linking rule, shared by the stroke,
 * text and question kind modules. The board's mirror of the rule in
 * src/apeSketch/kinds/question.py (answer_point, zone_contains, question_at,
 * link_answer, answers_of): the board applies an op locally before the host
 * does, so both must link the same stroke or text box to the same question.
 *
 * - A question's answer zone is its card below the prompt band:
 *   (x, y + prompt_height, width, height - prompt_height). Stored numbers only.
 * - A candidate is judged at its centre: the middle of a stroke's points' box
 *   (its line width aside) or of a text box's stored box. Zone edges count.
 * - Only `open` questions take answers; overlapping zones: the question highest
 *   in z_order wins.
 * - Only a person's new stroke (end_stroke) or text box (add_text without
 *   answer_of) is linked; an agent's ("agent:..." author) never is.
 * - Links never follow a move; set_answer_of links and unlinks.
 *
 * Nothing here runs per append_points: the rule runs once, when the stroke ends.
 */

let epoch = 0;

/** Bumped whenever an answer_of changes on the board: the question cards' count cache. */
export function answerEpoch() {
  return epoch;
}

export function answersChanged() {
  epoch += 1;
}

export function questionsOf(page) {
  return (page && page.questions) || {};
}

/** The zone {x, y, width, height} of a question. */
export function zoneOf(q) {
  const band = q.prompt_height || 0;
  return { x: q.x, y: q.y + band, width: q.width, height: q.height - band };
}

export function zoneContains(q, x, y) {
  const z = zoneOf(q);
  return z.x <= x && x <= z.x + z.width && z.y <= y && y <= z.y + z.height;
}

function pointXY(p) {
  return Array.isArray(p) ? [p[0], p[1]] : [p.x, p.y];
}

/** Where a candidate is judged, [x, y], or null (no points, a kind that cannot answer). */
export function answerPoint(kindName, obj) {
  if (!obj) return null;
  if (kindName === "stroke") {
    const pts = obj.points || [];
    if (!pts.length) return null;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const p of pts) {
      const [x, y] = pointXY(p);
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    }
    return [(minX + maxX) / 2, (minY + maxY) / 2];
  }
  if (kindName === "text") return [obj.x + obj.width / 2, obj.y + obj.height / 2];
  return null;
}

/** The open question whose zone holds (x, y), the highest in z_order; else null. */
export function questionAt(page, x, y) {
  const found = [];
  for (const q of Object.values(questionsOf(page))) {
    if ((q.status || "open") === "open" && zoneContains(q, x, y)) found.push(q);
  }
  if (found.length < 2) return found[0] || null;
  const order = page.z_order || [];
  let best = null;
  let bestAt = -2;
  for (const q of found) {
    const at = order.indexOf(q.question_id);
    if (at > bestAt) {
      best = q;
      bestAt = at;
    }
  }
  return best;
}

/**
 * Link a person's new stroke or text box to the open question it was written
 * in: sets obj.answer_of and returns the question id, or returns null and
 * changes nothing.
 */
export function linkAnswer(page, kindName, obj) {
  if (!obj || obj.answer_of != null) return null;
  if (String(obj.author || "").startsWith("agent:")) return null;
  const point = answerPoint(kindName, obj);
  if (!point) return null;
  const q = questionAt(page, point[0], point[1]);
  if (!q) return null;
  obj.answer_of = q.question_id;
  answersChanged();
  return q.question_id;
}

/**
 * Whether a linked stroke or text box counts as an answer: a text box once it
 * holds text (kinds/question.py counts_as_answer). The empty box a click in a
 * zone makes is linked, but answers nothing until the person types.
 */
export function countsAsAnswer(kindName, obj) {
  if (kindName !== "text") return true;
  return String((obj && obj.content) || "").trim() !== "";
}

/**
 * The question a new stroke or text box answers, from the answer_of its op
 * names, as Document._answer_target keeps it: the link stays while that
 * question is on the page and is dropped when it is not (the host refuses an
 * agent's link to a missing or closed question, so none reaches a board).
 */
export function namedAnswer(page, answerOf) {
  if (!answerOf) return null;
  const questions = questionsOf(page);
  return Object.prototype.hasOwnProperty.call(questions, answerOf) ? answerOf : null;
}

/** Ids of the strokes and text boxes on `page` that answer `questionId`, in z order. */
export function answerIds(page, questionId) {
  const found = new Set();
  for (const [kindName, map] of [["stroke", page && page.strokes], ["text", page && page.texts]]) {
    for (const [id, obj] of Object.entries(map || {})) {
      if (obj && obj.answer_of === questionId && countsAsAnswer(kindName, obj)) found.add(id);
    }
  }
  if (found.size < 2) return [...found];
  return (page.z_order || []).filter((id) => found.has(id));
}

/**
 * Whether a press at (x, y) with the pen tool may be a click to type an answer.
 * Only a mouse: a stylus or finger tap is ink (the dot of an "i"). The board
 * types on release, and draws as usual if the mouse moves first.
 */
export function clickMayType(page, pointerType, x, y) {
  return pointerType === "mouse" && questionAt(page, x, y) !== null;
}

/**
 * A text box the person places with a click at (x, y): when the click is in an
 * open question's zone, the box answers that question explicitly (the click
 * decides, not the box's centre) and is narrowed to end at the zone's right
 * edge. Returns {answer_of, width} or null (not in a zone).
 */
export function typedAnswer(page, x, y, width, minWidth = 40) {
  const q = questionAt(page, x, y);
  if (!q) return null;
  const zone = zoneOf(q);
  const room = zone.x + zone.width - 6 - x;
  return { answer_of: q.question_id, width: Math.max(minWidth, Math.min(width, room)) };
}
