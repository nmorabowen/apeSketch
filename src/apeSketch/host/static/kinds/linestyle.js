/**
 * Line styles and arrow heads, shared by every kind that draws a line.
 *
 * The geometry mirrors src/apeSketch/kinds/_render.py (dash_array, head_parts,
 * end_direction), so the board and the exports agree. Strokes use it now;
 * connectors reuse the same helpers.
 *
 * Vocabulary: dash "solid" | "dashed" | "dotted" | "dashdot" (pattern lengths
 * scale with the stroke width); head "none" | "arrow" | "triangle" | "dot" |
 * "bar" (size scales with the stroke width).
 */

export const DASHES = Object.freeze(["solid", "dashed", "dotted", "dashdot"]);
export const HEADS = Object.freeze(["none", "arrow", "triangle", "dot", "bar"]);
const HEAD_SCALE = 4;

/** On/off lengths of `dash` for a line `width` wide; [] is solid. */
export function dashArray(dash, width) {
  const w = Math.max(width, 1);
  if (dash === "dashed") return [4 * w, 3 * w];
  if (dash === "dotted") return [0.01, 2 * w];
  if (dash === "dashdot") return [4 * w, 2 * w, 0.01, 2 * w];
  return [];
}

export function headSize(width) {
  return HEAD_SCALE * Math.max(width, 1.5);
}

/**
 * The pieces of `head` at the end point (x, y); (dx, dy) points out of the
 * line. Each piece is {shape: "open" | "filled" | "circle", points, r}.
 */
export function headParts(head, x, y, dx, dy, width) {
  const norm = Math.hypot(dx, dy);
  if (!head || head === "none" || norm < 1e-9) return [];
  const ux = dx / norm;
  const uy = dy / norm;
  const nx = -uy;
  const ny = ux;
  const size = headSize(width);
  const half = size / 2;
  const bx = x - ux * size;
  const by = y - uy * size;
  const wingA = [bx + nx * half, by + ny * half];
  const wingB = [bx - nx * half, by - ny * half];
  if (head === "arrow") return [{ shape: "open", points: [wingA, [x, y], wingB], r: 0 }];
  if (head === "triangle") return [{ shape: "filled", points: [wingA, [x, y], wingB], r: 0 }];
  if (head === "dot") {
    return [{ shape: "circle", points: [[x - ux * half, y - uy * half]], r: half * 0.8 }];
  }
  if (head === "bar") {
    return [{ shape: "open", points: [[x + nx * half, y + ny * half], [x - nx * half, y - ny * half]], r: 0 }];
  }
  return [];
}

/**
 * [x, y, dx, dy] at the first (or last) of `pts` ([[x, y], ...]), pointing out
 * of the line; null when the points coincide or there are fewer than two.
 */
export function endDirection(pts, atStart) {
  if (!pts || pts.length < 2) return null;
  const n = pts.length;
  const at = (i) => pts[atStart ? i : n - 1 - i];
  const [x, y] = at(0);
  let best = null;
  let bestD = 0;
  for (let i = 1; i < n; i++) {
    const [px, py] = at(i);
    const d = Math.hypot(px - x, py - y);
    if (d >= 1) {
      best = [px, py];
      bestD = d;
      break;
    }
    if (d > bestD) {
      best = [px, py];
      bestD = d;
    }
  }
  if (!best || bestD < 1e-9) return null;
  return [x, y, x - best[0], y - best[1]];
}

/** True when a stroke style needs the single styled path (dash, heads, closed). */
export function isDecorated(style) {
  return !!style && (
    (style.dash && style.dash !== "solid") ||
    (style.head_start && style.head_start !== "none") ||
    (style.head_end && style.head_end !== "none") ||
    !!style.closed
  );
}

/**
 * The style fields beyond color/width/kind/tip that are not at their default,
 * so a snapshot or a saved style carries only what the stroke uses.
 */
export function styleExtras(style) {
  const out = {};
  if (!style) return out;
  if (style.dash && style.dash !== "solid") out.dash = style.dash;
  if (style.head_start && style.head_start !== "none") out.head_start = style.head_start;
  if (style.head_end && style.head_end !== "none") out.head_end = style.head_end;
  if (style.closed) out.closed = true;
  if (style.fill) out.fill = style.fill;
  return out;
}

/** The extra height a head adds around a line `width` wide, 0 without heads. */
export function headPad(style, width) {
  if (!style || style.closed) return 0;
  const has = (style.head_start && style.head_start !== "none") ||
    (style.head_end && style.head_end !== "none");
  return has ? headSize(width) + width / 2 : 0;
}

/** Draw head pieces on a canvas context in the line colour and width. */
export function drawHeads(ctx, parts, color, width) {
  for (const part of parts) {
    ctx.save();
    ctx.setLineDash([]);
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    if (part.shape === "circle") {
      ctx.arc(part.points[0][0], part.points[0][1], part.r, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.moveTo(part.points[0][0], part.points[0][1]);
      for (let i = 1; i < part.points.length; i++) ctx.lineTo(part.points[i][0], part.points[i][1]);
      if (part.shape === "filled") {
        ctx.closePath();
        ctx.lineWidth = width * 0.5;
        ctx.fill();
        ctx.stroke();
      } else {
        ctx.lineWidth = width;
        ctx.stroke();
      }
    }
    ctx.restore();
  }
}
