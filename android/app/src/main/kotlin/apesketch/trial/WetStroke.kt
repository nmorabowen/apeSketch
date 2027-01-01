package apesketch.trial

import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import apesketch.ink.LiveInk
import apesketch.ink.Pieces
import apesketch.ink.Sample
import apesketch.ink.Samples
import apesketch.ink.SmoothInk
import apesketch.ink.Style
import kotlin.math.acos
import kotlin.math.atan2
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min

/** Paint that never changes, so the render thread can have it. In page px. */
fun interface Mark {
    fun draw(canvas: Canvas, paint: Paint)
}

/** How one brush paints a stroke, from its first sample to the page. In page px. */
abstract class WetStroke {
    val points = Samples()

    /** Take in the new samples and the predicted tip; returns the box that changed. */
    abstract fun advance(next: Sample?): RectF

    /** The pen lifted: the final shape; returns the box that changed. */
    abstract fun finish(): RectF

    /** What of the stroke touches [box]. */
    abstract fun within(box: RectF): Mark?

    /** The box of the whole stroke. */
    abstract fun bounds(): RectF
}

/** The board's brush: straight pieces, one on the other. */
class PieceStroke(style: Style) : WetStroke() {
    private class Patch(val pieces: Pieces, val box: RectF)

    private val live = LiveInk(points, style)
    private val patches = ArrayList<Patch>()
    private var tail = Patch(Pieces.NONE, RectF())

    override fun advance(next: Sample?): RectF {
        val box = RectF(tail.box)
        val fresh = patch(live.settle())
        if (fresh.pieces.count > 0) patches += fresh
        tail = patch(live.tail(next))
        box.union(fresh.box)
        box.union(tail.box)
        return box
    }

    override fun finish() = advance(null)

    override fun within(box: RectF): Mark? {
        val touched = (patches + tail).filter { RectF.intersects(it.box, box) }.map { it.pieces }
        if (touched.isEmpty()) return null
        return Mark { canvas, paint -> for (p in touched) draw(canvas, p, paint) }
    }

    override fun bounds() = RectF(tail.box).also { for (p in patches) it.union(p.box) }

    private fun draw(canvas: Canvas, pieces: Pieces, paint: Paint) {
        val d = pieces.data
        paint.style = Paint.Style.STROKE
        for (i in 0 until pieces.count) {
            val o = i * Pieces.STRIDE
            paint.strokeWidth = d[o + 4]
            paint.alpha = (d[o + 5] * 255).toInt()
            canvas.drawLine(d[o], d[o + 1], d[o + 2], d[o + 3], paint)
        }
    }

    /** With an empty box for no pieces, which [RectF.union] ignores. */
    private fun patch(pieces: Pieces): Patch {
        if (pieces.count == 0) return Patch(pieces, RectF())
        val d = pieces.data
        val box = inside()
        for (i in 0 until pieces.count) {
            val o = i * Pieces.STRIDE
            val pad = d[o + 4] / 2 + EDGE
            box.left = min(box.left, min(d[o], d[o + 2]) - pad)
            box.top = min(box.top, min(d[o + 1], d[o + 3]) - pad)
            box.right = max(box.right, max(d[o], d[o + 2]) + pad)
            box.bottom = max(box.bottom, max(d[o + 1], d[o + 3]) + pad)
        }
        return Patch(pieces, box)
    }
}

/**
 * The smooth trial brush: every part of the stroke that a frame shows is filled as
 * one path, so no edge is painted twice (that is what makes [PieceStroke]'s rough).
 */
class RibbonStroke(width: Double) : WetStroke() {
    private val ink = SmoothInk(points, width)
    private var shown = 0
    private var shownFrom = RectF() // the box of the circles that may still change

    override fun advance(next: Sample?) = update(next, lifted = false)

    override fun finish() = update(null, lifted = true)

    private fun update(next: Sample?, lifted: Boolean): RectF {
        val from = max(ink.settled - 1, 0)
        val box = shownFrom
        ink.update(next, lifted)
        box.union(box(from, ink.count))
        shownFrom = box(max(ink.settled - 1, 0), ink.count)
        shown = ink.count
        return box
    }

    override fun bounds() = box(0, shown)

    private fun box(from: Int, to: Int): RectF {
        if (from >= to) return RectF()
        val box = inside()
        val d = ink.data
        for (i in from until to) {
            val o = i * 3
            val r = d[o + 2] + EDGE
            box.left = min(box.left, d[o] - r)
            box.top = min(box.top, d[o + 1] - r)
            box.right = max(box.right, d[o] + r)
            box.bottom = max(box.bottom, d[o + 1] + r)
        }
        return box
    }

    override fun within(box: RectF): Mark? {
        val d = ink.data
        val path = Path()
        if (shown == 1) path.addCircle(d[0], d[1], d[2], Path.Direction.CW)
        for (i in 0 until shown - 1) {
            val o = i * 3
            val r = max(d[o + 2], d[o + 5]) + EDGE
            if (max(d[o], d[o + 3]) + r < box.left || min(d[o], d[o + 3]) - r > box.right) continue
            if (max(d[o + 1], d[o + 4]) + r < box.top || min(d[o + 1], d[o + 4]) - r > box.bottom) continue
            hull(path, d[o], d[o + 1], d[o + 2], d[o + 3], d[o + 4], d[o + 5])
        }
        if (path.isEmpty) return null
        return Mark { canvas, paint ->
            paint.style = Paint.Style.FILL
            paint.alpha = 255
            canvas.drawPath(path, paint)
        }
    }

    /** The outline around two circles, always clockwise: overlaps then add up and leave no holes. */
    private fun hull(path: Path, x0: Float, y0: Float, r0: Float, x1: Float, y1: Float, r1: Float) {
        val d = hypot(x1 - x0, y1 - y0)
        if (d <= kotlin.math.abs(r0 - r1) + 1e-4f) {
            if (r0 > r1) path.addCircle(x0, y0, r0, Path.Direction.CW) else path.addCircle(x1, y1, r1, Path.Direction.CW)
            return
        }
        val along = Math.toDegrees(atan2(y1 - y0, x1 - x0).toDouble()).toFloat()
        val open = Math.toDegrees(acos((r0 - r1) / d).toDouble()).toFloat()
        path.arcTo(x1 - r1, y1 - r1, x1 + r1, y1 + r1, along - open, 2 * open, true)
        path.arcTo(x0 - r0, y0 - r0, x0 + r0, y0 + r0, along + open, 360 - 2 * open, false)
        path.close()
    }
}

/** A pixel of smoothing around every edge. */
private const val EDGE = 1f

/** The empty box that grows to whatever is put in it. */
private fun inside() = RectF(Float.MAX_VALUE, Float.MAX_VALUE, -Float.MAX_VALUE, -Float.MAX_VALUE)
