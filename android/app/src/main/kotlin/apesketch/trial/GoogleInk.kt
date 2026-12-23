package apesketch.trial

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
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
import androidx.input.motionprediction.MotionEventPredictor

/** Google's ink library with its own pressure pen: the yardstick for [OurInk]. */
@SuppressLint("ViewConstructor", "ClickableViewAccessibility")
class GoogleInk(context: Context) : FrameLayout(context), InkSurface, InProgressStrokesFinishedListener {
    override val view get() = this
    override var prediction = true

    private val finished = ArrayList<Stroke>()
    private val renderer = CanvasStrokeRenderer.create()
    private val brush = Brush.createWithColorIntArgb(
        family = StockBrushes.pressurePen(),
        colorIntArgb = Color.rgb(17, 17, 17),
        size = 2f * resources.displayMetrics.density,
        epsilon = 0.1f,
    )
    private val predictor = MotionEventPredictor.newInstance(this)
    private var pen = -1
    private var stroke: InProgressStrokeId? = null

    private val paper = object : View(context) {
        override fun onDraw(canvas: Canvas) {
            canvas.drawColor(OurInk.PAPER)
            for (s in finished) renderer.draw(canvas, s, IDENTITY)
        }
    }
    private val live = InProgressStrokesView(context)

    init {
        addView(paper)
        addView(live)
        live.addFinishedStrokesListener(this)
        live.setOnTouchListener { v, event -> touch(v, event) }
    }

    override fun clear() {
        finished.clear()
        paper.invalidate()
    }

    override fun onStrokesFinished(strokes: Map<InProgressStrokeId, Stroke>) {
        finished += strokes.values
        paper.invalidate()
        live.removeFinishedStrokes(strokes.keys)
    }

    private fun touch(v: View, event: MotionEvent): Boolean {
        val i = event.actionIndex
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN -> {
                if (pen < 0 && event.getToolType(i) == MotionEvent.TOOL_TYPE_STYLUS) {
                    v.requestUnbufferedDispatch(event)
                    predictor.record(event)
                    pen = event.getPointerId(i)
                    stroke = live.startStroke(event, pen, brush)
                }
            }
            MotionEvent.ACTION_MOVE -> stroke?.let {
                predictor.record(event)
                val ahead = if (prediction) predictor.predict() else null
                live.addToStroke(event, pen, it, ahead)
                ahead?.recycle()
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> {
                if (pen >= 0 && event.getPointerId(i) == pen) {
                    stroke?.let { live.finishStroke(event, pen, it) }
                    pen = -1
                    stroke = null
                }
            }
            MotionEvent.ACTION_CANCEL -> {
                stroke?.let { live.cancelStroke(it, event) }
                pen = -1
                stroke = null
            }
        }
        return true
    }

    private companion object {
        val IDENTITY = Matrix()
    }
}
