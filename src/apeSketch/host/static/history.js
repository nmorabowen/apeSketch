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
 * `undo`); this file keeps the page ops (clear_page, set_background) and the
 * stacks.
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
        if (kind) out.push(...kind.undo.snapshot(page[kind.collection][id], pageId));
      }
      return out;
    }
    for (const kind of registry.KINDS) {
      const objs = page[kind.collection] || {};
      for (const id of page[kind.legacyOrderKey] || Object.keys(objs)) {
        if (objs[id]) out.push(...kind.undo.snapshot(objs[id], pageId));
      }
    }
    return out;
  }

  // ---------------------------------------------------------------- inverses

  /** Ops that undo `op`, built from `page` as it is before `op` applies. */
  function invert(op, page) {
    const pageId = op.page_id || "p0";
    const before = page || {};
    switch (op.op) {
      case "clear_page":
        return pageSnapshot(before, pageId);
      case "set_background":
        return [{ op: "set_background", color: before.background || DEFAULT_BACKGROUND, page_id: pageId }];
      default: {
        // Each kind builds the inverses of its own ops (kinds/<kind>.js, undo.invert).
        const entry = kinds().UNDO_BY_OP[op.op];
        return entry && entry.invert ? entry.invert(op, before, pageId) : [];
      }
    }
  }

  /**
   * The op as it can still apply to `page`, or null. Mirrors the Document's
   * checks so a batch never stops at a failing op (ADR 0015, decision 5).
   */
  function applicable(op, page) {
    const entry = kinds().UNDO_BY_OP[op.op];
    return entry && entry.applicable ? entry.applicable(op, page || {}) : op;
  }

  // ---------------------------------------------------------------- history

  /**
   * @param {object} host
   * @param {() => object} host.page        the board's current page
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

    function record(op) {
      if (replaying) return;
      const inv = invert(op, host.page());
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
      const inv = invert(op, host.page());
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
      replaying = true;
      try {
        for (const raw of ops) {
          const op = applicable(raw, host.page());
          if (!op) continue;
          steps.push(invert(op, host.page()));
          host.applyLocal(op);
          sent.push(op);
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
      return { inverse, applied: sent.length, total: ops.length };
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
