/**
 * The board's object kinds, one module each (spec 1.0), mirroring
 * src/apeSketch/kinds/ on the Python side. board.js and history.js reach
 * every per-kind behaviour through this registry; adding a kind is a new
 * kinds/<kind>.js plus one entry in KINDS below
 * (AProjects/guides/adding-an-object-kind.md).
 *
 * A kind module's default export:
 *
 *   name, collection, idKey      "shape", "shapes", "shape_id"
 *   ink                          true only for strokes (board.js bakes them)
 *   box                          an x/y/width/height object: resize handles,
 *                                lock icon, transformOp(id, obj, pageId),
 *                                lockOp(id, locked, pageId)
 *   draw(ctx, obj, b)            paint in page space (null for ink)
 *   onLoad(obj, b)               optional: a snapshot brought this object
 *   bounds(obj)                  selection outline {minX, minY, maxX, maxY}
 *   pickBounds(obj)              what a marquee / lasso tests
 *   hit(obj, x, y, radius)       a tap or the stroke eraser at (x, y)
 *   eraseOp(id, pageId)          the op that removes it
 *   styleOps(ids, partial, objs, pageId)   selection recolour / width
 *   move                         {capture, apply, commit, before}: a selection drag
 *   ops                          {op_name(page, op, b)}: the local mirror of the
 *                                Document's handlers for this kind's ops
 *   children(obj), hides(obj)    optional: ids it carries when it moves, and
 *                                hides from drawing (a frame; structure.js)
 *   resizable(obj)               optional, box kinds: false hides the resize
 *                                handles for this object (a collapsed frame)
 *   translate(obj, dx, dy)       optional: the `move` op's shift, when
 *                                move.capture/apply cannot do it
 *   binds(obj), bindOps(obj, pageId, recreated), pin(obj, page),
 *   release(obj, pinned, page)   optional: ids it is bound to (a connector), the
 *                                ops that bind it again, and the erase-frees-end
 *                                rule (structure.js pinErased / releaseBindings)
 *   undo                         {snapshot(obj, pageId, page) -> ops,
 *                                 invert: {op_name(op, page, pageId) -> ops},
 *                                 applicable: {op_name(op, page) -> op | null}}
 *
 * `b` is the board's service object (board.js, "Kind services").
 *
 * structure.js is not a kind: it holds the ops on objects of any kind (move,
 * erase, reorder, set_lock, group, ungroup), merged into the tables below,
 * and the group / frame / z helpers board.js and history.js use.
 */

import connector from "./connector.js";
import dimension from "./dimension.js";
import equation from "./equation.js";
import frame from "./frame.js";
import image from "./image.js";
import question from "./question.js";
import scale from "./scale.js";
import shape from "./shape.js";
import stroke from "./stroke.js";
import structure, * as Structure from "./structure.js";
import table from "./table.js";
import text from "./text.js";
import viewSuggestion from "./view_suggestion.js";

/** Every kind, in the order of the Python registry (and of saved page maps). */
export const KINDS = Object.freeze([
  stroke, image, text, shape, frame, equation, connector, table, viewSuggestion, question, scale,
  dimension,
]);

export const KIND_BY_NAME = new Map();
/** op name -> (page, op, b) => void: the board's mirror of each kind's ops. */
export const OP_HANDLERS = Object.create(null);
/** op name -> {invert, applicable} (either may be missing). */
export const UNDO_BY_OP = Object.create(null);

const REQUIRED = ["name", "collection", "idKey", "bounds", "pickBounds", "hit", "eraseOp",
  "styleOps", "move", "ops", "undo"];

for (const kind of KINDS) {
  for (const key of REQUIRED) {
    if (kind[key] == null) throw new Error(`kind ${kind.name || "?"} has no ${key}`);
  }
  if (!kind.ink && typeof kind.draw !== "function") {
    throw new Error(`kind ${kind.name} has no draw`);
  }
  if (kind.box && (typeof kind.transformOp !== "function" || typeof kind.lockOp !== "function")) {
    throw new Error(`box kind ${kind.name} needs transformOp and lockOp`);
  }
  if (KIND_BY_NAME.has(kind.name)) throw new Error(`duplicate kind ${kind.name}`);
  KIND_BY_NAME.set(kind.name, kind);
  for (const [opName, handler] of Object.entries(kind.ops)) {
    if (opName in OP_HANDLERS) throw new Error(`op ${opName} has two kinds`);
    OP_HANDLERS[opName] = handler;
  }
  const names = new Set([
    ...Object.keys(kind.undo.invert || {}),
    ...Object.keys(kind.undo.applicable || {}),
  ]);
  for (const opName of names) {
    UNDO_BY_OP[opName] = {
      invert: (kind.undo.invert || {})[opName] || null,
      applicable: (kind.undo.applicable || {})[opName] || null,
    };
  }
}

// The ops on objects of any kind (structure.js) join the same tables.
for (const [opName, handler] of Object.entries(structure.ops)) {
  if (opName in OP_HANDLERS) throw new Error(`op ${opName} has two handlers`);
  OP_HANDLERS[opName] = handler;
}
for (const opName of Object.keys(structure.undo.invert)) {
  UNDO_BY_OP[opName] = {
    invert: structure.undo.invert[opName],
    applicable: structure.undo.applicable[opName] || null,
  };
}

/** Kinds that are not ink, then the ink kinds: the order selection queries report. */
export const PICK_ORDER = Object.freeze([...KINDS.filter((k) => !k.ink), ...KINDS.filter((k) => k.ink)]);

/** Schema v0's kinds in the order a v0 page drew them (images, text, strokes). */
export const V0_KINDS = Object.freeze(
  KINDS.filter((k) => k.legacyOrderKey).sort((a, b) => a.v0Rank - b.v0Rank)
);

/**
 * `map` as a map keyed by ids that came off the wire: an object without a
 * prototype, so an id such as "__proto__" or "constructor" is an entry like
 * any other, never Object.prototype (the host refuses such ids for anything
 * new, ops/_base.py JS_RESERVED_IDS; a file saved before may hold one).
 * Returns `map` itself when it is one already, else a copy (null/undefined:
 * a new empty one).
 */
export function safeMap(map) {
  if (map && Object.getPrototypeOf(map) === null) return map;
  const out = Object.create(null);
  if (map) for (const key of Object.keys(map)) out[key] = map[key];
  return out;
}

/** `map[key]` when `map` holds it as its own entry, else undefined (any map, safe or not). */
export function own(map, key) {
  return map && Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

/** The kind whose map on `page` holds `id`, or null. */
export function kindOf(page, id) {
  if (!page) return null;
  for (let i = 0; i < KINDS.length; i++) {
    const objs = page[KINDS[i].collection];
    // The own-entry test runs only on a hit: a map without one answers "constructor" too.
    if (objs && objs[id] && Object.prototype.hasOwnProperty.call(objs, id)) return KINDS[i];
  }
  return null;
}

/** The object `id` on `page`, any kind, or null. */
export function objectOf(page, id) {
  if (!page) return null;
  for (let i = 0; i < KINDS.length; i++) {
    const objs = page[KINDS[i].collection];
    const obj = objs && objs[id];
    if (obj && Object.prototype.hasOwnProperty.call(objs, id)) return obj;
  }
  return null;
}

/** The map of `kind`'s objects on `page` (an empty one when it has none). */
export function objectsOf(page, kind) {
  return (page && page[kind.collection]) || Object.create(null);
}

/** Give `page` an (empty) map for every kind it lacks; each map is a safe one (`safeMap`). */
export function ensureCollections(page) {
  for (const kind of KINDS) {
    const map = page[kind.collection];
    if (!map || Object.getPrototypeOf(map) !== null) page[kind.collection] = safeMap(map);
  }
  return page;
}

export const Kinds = Object.freeze({
  KINDS,
  KIND_BY_NAME,
  OP_HANDLERS,
  UNDO_BY_OP,
  PICK_ORDER,
  V0_KINDS,
  kindOf,
  objectOf,
  objectsOf,
  ensureCollections,
  safeMap,
  own,
  // Groups, frames, z (structure.js).
  groupsOf: Structure.groupsOf,
  groupMembers: Structure.groupMembers,
  resolveIds: Structure.resolveIds,
  carried: Structure.carried,
  containerOf: Structure.containerOf,
  hiddenIds: Structure.hiddenIds,
  lockedAmong: Structure.lockedAmong,
  restoreOps: Structure.restoreOps,
  pinBindings: Structure.pinBindings,
  pinErased: Structure.pinErased,
  releaseBindings: Structure.releaseBindings,
  objectBounds: Structure.objectBounds,
  structureOps: Structure.structureOps,
  snapshotsOf: Structure.snapshotsOf,
  // The host's lock rules, for the board's tools and history.js.
  erasable: Structure.erasable,
  heldByLocked: Structure.heldByLocked,
  keptByClear: Structure.keptByClear,
  clearPage: Structure.clearPage,
  reorderOps: Structure.reorderOps,
});

Structure.useRegistry(Kinds);

// history.js is a classic script loaded before the modules; board.js hands it
// this registry (History.useKinds), and the global is there for the console.
globalThis.ApeSketchKinds = Kinds;

export default Kinds;
