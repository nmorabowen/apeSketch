package apesketch.ink

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * A trial brush, not the board's: the stroke as one ribbon, a line of circles
 * whose hull is filled as one shape.
 *
 * - **Smoothing adds no lag.** Each sample is averaged with as many after it as
 *   before it, so the last one, under the pen, is where the pen is. Only the last
 *   few samples move a little as the next ones arrive.
 * - **It keeps the writing's shape.** No sample moves more than [MAX_SHIFT_PX]:
 *   enough for the pen's jitter, too little to round a corner or shrink a loop.
 * - **Pressure** uses the range a hand uses ([FULL_PRESSURE]), not the pen's.
 * - **The ends follow the hand** ([Taper]): a slow stop ends round, a flick runs
 *   out long and fine. The start is shaped while drawing, the end at the lift.
 *
 * [data] holds `x, y, radius` per circle. [update] rewrites it from [settled] on;
 * the circles before that never change again.
 */
class SmoothInk(private val points: Samples, private val width: Double) {
    var data = FloatArray(1024)
        private set
    var count = 0
        private set

    /** Circles that are final. */
    var settled = 0
        private set

    private var done = 0 // samples whose circles are final
    private var doneLength = 0.0 // length of the ribbon up to the last of those
    private var lifted = false
    private val curve = Curve()

    fun update(next: Sample? = null, lifted: Boolean = false) {
        this.lifted = lifted
        count = settled
        val real = points.count
        if (real < 1) return
        val n = real + (if (next != null) 1 else 0)

        // The smoothed samples still open, with two before them for the curve.
        val from = max(done - 2, 0)
        val knots = Array(n - from) { knot(from + it, n, next) }
        fun at(i: Int) = knots[i.coerceIn(0, n - 1) - from]

        val length = DoubleArray(n - from)
        val start = max(done - 1, from)
        length[start - from] = doneLength
        for (i in start + 1 until n) {
            val a = at(i - 1)
            val b = at(i)
            length[i - from] = length[i - 1 - from] + hypot(b.x - a.x, b.y - a.y)
        }
        val total = length[real - 1 - from] // without the prediction: it may be taken back
        // The start's speed is fixed by its first samples, before anything settles.
        val head = Taper(speed(0, min(SPEED_SAMPLES, real - 1)) * START_SHARE, total / 3)
        val foot = if (lifted) Taper(speed(max(real - 1 - SPEED_SAMPLES, 0), real - 1), total / 3) else null

        // Final: its whole window is in, and a lift can no longer taper it.
        var last = done
        if (total > 3 * Taper.LONGEST_PX + MARGIN_PX) {
            while (last + WINDOW + 2 < real && total - length[last - from] > Taper.LONGEST_PX + MARGIN_PX) last++
        }

        fun push(x: Double, y: Double, pressure: Double, along: Double) {
            val k = min(head.at(along), foot?.at(total - along) ?: 1.0)
            if ((count + 1) * 3 > data.size) data = data.copyOf(data.size * 2)
            val o = count * 3
            data[o] = x.toFloat()
            data[o + 1] = y.toFloat()
            data[o + 2] = max(radius(pressure) * k, MIN_RADIUS).toFloat()
            count++
        }

        var newSettled = settled
        var finalLength = doneLength
        for (i in done until n) {
            val b = at(i)
            if (i > 0) {
                val a = at(i - 1)
                val len = hypot(b.x - a.x, b.y - a.y)
                val splits = min(Brush.MAX_SPLITS, max(1, ceil(len / STEP_PX).toInt()))
                for (s in 1 until splits) {
                    val u = s.toDouble() / splits
                    curve.at(at(max(i - 2, 0)), a, b, at(i + 1), u)
                    push(curve.x, curve.y, a.pressure + (b.pressure - a.pressure) * u, length[i - 1 - from] + len * u)
                }
            }
            push(b.x, b.y, b.pressure, length[i - from])
            if (i == last - 1) {
                newSettled = count
                finalLength = length[i - from]
            }
        }
        settled = newSettled
        done = last
        doneLength = finalLength
    }

    private fun raw(i: Int, next: Sample?): Sample {
        if (i >= points.count && next != null) return next
        val o = i * 4
        val d = points.data
        // The pen's last report before the lift has almost no pressure: a needle on the tip.
        val pressure = if (lifted && i > 0 && i == points.count - 1) max(d[o + 3], d[o - 1]) else d[o + 3]
        return Sample(d[o].toDouble(), d[o + 1].toDouble(), d[o + 2].toDouble(), pressure.toDouble())
    }

    /** Sample [i] averaged with its neighbours, the same number on each side. */
    private fun knot(i: Int, n: Int, next: Sample?): Sample {
        val reach = min(WINDOW, min(i, n - 1 - i))
        var x = 0.0
        var y = 0.0
        var p = 0.0
        var sum = 0.0
        for (j in -reach..reach) {
            val w = (reach + 1 - abs(j)).toDouble()
            val s = raw(i + j, next)
            x += s.x * w
            y += s.y * w
            p += s.pressure * w
            sum += w
        }
        val s = raw(i, next)
        val dx = x / sum - s.x
        val dy = y / sum - s.y
        val k = min(1.0, MAX_SHIFT_PX / max(hypot(dx, dy), 1e-9))
        return Sample(s.x + dx * k, s.y + dy * k, 0.0, p / sum)
    }

    /** Page px a millisecond between two samples. */
    private fun speed(from: Int, to: Int): Double {
        if (to <= from) return 0.0
        var length = 0.0
        for (i in from until to) {
            val a = raw(i, null)
            val b = raw(i + 1, null)
            length += hypot(b.x - a.x, b.y - a.y)
        }
        return length / max(raw(to, null).t - raw(from, null).t, 1.0)
    }

    private fun radius(pressure: Double): Double {
        val q = min(1.0, max(pressure, 0.0) / FULL_PRESSURE).pow(0.8)
        return width / 2 * (0.25 + 0.9 * q)
    }

    /** How one end narrows, from the pen's [speed] there. No longer than [room]. */
    private class Taper(speed: Double, room: Double) {
        private val flick = sqrt(((speed - SLOW) / (FAST - SLOW)).coerceIn(0.0, 1.0))
        private val length = min(2.5 + (LONGEST_PX - 2.5) * flick, room)
        private val thin = 0.8 - 0.65 * flick

        /** The share of the width at [distance] from the end; it meets the full width without a corner. */
        fun at(distance: Double): Double {
            if (length < 0.5 || distance >= length) return 1.0
            return thin + (1 - thin) * sin(PI / 2 * max(distance, 0.0) / length)
        }

        companion object {
            /** Speeds (px/ms) of a careful stop and a flick: in the owner's trial ends ran 0.07 to 0.85. */
            const val SLOW = 0.08
            const val FAST = 0.6
            const val LONGEST_PX = 12.0
        }
    }

    companion object {
        /** Samples averaged on each side: 16 ms at the S Pen's 240 a second. */
        const val WINDOW = 4

        const val MAX_SHIFT_PX = 0.5

        /** The press that gives the full width: the hardest in the owner's trial was 0.44. */
        const val FULL_PRESSURE = 0.45

        /** How many steps between samples give the speed at an end. */
        private const val SPEED_SAMPLES = 4

        /** A pen lands blunter than it leaves. */
        private const val START_SHARE = 0.7

        private const val STEP_PX = 1.5
        private const val MIN_RADIUS = 0.4

        /** Smoothing can shorten the open end a little; stay clear of the taper by this much. */
        private const val MARGIN_PX = 4.0
    }
}
