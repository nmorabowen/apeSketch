package apesketch.trial

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Matrix
import android.view.MotionEvent
import android.view.View
import android.widget.FrameLayout
import androidx.ink.authoring.InProgressStrokeId
import androidx.ink.authoring.InProgressStrokesFinishedListener
import androidx.ink.authoring.InProgressStrokesView
import androidx.ink.brush.Brush
import androidx.ink.brush.StockBrushes
import androidx.ink.rendering.android.canvas.CanvasStrokeRenderer
import androidx.ink.strokes.Stroke

/**
 * Google's ink library with its own pressure pen: the yardstick for [OurInk].
 * Its prediction is not capped as ours is, so compare with prediction off too.
 */
@SuppressLint("ViewConstructor", "ClickableViewAccessibility")
class GoogleInk(context: Context) :
    FrameLayout(context), InkSurface, PenInput.Listener, InProgressStrokesFinishedListener {
    override val view get() = this
    override var prediction = true

    private val finished = ArrayList<Stroke>()
    private val renderer = CanvasStrokeRenderer.create()
    private val brush = Brush.createWithColorIntArgb(
        family = StockBrushes.pressurePen(),
        colorIntArgb = OurInk.INK,
        size = OurInk.WIDTH.toFloat() * resources.displayMetrics.density,
        epsilon = 0.1f,
    )
    private var stroke: InProgressStrokeId? = null

    private val paper = object : View(context) {
        override fun onDraw(canvas: Canvas) {
            canvas.drawColor(Paper.COLOR)
            for (s in finished) renderer.draw(canvas, s, IDENTITY)
        }
    }
    private val live = InProgressStrokesView(context)
    private val input = PenInput(live, this)

    init {
        addView(paper)
        addView(live)
        live.eagerInit()
        live.addFinishedStrokesListener(this)
        live.setOnTouchListener { _, event ->
            input.onTouch(event)
            true
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        post { input.attached() }
    }

    override fun clear() {
        input.reset()
        stroke = null
        live.cancelUnfinishedStrokes()
        finished.clear()
        paper.invalidate()
    }

    override fun onStrokesFinished(strokes: Map<InProgressStrokeId, Stroke>) {
        finished += strokes.values
        paper.invalidate()
        live.removeFinishedStrokes(strokes.keys)
    }

    override fun down(event: MotionEvent, index: Int) {
        stroke = live.startStroke(event, event.getPointerId(index), brush)
    }

    override fun move(event: MotionEvent, index: Int) {
        val id = stroke ?: return
        val ahead = if (prediction) input.predict() else null
        try {
            live.addToStroke(event, event.getPointerId(index), id, ahead)
        } finally {
            ahead?.recycle()
        }
    }

    override fun up(event: MotionEvent, index: Int) {
        stroke?.let { live.finishStroke(event, event.getPointerId(index), it) }
        stroke = null
    }

    override fun cancel(event: MotionEvent) {
        stroke?.let { live.cancelStroke(it, event) }
        stroke = null
    }

    private companion object {
        val IDENTITY = Matrix()
    }
}
