/**
 * Per-device undo and redo for the apeSketch board (ADR 0015).
 *
 * Before the board applies an op it sends, it calls record(op). We build the
 * op's inverse from the board's copy of the page, which is still the state
 * before the op. Undo sends those inverses as ordinary ops; redo sends the
 * inverses of the undo ops. Nothing here touches the Document directly, and
 * the history never leaves this device.
 *
 * The inverses of each kind's ops live with the kind (kinds/<kind>.js,
 * `undo`); this file keeps the page ops (clear_page, set_background, and the
 * pages themselves: add_page .. delete_page, spec item 17) and the stacks.
 * Each op is inverted and checked against its own page (op.page_id), so the
 * history stays right when the device shows another page.
 */
(function (global) {
  "use strict";

  const LIMIT = 200;
  const DEFAULT_BACKGROUND = "#f4f0e6";

  // The kind registry (static/kinds/index.js). This classic script loads
  // before the modules, so board.js hands it over with useKinds(); the global
  // the registry sets is the fallback.
  let kindRegistry = null;

  function useKinds(registry) {
    kindRegistry = registry;
  }

  function kinds() {
    const registry = kindRegistry || global.ApeSketchKinds;
    if (!registry) throw new Error("history.js: no kind registry (load kinds/index.js first)");
    return registry;
  }

  // ---------------------------------------------------------------- page ops

  /** Ops that put back everything on `page`, bottom first. */
  function pageSnapshot(page, pageId) {
    const registry = kinds();
    const out = [];
    if (Array.isArray(page.z_order)) {
      // v1 pages keep one stacking order for every kind (ADR 0016 decision 2):
      // re-adding in that order restores it, since each add lands on top.
      for (const id of page.z_order) {
        const kind = registry.kindOf(page, id);
        if (kind) out.push(...kind.undo.snapshot(page[kind.collection][id], pageId, page));
      }
      // Then groups, frame children and locks, once every object exists again.
      if (registry.structureOps) out.push(...registry.structureOps(page, page.z_order, pageId));
      return out;
    }
    for (const kind of registry.KINDS) {
      const objs = page[kind.collection] || {};
      for (const id of page[kind.legacyOrderKey] || Object.keys(objs)) {
        if (objs[id]) out.push(...kind.undo.snapshot(objs[id], pageId, page));
      }
    }
    return out;
  }

  /**
   * Undo of clear_page: clear_page keeps locked objects (and what locked
   * frames hold), so its undo re-creates only what it removed, each put back
   * at its old place in z_order, in its group and frame (structure.js
   * keptByClear / restoreOps).
   */
  function clearInverse(page, pageId) {
    const registry = kinds();
    if (!Array.isArray(page.z_order) || !registry.keptByClear) return pageSnapshot(page, pageId);
    const kept = registry.keptByClear(page);
    if (!kept.size) return pageSnapshot(page, pageId);
    const removed = page.z_order.filter((id) => !kept.has(id) && registry.objectOf(page, id));
    if (!removed.length) return [];
    return [...registry.snapshotsOf(page, removed, pageId), ...registry.restoreOps(page, removed, pageId)];
  }

  // ---------------------------------------------------------------- the pages

  /** The page ids of `doc` in order (pages.js pageOrder; this classic script cannot import). */
  function orderOf(doc) {
    const pages = (doc && doc.pages) || {};
    const listed = doc && Array.isArray(doc.page_order) ? doc.page_order : [];
    const out = [];
    for (const pid of [...listed, ...Object.keys(pages)]) {
      // Own pages only: a page id such as "constructor" is not Object.prototype's.
      if (Object.prototype.hasOwnProperty.call(pages, pid) && pages[pid] && !out.includes(pid)) out.push(pid);
    }
    return out;
  }

  /**
   * Ops that undo a page op, from the page and the document before it. A
   * deleted page comes back where it was, with its background and everything
   * that was on it (re-added bottom first, then groups, frames and locks).
   */
  function invertPageOp(op, page, doc, pageId) {
    const at = orderOf(doc).indexOf(pageId);
    switch (op.op) {
      case "add_page":
        return [{ op: "delete_page", page_id: pageId }];
      case "rename_page":
        return page ? [{ op: "rename_page", page_id: pageId, name: page.name || "" }] : [];
      case "move_page":
        return at >= 0 ? [{ op: "move_page", page_id: pageId, position: at }] : [];
      case "delete_page": {
        if (!page) return [];
        const add = { op: "add_page", page_id: pageId, name: page.name || "" };
        if (at >= 0) add.position = at;
        return [
          add,
          { op: "set_background", color: page.background || DEFAULT_BACKGROUND, page_id: pageId },
          ...pageSnapshot(page, pageId),
        ];
      }
      default:
        return [];
    }
  }

  /** A page op as it can still apply, or null (its page gone, or taken, or not empty). */
  function applicablePageOp(op, page) {
    switch (op.op) {
      case "add_page":
        return page ? null : op;
      case "delete_page":
        if (!page) return null;
        return op.force || !Array.isArray(page.z_order) || !page.z_order.length ? op : null;
      default:
        return page ? op : null;
    }
  }

  const PAGE_OPS = new Set(["add_page", "rename_page", "move_page", "delete_page"]);

  // ---------------------------------------------------------------- inverses

  /**
   * Ops that undo `op`, built from `page` (op's page) and `doc` (the board's
   * copy of the Document, which the page ops read) as they are before `op`.
   */
  function invert(op, page, doc) {
    const pageId = op.page_id || "p0";
    if (PAGE_OPS.has(op.op)) return invertPageOp(op, page || null, doc || null, pageId);
    const before = page || {};
    switch (op.op) {
      case "clear_page":
        return clearInverse(before, pageId);
      case "set_background":
        return [{ op: "set_background", color: before.background || DEFAULT_BACKGROUND, page_id: pageId }];
      default: {
        // Each kind builds the inverses of its own ops (kinds/<kind>.js, undo.invert).
        const entry = kinds().UNDO_BY_OP[op.op];
        return entry && entry.invert ? withRestore(entry.invert(op, before, pageId), before, pageId) : [];
      }
    }
  }

  /** The id an add_* op creates (the field named by its kind's idKey), or null. */
  function createdId(op) {
    if (typeof op.op !== "string" || op.op.indexOf("add_") !== 0) return null;
    for (const kind of kinds().KINDS) {
      if (typeof op[kind.idKey] === "string") return op[kind.idKey];
    }
    return null;
  }

  /**
   * An inverse that re-creates objects erased by the op (an erase, a partial
   * erase that removed a stroke, erase_frame) re-adds them on top of the
   * stack. Put each back where it was in z_order, and back in its group and
   * frame, locked as it was (structure.js restoreOps): ADR 0015 meets spec
   * item 10. Any kind, through the registry.
   */
  function withRestore(inverse, before, pageId) {
    const registry = kinds();
    if (!registry.restoreOps || !inverse.length) return inverse;
    const ids = [];
    for (const inv of inverse) {
      const id = createdId(inv);
      if (id && registry.objectOf(before, id) && !ids.includes(id)) ids.push(id);
    }
    return ids.length ? [...inverse, ...registry.restoreOps(before, ids, pageId)] : inverse;
  }

  /**
   * The op as it can still apply to `page`, or null. Mirrors the Document's
   * checks so a batch never stops at a failing op (ADR 0015, decision 5).
   */
  function applicable(op, page) {
    if (PAGE_OPS.has(op.op)) return applicablePageOp(op, page || null);
    if (page === null) return null; // its page is gone: the host would refuse it
    const entry = kinds().UNDO_BY_OP[op.op];
    return entry && entry.applicable ? entry.applicable(op, page || {}) : op;
  }

  // ---------------------------------------------------------------- history

  /**
   * @param {object} host
   * @param {(pageId?: string) => object|null} host.page  the board's page `pageId`
   *        (null when it has none); a host that ignores the id serves one page
   * @param {() => object} [host.doc]       the board's copy of the Document (page ops)
   * @param {(op: object) => void} host.applyLocal  apply one op to the board, no paint
   * @param {(ops: object[]) => void} host.emit     send ops to the Session
   * @param {() => void} host.repaint
   * @param {(state: {canUndo: boolean, canRedo: boolean}) => void} [host.onChange]
   */
  function create(host) {
    const undoStack = [];
    const redoStack = [];
    let taskSteps = null; // ops sent in this synchronous run of code
    let syncSteps = null; // queued eraser ops, until the board flushes them
    let replaying = false;

    function notify() {
      if (host.onChange) host.onChange({ canUndo: undoStack.length > 0, canRedo: redoStack.length > 0 });
    }

    function push(stack, inverse) {
      stack.push(inverse);
      if (stack.length > LIMIT) stack.shift();
    }

    // Steps hold the inverses in the order the ops were sent. Undo must run
    // them last-first, so a committed entry is the reversed concatenation.
    function commitSteps(steps) {
      const inverse = [];
      for (let i = steps.length - 1; i >= 0; i--) inverse.push(...steps[i]);
      if (!inverse.length) return;
      push(undoStack, inverse);
      redoStack.length = 0;
      notify();
    }

    // Every op is inverted and checked on its own page, whichever page the board shows.
    function pageOf(op) {
      return host.page(op.page_id || "p0");
    }

    function docOf() {
      return host.doc ? host.doc() : null;
    }

    function record(op) {
      if (replaying) return;
      const inv = invert(op, pageOf(op), docOf());
      if (!inv.length) return;
      pushTaskStep(inv);
    }

    /** Record `inverse`, already in undo order, as one step of this action. */
    function recordInverse(inverse) {
      if (replaying || !inverse || !inverse.length) return;
      pushTaskStep(inverse);
    }

    function pushTaskStep(inverse) {
      if (!taskSteps) {
        taskSteps = [];
        queueMicrotask(flushTask);
      }
      taskSteps.push(inverse);
    }

    function flushTask() {
      if (!taskSteps) return;
      const steps = taskSteps;
      taskSteps = null;
      commitSteps(steps);
    }

    function recordQueued(op) {
      if (replaying) return;
      const inv = invert(op, pageOf(op), docOf());
      if (!inv.length) return;
      if (!syncSteps) syncSteps = [];
      syncSteps.push(inv);
    }

    function flushQueued() {
      if (!syncSteps) return;
      const steps = syncSteps;
      syncSteps = null;
      commitSteps(steps);
    }

    // Apply `ops` one by one, each checked against the page as it is then,
    // and return the inverses of what was applied, ready for the other stack.
    function replay(ops) {
      const sent = [];
      const steps = [];
      const pages = new Set();
      const taken = new Set(); // pages a skipped add_page would have brought back
      replaying = true;
      try {
        for (const raw of ops) {
          if (taken.has(raw.page_id || "p0")) continue; // never onto a page someone else made
          const op = applicable(raw, pageOf(raw));
          if (!op) {
            if (raw.op === "add_page") taken.add(raw.page_id);
            continue;
          }
          steps.push(invert(op, pageOf(op), docOf()));
          host.applyLocal(op);
          sent.push(op);
          pages.add(op.page_id || "p0");
        }
      } finally {
        replaying = false;
      }
      if (sent.length) {
        host.emit(sent);
        host.repaint();
      }
      const inverse = [];
      for (let i = steps.length - 1; i >= 0; i--) inverse.push(...steps[i]);
      return { inverse, applied: sent.length, total: ops.length, pages: [...pages] };
    }

    function step(from, to) {
      flushTask();
      flushQueued();
      // Skip entries that no longer apply at all; they would be no-ops.
      while (from.length) {
        const result = replay(from.pop());
        if (result.applied === 0) continue;
        if (result.inverse.length) push(to, result.inverse);
        notify();
        return result;
      }
      notify();
      return null;
    }

    function clear() {
      undoStack.length = 0;
      redoStack.length = 0;
      taskSteps = null;
      syncSteps = null;
      notify();
    }

    return {
      record,
      recordInverse,
      recordQueued,
      flushQueued,
      undo: () => step(undoStack, redoStack),
      redo: () => step(redoStack, undoStack),
      clear,
      canUndo: () => undoStack.length > 0,
      canRedo: () => redoStack.length > 0,
    };
  }

  global.ApeSketchHistory = { create, invert, applicable, useKinds };
})(typeof window !== "undefined" ? window : globalThis);
