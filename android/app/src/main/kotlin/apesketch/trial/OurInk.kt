package apesketch.trial

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BlendMode
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.graphics.lowlatency.CanvasFrontBufferedRenderer
import androidx.input.motionprediction.MotionEventPredictor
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
 * The front buffer keeps what was painted, so a frame wipes only the box the
 * last tail covered and repaints the pieces that touch it. A finished stroke is
 * added to a bitmap of the page, which the normal (double-buffered) layer shows.
 */
@SuppressLint("ViewConstructor")
class OurInk(context: Context) : SurfaceView(context), InkSurface, CanvasFrontBufferedRenderer.Callback<OurInk.Frame> {
    /** One frame of the open stroke: wipe [box], then paint [settled] and [tail] inside it. */
    class Frame(val box: RectF, val settled: Array<Pieces>, val tail: Pieces)

    override val view get() = this
    override var prediction = true

    private val scale = resources.displayMetrics.density // page px are CSS px, as on the board
    private val style = Style(Color.rgb(17, 17, 17), 2.0)
    private val points = Samples()
    private var live = LiveInk(points, style)
    private val settled = ArrayList<Pieces>()
    private var lastTail = RectF()
    private var pen = -1
    private var startedAt = 0L
    private val predictor = MotionEventPredictor.newInstance(this)

    // The page. The UI thread adds strokes, the render thread shows it: both lock it.
    private val lock = Any()
    private var bitmap: Bitmap? = null
    private var renderer: CanvasFrontBufferedRenderer<Frame>? = null

    // One per thread: a Paint is not safe to share.
    private val uiPaint = strokePaint()
    private val renderPaint = strokePaint()

    init {
        holder.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) = Unit
            override fun surfaceDestroyed(h: SurfaceHolder) = Unit
            override fun surfaceChanged(h: SurfaceHolder, format: Int, width: Int, height: Int) = resize(width, height)
        })
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        renderer = CanvasFrontBufferedRenderer(this, this)
    }

    override fun onDetachedFromWindow() {
        renderer?.release(true)
        renderer = null
        super.onDetachedFromWindow()
    }

    private fun strokePaint() = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = this@OurInk.style.color
        this.style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }

    /**
     * Never commits: the renderer redraws by itself after a size change, and a
     * commit before it has its layers never ends, which holds back every frame after it.
     */
    private fun resize(width: Int, height: Int) {
        synchronized(lock) {
            val old = bitmap
            if (old?.width == width && old.height == height) return
            bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888).also { new ->
                new.eraseColor(PAPER)
                old?.let { Canvas(new).drawBitmap(it, 0f, 0f, null) }
            }
        }
    }

    override fun clear() {
        drop()
        synchronized(lock) { bitmap?.eraseColor(PAPER) }
        renderer?.commit()
    }

    // ---- the pen (UI thread)

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        val i = event.actionIndex
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN -> {
                if (pen < 0 && event.getToolType(i) == MotionEvent.TOOL_TYPE_STYLUS) {
                    requestUnbufferedDispatch(event)
                    drop()
                    pen = event.getPointerId(i)
                    startedAt = event.eventTime
                    predictor.record(event)
                    add(event, i)
                    paint(null)
                }
            }
            MotionEvent.ACTION_MOVE -> {
                val p = event.findPointerIndex(pen)
                if (pen >= 0 && p >= 0) {
                    predictor.record(event)
                    for (h in 0 until event.historySize) {
                        points.add(
                            event.getHistoricalX(p, h) / scale,
                            event.getHistoricalY(p, h) / scale,
                            (event.getHistoricalEventTime(h) - startedAt).toFloat(),
                            event.getHistoricalPressure(p, h).coerceIn(0f, 1f),
                        )
                    }
                    add(event, p)
                    paint(if (prediction) predictor.predict() else null)
                }
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> {
                if (pen >= 0 && event.getPointerId(i) == pen) {
                    add(event, i)
                    finish()
                }
            }
            MotionEvent.ACTION_CANCEL -> if (pen >= 0) {
                drop()
                renderer?.cancel()
            }
        }
        return true
    }

    private fun add(event: MotionEvent, i: Int) = points.add(
        event.getX(i) / scale,
        event.getY(i) / scale,
        (event.eventTime - startedAt).toFloat(),
        event.getPressure(i).coerceIn(0f, 1f),
    )

    private fun drop() {
        pen = -1
        points.clear()
        live = LiveInk(points, style)
        settled.clear()
        lastTail = RectF()
    }

    private fun paint(predicted: MotionEvent?) {
        val fresh = live.settle()
        if (fresh.count > 0) settled += fresh
        val next = predicted?.let { ev ->
            val p = ev.findPointerIndex(pen)
            if (p < 0) null
            else trustNext(
                points,
                (ev.getX(p) / scale).toDouble(),
                (ev.getY(p) / scale).toDouble(),
                (ev.eventTime - startedAt).toDouble(),
                scale.toDouble(),
            )
        }
        predicted?.recycle()
        val tail = live.tail(next)
        val tailBox = bounds(tail)
        val box = RectF(lastTail)
        join(box, tailBox)
        join(box, bounds(fresh))
        lastTail = tailBox
        if (box.isEmpty) return
        // Newest pieces last. Older ones matter only where the stroke crosses itself.
        val touching = settled.filter { RectF.intersects(bounds(it), box) }.toTypedArray()
        renderer?.renderFrontBufferedLayer(Frame(box, touching, tail))
    }

    private fun finish() {
        val fresh = live.settle()
        val rest = live.tail(null)
        synchronized(lock) {
            val canvas = bitmap?.let(::Canvas) ?: return@synchronized
            canvas.scale(scale, scale)
            for (piece in settled) draw(canvas, piece, uiPaint)
            draw(canvas, fresh, uiPaint)
            draw(canvas, rest, uiPaint)
        }
        drop()
        renderer?.commit()
    }

    // ---- the screen (render thread)

    override fun onDrawFrontBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, param: Frame) {
        canvas.save()
        canvas.scale(scale, scale)
        canvas.clipRect(param.box)
        canvas.drawColor(Color.TRANSPARENT, BlendMode.CLEAR)
        for (piece in param.settled) draw(canvas, piece, renderPaint)
        draw(canvas, param.tail, renderPaint)
        canvas.restore()
    }

    override fun onDrawMultiBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, params: Collection<Frame>) {
        synchronized(lock) { bitmap?.let { canvas.drawBitmap(it, 0f, 0f, null) } }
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

    private fun join(box: RectF, other: RectF) {
        if (!other.isEmpty) box.union(other)
    }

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
        /** The board's paper. */
        val PAPER = Color.rgb(0xf4, 0xf0, 0xe6)
    }
}
