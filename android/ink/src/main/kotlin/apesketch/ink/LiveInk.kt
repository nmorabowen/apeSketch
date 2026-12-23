package apesketch.ink

import kotlin.math.ceil
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/** Samples as `x, y, t, pressure`, packed as floats like the board's open stroke. */
class Samples(capacity: Int = 256) {
    var data = FloatArray(max(capacity, 1) * 4)
        private set
    var count = 0
        private set

    fun add(x: Float, y: Float, t: Float, pressure: Float) {
        if ((count + 1) * 4 > data.size) data = data.copyOf(data.size * 2)
        val o = count * 4
        data[o] = x
        data[o + 1] = y
        data[o + 2] = t
        data[o + 3] = pressure
        count++
    }

    fun clear() {
        count = 0
    }
}

/** One sample that is not in the stroke yet: the predicted tip. */
data class Sample(val x: Double, val y: Double, val t: Double, val pressure: Double)

/** Straight pieces to paint, in order: `x0, y0, x1, y1, width, alpha` each. */
class Pieces(val data: FloatArray, val count: Int) {
    companion object {
        const val STRIDE = 6
        val NONE = Pieces(FloatArray(0), 0)
    }
}

/**
 * The stroke being drawn, as `createLiveInk` of `ink.js`: a segment depends on
 * the point after its end, so all but the last two never change again.
 * [settle] gives those once; [tail] gives the rest, prediction included. The two
 * together are what painting the whole stroke gives.
 *
 * Not ported: chalk and the chisel tip (they do not paint single lines).
 */
class LiveInk(private val points: Samples, private val style: Style) {
    init {
        require(style.kind == "pen" || style.kind == "fountain") { "brush not ported: ${style.kind}" }
        require(style.tip == "round" || style.tip == "square") { "tip not ported: ${style.tip}" }
    }

    private var settled = 0
    private var pressure = Double.NaN

    /** The pieces that became final since the last call. */
    fun settle(): Pieces {
        val to = points.count - 2
        if (to <= settled) return Pieces.NONE
        val out = range(settled, to, null)
        settled = to
        pressure = endPressure
        return out
    }

    /** Everything after the settled pieces, up to [next] if there is one. */
    fun tail(next: Sample?): Pieces {
        val n = points.count
        if (n < 1) return Pieces.NONE
        return range(settled, n - 1 + (if (next != null) 1 else 0), next)
    }

    private var endPressure = 0.0
    private var display = FloatArray(1024)
    private var shown = 0

    private fun push(x: Double, y: Double, t: Double, p: Double) {
        if ((shown + 1) * 4 > display.size) display = display.copyOf(display.size * 2)
        val o = shown * 4
        display[o] = x.toFloat()
        display[o + 1] = y.toFloat()
        display[o + 2] = t.toFloat()
        display[o + 3] = p.toFloat()
        shown++
    }

    private fun at(i: Int, next: Sample?): Sample {
        if (i >= points.count && next != null) return next
        val o = min(max(i, 0), points.count - 1) * 4
        val d = points.data
        return Sample(d[o].toDouble(), d[o + 1].toDouble(), d[o + 2].toDouble(), d[o + 3].toDouble())
    }

    private fun range(from: Int, to: Int, next: Sample?): Pieces {
        shown = 0
        val alpha = Brush.preset(style.kind, style.tip).inertia
        val first = at(from, next)
        var p = if (pressure.isNaN()) first.pressure else pressure
        push(first.x, first.y, first.t, p)
        for (i in from until to) {
            val p0 = at(i - 1, next)
            val p1 = at(i, next)
            val p2 = at(i + 1, next)
            val p3 = at(i + 2, next)
            p += (p2.pressure - p) * alpha
            val len = hypot(p2.x - p1.x, p2.y - p1.y)
            val sharp = (p1.x - p0.x) * (p2.x - p1.x) + (p1.y - p0.y) * (p2.y - p1.y) < 0
            val splits =
                if (!sharp && len > Brush.SPLIT_PX) min(Brush.MAX_SPLITS, max(1, ceil(len / Brush.STEP_PX).toInt()))
                else 1
            for (s in 1 until splits) {
                val u = s.toDouble() / splits
                curve.at(p0, p1, p2, p3, u)
                push(curve.x, curve.y, p1.t + (p2.t - p1.t) * u, p)
            }
            push(p2.x, p2.y, p2.t, p)
        }
        endPressure = p
        return segments(predicted = next != null && to == points.count)
    }

    private val curve = Curve()

    private fun segments(predicted: Boolean): Pieces {
        val n = shown - 1
        if (n < 1) return Pieces.NONE
        val base = if (style.kind == "fountain") 0.92f else 1f
        val out = FloatArray(n * Pieces.STRIDE)
        for (i in 0 until n) {
            val a = i * 4
            val b = a + 4
            val x0 = display[a].toDouble()
            val y0 = display[a + 1].toDouble()
            val x1 = display[b].toDouble()
            val y1 = display[b + 1].toDouble()
            val dt = max(display[b + 2].toDouble() - display[a + 2].toDouble(), 0.5)
            val mean = (display[a + 3].toDouble() + display[b + 3].toDouble()) * 0.5
            val o = i * Pieces.STRIDE
            out[o] = display[a]
            out[o + 1] = display[a + 1]
            out[o + 2] = display[b]
            out[o + 3] = display[b + 1]
            out[o + 4] = Brush.width(style.width, mean, hypot(x1 - x0, y1 - y0) / dt, style.kind, style.tip).toFloat()
            out[o + 5] = if (predicted && i == n - 1) base * 0.6f else base
        }
        return Pieces(out, n)
    }
}

/** Centripetal Catmull-Rom between p1 and p2 at u in 0..1, into [x], [y]. */
internal class Curve {
    var x = 0.0
        private set
    var y = 0.0
        private set

    fun at(p0: Sample, p1: Sample, p2: Sample, p3: Sample, u: Double) {
        val t1 = max(sqrt(hypot(p1.x - p0.x, p1.y - p0.y)), 1e-6)
        val t2 = t1 + max(sqrt(hypot(p2.x - p1.x, p2.y - p1.y)), 1e-6)
        val t3 = t2 + max(sqrt(hypot(p3.x - p2.x, p3.y - p2.y)), 1e-6)
        val t = t1 + u * (t2 - t1)
        fun mix(a: Double, b: Double, ta: Double, tb: Double) = if (tb - ta < 1e-9) a else a + (b - a) * ((t - ta) / (tb - ta))
        fun axis(a: Double, b: Double, c: Double, d: Double): Double {
            val ab = mix(a, b, 0.0, t1)
            val bc = mix(b, c, t1, t2)
            val cd = mix(c, d, t2, t3)
            return mix(mix(ab, bc, 0.0, t2), mix(bc, cd, t1, t3), t1, t2)
        }
        x = axis(p0.x, p1.x, p2.x, p3.x)
        y = axis(p0.y, p1.y, p2.y, p3.y)
    }
}

/**
 * The platform's predicted point as the next sample, capped to what the eye
 * accepts (`trustNext`), or null when it is too close to matter. [scale] is
 * screen px per page px.
 */
fun trustNext(points: Samples, x: Double, y: Double, t: Double, scale: Double): Sample? {
    if (points.count < 1) return null
    val o = (points.count - 1) * 4
    val fx = points.data[o].toDouble()
    val fy = points.data[o + 1].toDouble()
    val ft = points.data[o + 2].toDouble()
    val mag = hypot(x - fx, y - fy)
    if (!(mag >= 0.4 / scale)) return null
    val cap = Brush.PREDICT_MAX_PX / scale
    val k = if (mag > cap) cap / mag else 1.0
    return Sample(fx + (x - fx) * k, fy + (y - fy) * k, ft + max(t - ft, 1.0), points.data[o + 3].toDouble())
}
