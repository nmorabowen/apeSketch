/**
 * A rollback on the board (spec item 15, ADR 0016 A2).
 *
 * The host rolls one revision back as a new revision. When the change is only
 * "take away what it created" the boards hear an ordinary `batch` of `erase`;
 * any other rollback puts objects back in an earlier state, which no wire op
 * can say, so they hear one `rollback` message:
 *
 *   {type: "rollback", rev, author, note, reverts,
 *    pages: [{page_id, set?, remove?, z_order?, z?, background?}]}
 *
 * built from the host's result (src/apeSketch/revert.py `rollback_patch`), so
 * this file holds no rule for putting a table row back or an object back in
 * its group: the host did that, and the patch carries the objects as they are
 * now. Applying it is a remote change like a `batch`: it touches only the
 * objects named, never the stroke or text edit in progress, and the device's
 * undo history stays as it is (history.js skips what no longer applies).
 *
 * Kept apart from board.js so it runs under node (tests/js/rollback_board.mjs
 * feeds it what a real host sent). The kind registry and the board's kind
 * services are handed in.
 */

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

const PEN = new Set(["begin_stroke", "append_points", "end_stroke"]);

/**
 * This device's ops the host had not applied when it committed the rollback
 * `msg`: they land after it, on what it set. `log` is what the board sent,
 * oldest first, each `{op, seen}` with `seen` the newest revision the board had
 * heard of when it sent the op (board.js `sentLog`).
 *
 * An op sent once the board had heard of the revision the rollback reverts
 * (`seen >= msg.reverts`) reached the host after that revision; had it been
 * applied before the rollback, any object it touched would have stopped the
 * rollback (changed since: refused, no message). So every such op that names
 * an object the rollback set or removed is still on its way. An op sent
 * earlier may be the reverted revision itself: it is left alone. A rollback
 * that reverts no single revision (a restore) re-applies nothing.
 */
export function inFlight(log, msg) {
  const reverts = msg && msg.reverts;
  if (typeof reverts !== "number" || !Array.isArray(log)) return [];
  return log.filter((entry) => entry && entry.op && typeof entry.seen === "number" && entry.seen >= reverts);
}

/**
 * `op` cut down to the objects among `ids` (a Set): what re-applying it on top
 * of a patch may change. A whole-object op (its kind's id field) stays whole
 * when that object is among `ids`; the id lists of an op on several objects
 * (`ids`, `stroke_ids`, a frame's `add` / `remove`) keep only those among
 * `ids`. null when nothing is left, or for an op that creates an object (the
 * host has not heard of it: it stays as it is) or changes no object.
 */
export function restrictOp(Kinds, op, ids) {
  if (!op || PEN.has(op.op) || String(op.op).startsWith("add_")) return null;
  let named = false;
  let kept = false;
  const out = { ...op };
  for (const kind of Kinds.KINDS) {
    const id = op[kind.idKey];
    if (typeof id !== "string") continue;
    named = true;
    if (!ids.has(id)) return null;
    kept = true;
  }
  for (const key of ["ids", "stroke_ids", "add", "remove"]) {
    if (!Array.isArray(op[key])) continue;
    named = true;
    out[key] = op[key].filter((id) => ids.has(id));
    if (out[key].length) kept = true;
  }
  return named && kept ? out : null;
}

/**
 * Apply one page entry of a `rollback` message to `page` (the board's copy).
 *
 * @param {object} Kinds     the kind registry (kinds/index.js)
 * @param {object} page      the board's page, with every kind's map and `z_order`
 * @param {object} patch     one entry of the message's `pages`
 * @param {object} services  the board's kind services (`objectErased`, `touchZ`, ...)
 * @returns {{background: string | null, touched: string[]}} the new background if it
 *   changed, and every id the patch set or removed
 */
export function applyPagePatch(Kinds, page, patch, services) {
  Kinds.ensureCollections(page);
  if (!Array.isArray(page.z_order)) page.z_order = [];
  const touched = [];

  // What went. A frame that held it let it go in `set` (the host sends the frame).
  for (const id of patch.remove || []) {
    const kind = Kinds.kindOf(page, id);
    if (!kind) continue;
    delete page[kind.collection][id];
    if (services.objectErased) services.objectErased(kind.name, id);
    touched.push(id);
  }

  // What is in another state now, each object whole, replacing the one it has.
  for (const [id, state] of Object.entries(patch.set || {})) {
    const kind = Kinds.KIND_BY_NAME.get(state && state.kind);
    if (!kind) continue; // a kind this board does not know: its next snapshot has it
    const old = Kinds.kindOf(page, id);
    if (old && old !== kind) delete page[old.collection][id];
    const object = clone(state);
    page[kind.collection][id] = object;
    if (typeof kind.onLoad === "function") kind.onLoad(object, services);
    touched.push(id);
  }

  // The draw order. An id the host's order lacks and the patch did not remove is
  // one this board made that the host has not heard of yet (a stroke begun a
  // moment ago): it keeps its place on top.
  if (Array.isArray(patch.z_order)) {
    const hostOrder = new Set(patch.z_order);
    const gone = new Set(patch.remove || []);
    const local = page.z_order.filter((id) => !hostOrder.has(id) && !gone.has(id));
    page.z_order = [...patch.z_order.filter((id) => Kinds.objectOf(page, id)), ...local];
    for (const [id, z] of Object.entries(patch.z || {})) {
      const object = Kinds.objectOf(page, id);
      if (object) object.z = z;
    }
  }
  if (services.touchZ) services.touchZ();

  return {
    background: typeof patch.background === "string" ? patch.background : null,
    touched,
  };
}

/**
 * Apply a whole `rollback` message to `documentState` (the board's document).
 *
 * @param {object} Kinds
 * @param {object} documentState        {active_page_id, pages: {id: page}}
 * @param {object} msg                  the message
 * @param {object} services
 * @param {(pageId: string) => object} [makePage]  a new page for an id the board lacks
 * @returns {{backgrounds: Object<string, string>, touched: string[]}}
 */
export function applyRollback(Kinds, documentState, msg, services, makePage, log = []) {
  const backgrounds = Object.create(null);
  const touched = [];
  const pages = documentState.pages;
  const later = inFlight(log, msg);
  for (const patch of msg.pages || []) {
    const pageId = patch.page_id;
    if (typeof pageId !== "string") continue;
    if (!Object.prototype.hasOwnProperty.call(pages, pageId)) {
      pages[pageId] = makePage
        ? makePage(pageId)
        : Kinds.ensureCollections({ page_id: pageId, z_order: [] });
    }
    const page = pages[pageId];
    const result = applyPagePatch(Kinds, page, patch, services);
    if (result.background !== null) {
      backgrounds[pageId] = result.background;
      page.background = result.background;
    }
    touched.push(...result.touched);
    // This device's ops still on their way land on what the rollback set, on the
    // host as here: apply them again to those objects (only those).
    const patched = new Set(result.touched);
    for (const { op } of later) {
      if ((op.page_id || "p0") !== pageId) continue;
      const again = restrictOp(Kinds, op, patched);
      const handler = again && Kinds.OP_HANDLERS[again.op];
      if (!handler) continue;
      const pins = Kinds.pinErased(page, again);
      handler(page, again, services);
      if (pins) Kinds.releaseBindings(page, pins);
    }
  }
  return { backgrounds, touched };
}
