/**
 * Structure on the board (spec item 10): the ops that act on objects of any
 * kind (move, erase, reorder, set_lock, group, ungroup), their undo, and the
 * helpers board.js and history.js share. Mirrors src/apeSketch/structure.py
 * and ops/structure.py. Not a kind: kinds/index.js merges these handlers into
 * its op tables. Every kind is reached through the registry, so a kind added
 * later is grouped, locked, restacked and moved with no change here.
 *
 * A group is the objects sharing one envelope group_id; it is not an object.
 * A kind may carry other objects when it moves (`children(obj)`, a frame) and
 * hide them from drawing (`hides(obj)`, a collapsed frame).
 */

// The registry is handed in by kinds/index.js (it imports this module), so
// this file never imports index.js back.
let registry = null;

export function useRegistry(reg) {
  registry = reg;
}

function kindOf(page, id) {
  return registry.kindOf(page, id);
}

function objectOf(page, id) {
  return registry.objectOf(page, id);
}

function zOrder(page) {
  return (page && Array.isArray(page.z_order)) ? page.z_order : [];
}

function objectsInZ(page) {
  const out = [];
  for (const id of zOrder(page)) {
    const obj = objectOf(page, id);
    if (obj) out.push([id, obj]);
  }
  return out;
}

// ---------------------------------------------------------------- the page an object is on

// The kind interface hands draw / bounds / hit only the object, so a kind whose
// geometry is read from other objects (connectors, dimensions, scales) finds the
// page it is on here: the page its add op landed on (noteHome), else a search of
// the board's pages (usePageSource, set by board.js through connector.js usePages).
const homes = new WeakMap();
let pageSource = null;

export function usePageSource(source) {
  pageSource = source;
}

function holdsIn(page, obj, collection, idKey) {
  return !!page && !!page[collection] && page[collection][obj[idKey]] === obj;
}

/** The page holding `obj` in its `collection` under `obj[idKey]`, or null. */
export function homeOf(obj, collection, idKey) {
  const known = homes.get(obj);
  if (holdsIn(known, obj, collection, idKey)) return known;
  if (pageSource) {
    for (const page of pageSource() || []) {
      if (holdsIn(page, obj, collection, idKey)) {
        homes.set(obj, page);
        return page;
      }
    }
  }
  return known || null;
}

/** Note that `obj` is on `page` (an add op put it there). */
export function noteHome(obj, page) {
  homes.set(obj, page);
}

// ---------------------------------------------------------------- groups

/** group id -> member ids, in draw order. */
export function groupsOf(page) {
  const groups = new Map();
  for (const [id, obj] of objectsInZ(page)) {
    if (obj.group_id == null) continue;
    if (!groups.has(obj.group_id)) groups.set(obj.group_id, []);
    groups.get(obj.group_id).push(id);
  }
  return groups;
}

export function groupMembers(page, groupId) {
  return groupsOf(page).get(groupId) || [];
}

export function isGroup(page, id) {
  return !objectOf(page, id) && groupsOf(page).has(id);
}

/** Object ids for `ids`: a group id becomes its members; unknown ids are dropped. */
export function resolveIds(page, ids) {
  const out = [];
  const seen = new Set();
  let groups = null;
  for (const id of ids || []) {
    if (objectOf(page, id)) {
      if (!seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
      continue;
    }
    if (!groups) groups = groupsOf(page);
    for (const member of groups.get(id) || []) {
      if (!seen.has(member)) {
        seen.add(member);
        out.push(member);
      }
    }
  }
  return out;
}

// ---------------------------------------------------------------- frames

export function childrenOf(page, id) {
  const kind = kindOf(page, id);
  const obj = kind ? page[kind.collection][id] : null;
  return obj && typeof kind.children === "function" ? kind.children(obj) : [];
}

/** The id of the object (a frame) that carries `id`, or null. */
export function containerOf(page, id) {
  for (const [oid] of objectsInZ(page)) {
    if (childrenOf(page, oid).includes(id)) return oid;
  }
  return null;
}

/** `ids` with what they carry: group members and frame children, recursively. */
export function carried(page, ids) {
  const groups = groupsOf(page);
  const out = [];
  const seen = new Set();
  const todo = [...(ids || [])];
  while (todo.length) {
    const id = todo.shift();
    if (seen.has(id)) continue;
    const obj = objectOf(page, id);
    if (!obj) {
      if (groups.has(id)) todo.push(...groups.get(id));
      continue;
    }
    seen.add(id);
    out.push(id);
    if (obj.group_id != null) todo.push(...(groups.get(obj.group_id) || []));
    for (const child of childrenOf(page, id)) if (objectOf(page, child)) todo.push(child);
  }
  return out;
}

/** Ids a collapsed frame keeps from being drawn (recursively). */
export function hiddenIds(page) {
  const hidden = new Set();
  const todo = [];
  for (const kind of registry.KINDS) {
    if (typeof kind.hides !== "function") continue;
    for (const obj of Object.values((page && page[kind.collection]) || {})) todo.push(...kind.hides(obj));
  }
  while (todo.length) {
    const id = todo.pop();
    if (hidden.has(id) || !objectOf(page, id)) continue;
    hidden.add(id);
    todo.push(...childrenOf(page, id));
  }
  return hidden;
}

export function lockedAmong(page, ids) {
  return ids.filter((id) => {
    const obj = objectOf(page, id);
    return obj && obj.locked;
  });
}

/** True when the frame that carries `id` is locked: a locked frame keeps its children. */
export function heldByLocked(page, id) {
  const holder = containerOf(page, id);
  return !!holder && !!objectOf(page, holder).locked;
}

/**
 * True when an erase may remove `id`: it exists, is not locked and is not a
 * child of a locked frame (the host's rule, `Footprint.edits` plus the frame
 * check). Every erase handler and every undo `applicable` goes through here.
 */
export function erasable(page, id) {
  const obj = objectOf(page, id);
  return !!obj && !obj.locked && !heldByLocked(page, id);
}

/** True when an erase may remove every one of `ids` (all or none, as the host). */
export function allErasable(page, ids) {
  return ids.every((id) => erasable(page, id));
}

/**
 * True when `frameId` may adopt `id`: taking a child away from a locked frame
 * is refused (set_frame / add_frame `add`, as the host).
 */
export function adoptable(page, id, frameId) {
  const holder = containerOf(page, id);
  return !holder || holder === frameId || !objectOf(page, holder).locked;
}

/**
 * The ids clear_page keeps: what an erase may not remove (locked objects and
 * the children of locked frames). One place, so the local clear and its undo
 * agree with each other and with the host.
 */
export function keptByClear(page) {
  // One pass over the frames instead of containerOf per object: a clear may
  // meet thousands of strokes.
  const holders = new Map();
  for (const [id] of objectsInZ(page)) for (const child of childrenOf(page, id)) holders.set(child, id);
  const kept = new Set();
  for (const [id, obj] of objectsInZ(page)) {
    const holder = holders.get(id);
    if (obj.locked || (holder && objectOf(page, holder).locked)) kept.add(id);
  }
  return kept;
}

/**
 * clear_page on the board's copy: every object an erase may remove goes,
 * locked objects (and what locked frames hold) stay, in their order. A kept
 * frame forgets the children that went (Page.remove's forget).
 */
export function clearPage(page, b) {
  const kept = keptByClear(page);
  for (const kind of registry.KINDS) {
    const objs = page[kind.collection] || {};
    const next = Object.create(null); // a map keyed by wire ids (kinds/index.js safeMap)
    for (const [id, obj] of Object.entries(objs)) if (kept.has(id)) next[id] = obj;
    page[kind.collection] = next;
  }
  b.setZOrder(page, zOrder(page).filter((id) => kept.has(id)));
  for (const id of kept) {
    const kind = kindOf(page, id);
    if (!kind || typeof kind.forget !== "function") continue;
    const obj = page[kind.collection][id];
    for (const child of childrenOf(page, id).slice()) if (!kept.has(child)) kind.forget(obj, child);
  }
  return kept;
}

// ---------------------------------------------------------------- moving

/** Translate one object through its kind's move behaviour (any kind). */
export function translate(page, id, dx, dy) {
  const kind = kindOf(page, id);
  if (!kind) return;
  const obj = page[kind.collection][id];
  if (typeof kind.translate === "function") {
    kind.translate(obj, dx, dy);
    return;
  }
  const wasLocked = obj.locked;
  obj.locked = false; // capture() leaves locked boxes out; the op was checked already
  const snap = kind.move.capture(obj);
  if (snap) kind.move.apply(obj, snap, dx, dy);
  obj.locked = wasLocked;
}

// ---------------------------------------------------------------- stacking

/**
 * The box forward / backward test overlaps with: geometry.bbox on the host
 * (a kind's `orderBounds` when its selection outline differs, as a stroke's
 * does), so a relative reorder an agent sends lands the same here as there.
 */
function boundsOf(page, id) {
  const kind = kindOf(page, id);
  if (!kind) return null;
  const obj = page[kind.collection][id];
  return typeof kind.orderBounds === "function" ? kind.orderBounds(obj) : kind.bounds(obj);
}

/** The host's geometry.bbox of object `id` (what a connector end binds to), or null. */
export function objectBounds(page, id) {
  return boundsOf(page, id);
}

function overlaps(a, b) {
  return a && b && !(b.minX > a.maxX || b.maxX < a.minX || b.minY > a.maxY || b.maxY < a.minY);
}

function step(page, order, chosen, up) {
  const work = up ? order.slice() : order.slice().reverse();
  for (let index = work.length - 1; index >= 0; index--) {
    const id = work[index];
    if (!chosen.has(id)) continue;
    const box = boundsOf(page, id);
    let target = -1;
    let nearest = -1;
    for (let j = index + 1; j < work.length; j++) {
      const other = work[j];
      if (chosen.has(other)) break;
      if (nearest < 0) nearest = j;
      if (overlaps(box, boundsOf(page, other))) {
        target = j;
        break;
      }
    }
    const dest = target >= 0 ? target : nearest;
    if (dest < 0) continue;
    work.splice(index, 1);
    work.splice(dest, 0, id);
  }
  return up ? work : work.reverse();
}

/** The z_order `reorder` leaves (structure.reorder in Python), or null when it is refused. */
export function reorderedZ(page, ids, to, above) {
  const order = zOrder(page).slice();
  const chosen = new Set(ids);
  const picked = order.filter((id) => chosen.has(id));
  const rest = order.filter((id) => !chosen.has(id));
  if (!picked.length) return null;
  if (above != null) {
    const at = rest.indexOf(above);
    if (at < 0) return null;
    return [...rest.slice(0, at + 1), ...picked, ...rest.slice(at + 1)];
  }
  if (to === "front") return [...rest, ...picked];
  if (to === "back") return [...picked, ...rest];
  if (typeof to === "number") {
    const at = Math.max(0, Math.min(to, rest.length));
    return [...rest.slice(0, at), ...picked, ...rest.slice(at)];
  }
  if (to === "forward") return step(page, order, chosen, true);
  if (to === "backward") return step(page, order, chosen, false);
  return null;
}

/**
 * What this board sends for a restack: forward and backward depend on boxes,
 * so they go out resolved, as one single-id `reorder` per moved object (each
 * directly above the object below it in the result, or to the back). Every
 * device and the host then apply the same order, whatever their geometry.
 * front, back and an index are the same everywhere and go out as they are.
 */
export function reorderOps(page, ids, to, pageId) {
  if (to !== "forward" && to !== "backward") return [{ op: "reorder", ids, to, page_id: pageId }];
  const moved = resolveIds(page, ids);
  const after = reorderedZ(page, moved, to);
  const before = zOrder(page);
  if (!after || after.every((id, i) => id === before[i])) return [];
  const chosen = new Set(moved);
  const ops = [];
  for (let i = 0; i < after.length; i++) {
    if (!chosen.has(after[i])) continue;
    if (i > 0) ops.push({ op: "reorder", ids: [after[i]], above: after[i - 1], page_id: pageId });
    else ops.push({ op: "reorder", ids: [after[i]], to: "back", page_id: pageId });
  }
  return ops;
}

// ---------------------------------------------------------------- bindings

/**
 * What each op that can take objects off a page takes, before it runs: the
 * ops the host marks `Footprint.erases` (or gives an `erased(page)`), with the
 * same ids (tests/test_connectors.py holds the two lists together). Every
 * other op erases nothing.
 */
export const ERASES = Object.freeze({
  clear_page: (page) => {
    const kept = keptByClear(page);
    return zOrder(page).filter((id) => !kept.has(id));
  },
  delete_page: (page, op) => (op.force ? zOrder(page).slice() : []),
  erase: (page, op) => resolveIds(page, op.ids),
  erase_connector: (page, op) => [op.connector_id],
  erase_frame: (page, op) => (op.children ? carried(page, [op.frame_id]) : [op.frame_id]),
  erase_image: (page, op) => [op.image_id],
  erase_shape: (page, op) => [op.shape_id],
  erase_stroke: (page, op) => [op.stroke_id],
  erase_text: (page, op) => [op.text_id],
  replace_stroke_points: (page, op) => (op.points && op.points.length ? [] : [op.stroke_id]),
});

/** Objects on `page` bound to any of `ids` (a kind's `binds`), not themselves among them. */
export function boundTo(page, ids) {
  const gone = new Set(ids);
  const out = [];
  if (!gone.size) return out;
  for (const kind of registry.KINDS) {
    if (typeof kind.binds !== "function") continue;
    for (const [id, obj] of Object.entries((page && page[kind.collection]) || {})) {
      if (!gone.has(id) && kind.binds(obj).some((target) => gone.has(target))) out.push(id);
    }
  }
  return out;
}

/**
 * Where the bound ends on `page` are now (a kind's `pin(obj, page)`), by
 * object id; `only` limits it to those ids. board.js notes this before an op
 * that erases something (`pinErased`) and hands it to releaseBindings after,
 * as Document._dispatch does: an end whose object the op erased is freed at
 * the point it had (kinds/connector.js).
 */
export function pinBindings(page, only = null) {
  const wanted = only ? new Set(only) : null;
  const pins = new Map();
  for (const kind of registry.KINDS) {
    if (typeof kind.pin !== "function") continue;
    for (const [id, obj] of Object.entries((page && page[kind.collection]) || {})) {
      if (wanted && !wanted.has(id)) continue;
      const pinned = kind.pin(obj, page);
      if (pinned) pins.set(id, pinned);
    }
  }
  return pins;
}

/**
 * The pins `op` needs (`pinBindings` of what is bound to what it erases), or
 * null when it erases nothing bound. Only those: pinning routes a connector,
 * which measures both its ends' objects (a table lays out), so pinning every
 * connector before every op made each unrelated op pay for them all.
 */
export function pinErased(page, op) {
  const erases = ERASES[op && op.op];
  if (!erases) return null;
  const bound = boundTo(page, erases(page, op).filter((id) => id != null));
  return bound.length ? pinBindings(page, bound) : null;
}

/** Free the ends whose object left `page` at their pinned points (a kind's `release`). */
export function releaseBindings(page, pins) {
  if (!pins || !pins.size) return;
  for (const [id, pinned] of pins) {
    const kind = kindOf(page, id);
    if (kind && typeof kind.release === "function") kind.release(page[kind.collection][id], pinned, page);
  }
}

/** Ops that bind again what binds to `ids`, or what among `ids` is bound (a kind's `bindOps`). */
function bindingOps(page, ids, pageId) {
  const wanted = new Set(ids);
  const ops = [];
  for (const kind of registry.KINDS) {
    if (typeof kind.binds !== "function" || typeof kind.bindOps !== "function") continue;
    for (const [id, obj] of Object.entries((page && page[kind.collection]) || {})) {
      const targets = kind.binds(obj);
      if (!targets.length) continue;
      if (wanted.has(id) || targets.some((t) => wanted.has(t))) ops.push(...kind.bindOps(obj, pageId, wanted.has(id)));
    }
  }
  return ops;
}

// ---------------------------------------------------------------- undo helpers

/**
 * Ops that put back objects' groups, frames, bindings and locks as they are
 * on `page`. Bindings: a connector re-created among `ids` comes back with free
 * ends (its snapshot), and an erase freed the ends bound to what it took;
 * both bind again here, once every object exists.
 */
export function structureOps(page, ids, pageId) {
  const ops = [];
  const groups = new Map();
  const frames = new Map();
  const locked = [];
  const addTo = (map, key, id) => {
    if (!map.has(key)) map.set(key, []);
    if (!map.get(key).includes(id)) map.get(key).push(id);
  };
  for (const id of ids) {
    const obj = objectOf(page, id);
    if (!obj) continue;
    if (obj.group_id != null) addTo(groups, obj.group_id, id);
    const holder = containerOf(page, id);
    if (holder) addTo(frames, holder, id);
    for (const child of childrenOf(page, id)) addTo(frames, id, child);
    if (obj.locked) locked.push(id);
  }
  for (const [groupId, members] of groups) ops.push({ op: "group", group_id: groupId, ids: members, page_id: pageId });
  for (const [frameId, members] of frames) {
    ops.push({ op: "set_frame", frame_id: frameId, add: members, remove: [], page_id: pageId });
  }
  ops.push(...bindingOps(page, ids, pageId));
  // Locks last: a locked frame would refuse the set_frame above.
  if (locked.length) ops.push({ op: "set_lock", ids: locked, locked: true, page_id: pageId });
  return ops;
}

/**
 * Ops that put objects re-created on top of the stack back where they were on
 * `page` (each directly above the object that was below it, bottom first),
 * back in their groups and frames, and locked again. Undo of every erase.
 */
export function restoreOps(page, ids, pageId) {
  const order = zOrder(page);
  const wanted = new Set(ids);
  const ops = [];
  for (let i = 0; i < order.length; i++) {
    const id = order[i];
    if (!wanted.has(id)) continue;
    if (i > 0) ops.push({ op: "reorder", ids: [id], above: order[i - 1], page_id: pageId });
    else ops.push({ op: "reorder", ids: [id], to: "back", page_id: pageId });
  }
  return [...ops, ...structureOps(page, ids, pageId)];
}

/** The ops that re-create `ids` (each kind's snapshot), bottom first. */
function snapshotsOf(page, ids, pageId) {
  const wanted = new Set(ids);
  const out = [];
  for (const id of zOrder(page)) {
    if (!wanted.has(id)) continue;
    const kind = kindOf(page, id);
    if (kind) out.push(...kind.undo.snapshot(page[kind.collection][id], pageId, page));
  }
  return out;
}

export { snapshotsOf };

// ---------------------------------------------------------------- the ops

function setZ(page, order, b) {
  if (order) b.setZOrder(page, order);
}

export default {
  ops: {
    move(page, op) {
      // All or none, as the host: a locked object among what moves refuses it.
      const ids = carried(page, op.ids);
      if (!ids.length || lockedAmong(page, ids).length) return;
      for (const id of ids) translate(page, id, op.dx, op.dy);
    },
    erase(page, op, b) {
      // All or none, as the host: a locked object, or a child of a locked frame, refuses it.
      const ids = resolveIds(page, op.ids);
      if (!ids.length || !allErasable(page, ids)) return;
      for (const id of ids) b.removeObject(page, id);
    },
    reorder(page, op, b) {
      setZ(page, reorderedZ(page, resolveIds(page, op.ids), op.to, op.above), b);
    },
    set_lock(page, op) {
      for (const id of resolveIds(page, op.ids)) objectOf(page, id).locked = !!op.locked;
    },
    group(page, op) {
      if (objectOf(page, op.group_id)) return;
      const objs = [];
      for (const id of op.ids || []) {
        const obj = objectOf(page, id);
        if (!obj || (obj.group_id != null && obj.group_id !== op.group_id)) return;
        objs.push(obj);
      }
      for (const obj of objs) obj.group_id = op.group_id;
    },
    ungroup(page, op) {
      for (const id of resolveIds(page, op.ids)) objectOf(page, id).group_id = null;
    },
  },

  undo: {
    invert: {
      move(op, page, pageId) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        return ids.length ? [{ op: "move", ids, dx: -op.dx, dy: -op.dy, page_id: pageId }] : [];
      },
      erase(op, page, pageId) {
        // history.js adds the restacking, groups, frames and locks (restoreOps).
        return snapshotsOf(page, resolveIds(page, op.ids), pageId);
      },
      reorder(op, page, pageId) {
        const moved = new Set(resolveIds(page, op.ids));
        const order = zOrder(page);
        const out = [];
        for (let i = 0; i < order.length; i++) {
          if (!moved.has(order[i])) continue;
          if (i > 0) out.push({ op: "reorder", ids: [order[i]], above: order[i - 1], page_id: pageId });
          else out.push({ op: "reorder", ids: [order[i]], to: "back", page_id: pageId });
        }
        return out;
      },
      set_lock(op, page, pageId) {
        const was = { true: [], false: [] };
        for (const id of resolveIds(page, op.ids)) was[!!objectOf(page, id).locked].push(id);
        const out = [];
        for (const state of [false, true]) {
          if (was[state].length) out.push({ op: "set_lock", ids: was[state], locked: state, page_id: pageId });
        }
        return out;
      },
      group(op, page, pageId) {
        if (groupsOf(page).has(op.group_id)) {
          const joined = (op.ids || []).filter((id) => {
            const obj = objectOf(page, id);
            return obj && obj.group_id !== op.group_id;
          });
          return joined.length ? [{ op: "ungroup", ids: joined, page_id: pageId }] : [];
        }
        return [{ op: "ungroup", ids: [op.group_id], page_id: pageId }];
      },
      ungroup(op, page, pageId) {
        const groups = new Map();
        for (const id of resolveIds(page, op.ids)) {
          const g = objectOf(page, id).group_id;
          if (g == null) continue;
          if (!groups.has(g)) groups.set(g, []);
          groups.get(g).push(id);
        }
        return [...groups].map(([g, ids]) => ({ op: "group", group_id: g, ids, page_id: pageId }));
      },
    },
    applicable: {
      move(op, page) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        if (!ids.length || lockedAmong(page, carried(page, ids)).length) return null;
        return { ...op, ids };
      },
      erase(op, page) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        if (!ids.length || !allErasable(page, resolveIds(page, ids))) return null;
        return { ...op, ids };
      },
      reorder(op, page) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        if (!ids.length) return null;
        if (op.above != null && (!objectOf(page, op.above) || ids.includes(op.above))) return null;
        return { ...op, ids };
      },
      set_lock(op, page) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        return ids.length ? { ...op, ids } : null;
      },
      group(op, page) {
        if (objectOf(page, op.group_id)) return null;
        const ids = (op.ids || []).filter((id) => {
          const obj = objectOf(page, id);
          return obj && (obj.group_id == null || obj.group_id === op.group_id);
        });
        return ids.length ? { ...op, ids } : null;
      },
      ungroup(op, page) {
        const ids = (op.ids || []).filter((id) => objectOf(page, id) || isGroup(page, id));
        return ids.length ? { ...op, ids } : null;
      },
    },
  },
};
