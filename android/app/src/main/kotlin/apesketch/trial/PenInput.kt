package apesketch.trial

import android.os.Build
import android.view.InputDevice
import android.view.MotionEvent
import android.view.View
import androidx.input.motionprediction.MotionEventPredictor

/**
 * The pen, and only the pen, out of a view's touch events. Both inks use this one,
 * so the trial compares renderers and not input handling.
 *
 * The predictor refuses events with a second pointer, so it is fed the pen alone:
 * a resting palm must not switch prediction off.
 */
class PenInput(private val view: View, private val pen: Listener) {
    interface Listener {
        fun down(event: MotionEvent, index: Int)

        fun move(event: MotionEvent, index: Int)

        fun up(event: MotionEvent, index: Int)

        fun cancel(event: MotionEvent)
    }

    private val predictor = MotionEventPredictor.newInstance(view)
    private var id = NONE
    private var device = 0
    private var downTime = 0L

    /** Call when the view is attached: samples then arrive at once, not once per frame. */
    fun attached() {
        // The event form of this call ignores ACTION_POINTER_DOWN, a pen landing after a palm.
        if (Build.VERSION.SDK_INT >= 30) view.requestUnbufferedDispatch(InputDevice.SOURCE_CLASS_POINTER)
    }

    /** Forget the stroke in progress. */
    fun reset() {
        id = NONE
    }

    /** Where the pen is about to be, or null. The caller recycles it. */
    fun predict(): MotionEvent? = if (id == NONE) null else predictor.predict()

    fun onTouch(event: MotionEvent) {
        val i = event.actionIndex
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN -> {
                if (id != NONE || event.getToolType(i) != MotionEvent.TOOL_TYPE_STYLUS) return
                if (Build.VERSION.SDK_INT < 30) view.requestUnbufferedDispatch(event)
                id = event.getPointerId(i)
                device = event.deviceId
                downTime = event.eventTime
                record(event, i, MotionEvent.ACTION_DOWN)
                pen.down(event, i)
            }
            MotionEvent.ACTION_MOVE -> {
                val p = index(event)
                if (p < 0) return
                record(event, p, MotionEvent.ACTION_MOVE)
                pen.move(event, p)
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> {
                if (index(event) != i) return
                val canceled = Build.VERSION.SDK_INT >= 33 && event.flags and MotionEvent.FLAG_CANCELED != 0
                record(event, i, if (canceled) MotionEvent.ACTION_CANCEL else MotionEvent.ACTION_UP)
                id = NONE
                if (canceled) pen.cancel(event) else pen.up(event, i)
            }
            MotionEvent.ACTION_CANCEL -> {
                val p = index(event)
                if (p < 0) return
                record(event, p, MotionEvent.ACTION_CANCEL)
                id = NONE
                pen.cancel(event)
            }
        }
    }

    /** The pen's index in [event], or -1 when the event is not about our pen. */
    private fun index(event: MotionEvent) =
        if (id == NONE || event.deviceId != device) -1 else event.findPointerIndex(id)

    private fun record(event: MotionEvent, i: Int, action: Int) {
        if (event.pointerCount == 1 && event.action == action) {
            predictor.record(event)
            return
        }
        val who = arrayOf(MotionEvent.PointerProperties().also { event.getPointerProperties(i, it) })
        val at = arrayOf(MotionEvent.PointerCoords())
        val history = if (action == MotionEvent.ACTION_MOVE) event.historySize else 0
        fun load(h: Int) = if (h < history) event.getHistoricalPointerCoords(i, h, at[0]) else event.getPointerCoords(i, at[0])
        load(0)
        val alone = MotionEvent.obtain(
            downTime, if (history > 0) event.getHistoricalEventTime(0) else event.eventTime, action, 1, who, at,
            event.metaState, event.buttonState, event.xPrecision, event.yPrecision,
            event.deviceId, event.edgeFlags, event.source, 0,
        )
        for (h in 1..history) {
            load(h)
            alone.addBatch(if (h < history) event.getHistoricalEventTime(h) else event.eventTime, at, event.metaState)
        }
        predictor.record(alone)
        alone.recycle()
    }

    private companion object {
        const val NONE = -1
    }
}
