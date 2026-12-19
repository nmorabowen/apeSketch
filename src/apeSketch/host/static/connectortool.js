/**
 * The connector tool and end editing on the board (spec item 8).
 *
 * Connector tool: press on an object (or on empty paper) and drag to another
 * object (or to empty paper). Over an object the overlay shows its side
 * anchors; near an edge the end binds to that side at the nearest quarter,
 * inside the box it binds with side "auto". A frame binds only near its edge
 * (inside it is room to draw in); a stroke only when the pointer is on it.
 * Release sends one add_connector with the tool's defaults.
 *
 * Select tool: a selected connector shows a handle on each end. Dragging a
 * handle onto an object binds that end, off it frees the end; release sends
 * one set_connector_ends (its undo puts the end back).
 *
 * board.js owns the pointer events, the selection and the sending; this module
 * keeps the gestures and draws their overlay. Everything about routing and
 * binding is kinds/connector.js.
 */

import Kinds from "./kinds/index.js";
import { anchorAt, endAt, isBound, routed, sideAnchorPoints } from "./kinds/connector.js";

const CREATE_MIN_PX = 8;
const HANDLE_PX = 7;
const ACCENT = "rgba(47, 93, 80, 0.9)";
const ACCENT_SOFT = "rgba(47, 93, 80, 0.12)";

/**
 * @param {object} deps
 * @param {() => object|null} deps.page          the active page
 * @param {() => string} [deps.pageId]       the active page's id (spec item 17; default p0)
 * @param {() => number} deps.scale              view scale (screen px per page px)
 * @param {(page: object) => Set<string>} deps.hidden   ids a collapsed frame hides
 * @param {(op: object) => void} deps.sendOp     record undo, apply, send
 * @param {() => string} deps.author
 * @param {() => object} deps.defaults           the tool's style defaults
 * @param {(id: string) => void} deps.created    a connector was added
 * @param {(msg: string) => void} deps.status
 * @param {() => void} deps.overlay              schedule an overlay paint
 * @param {() => void} deps.redraw               schedule a board paint
 */
export function createConnectorTool(deps) {
  const pageId = () => (deps.pageId ? deps.pageId() : "p0");
  let drag = null; // the tool's create drag
  let endDrag = null; // a selected connector's end being moved
  let hover = null; // the object the tool points at, with the anchor it offers

  function reach(px) {
    return px / Math.max(deps.scale(), 1e-6);
  }

  /** The object an end at (x, y) would bind to, and how: {id, box, side, anchor, point}. */
  function bindingAt(page, x, y, exclude = null) {
    if (!page) return null;
    const order = Array.isArray(page.z_order) ? page.z_order : [];
    const hidden = deps.hidden(page);
    const r = reach(6);
    for (let i = order.length - 1; i >= 0; i--) {
      const id = order[i];
      if (id === exclude || hidden.has(id)) continue;
      const kind = Kinds.kindOf(page, id);
      if (!kind || kind.name === "connector") continue;
      const box = Kinds.objectBounds(page, id);
      if (!box) continue;
      const inside = x >= box.minX - r && x <= box.maxX + r && y >= box.minY - r && y <= box.maxY + r;
      if (!inside) continue;
      if (kind.ink && !kind.hit(page[kind.collection][id], x, y, reach(8))) continue;
      const anchor = anchorAt(box, x, y);
      if (kind.name === "frame" && anchor.side === "auto") continue;
      return { id, box, ...anchor };
    }
    return null;
  }

  function endFor(binding, x, y) {
    return binding
      ? { object_id: binding.id, side: binding.side, anchor: binding.anchor }
      : { x, y };
  }

  function sameEnd(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  // ---------------------------------------------------------------- the tool

  function begin(p, pointerId) {
    const page = deps.page();
    const binding = bindingAt(page, p.x, p.y);
    drag = { pointerId, start: endFor(binding, p.x, p.y), startBinding: binding, x0: p.x, y0: p.y, cur: p, target: null };
    hover = binding;
    deps.status(binding ? "drag to an object or to empty space" : "drag from here to an object");
    deps.overlay();
  }

  function pointTool(p) {
    const page = deps.page();
    const next = bindingAt(page, p.x, p.y, drag && drag.startBinding ? drag.startBinding.id : null);
    if (drag) {
      drag.cur = p;
      drag.target = next;
    }
    hover = next;
    deps.overlay();
  }

  function finish() {
    const d = drag;
    drag = null;
    hover = null;
    deps.overlay();
    if (!d) return null;
    const moved = Math.hypot(d.cur.x - d.x0, d.cur.y - d.y0);
    if (moved < reach(CREATE_MIN_PX) && !d.target) {
      deps.status("drag from an object to another, or to empty space");
      return null;
    }
    const id = `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    deps.sendOp({
      op: "add_connector",
      connector_id: id,
      start: d.start,
      end: endFor(d.target, d.cur.x, d.cur.y),
      ...deps.defaults(),
      author: deps.author(),
      page_id: pageId(),
    });
    deps.created(id);
    return id;
  }

  // ---------------------------------------------------------------- moving an end

  /** Start dragging an end of the selected connector `id` when (x, y) is on its handle. */
  function beginEnd(p, pointerId, id) {
    const page = deps.page();
    const conn = page && page.connectors ? page.connectors[id] : null;
    if (!conn) return false;
    const which = endAt(conn, p.x, p.y, reach(HANDLE_PX + 3), page);
    if (!which) return false;
    if (conn.locked) {
      deps.status("connector locked");
      return true;
    }
    endDrag = { pointerId, id, which, orig: JSON.parse(JSON.stringify(conn[which])) };
    return true;
  }

  function moveEnd(p) {
    const page = deps.page();
    const conn = page && page.connectors ? page.connectors[endDrag.id] : null;
    if (!conn) {
      endDrag = null;
      return;
    }
    const binding = bindingAt(page, p.x, p.y, endDrag.id);
    hover = binding;
    // A live preview in the board's copy; the release puts it back and sends the op.
    conn[endDrag.which] = endFor(binding, p.x, p.y);
    deps.redraw();
    deps.overlay();
  }

  function finishEnd() {
    const g = endDrag;
    endDrag = null;
    hover = null;
    const page = deps.page();
    const conn = page && page.connectors ? page.connectors[g.id] : null;
    deps.overlay();
    if (!conn) return;
    const next = conn[g.which];
    conn[g.which] = g.orig;
    if (sameEnd(next, g.orig)) {
      deps.redraw();
      return;
    }
    deps.sendOp({ op: "set_connector_ends", connector_id: g.id, [g.which]: next, page_id: pageId() });
    deps.status(isBound(next) ? "end bound" : "end free");
  }

  // ---------------------------------------------------------------- overlay

  function drawAnchors(octx, binding) {
    const s = deps.scale();
    const box = binding.box;
    octx.save();
    octx.strokeStyle = ACCENT;
    octx.fillStyle = ACCENT_SOFT;
    octx.lineWidth = 1.5 / s;
    octx.setLineDash([4 / s, 3 / s]);
    octx.fillRect(box.minX, box.minY, box.maxX - box.minX, box.maxY - box.minY);
    octx.strokeRect(box.minX, box.minY, box.maxX - box.minX, box.maxY - box.minY);
    octx.setLineDash([]);
    const r = 3.5 / s;
    for (const side of ["top", "right", "bottom", "left"]) {
      for (const [x, y] of sideAnchorPoints(box, side, [0.25, 0.5, 0.75])) {
        octx.beginPath();
        octx.arc(x, y, r, 0, Math.PI * 2);
        octx.fillStyle = "#ffffff";
        octx.fill();
        octx.stroke();
      }
    }
    if (binding.point) {
      octx.beginPath();
      octx.arc(binding.point[0], binding.point[1], r * 1.6, 0, Math.PI * 2);
      octx.fillStyle = ACCENT;
      octx.fill();
    }
    octx.restore();
  }

  function drawPreview(octx) {
    const page = deps.page();
    const ghost = {
      ...deps.defaults(),
      start: drag.start,
      end: endFor(drag.target, drag.cur.x, drag.cur.y),
    };
    const { points } = routed(ghost, page);
    const s = deps.scale();
    octx.save();
    octx.strokeStyle = ACCENT;
    octx.lineWidth = Math.max(1.5 / s, ghost.width || 2);
    octx.lineCap = "round";
    octx.lineJoin = "round";
    octx.setLineDash([6 / s, 4 / s]);
    octx.beginPath();
    octx.moveTo(points[0][0], points[0][1]);
    for (let i = 1; i < points.length; i++) octx.lineTo(points[i][0], points[i][1]);
    octx.stroke();
    octx.restore();
  }

  /** The handles of a selected connector's ends: filled when bound, hollow when free. */
  function drawHandles(octx, id) {
    const page = deps.page();
    const conn = page && page.connectors ? page.connectors[id] : null;
    if (!conn) return;
    const { points } = routed(conn, page);
    const s = deps.scale();
    const r = HANDLE_PX / s;
    octx.save();
    octx.lineWidth = 1.5 / s;
    octx.strokeStyle = ACCENT;
    for (const [name, at] of [["start", points[0]], ["end", points[points.length - 1]]]) {
      octx.beginPath();
      octx.arc(at[0], at[1], r, 0, Math.PI * 2);
      octx.fillStyle = isBound(conn[name]) ? ACCENT : "#ffffff";
      octx.fill();
      octx.stroke();
    }
    octx.restore();
  }

  return {
    /** The tool's pointer down. */
    begin,
    /** Select tool: begin moving an end of the selected connector, if (x, y) is on a handle. */
    beginEnd,
    /** Pointer move: true when a gesture of this module took it. Hover with the tool shows anchors. */
    move(p, pointerId, toolActive) {
      if (endDrag && endDrag.pointerId === pointerId) {
        moveEnd(p);
        return true;
      }
      if (drag && drag.pointerId === pointerId) {
        pointTool(p);
        return true;
      }
      if (toolActive) pointTool(p);
      else if (hover) {
        hover = null;
        deps.overlay();
      }
      return false;
    },
    /** Pointer up: true when a gesture of this module took it. */
    up(pointerId) {
      if (endDrag && endDrag.pointerId === pointerId) {
        finishEnd();
        return true;
      }
      if (drag && drag.pointerId === pointerId) {
        finish();
        return true;
      }
      return false;
    },
    /** Escape: drop the gesture in progress (an end goes back). True when there was one. */
    cancel() {
      if (endDrag) {
        const page = deps.page();
        const conn = page && page.connectors ? page.connectors[endDrag.id] : null;
        if (conn) conn[endDrag.which] = endDrag.orig;
        endDrag = null;
        hover = null;
        deps.redraw();
        deps.overlay();
        return true;
      }
      if (drag) {
        drag = null;
        hover = null;
        deps.overlay();
        return true;
      }
      if (hover) {
        hover = null;
        deps.overlay();
      }
      return false;
    },
    busy: () => !!(drag || endDrag),
    /** Anything to paint (the overlay skips its work when nothing is). */
    showing: () => !!(drag || endDrag || hover),
    /** Paint the overlay (page space): anchors, the preview, the selected connector's handles. */
    draw(octx, selectedId) {
      if (hover) drawAnchors(octx, hover);
      if (drag) drawPreview(octx);
      if (selectedId) drawHandles(octx, selectedId);
    },
  };
}
