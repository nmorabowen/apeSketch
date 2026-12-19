/**
 * Per-device undo and redo for the apeSketch board (ADR 0015).
 *
 * Before the board applies an op it sends, it calls record(op). We build the
 * op's inverse from the board's copy of the page, which is still the state
 * before the op. Undo sends those inverses as ordinary ops; redo sends the
 * inverses of the undo ops. Nothing here touches the Document directly, and
 * the history never leaves this device.
 */
(function (global) {
  "use strict";

  const LIMIT = 200;
  const DEFAULT_BACKGROUND = "#f4f0e6";

  function clone(value) {
    return value == null ? value : JSON.parse(JSON.stringify(value));
  }

  function pointList(p) {
    if (Array.isArray(p)) return [p[0], p[1], p[2] ?? 0, p[3] ?? 0.5];
    return [p.x, p.y, p.t ?? 0, p.pressure ?? 0.5];
  }

  // ---------------------------------------------------------------- snapshots

  function strokeSnapshot(stroke, pageId) {
    const style = stroke.style || {};
    const op = {
      op: "add_stroke",
      stroke_id: stroke.stroke_id,
      page_id: pageId,
      points: (stroke.points || []).map(pointList),
      author: stroke.author || "",
      style: {
        color: style.color || "#111111",
        width: style.width != null ? style.width : 2,
        kind: style.kind || "pen",
        tip: style.tip || "round",
      },
    };
    if (stroke.layer) op.layer = stroke.layer;
    return op;
  }

  function imageSnapshot(image, pageId) {
    const ops = [
      {
        op: "add_image",
        image_id: image.image_id,
        asset_id: image.asset_id,
        page_id: pageId,
        x: image.x,
        y: image.y,
        width: image.width,
        height: image.height,
        author: image.author || "",
        layer: image.layer || "images",
      },
    ];
    if (image.locked) {
      ops.push({ op: "set_image_lock", image_id: image.image_id, locked: true, page_id: pageId });
    }
    return ops;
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
      },
    ];
    if (text.locked) {
      ops.push({ op: "set_text_lock", text_id: text.text_id, locked: true, page_id: pageId });
    }
    return ops;
  }

  // ---------------------------------------------------------------- inverses

  /** Ops that undo `op`, built from `page` as it is before `op` applies. */
  function invert(op, page) {
    const pageId = op.page_id || "p0";
    const strokes = (page && page.strokes) || {};
    const images = (page && page.images) || {};
    const texts = (page && page.texts) || {};
    switch (op.op) {
      case "begin_stroke":
      case "add_stroke":
        return [{ op: "erase_stroke", stroke_id: op.stroke_id, page_id: pageId }];
      case "append_points":
      case "end_stroke":
        return [];
      case "erase_stroke": {
        const s = strokes[op.stroke_id];
        return s ? [strokeSnapshot(s, pageId)] : [];
      }
      case "replace_stroke_points": {
        const s = strokes[op.stroke_id];
        if (!s) return [];
        if (!op.points || op.points.length === 0) return [strokeSnapshot(s, pageId)];
        return [{
          op: "replace_stroke_points",
          stroke_id: op.stroke_id,
          page_id: pageId,
          points: (s.points || []).map(pointList),
        }];
      }
      case "move_strokes": {
        const ids = (op.stroke_ids || []).filter((id) => strokes[id]);
        if (!ids.length) return [];
        return [{ op: "move_strokes", stroke_ids: ids, dx: -op.dx, dy: -op.dy, page_id: pageId }];
      }
      case "set_stroke_style": {
        const out = [];
        for (const id of op.stroke_ids || []) {
          const s = strokes[id];
          if (!s) continue;
          const style = s.style || {};
          const back = { op: "set_stroke_style", stroke_ids: [id], page_id: pageId };
          if (op.color != null) back.color = style.color || "#111111";
          if (op.width != null) back.width = style.width != null ? style.width : 2;
          out.push(back);
        }
        return out;
      }
      case "clear_page": {
        const out = [];
        if (Array.isArray(page.z_order)) {
          // v1 pages keep one stacking order for every kind (ADR 0016 decision 2):
          // re-adding in that order restores it, since each add lands on top.
          for (const id of page.z_order) {
            if (strokes[id]) out.push(strokeSnapshot(strokes[id], pageId));
            else if (images[id]) out.push(...imageSnapshot(images[id], pageId));
            else if (texts[id]) out.push(...textSnapshot(texts[id], pageId));
          }
          return out;
        }
        for (const id of page.stroke_order || Object.keys(strokes)) {
          if (strokes[id]) out.push(strokeSnapshot(strokes[id], pageId));
        }
        for (const id of page.image_order || Object.keys(images)) {
          if (images[id]) out.push(...imageSnapshot(images[id], pageId));
        }
        for (const id of page.text_order || Object.keys(texts)) {
          if (texts[id]) out.push(...textSnapshot(texts[id], pageId));
        }
        return out;
      }
      case "set_background":
        return [{ op: "set_background", color: page.background || DEFAULT_BACKGROUND, page_id: pageId }];
      case "add_image":
        return [{ op: "erase_image", image_id: op.image_id, page_id: pageId }];
      case "erase_image": {
        const im = images[op.image_id];
        return im ? imageSnapshot(im, pageId) : [];
      }
      case "transform_image": {
        const im = images[op.image_id];
        if (!im || im.locked) return [];
        return [{
          op: "transform_image",
          image_id: op.image_id,
          page_id: pageId,
          x: im.x,
          y: im.y,
          width: im.width,
          height: im.height,
        }];
      }
      case "set_image_lock": {
        const im = images[op.image_id];
        return im ? [{ op: "set_image_lock", image_id: op.image_id, locked: !!im.locked, page_id: pageId }] : [];
      }
      case "add_text":
        return [{ op: "erase_text", text_id: op.text_id, page_id: pageId }];
      case "erase_text": {
        const t = texts[op.text_id];
        return t ? textSnapshot(t, pageId) : [];
      }
      case "set_text_content": {
        const t = texts[op.text_id];
        if (!t || t.locked) return [];
        return [{
          op: "set_text_content",
          text_id: op.text_id,
          page_id: pageId,
          content: t.content || "",
          blocks: clone(t.blocks),
        }];
      }
      case "set_text_style": {
        const t = texts[op.text_id];
        if (!t || t.locked) return [];
        const back = { op: "set_text_style", text_id: op.text_id, page_id: pageId };
        if (op.font_size != null) back.font_size = t.font_size;
        if (op.color != null) back.color = t.color;
        if (op.bold != null) back.bold = !!t.bold;
        if (op.italic != null) back.italic = !!t.italic;
        return [back];
      }
      case "transform_text": {
        const t = texts[op.text_id];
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
      }
      case "set_text_lock": {
        const t = texts[op.text_id];
        return t ? [{ op: "set_text_lock", text_id: op.text_id, locked: !!t.locked, page_id: pageId }] : [];
      }
      default:
        return [];
    }
  }

  /**
   * The op as it can still apply to `page`, or null. Mirrors the Document's
   * checks so a batch never stops at a failing op (ADR 0015, decision 5).
   */
  function applicable(op, page) {
    const strokes = (page && page.strokes) || {};
    const images = (page && page.images) || {};
    const texts = (page && page.texts) || {};
    switch (op.op) {
      case "add_stroke":
        return strokes[op.stroke_id] || !(op.points && op.points.length) ? null : op;
      case "erase_stroke":
      case "replace_stroke_points":
        return strokes[op.stroke_id] ? op : null;
      case "move_strokes":
      case "set_stroke_style": {
        const ids = (op.stroke_ids || []).filter((id) => strokes[id]);
        return ids.length ? { ...op, stroke_ids: ids } : null;
      }
      case "add_image":
        return images[op.image_id] ? null : op;
      case "erase_image":
      case "set_image_lock":
        return images[op.image_id] ? op : null;
      case "transform_image": {
        const im = images[op.image_id];
        return im && !im.locked ? op : null;
      }
      case "add_text":
        return texts[op.text_id] ? null : op;
      case "erase_text":
      case "set_text_lock":
        return texts[op.text_id] ? op : null;
      case "set_text_content":
      case "set_text_style":
      case "transform_text": {
        const t = texts[op.text_id];
        return t && !t.locked ? op : null;
      }
      default:
        return op;
    }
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

  global.ApeSketchHistory = { create, invert, applicable };
})(typeof window !== "undefined" ? window : globalThis);
