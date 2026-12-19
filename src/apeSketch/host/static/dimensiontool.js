/**
 * The dimension tool, the set-scale tool and dimension point editing on the
 * board (spec item 18).
 *
 * Dimension tool: press on the first point and drag to the second (or click
 * one, then the other), then move to pull the dimension line off the measured
 * segment and click to place it. A point over an object binds to it at the
 * fractions (u, v) of its box, snapping to its corners, edge midpoints and
 * centre near them; a frame binds only near its edge, a stroke only on it;
 * connectors, scales and dimensions take no point. Release sends one
 * add_dimension with the tool's defaults.
 *
 * Set-scale tool: drag a line over something of known length; the dimension
 * panel asks for the length (`deps.askLength`), and `applyLength` sends the
 * calibration: set_scale on the scale of the image the line lies on, or
 * add_scale bound to that image; with no image, set_scale on the page scale,
 * or add_scale free.
 *
 * Select tool: a selected dimension shows a handle on each point and one on
 * its text. Dragging a point binds or frees it (set_dimension start / end);
 * dragging the text handle sets the offset.
 *
 * board.js owns the pointer events, the selection and the sending; this module
 * keeps the gestures and draws their overlay. Measuring is kinds/dimension.js
 * and kinds/measure.js.
 */

import Kinds from "./kinds/index.js";
import { dimensionPoints, endDict, isBound, measured } from "./kinds/dimension.js";
import * as M from "./kinds/measure.js";

const CREATE_MIN_PX = 8;
const SNAP_PX = 8;
const HANDLE_PX = 7;
const ACCENT = "rgba(47, 93, 80, 0.9)";
const ACCENT_SOFT = "rgba(47, 93, 80, 0.12)";
const NO_POINT = new Set(["connector", "scale", "dimension"]);

/** Snap a fraction to 0, 0.5 or 1 when within `tol` of it. */
export function snapFraction(f, tol) {
  for (const t of [0, 0.5, 1]) if (Math.abs(f - t) <= tol) return t;
  return Math.min(1, Math.max(0, f));
}

/** The signed offset of `p` from the line p1 -> p2 (measure.js: positive is above, drawn left to right). */
export function offsetFrom(p1, p2, p) {
  const g = M.dimensionGeometry(p1, p2, 0);
  return (p[0] - p1[0]) * g.nx + (p[1] - p1[1]) * g.ny;
}

/** The image whose box holds both points (topmost first), skipping `hidden`; or null. */
export function imageUnder(page, p1, p2, hidden = new Set()) {
  const order = (page && page.z_order) || [];
  for (let i = order.length - 1; i >= 0; i--) {
    const id = order[i];
    const image = page.images && page.images[id];
    if (!image || hidden.has(id)) continue;
    const holds = (p) => p[0] >= image.x && p[0] <= image.x + image.width && p[1] >= image.y && p[1] <= image.y + image.height;
    if (holds(p1) && holds(p2)) return id;
  }
  return null;
}

/**
 * Why a line p1 -> p2 of `metres` cannot calibrate a scale, in plain words, or
 * null when it can: the host takes a length up to WIRE_NUMBER_MAX metres and a
 * scale from PX_PER_M_MIN to PX_PER_M_MAX px per metre (kinds/scale.py).
 */
export function calibrationProblem(p1, p2, metres) {
  if (!(metres > 0) || !Number.isFinite(metres) || metres > M.WIRE_NUMBER_MAX) {
    return "that length cannot be used: type a positive length";
  }
  const pxPerM = M.pageLength(p1, p2) / metres;
  if (pxPerM < M.PX_PER_M_MIN) {
    return `that scale is too small (under ${M.PX_PER_M_MIN} px per metre): draw a longer line or type a shorter length`;
  }
  if (!(pxPerM <= M.PX_PER_M_MAX)) {
    return `that scale is too large (over ${M.PX_PER_M_MAX} px per metre): draw a shorter line or type a longer length`;
  }
  return null;
}

/**
 * The op that calibrates with a line p1 -> p2 of `metres` (see the module):
 * {op, …} ready to send, given the page and the new scale's id.
 */
export function calibrationOp(page, p1, p2, metres, units, newId, pageId, hidden) {
  const imageId = imageUnder(page, p1, p2, hidden);
  const scales = Object.values((page && page.scales) || {});
  const base = { ref_points: [p1, p2], ref_length: metres, page_id: pageId };
  if (units) base.units = units;
  if (imageId) {
    const held = scales.find((s) => s.image_id === imageId);
    if (held) return { op: "set_scale", scale_id: held.scale_id, ...base };
    return { op: "add_scale", scale_id: newId, image_id: imageId, ...base };
  }
  const order = (page && page.z_order) || [];
  const free = scales
    .filter((s) => s.image_id == null)
    .sort((a, b) => order.indexOf(a.scale_id) - order.indexOf(b.scale_id))[0];
  if (free) return { op: "set_scale", scale_id: free.scale_id, ...base };
  return { op: "add_scale", scale_id: newId, ...base };
}

/**
 * @param {object} deps
 * @param {() => object|null} deps.page
 * @param {() => string} deps.pageId
 * @param {() => number} deps.scale              view scale (screen px per page px)
 * @param {(page: object) => Set<string>} deps.hidden
 * @param {(op: object) => void} deps.sendOp
 * @param {() => string} deps.author
 * @param {() => object} deps.defaults           the dimension tool's style defaults
 * @param {(id: string) => void} deps.created    a dimension was added
 * @param {(line: {p1, p2, px}) => void} deps.askLength   a calibration line is drawn
 * @param {(msg: string) => void} deps.status
 * @param {() => void} deps.overlay
 * @param {() => void} deps.redraw
 */
export function createDimensionTool(deps) {
  const pageId = () => (deps.pageId ? deps.pageId() : "p0");
  let make = null; // {mode: "dimension"|"scale", phase, pointerId, a, b, cur, offset}
  let pending = null; // a drawn calibration line waiting for its length {p1, p2}
  let edit = null; // a selected dimension's point or offset being dragged
  let hover = null; // {id, box, point} under the pointer

  function reach(px) {
    return px / Math.max(deps.scale(), 1e-6);
  }

  /** The binding a point at (x, y) would take, or null (free): {id, box, u, v, point}. */
  function pointAt(page, x, y, exclude = null) {
    if (!page) return null;
    const order = Array.isArray(page.z_order) ? page.z_order : [];
    const hidden = deps.hidden(page);
    const r = reach(6);
    for (let i = order.length - 1; i >= 0; i--) {
      const id = order[i];
      if (id === exclude || hidden.has(id)) continue;
      const kind = Kinds.kindOf(page, id);
      if (!kind || NO_POINT.has(kind.name)) continue;
      const box = Kinds.objectBounds(page, id);
      if (!box) continue;
      if (x < box.minX - r || x > box.maxX + r || y < box.minY - r || y > box.maxY + r) continue;
      if (kind.ink && !kind.hit(page[kind.collection][id], x, y, reach(8))) continue;
      const w = box.maxX - box.minX;
      const h = box.maxY - box.minY;
      const u = w > 0 ? snapFraction((x - box.minX) / w, reach(SNAP_PX) / w) : 0.5;
      const v = h > 0 ? snapFraction((y - box.minY) / h, reach(SNAP_PX) / h) : 0.5;
      if (kind.name === "frame" && u !== 0 && u !== 1 && v !== 0 && v !== 1) continue;
      return { id, box, u, v, point: M.boxPoint(box, u, v) };
    }
    return null;
  }

  function endFor(binding, p) {
    return binding ? { object_id: binding.id, u: binding.u, v: binding.v } : { x: p.x, y: p.y };
  }

  function pointOf(binding, p) {
    return binding ? binding.point : [p.x, p.y];
  }

  // ---------------------------------------------------------------- making one

  function begin(p, pointerId, mode = "dimension") {
    const page = deps.page();
    if (make && make.mode === mode && make.phase === "second") {
      // Click-click: this press is the second point.
      const b = mode === "dimension" ? pointAt(page, p.x, p.y) : null;
      make.b = { binding: b, at: pointOf(b, p), end: endFor(b, p) };
      make.phase = "release";
      make.pointerId = pointerId;
      deps.overlay();
      return;
    }
    if (make && make.phase === "offset") {
      finishDimension();
      return;
    }
    pending = null;
    const a = mode === "dimension" ? pointAt(page, p.x, p.y) : null;
    make = { mode, phase: "drag", pointerId, a: { binding: a, at: pointOf(a, p), end: endFor(a, p) }, b: null, cur: p, x0: p.x, y0: p.y, offset: 0 };
    hover = a;
    deps.status(mode === "dimension" ? "drag to the second point, or click it" : "drag over a known length");
    deps.overlay();
  }

  function point(p) {
    const page = deps.page();
    if (!make) {
      hover = pointAt(page, p.x, p.y);
      deps.overlay();
      return;
    }
    make.cur = p;
    if (make.phase === "offset") {
      make.offset = offsetFrom(make.a.at, make.b.at, [p.x, p.y]);
      hover = null;
    } else if (make.mode === "dimension") {
      hover = pointAt(page, p.x, p.y);
    }
    deps.overlay();
  }

  function release() {
    if (!make) return;
    const page = deps.page();
    if (make.phase === "drag") {
      const moved = Math.hypot(make.cur.x - make.x0, make.cur.y - make.y0);
      if (moved < reach(CREATE_MIN_PX)) {
        make.phase = "second"; // a click: wait for the second point
        deps.status(make.mode === "dimension" ? "click the second point" : "click the line's other end");
        return;
      }
      const b = make.mode === "dimension" ? pointAt(page, make.cur.x, make.cur.y) : null;
      make.b = { binding: b, at: pointOf(b, make.cur), end: endFor(b, make.cur) };
    }
    if (make.mode === "scale") {
      const line = { p1: make.a.at, p2: make.b.at };
      make = null;
      hover = null;
      const px = M.pageLength(line.p1, line.p2);
      if (px < reach(CREATE_MIN_PX)) {
        deps.status("draw a longer line");
        deps.overlay();
        return;
      }
      pending = line;
      deps.askLength({ ...line, px });
      deps.status("type the line's length");
      deps.overlay();
      return;
    }
    make.phase = "offset";
    make.offset = 0;
    hover = null;
    deps.status("move to place the dimension line, click to finish");
    deps.overlay();
  }

  function finishDimension() {
    const d = make;
    make = null;
    hover = null;
    deps.overlay();
    if (!d || !d.b) return null;
    const id = `d-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    deps.sendOp({
      op: "add_dimension",
      dimension_id: id,
      start: d.a.end,
      end: d.b.end,
      offset: Math.round(d.offset * 100) / 100,
      ...deps.defaults(),
      author: deps.author(),
      page_id: pageId(),
    });
    deps.created(id);
    return id;
  }

  /** The dimension panel's answer to askLength: send the calibration (null drops the line). */
  function applyLength(metres, units) {
    const line = pending;
    pending = null;
    deps.overlay();
    if (!line || !(metres > 0)) return null;
    const why = calibrationProblem(line.p1, line.p2, metres);
    if (why) {
      deps.status(why); // said here, rather than a refusal from the host that resyncs the board
      return null;
    }
    const page = deps.page();
    const id = `sc-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    const op = calibrationOp(page, line.p1, line.p2, metres, units, id, pageId(), deps.hidden(page));
    deps.sendOp({ ...op, ...(op.op === "add_scale" ? { author: deps.author() } : {}) });
    deps.status(op.op === "add_scale" ? "scale set" : "scale recalibrated");
    return op;
  }

  // ---------------------------------------------------------------- editing a selected one

  function handlesOf(page, dim) {
    const [p1, p2] = dimensionPoints(dim, page);
    const g = M.dimensionGeometry(p1, p2, Number(dim.offset) || 0);
    return { start: p1, end: p2, offset: g.mid };
  }

  function beginEdit(p, pointerId, id) {
    const page = deps.page();
    const dim = page && page.dimensions ? page.dimensions[id] : null;
    if (!dim) return false;
    const handles = handlesOf(page, dim);
    const r = reach(HANDLE_PX + 3);
    const which = ["offset", "start", "end"].find((n) => Math.hypot(handles[n][0] - p.x, handles[n][1] - p.y) <= r);
    if (!which) return false;
    if (dim.locked) {
      deps.status("dimension locked");
      return true;
    }
    edit = { pointerId, id, which, orig: which === "offset" ? dim.offset || 0 : endDict(dim[which]) };
    return true;
  }

  function moveEdit(p) {
    const page = deps.page();
    const dim = page && page.dimensions ? page.dimensions[edit.id] : null;
    if (!dim) {
      edit = null;
      return;
    }
    if (edit.which === "offset") {
      const [p1, p2] = dimensionPoints(dim, page);
      dim.offset = offsetFrom(p1, p2, [p.x, p.y]);
      hover = null;
    } else {
      const binding = pointAt(page, p.x, p.y);
      hover = binding;
      dim[edit.which] = endFor(binding, p); // a live preview; the release puts it back
    }
    deps.redraw();
    deps.overlay();
  }

  function finishEdit() {
    const g = edit;
    edit = null;
    hover = null;
    deps.overlay();
    const page = deps.page();
    const dim = page && page.dimensions ? page.dimensions[g.id] : null;
    if (!dim) return;
    const next = g.which === "offset" ? Math.round((Number(dim.offset) || 0) * 100) / 100 : dim[g.which];
    dim[g.which] = g.orig;
    if (JSON.stringify(next) === JSON.stringify(g.orig)) {
      deps.redraw();
      return;
    }
    deps.sendOp({ op: "set_dimension", dimension_id: g.id, [g.which]: next, page_id: pageId() });
    if (g.which !== "offset") deps.status(isBound(next) ? "point bound" : "point free");
  }

  // ---------------------------------------------------------------- overlay

  function drawBinding(octx, binding) {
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
    const r = 3 / s;
    octx.fillStyle = "#ffffff";
    for (const u of [0, 0.5, 1]) {
      for (const v of [0, 0.5, 1]) {
        const [x, y] = M.boxPoint(box, u, v);
        octx.beginPath();
        octx.arc(x, y, r, 0, Math.PI * 2);
        octx.fill();
        octx.stroke();
      }
    }
    octx.beginPath();
    octx.arc(binding.point[0], binding.point[1], r * 1.8, 0, Math.PI * 2);
    octx.fillStyle = ACCENT;
    octx.fill();
    octx.restore();
  }

  function drawLine(octx, p1, p2, label) {
    const s = deps.scale();
    octx.save();
    octx.strokeStyle = ACCENT;
    octx.fillStyle = ACCENT;
    octx.lineWidth = 2 / s;
    octx.setLineDash([6 / s, 4 / s]);
    octx.beginPath();
    octx.moveTo(p1[0], p1[1]);
    octx.lineTo(p2[0], p2[1]);
    octx.stroke();
    octx.setLineDash([]);
    for (const p of [p1, p2]) {
      octx.beginPath();
      octx.arc(p[0], p[1], 3.5 / s, 0, Math.PI * 2);
      octx.fill();
    }
    if (label) {
      octx.font = `${12 / s}px system-ui, sans-serif`;
      octx.fillText(label, (p1[0] + p2[0]) / 2 + 6 / s, (p1[1] + p2[1]) / 2 - 6 / s);
    }
    octx.restore();
  }

  /** The dimension (or calibration line) being made, with the length it will show. */
  function drawGhost(octx) {
    const page = deps.page();
    if (!page) return;
    const defaults = deps.defaults();
    const second = make.phase === "drag" || make.phase === "second" ? { x: make.cur.x, y: make.cur.y } : make.b.end;
    // Not on the page: measured against the page directly (kinds/dimension.js reads the page given).
    const ghost = { dimension_id: "", ...defaults, start: make.a.end, end: second, offset: make.phase === "offset" ? make.offset : 0 };
    const found = measured(ghost, page);
    if (make.mode === "scale") {
      drawLine(octx, found.p1, found.p2, M.formatPx(found.px, 0));
    } else if (make.phase !== "offset") {
      drawLine(octx, found.p1, found.p2, found.text);
    } else {
      octx.save();
      octx.globalAlpha = 0.75;
      drawGhostDimension(octx, ghost, page);
      octx.restore();
    }
  }

  function drawGhostDimension(octx, ghost, page) {
    const found = measured(ghost, page);
    const g = M.dimensionGeometry(found.p1, found.p2, ghost.offset);
    const s = deps.scale();
    octx.strokeStyle = ACCENT;
    octx.fillStyle = ACCENT;
    octx.lineWidth = Math.max(1.25 / s, ghost.width || 1.25);
    octx.beginPath();
    for (const [p, q] of [...g.ext, [g.a, g.b]]) {
      octx.moveTo(p[0], p[1]);
      octx.lineTo(q[0], q[1]);
    }
    octx.stroke();
    for (const mark of M.endMarks(ghost.style || "arrow", ghost.width || 1.25, g)) {
      octx.beginPath();
      if (mark.shape === "polygon") {
        octx.moveTo(mark.points[0][0], mark.points[0][1]);
        for (const p of mark.points.slice(1)) octx.lineTo(p[0], p[1]);
        octx.closePath();
        octx.fill();
      } else if (mark.shape === "line") {
        octx.moveTo(mark.points[0][0], mark.points[0][1]);
        octx.lineTo(mark.points[1][0], mark.points[1][1]);
        octx.stroke();
      } else {
        octx.arc(mark.points[0][0], mark.points[0][1], mark.r, 0, Math.PI * 2);
        octx.fill();
      }
    }
    octx.translate(g.mid[0], g.mid[1]);
    octx.rotate(g.angle);
    octx.font = `${ghost.text_size || 14}px system-ui, sans-serif`;
    octx.textAlign = "center";
    octx.fillText(found.text, 0, -M.TEXT_GAP);
  }

  function drawHandles(octx, id) {
    const page = deps.page();
    const dim = page && page.dimensions ? page.dimensions[id] : null;
    if (!dim) return;
    const handles = handlesOf(page, dim);
    const s = deps.scale();
    const r = HANDLE_PX / s;
    octx.save();
    octx.lineWidth = 1.5 / s;
    octx.strokeStyle = ACCENT;
    for (const name of ["start", "end"]) {
      const at = handles[name];
      octx.beginPath();
      octx.arc(at[0], at[1], r, 0, Math.PI * 2);
      octx.fillStyle = isBound(dim[name]) ? ACCENT : "#ffffff";
      octx.fill();
      octx.stroke();
    }
    const at = handles.offset;
    octx.fillStyle = "#ffffff";
    octx.fillRect(at[0] - r * 0.8, at[1] - r * 0.8, r * 1.6, r * 1.6);
    octx.strokeRect(at[0] - r * 0.8, at[1] - r * 0.8, r * 1.6, r * 1.6);
    octx.restore();
  }

  function cancel() {
    if (edit) {
      const page = deps.page();
      const dim = page && page.dimensions ? page.dimensions[edit.id] : null;
      if (dim) dim[edit.which] = edit.orig;
      edit = null;
      hover = null;
      deps.redraw();
      deps.overlay();
      return true;
    }
    if (make || pending) {
      make = null;
      pending = null;
      hover = null;
      deps.overlay();
      return true;
    }
    if (hover) {
      hover = null;
      deps.overlay();
    }
    return false;
  }

  return {
    /** The tool's pointer down: `mode` "dimension" or "scale". */
    begin,
    /** Select tool: begin dragging a point or the text of the selected dimension `id`. */
    beginEdit,
    /** Pointer move: true when a gesture of this module took it. */
    move(p, pointerId, toolActive) {
      if (edit && edit.pointerId === pointerId) {
        moveEdit(p);
        return true;
      }
      if (make) {
        point(p);
        return make.phase !== "second" && make.phase !== "offset" ? make.pointerId === pointerId : true;
      }
      if (toolActive === "dimension") point(p);
      else if (hover) {
        hover = null;
        deps.overlay();
      }
      return false;
    },
    /** Pointer up: true when a gesture of this module took it. */
    up(pointerId) {
      if (edit && edit.pointerId === pointerId) {
        finishEdit();
        return true;
      }
      if (make && make.pointerId === pointerId && (make.phase === "drag" || make.phase === "release")) {
        release();
        return true;
      }
      return false;
    },
    applyLength,
    /** The calibration line waiting for its length, or null. */
    pendingLine: () => (pending ? { ...pending, px: M.pageLength(pending.p1, pending.p2) } : null),
    cancel,
    busy: () => !!(make || edit),
    showing: () => !!(make || edit || hover || pending),
    draw(octx, selectedId) {
      if (hover) drawBinding(octx, hover);
      if (make) drawGhost(octx);
      if (pending) drawLine(octx, pending.p1, pending.p2, "");
      if (selectedId) drawHandles(octx, selectedId);
    },
  };
}
