package apesketch.trial

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.BlendMode
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.graphics.lowlatency.CanvasFrontBufferedRenderer
import apesketch.ink.LiveInk
import apesketch.ink.Pieces
import apesketch.ink.Samples
import apesketch.ink.Style
import apesketch.ink.trustNext
import kotlin.math.max
import kotlin.math.min

/**
 * Our brush on the front buffer: what the pen draws goes to the screen without
 * waiting for the compositor.
 *
 * The front buffer keeps what was painted, so a frame wipes only the box the last
 * tail covered and repaints the pieces that touch it. Finished strokes stay there
 * too while the person writes: a commit to the normal layer holds back the next
 * stroke until it is on screen, so it waits for a pause.
 */
@SuppressLint("ViewConstructor")
class OurInk(context: Context) :
    SurfaceView(context), InkSurface, PenInput.Listener, CanvasFrontBufferedRenderer.Callback<OurInk.Frame> {

    /** Pieces and the box (page px) their paint can reach. */
    class Patch(val pieces: Pieces, val box: RectF)

    /** One frame: wipe [box], then paint [ink] and [tail] inside it. */
    class Frame(val box: RectF, val ink: Array<Patch>, val tail: Pieces)

    override val view get() = this
    override var prediction = true

    private val scale = resources.displayMetrics.density // page px are CSS px, as on the board
    private val style = Style(INK, WIDTH)
    private val input = PenInput(this, this)
    private val points = Samples()
    private var live = LiveInk(points, style)
    private var open = false
    private var startedAt = 0L

    /** On the front buffer and final: this stroke's from [strokeFrom], and those since the last commit. */
    private val wet = ArrayList<Patch>()
    private var strokeFrom = 0
    private var lastTail = RectF()

    @Volatile private var paper: Paper? = null
    private var ready = false // the surface exists, so the renderer has its layers
    private var renderer: CanvasFrontBufferedRenderer<Frame>? = null

    // One per thread: a Paint is not safe to share.
    private val uiPaint = strokePaint()
    private val renderPaint = strokePaint()

    private val dry = Runnable { commit() }
    private val takeBackTip = Runnable { if (open) paint(null) }

    init {
        holder.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) = Unit

            override fun surfaceDestroyed(h: SurfaceHolder) {
                ready = false
                drop()
            }

            /**
             * Never commits: the renderer redraws by itself after a size change, and a
             * commit before it has its layers never ends, which holds back every frame after it.
             */
            override fun surfaceChanged(h: SurfaceHolder, format: Int, width: Int, height: Int) {
                drop()
                val old = paper
                if (old?.width != width || old.height != height) {
                    paper = Paper(width, height).also { new ->
                        if (old != null) new.add(RectF(0f, 0f, old.width.toFloat(), old.height.toFloat()), old::draw)
                    }
                }
                ready = true
            }
        })
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        renderer = CanvasFrontBufferedRenderer(this, this)
        input.attached()
    }

    override fun onDetachedFromWindow() {
        ready = false
        drop()
        renderer?.release(true)
        renderer = null
        super.onDetachedFromWindow()
    }

    private fun strokePaint() = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = INK
        this.style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }

    override fun clear() {
        drop()
        paper?.clear()
        commit()
    }

    /** Show the page on the normal layer; the front buffer starts empty again. */
    private fun commit() {
        removeCallbacks(dry)
        wet.clear()
        strokeFrom = 0
        if (ready) renderer?.commit()
    }

    /** Forget the open stroke and what is on the front buffer. */
    private fun drop() {
        end()
        input.reset()
        removeCallbacks(dry)
        wet.clear()
        strokeFrom = 0
    }

    private fun end() {
        open = false
        removeCallbacks(takeBackTip)
        points.clear()
        live = LiveInk(points, style)
        lastTail = RectF()
    }

    // ---- the pen (UI thread)

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        input.onTouch(event)
        return true
    }

    override fun down(event: MotionEvent, index: Int) {
        removeCallbacks(dry)
        end()
        open = true
        strokeFrom = wet.size
        startedAt = event.eventTime
        add(event, index)
        paint(null)
    }

    override fun move(event: MotionEvent, index: Int) {
        if (!open) return
        for (h in 0 until event.historySize) {
            points.add(
                event.getHistoricalX(index, h) / scale,
                event.getHistoricalY(index, h) / scale,
                (event.getHistoricalEventTime(h) - startedAt).toFloat(),
                event.getHistoricalPressure(index, h).coerceIn(0f, 1f),
            )
        }
        add(event, index)
        paint(if (prediction) input.predict() else null)
    }

    override fun up(event: MotionEvent, index: Int) {
        if (!open) return
        // The lift itself has no pressure and would thin the end; the board leaves it out too.
        paint(null) // the last frame: no predicted tip left behind
        keep(live.tail(null))
        val stroke = wet.subList(strokeFrom, wet.size).toList()
        val box = RectF()
        for (p in stroke) box.union(p.box)
        paper?.add(RectF(box.left * scale, box.top * scale, box.right * scale, box.bottom * scale)) { canvas ->
            canvas.scale(scale, scale)
            for (p in stroke) draw(canvas, p.pieces, uiPaint)
        }
        end()
        postDelayed(dry, DRY_MS)
    }

    override fun cancel(event: MotionEvent) {
        if (!open) return
        end()
        commit() // the page has every finished stroke, and not this one
    }

    private fun add(event: MotionEvent, i: Int) = points.add(
        event.getX(i) / scale,
        event.getY(i) / scale,
        (event.eventTime - startedAt).toFloat(),
        event.getPressure(i).coerceIn(0f, 1f),
    )

    private fun keep(pieces: Pieces): RectF {
        val box = bounds(pieces)
        if (pieces.count > 0) wet += Patch(pieces, box)
        return box
    }

    private fun paint(predicted: MotionEvent?) {
        removeCallbacks(takeBackTip)
        val box = RectF(lastTail)
        box.union(keep(live.settle()))
        val next = predicted?.let {
            // The board's cap is in CSS px at zoom 1, and so are these points.
            trustNext(
                points,
                (it.x / scale).toDouble(),
                (it.y / scale).toDouble(),
                (it.eventTime - startedAt).toDouble(),
                1.0,
            )
        }
        predicted?.recycle()
        val tail = live.tail(next)
        lastTail = bounds(tail)
        box.union(lastTail)
        if (next != null) postDelayed(takeBackTip, TIP_MS)
        if (box.isEmpty || !ready) return
        val ink = wet.filter { RectF.intersects(it.box, box) }.toTypedArray()
        renderer?.renderFrontBufferedLayer(Frame(box, ink, tail))
    }

    // ---- the screen (render thread)

    override fun onDrawFrontBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, param: Frame) {
        canvas.save()
        canvas.scale(scale, scale)
        canvas.clipRect(param.box)
        canvas.drawColor(Color.TRANSPARENT, BlendMode.CLEAR)
        for (p in param.ink) draw(canvas, p.pieces, renderPaint)
        draw(canvas, param.tail, renderPaint)
        canvas.restore()
    }

    override fun onDrawMultiBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, params: Collection<Frame>) {
        paper?.draw(canvas)
    }

    private fun draw(canvas: Canvas, pieces: Pieces, paint: Paint) {
        val d = pieces.data
        for (i in 0 until pieces.count) {
            val o = i * Pieces.STRIDE
            paint.strokeWidth = d[o + 4]
            paint.alpha = (d[o + 5] * 255).toInt()
            canvas.drawLine(d[o], d[o + 1], d[o + 2], d[o + 3], paint)
        }
    }

    /** An empty box for no pieces, which [RectF.union] ignores. */
    private fun bounds(pieces: Pieces): RectF {
        if (pieces.count == 0) return RectF()
        val d = pieces.data
        val box = RectF(Float.MAX_VALUE, Float.MAX_VALUE, -Float.MAX_VALUE, -Float.MAX_VALUE)
        for (i in 0 until pieces.count) {
            val o = i * Pieces.STRIDE
            val pad = d[o + 4] / 2 + 1 // the round cap, and a pixel of smoothing
            box.left = min(box.left, min(d[o], d[o + 2]) - pad)
            box.top = min(box.top, min(d[o + 1], d[o + 3]) - pad)
            box.right = max(box.right, max(d[o], d[o + 2]) + pad)
            box.bottom = max(box.bottom, max(d[o + 1], d[o + 3]) + pad)
        }
        return box
    }

    companion object {
        val INK = Color.rgb(17, 17, 17)

        /** The board's default pen, in CSS px. */
        const val WIDTH = 2.5

        /** How long the pen rests before finished strokes leave the front buffer. */
        private const val DRY_MS = 400L

        /** A predicted tip that no sample confirms is taken back (`PREDICT_HOLD_MS`). */
        private const val TIP_MS = 50L
    }
}
