/**
 * Helpers for "box" kinds: objects placed by an x, y, width, height rectangle
 * (image, text; shapes, frames and tables will be too). A box kind gets the
 * board's eight resize handles, its lock icon and absolute-box moves for free.
 */

/** The object's rectangle as {minX, minY, maxX, maxY}. */
export function boxBounds(obj) {
  return {
    minX: obj.x,
    minY: obj.y,
    maxX: obj.x + obj.width,
    maxY: obj.y + obj.height,
  };
}

export function pointInBox(obj, x, y) {
  return x >= obj.x && x <= obj.x + obj.width && y >= obj.y && y <= obj.y + obj.height;
}

/** The rectangle alone: what a move or resize gesture saves at its start. */
export function boxOf(obj) {
  return { x: obj.x, y: obj.y, width: obj.width, height: obj.height };
}

/** Write a rectangle into the board's copy (a gesture in progress); a locked object stays. */
export function setBox(obj, box) {
  if (!obj || obj.locked) return;
  obj.x = box.x;
  obj.y = box.y;
  obj.width = box.width;
  obj.height = box.height;
}

/**
 * The selection-move behaviour of a box kind: unlocked objects save their
 * box, follow the drag locally, and commit one absolute transform op each.
 * `transformOp(id, obj, pageId)` builds that op from the object's current box.
 */
export function boxMove(transformOp) {
  return {
    capture(obj) {
      return obj && !obj.locked ? boxOf(obj) : null;
    },
    apply(obj, snap, dx, dy) {
      setBox(obj, { x: snap.x + dx, y: snap.y + dy, width: snap.width, height: snap.height });
    },
    /** Ops for the objects that moved. Absolute boxes: nothing to reset first. */
    commit(entries, objs, pageId) {
      const ops = [];
      for (const [id, orig] of entries) {
        const obj = objs[id];
        if (!obj || obj.locked) continue;
        if (obj.x !== orig.x || obj.y !== orig.y) ops.push(transformOp(id, obj, pageId));
      }
      return ops;
    },
    /** The part of the object `snap` restores, for building the undo against. */
    before(snap) {
      return snap;
    },
  };
}
