/** Reading stroke samples and the curve through them: what every brush shares. */

export function strokeLen(points) {
  if (!points) return 0;
  if (points.packed) return points.count | 0;
  return points.length;
}

/** Sample `i` into `out`, from packed floats, `[x, y, t, pressure]` lists or objects. */
export function strokeAt(points, i, out) {
  if (points.packed) {
    const o = i * 4;
    out.x = points.packed[o];
    out.y = points.packed[o + 1];
    out.t = points.packed[o + 2];
    out.pressure = points.packed[o + 3];
    return out;
  }
  const p = points[i];
  if (Array.isArray(p)) {
    out.x = p[0];
    out.y = p[1];
    out.t = p[2] || 0;
    out.pressure = p.length > 3 ? p[3] : 0.5;
  } else {
    out.x = p.x;
    out.y = p.y;
    out.t = p.t || 0;
    out.pressure = typeof p.pressure === "number" ? p.pressure : 0.5;
  }
  return out;
}

export function distPts(a, b) {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

const _cr = { x: 0, y: 0 };
const _mA1 = { x: 0, y: 0 };
const _mA2 = { x: 0, y: 0 };
const _mA3 = { x: 0, y: 0 };
const _mB1 = { x: 0, y: 0 };
const _mB2 = { x: 0, y: 0 };

function mix2(ax, ay, bx, by, ta, tb, tq, out) {
  if (Math.abs(tb - ta) < 1e-9) {
    out.x = ax;
    out.y = ay;
    return out;
  }
  const u = (tq - ta) / (tb - ta);
  out.x = ax + (bx - ax) * u;
  out.y = ay + (by - ay) * u;
  return out;
}

/** Centripetal Catmull-Rom between p1 and p2; t in [0,1]. Returns a shared point. */
export function catmullCentripetal(p0, p1, p2, p3, t) {
  const d01 = Math.pow(distPts(p0, p1), 0.5);
  const d12 = Math.pow(distPts(p1, p2), 0.5);
  const d23 = Math.pow(distPts(p2, p3), 0.5);
  const t0 = 0;
  const t1 = t0 + Math.max(d01, 1e-6);
  const t2 = t1 + Math.max(d12, 1e-6);
  const t3 = t2 + Math.max(d23, 1e-6);
  const tt = t1 + t * (t2 - t1);
  mix2(p0.x, p0.y, p1.x, p1.y, t0, t1, tt, _mA1);
  mix2(p1.x, p1.y, p2.x, p2.y, t1, t2, tt, _mA2);
  mix2(p2.x, p2.y, p3.x, p3.y, t2, t3, tt, _mA3);
  mix2(_mA1.x, _mA1.y, _mA2.x, _mA2.y, t0, t2, tt, _mB1);
  mix2(_mA2.x, _mA2.y, _mA3.x, _mA3.y, t1, t3, tt, _mB2);
  return mix2(_mB1.x, _mB1.y, _mB2.x, _mB2.y, t1, t2, tt, _cr);
}
