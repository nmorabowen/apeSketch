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
import apesketch.ink.Sample
import apesketch.ink.Style
import apesketch.ink.trustNext
import kotlin.math.ceil
import kotlin.math.floor

/**
 * Our brush on the front buffer: what the pen draws goes to the screen without
 * waiting for the compositor. [newStroke] gives the brush.
 *
 * The front buffer keeps what was painted, so a frame wipes only the box the last
 * tail covered and repaints the pieces that touch it. Finished strokes stay there
 * too while the person writes: a commit to the normal layer holds back the next
 * stroke until it is on screen, so it waits for a pause.
 */
@SuppressLint("ViewConstructor")
class OurInk(context: Context, private val newStroke: () -> WetStroke) :
    SurfaceView(context), InkSurface, PenInput.Listener, CanvasFrontBufferedRenderer.Callback<OurInk.Frame> {

    /** One frame: wipe [box] (whole screen px), then paint [ink] inside it. */
    class Frame(val box: RectF, val ink: List<Mark>)

    override val view get() = this
    override var prediction = true

    private val scale = resources.displayMetrics.density // page px are CSS px, as on the board
    private val input = PenInput(this, this)
    private var open: WetStroke? = null
    private var startedAt = 0L

    /** Finished strokes still on the front buffer: those since the last commit. */
    private val wet = ArrayList<WetStroke>()

    @Volatile private var paper: Paper? = null
    private var ready = false // the surface exists, so the renderer has its layers
    private var renderer: CanvasFrontBufferedRenderer<Frame>? = null

    // One per thread: a Paint is not safe to share.
    private val uiPaint = strokePaint()
    private val renderPaint = strokePaint()

    private val dry = Runnable { commit() }
    private val takeBackTip = Runnable { open?.let { show(it.advance(null)) } }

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
        if (ready) renderer?.commit()
    }

    /** Forget the open stroke and what is on the front buffer. */
    private fun drop() {
        end()
        input.reset()
        removeCallbacks(dry)
        wet.clear()
    }

    private fun end() {
        open = null
        removeCallbacks(takeBackTip)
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
        val stroke = newStroke()
        open = stroke
        startedAt = event.eventTime
        add(stroke, event, index)
        show(stroke.advance(null))
    }

    override fun move(event: MotionEvent, index: Int) {
        val stroke = open ?: return
        for (h in 0 until event.historySize) {
            stroke.points.add(
                event.getHistoricalX(index, h) / scale,
                event.getHistoricalY(index, h) / scale,
                (event.getHistoricalEventTime(h) - startedAt).toFloat(),
                event.getHistoricalPressure(index, h).coerceIn(0f, 1f),
            )
        }
        add(stroke, event, index)
        val next = if (prediction) input.predict()?.let { tip(stroke, it) } else null
        removeCallbacks(takeBackTip)
        if (next != null) postDelayed(takeBackTip, TIP_MS)
        show(stroke.advance(next))
    }

    override fun up(event: MotionEvent, index: Int) {
        val stroke = open ?: return
        // The lift itself has no pressure and would thin the end; the board leaves it out too.
        show(stroke.finish()) // the last frame: no predicted tip left behind
        end()
        wet += stroke
        val box = stroke.bounds()
        val mark = stroke.within(box)
        paper?.add(RectF(box.left * scale, box.top * scale, box.right * scale, box.bottom * scale)) { canvas ->
            canvas.scale(scale, scale)
            mark?.draw(canvas, uiPaint)
        }
        postDelayed(dry, DRY_MS)
    }

    override fun cancel(event: MotionEvent) {
        if (open == null) return
        end()
        commit() // the page has every finished stroke, and not this one
    }

    private fun add(stroke: WetStroke, event: MotionEvent, i: Int) = stroke.points.add(
        event.getX(i) / scale,
        event.getY(i) / scale,
        (event.eventTime - startedAt).toFloat(),
        event.getPressure(i).coerceIn(0f, 1f),
    )

    private fun tip(stroke: WetStroke, predicted: MotionEvent): Sample? {
        // The board's cap is in CSS px at zoom 1, and so are these points.
        val next = trustNext(
            stroke.points,
            (predicted.x / scale).toDouble(),
            (predicted.y / scale).toDouble(),
            (predicted.eventTime - startedAt).toDouble(),
            1.0,
        )
        predicted.recycle()
        return next
    }

    /** Repaint [changed] (page px) on the front buffer, to whole pixels: a cut one would show a seam. */
    private fun show(changed: RectF) {
        if (changed.isEmpty || !ready) return
        val px = RectF(
            floor(changed.left * scale), floor(changed.top * scale),
            ceil(changed.right * scale), ceil(changed.bottom * scale),
        )
        val box = RectF(px.left / scale, px.top / scale, px.right / scale, px.bottom / scale)
        val ink = wet.mapNotNull { it.within(box) } + listOfNotNull(open?.within(box))
        renderer?.renderFrontBufferedLayer(Frame(px, ink))
    }

    // ---- the screen (render thread)

    override fun onDrawFrontBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, param: Frame) {
        canvas.save()
        canvas.clipRect(param.box)
        canvas.drawColor(Color.TRANSPARENT, BlendMode.CLEAR)
        canvas.scale(scale, scale)
        for (mark in param.ink) mark.draw(canvas, renderPaint)
        canvas.restore()
    }

    override fun onDrawMultiBufferedLayer(canvas: Canvas, bufferWidth: Int, bufferHeight: Int, params: Collection<Frame>) {
        paper?.draw(canvas)
    }

    companion object {
        val INK = Color.rgb(17, 17, 17)

        /** The board's default pen, in CSS px. */
        const val WIDTH = 2.5

        /** The board's brush. */
        fun board(context: Context) = OurInk(context) { PieceStroke(Style(INK, WIDTH)) }

        /** The smooth trial brush. */
        fun smooth(context: Context) = OurInk(context) { RibbonStroke(WIDTH) }

        /** How long the pen rests before finished strokes leave the front buffer. */
        private const val DRY_MS = 400L

        /** A predicted tip that no sample confirms is taken back (`PREDICT_HOLD_MS`). */
        private const val TIP_MS = 50L
    }
}
