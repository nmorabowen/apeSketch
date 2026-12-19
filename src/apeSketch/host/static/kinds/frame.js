/**
 * The "frame" kind on the board (spec item 10): a titled rectangle that holds
 * other objects. Its children are explicit (`children`, ids); moving a frame
 * is the generic `move` op, which carries them; a collapsed frame draws only
 * its title bar and hides them. Mirrors src/apeSketch/kinds/frame.py and
 * ops/frame.py.
 */

import { prepareTextContext, textFontCss } from "../textwrap.js";
import { boxBounds, boxOf, setBox } from "./box.js";
import { adoptable, allErasable, carried, containerOf, snapshotsOf } from "./structure.js";

const TITLE_BAR = 28;
const TITLE_SIZE = 15;
const TITLE_PAD = 8;
const ACCENT = "rgba(47, 93, 80, 0.7)";
const BAND = "rgba(47, 93, 80, 0.08)";
const TITLE_COLOR = "#2f5d50";

function framesOf(page) {
  return (page && page.frames) || {};
}

function bandHeight(frame) {
  return Math.min(TITLE_BAR, frame.height);
}

function bandBounds(frame) {
  return { minX: frame.x, minY: frame.y, maxX: frame.x + frame.width, maxY: frame.y + bandHeight(frame) };
}

function frameBounds(frame) {
  return frame.collapsed ? bandBounds(frame) : boxBounds(frame);
}

function label(frame) {
  const n = (frame.children || []).length;
  return frame.collapsed && n ? `${frame.title || ""} (${n})`.trim() : frame.title || "";
}

function transformOp(id, frame, pageId) {
  return {
    op: "set_frame",
    frame_id: id,
    x: frame.x,
    y: frame.y,
    width: frame.width,
    height: frame.height,
    add: [],
    remove: [],
    page_id: pageId,
  };
}

function frameSnapshot(frame, pageId) {
  // Children, groups and the lock come back through structure.restoreOps /
  // structureOps, once the objects they name exist again.
  return [
    {
      op: "add_frame",
      frame_id: frame.frame_id,
      x: frame.x,
      y: frame.y,
      width: frame.width,
      height: frame.height,
      title: frame.title || "",
      collapsed: !!frame.collapsed,
      children: [],
      author: frame.author || "",
      layer: frame.layer || "frames",
      page_id: pageId,
    },
  ];
}

/** Whether `frameId` sits inside `id` through frames (adding `id` would make a loop). */
function holdsFrame(page, id, frameId) {
  const seen = new Set();
  const todo = [id];
  while (todo.length) {
    const cur = todo.pop();
    if (seen.has(cur)) continue;
    seen.add(cur);
    const f = framesOf(page)[cur];
    if (!f) continue;
    for (const child of f.children || []) {
      if (child === frameId) return true;
      todo.push(child);
    }
  }
  return false;
}

function exists(page, b, id) {
  return !!b.pageObjectOf(page, id);
}

/** Make `ids` children of `frame`, taking each out of the frame it was in. */
function adopt(page, frame, ids) {
  for (const id of ids) {
    const holder = containerOf(page, id);
    if (holder === frame.frame_id) continue;
    if (holder && framesOf(page)[holder]) {
      const list = framesOf(page)[holder].children;
      list.splice(list.indexOf(id), 1);
    }
    frame.children.push(id);
  }
}

export default {
  name: "frame",
  collection: "frames",
  idKey: "frame_id",
  ink: false,
  box: true,

  draw(ctx, frame, b) {
    if (!frame) return;
    const band = bandHeight(frame);
    ctx.save();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = ACCENT;
    if (!frame.collapsed) ctx.strokeRect(frame.x, frame.y, frame.width, frame.height);
    ctx.fillStyle = BAND;
    ctx.fillRect(frame.x, frame.y, frame.width, band);
    ctx.strokeRect(frame.x, frame.y, frame.width, band);
    const text = label(frame);
    if (text && b.textFontsReady) {
      ctx.beginPath();
      ctx.rect(frame.x, frame.y, frame.width, band);
      ctx.clip();
      prepareTextContext(ctx);
      ctx.font = textFontCss(TITLE_SIZE, true, false);
      ctx.fillStyle = TITLE_COLOR;
      ctx.textBaseline = "alphabetic";
      ctx.fillText(text, frame.x + TITLE_PAD, frame.y + band / 2 + TITLE_SIZE * 0.35);
    }
    ctx.restore();
  },

  /** The selection outline: the whole frame, or the title bar when collapsed. */
  bounds: frameBounds,
  /** A marquee picks a frame by its title bar, so one drawn inside it picks what it holds. */
  pickBounds: bandBounds,

  /** The title bar, or the border; the inside belongs to what the frame holds. */
  hit(frame, x, y, radius) {
    const r = Math.max(radius || 0, 4);
    const band = bandBounds(frame);
    if (x >= band.minX - r && x <= band.maxX + r && y >= band.minY - r && y <= band.maxY + r) return true;
    if (frame.collapsed) return false;
    const inOuter = x >= frame.x - r && x <= frame.x + frame.width + r &&
      y >= frame.y - r && y <= frame.y + frame.height + r;
    const inInner = x > frame.x + r && x < frame.x + frame.width - r &&
      y > frame.y + r && y < frame.y + frame.height - r;
    return inOuter && !inInner;
  },

  /** Erasing a frame leaves its children; `{children: true}` erases them too. */
  eraseOp(id, pageId, options) {
    const op = { op: "erase_frame", frame_id: id, page_id: pageId };
    if (options && options.children) op.children = true;
    return op;
  },

  transformOp,

  /** A collapsed frame shows its title bar only: no resize handles until expanded. */
  resizable(frame) {
    return !frame.collapsed;
  },

  lockOp(id, locked, pageId) {
    return { op: "set_lock", ids: [id], locked, page_id: pageId };
  },

  styleOps() {
    return [];
  },

  /** What the frame carries when it moves, and hides when collapsed (structure.js). */
  children(frame) {
    return frame.children || [];
  },
  hides(frame) {
    return frame.collapsed ? frame.children || [] : [];
  },
  /** An object left the page: it leaves the frame too (Page.remove's forget). */
  forget(frame, id) {
    const at = (frame.children || []).indexOf(id);
    if (at >= 0) frame.children.splice(at, 1);
  },

  /** A selection drag: follow it locally, then one relative `move` (which carries the children). */
  move: {
    capture(frame) {
      return frame && !frame.locked ? boxOf(frame) : null;
    },
    apply(frame, snap, dx, dy) {
      setBox(frame, { x: snap.x + dx, y: snap.y + dy, width: snap.width, height: snap.height });
    },
    commit(entries, objs, pageId, dx, dy) {
      if (!entries.length) return [];
      for (const [id, snap] of entries) if (objs[id]) setBox(objs[id], snap);
      return [{ op: "move", ids: entries.map(([id]) => id), dx, dy, page_id: pageId }];
    },
    before(snap) {
      return snap;
    },
  },

  ops: {
    add_frame(page, op, b) {
      const children = op.children || [];
      // The host refuses an unknown child, and one taken from a locked frame.
      if (!children.every((id) => exists(page, b, id) && adoptable(page, id, op.frame_id))) return;
      const frame = {
        frame_id: op.frame_id,
        x: op.x || 0,
        y: op.y || 0,
        width: op.width,
        height: op.height,
        title: op.title || "",
        collapsed: !!op.collapsed,
        children: [],
        author: op.author || "",
        layer: op.layer || "frames",
        locked: false,
      };
      if (!b.pushZ(page, op.frame_id, "frame", frame)) return;
      adopt(page, frame, children);
      if (children.length) {
        // Directly below the lowest child, as the host places it.
        const order = page.z_order.filter((id) => id !== op.frame_id);
        const lowest = Math.min(...children.map((id) => order.indexOf(id)));
        order.splice(lowest, 0, op.frame_id);
        b.setZOrder(page, order);
      }
    },
    set_frame(page, op, b) {
      const frame = framesOf(page)[op.frame_id];
      if (!frame || frame.locked) return;
      const add = op.add || [];
      const remove = op.remove || [];
      if (!remove.every((id) => frame.children.includes(id))) return;
      const ok = (id) => exists(page, b, id) && id !== op.frame_id && !holdsFrame(page, id, op.frame_id) &&
        adoptable(page, id, op.frame_id);
      if (!add.every(ok)) return;
      adopt(page, frame, add);
      frame.children = frame.children.filter((id) => !remove.includes(id));
      for (const key of ["title", "collapsed", "x", "y", "width", "height"]) {
        if (op[key] != null) frame[key] = op[key];
      }
      b.touchZ();
    },
    erase_frame(page, op, b) {
      if (!framesOf(page)[op.frame_id]) return;
      const doomed = op.children ? carried(page, [op.frame_id]) : [op.frame_id];
      // A locked object among them, or a frame held by a locked frame, refuses it (as the host).
      if (!allErasable(page, doomed)) return;
      for (const id of doomed) b.removeObject(page, id);
    },
  },

  undo: {
    snapshot: frameSnapshot,
    invert: {
      add_frame(op, page, pageId) {
        const out = [{ op: "erase_frame", frame_id: op.frame_id, page_id: pageId }];
        for (const id of op.children || []) {
          const holder = containerOf(page, id);
          if (holder) out.push({ op: "set_frame", frame_id: holder, add: [id], remove: [], page_id: pageId });
        }
        return out;
      },
      set_frame(op, page, pageId) {
        const frame = framesOf(page)[op.frame_id];
        if (!frame || frame.locked) return [];
        const children = frame.children || [];
        const back = { op: "set_frame", frame_id: op.frame_id, add: [], remove: [], page_id: pageId };
        for (const key of ["title", "collapsed", "x", "y", "width", "height"]) {
          if (op[key] != null) back[key] = frame[key];
        }
        const extra = [];
        for (const id of op.add || []) {
          if (children.includes(id)) continue;
          back.remove.push(id);
          const holder = containerOf(page, id);
          if (holder) extra.push({ op: "set_frame", frame_id: holder, add: [id], remove: [], page_id: pageId });
        }
        for (const id of op.remove || []) if (children.includes(id)) back.add.push(id);
        return [back, ...extra];
      },
      erase_frame(op, page, pageId) {
        // history.js puts them back in place, in their frames and groups (restoreOps).
        if (!framesOf(page)[op.frame_id]) return [];
        const doomed = op.children ? carried(page, [op.frame_id]) : [op.frame_id];
        return snapshotsOf(page, doomed, pageId);
      },
    },
    applicable: {
      add_frame(op, page) {
        if (framesOf(page)[op.frame_id]) return null;
        const children = (op.children || []).filter(
          (id) => carried(page, [id]).length && adoptable(page, id, op.frame_id)
        );
        return { ...op, children };
      },
      set_frame(op, page) {
        const frame = framesOf(page)[op.frame_id];
        if (!frame || frame.locked) return null;
        const add = (op.add || []).filter(
          (id) => carried(page, [id]).length && id !== op.frame_id && !holdsFrame(page, id, op.frame_id) &&
            adoptable(page, id, op.frame_id)
        );
        const remove = (op.remove || []).filter((id) => (frame.children || []).includes(id));
        return { ...op, add, remove };
      },
      erase_frame(op, page) {
        if (!framesOf(page)[op.frame_id]) return null;
        const doomed = op.children ? carried(page, [op.frame_id]) : [op.frame_id];
        return allErasable(page, doomed) ? op : null;
      },
    },
  },
};
