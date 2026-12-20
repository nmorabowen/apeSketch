/**
 * Drawing scale and dimensions: the arithmetic the board shares with the host
 * (spec item 18). src/apeSketch/measure.py written again, held together by
 * tests/fixtures/dimension_cases.json (tests/test_dimensions.py runs both):
 * the text must match exactly, the geometry to 1e-9. Keep the arithmetic in
 * the same order as there (Math.sqrt of a sum of products, never hypot;
 * powers of ten by repeated multiplication, never pow).
 *
 * Pure numbers: no page, no canvas. kinds/scale.js and kinds/dimension.js
 * find the points, boxes and scale factors on their page.
 */

export const UNITS = Object.freeze(["m", "cm", "mm", "ft-in"]);
export const DIMENSION_UNITS = Object.freeze(["auto", ...UNITS]);
export const UNITS_PER_METRE = Object.freeze({ m: 1, cm: 100, mm: 1000 });
export const FOOT_M = 0.3048;
export const INCH_M = 0.0254;
export const PRECISION_MAX = 4;
export const DEFAULT_PRECISION = 2;
const SAFE_INTEGER = 4503599627370496;
/** "∞": the digits of a length too long to show exactly (or Infinity); measure.py OVERFLOW_TEXT. */
export const OVERFLOW_TEXT = "\u221e";
/** "—": the digits of a length that is not a number; measure.py NAN_TEXT. */
export const NAN_TEXT = "\u2014";
/** The range a scale's px_per_m stores (kinds/scale.py check_px_per_m, limits.py). */
export const PX_PER_M_MIN = 0.01;
export const PX_PER_M_MAX = 1e6;
/** Any other number an op carries (limits.py WIRE_NUMBER_MAX): a typed length, say. */
export const WIRE_NUMBER_MAX = 1e15;
/** The largest coordinate (limits.py COORD_MAX): a position a scale stores stays inside it. */
export const COORD_MAX = 1e7;
export const STYLES = Object.freeze(["arrow", "tick", "dot"]);
export const EXT_GAP = 4;
export const EXT_OVER = 6;
export const TEXT_GAP = 3;
export const BAR_TARGET = 150;
export const BAR_HEIGHT = 22;
export const BAR_LINE_Y = 16;
export const BAR_TICK = 6;
export const BAR_TEXT_SIZE = 12;
export const BAR_TEXT_GAP = 6;

// ---------------------------------------------------------------- numbers

export function pow10(k) {
  let out = 1;
  for (let i = 0; i < Math.abs(k); i++) out *= 10;
  return k >= 0 ? out : 1 / out;
}

function pad(n, width) {
  return String(n).padStart(width, "0");
}

/**
 * `value` with `precision` decimals, rounded half up, digits from an integer.
 * Total (measure.py fixed): negative is 0, NaN is NAN_TEXT, and a value whose
 * integer reaches 2**52 at 0 decimals (Infinity too) is OVERFLOW_TEXT.
 */
export function fixed(value, precision) {
  if (Number.isNaN(value)) return NAN_TEXT;
  value = Math.max(0, value);
  const scale = pow10(precision);
  const scaled = value * scale + 0.5;
  if (scaled >= SAFE_INTEGER) return precision > 0 ? fixed(value, 0) : OVERFLOW_TEXT;
  const n = Math.floor(scaled);
  if (precision === 0) return String(n);
  const whole = Math.floor(n / scale);
  const frac = n - whole * scale;
  return `${whole}.${pad(frac, precision)}`;
}

/** A length in metres as text in `units` at `precision` (measure.py format_length). */
export function formatLength(metres, units, precision) {
  if (Number.isNaN(metres)) return units === "ft-in" ? `${NAN_TEXT}'` : `${NAN_TEXT} ${unitOf(units)}`;
  metres = Math.max(0, metres);
  if (units === "ft-in") {
    const scale = pow10(precision);
    const inches = metres / INCH_M;
    const scaled = inches * scale + 0.5;
    if (scaled >= SAFE_INTEGER) return precision > 0 ? formatLength(metres, units, 0) : `${OVERFLOW_TEXT}'`;
    const n = Math.floor(scaled);
    const perFoot = 12 * scale;
    const feet = Math.floor(n / perFoot);
    const rest = n - feet * perFoot;
    let inch;
    if (precision === 0) inch = String(rest);
    else {
      const whole = Math.floor(rest / scale);
      inch = `${whole}.${pad(rest - whole * scale, precision)}`;
    }
    return `${feet}'-${inch}"`;
  }
  const factor = knownUnit(units) ? UNITS_PER_METRE[units] : 1;
  return `${fixed(metres * factor, precision)} ${unitOf(units)}`;
}

function knownUnit(units) {
  return Object.prototype.hasOwnProperty.call(UNITS_PER_METRE, units);
}

function unitOf(units) {
  return knownUnit(units) ? units : "m";
}

export function formatPx(px, precision) {
  return `${fixed(px, precision)} px`;
}

/** `v` inside ±COORD_MAX, NaN as 0 (limits.py clamp_coord). */
export function clampCoord(v) {
  if (Number.isNaN(v)) return 0;
  return Math.max(-COORD_MAX, Math.min(COORD_MAX, v));
}

/** Whether `v` is a px_per_m a scale can store (the host refuses any other). */
export function pxPerMOk(v) {
  return typeof v === "number" && Number.isFinite(v) && v >= PX_PER_M_MIN && v <= PX_PER_M_MAX;
}

/** `v` pulled into the range a scale stores (kinds/scale.py clamp_px_per_m). */
export function clampPxPerM(v) {
  if (Number.isNaN(v)) return PX_PER_M_MIN;
  return Math.max(PX_PER_M_MIN, Math.min(PX_PER_M_MAX, v));
}

/** What a dimension shows: `override` when set, with `<>` standing for `measured`. */
export function shownText(override, measured) {
  if (!override) return measured;
  if (override.includes("<>")) return override.split("<>").join(measured);
  return override;
}

export function scaledLength(p1, p2, sx, sy) {
  const mx = (p2[0] - p1[0]) / sx;
  const my = (p2[1] - p1[1]) / sy;
  return Math.sqrt(mx * mx + my * my);
}

export function pageLength(p1, p2) {
  const dx = p2[0] - p1[0];
  const dy = p2[1] - p1[1];
  return Math.sqrt(dx * dx + dy * dy);
}

/** {metres, text} between two points; metres null (text in px) when `factors` is null. */
export function measuredText(p1, p2, factors, units, precision) {
  if (!factors) return { metres: null, text: formatPx(pageLength(p1, p2), precision) };
  const metres = scaledLength(p1, p2, factors[0], factors[1]);
  return { metres, text: formatLength(metres, units, precision) };
}

// ---------------------------------------------------------------- points in boxes

/** The point at fractions u, v of a {minX, minY, maxX, maxY} box. */
export function boxPoint(box, u, v) {
  return [box.minX + u * (box.maxX - box.minX), box.minY + v * (box.maxY - box.minY)];
}

// ---------------------------------------------------------------- the dimension's drawing

/** measure.py dimension_geometry: {a, b, ext, ux, uy, nx, ny, mid, angle}. */
export function dimensionGeometry(p1, p2, offset) {
  const dx = p2[0] - p1[0];
  const dy = p2[1] - p1[1];
  const length = Math.sqrt(dx * dx + dy * dy);
  let ux = 1;
  let uy = 0;
  if (length > 0) {
    ux = dx / length;
    uy = dy / length;
  }
  const nx = uy;
  const ny = -ux;
  const a = [p1[0] + offset * nx, p1[1] + offset * ny];
  const b = [p2[0] + offset * nx, p2[1] + offset * ny];
  let ext = [];
  if (Math.abs(offset) > EXT_GAP) {
    const sign = offset > 0 ? 1 : -1;
    const near = sign * EXT_GAP;
    const far = offset + sign * EXT_OVER;
    ext = [p1, p2].map((p) => [
      [p[0] + near * nx, p[1] + near * ny],
      [p[0] + far * nx, p[1] + far * ny],
    ]);
  }
  let angle = Math.atan2(uy, ux);
  if (angle > Math.PI / 2 || angle <= -Math.PI / 2) angle = angle <= 0 ? angle + Math.PI : angle - Math.PI;
  const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  return { a, b, ext, ux, uy, nx, ny, mid, angle };
}

export function endSize(width) {
  return 4 + 3 * width;
}

/** The text box's four corners on the page (turned with the text). */
export function textCorners(geom, textWidth, size) {
  const c = Math.cos(geom.angle);
  const s = Math.sin(geom.angle);
  const top = -TEXT_GAP - size;
  const bottom = -TEXT_GAP + 0.3 * size;
  return [
    [-textWidth / 2, top],
    [textWidth / 2, top],
    [textWidth / 2, bottom],
    [-textWidth / 2, bottom],
  ].map(([lx, ly]) => [geom.mid[0] + lx * c - ly * s, geom.mid[1] + lx * s + ly * c]);
}

/** The two end marks: [{shape: "polygon"|"line"|"circle", points, r}] (kinds/dimension.py _ends). */
export function endMarks(style, width, geom) {
  const size = endSize(width);
  const out = [];
  for (const [tip, sign] of [[geom.a, 1], [geom.b, -1]]) {
    if (style === "tick") {
      const k = size / 2 / Math.sqrt(2);
      const tx = (geom.ux + geom.nx) * k;
      const ty = (geom.uy + geom.ny) * k;
      out.push({ shape: "line", points: [[tip[0] - tx, tip[1] - ty], [tip[0] + tx, tip[1] + ty]], r: 0 });
    } else if (style === "dot") {
      out.push({ shape: "circle", points: [tip], r: size / 3 });
    } else {
      const bx = tip[0] + sign * size * geom.ux;
      const by = tip[1] + sign * size * geom.uy;
      const half = size * 0.35;
      out.push({
        shape: "polygon",
        points: [tip, [bx + half * geom.nx, by + half * geom.ny], [bx - half * geom.nx, by - half * geom.ny]],
        r: 0,
      });
    }
  }
  return out;
}

// ---------------------------------------------------------------- scale bar

/** measure.py nice_bar: {lengthPx, value, label}; an empty bar for a scale that is no positive number. */
export function niceBar(pxPerM, units) {
  const unitM = units === "ft-in" ? FOOT_M : 1 / (UNITS_PER_METRE[units] || 1);
  const perUnit = pxPerM * unitM;
  if (!(perUnit > 0 && perUnit < Infinity)) return { lengthPx: 0, value: 0, label: barLabel(NAN_TEXT, units) };
  const target = BAR_TARGET / perUnit;
  let k = 0;
  while (k < 15 && pow10(k + 1) <= target) k += 1;
  while (k > -15 && pow10(k) > target) k -= 1;
  const base = pow10(k);
  let mult = 1;
  for (const m of [2, 5]) if (m * base <= target) mult = m;
  const value = mult * base;
  return { lengthPx: value * perUnit, value, label: barLabel(fixed(value, Math.max(0, -k)), units) };
}

function barLabel(shown, units) {
  return units === "ft-in" ? `${shown}'` : `${shown} ${units}`;
}

// ---------------------------------------------------------------- reading a typed length

/**
 * A length the person typed, in metres, or null. A bare number is in `units`
 * (feet for ft-in); a unit written after it wins: "6", "6 m", "600cm",
 * "6000 mm", "19'-8.5\"", "19' 8.5\"", "20'", "236\"" or "236 in".
 */
export function parseLength(text, units = "m") {
  const s = String(text == null ? "" : text).trim().toLowerCase().replace(",", ".");
  if (!s) return null;
  const num = "(\\d+(?:\\.\\d*)?|\\.\\d+)";
  let m = s.match(new RegExp(`^${num}\\s*(?:'|ft)\\s*-?\\s*(?:${num}\\s*(?:"|in)?)?$`));
  if (m) return Number(m[1]) * FOOT_M + (m[2] ? Number(m[2]) * INCH_M : 0);
  m = s.match(new RegExp(`^${num}\\s*(?:"|in)$`));
  if (m) return Number(m[1]) * INCH_M;
  m = s.match(new RegExp(`^${num}\\s*(m|cm|mm)?$`));
  if (!m) return null;
  const value = Number(m[1]);
  const unit = m[2] || units;
  if (unit === "ft-in") return value * FOOT_M;
  return value / (UNITS_PER_METRE[unit] || 1);
}
