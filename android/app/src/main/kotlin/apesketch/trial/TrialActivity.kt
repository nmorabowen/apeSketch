package apesketch.trial

import android.app.Activity
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.Switch
import android.widget.TextView

/** A surface the pen writes on. Only a pen: fingers and palms are ignored (A0). */
interface InkSurface {
    val view: View
    var prediction: Boolean

    fun clear()
}

/**
 * Phase A0 (`AProjects/specs/android-app.md`): our ink, a smoother brush
 * for it and `androidx.ink`, one at a time on the same screen, to film against the board in Chrome. Nothing is saved.
 */
class TrialActivity : Activity() {
    private lateinit var page: FrameLayout
    private lateinit var info: TextView
    private lateinit var predict: Switch
    private var surface: InkSurface? = null

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        // Ask for the fastest mode at the current resolution: the trial compares frames.
        @Suppress("DEPRECATION") val display = windowManager.defaultDisplay
        val now = display.mode
        val fastest = display.supportedModes
            .filter { it.physicalWidth == now.physicalWidth && it.physicalHeight == now.physicalHeight }
            .maxByOrNull { it.refreshRate }
        if (fastest != null) window.attributes = window.attributes.apply { preferredDisplayModeId = fastest.modeId }

        page = FrameLayout(this)
        info = TextView(this).apply { setPadding(24, 0, 24, 0) }
        predict = Switch(this).apply {
            setText(R.string.prediction)
            isChecked = true
            setOnCheckedChangeListener { _, on -> surface?.prediction = on }
        }
        val ours = RadioButton(this).apply { id = View.generateViewId(); setText(R.string.ours) }
        val smooth = RadioButton(this).apply { id = View.generateViewId(); setText(R.string.smooth) }
        val google = RadioButton(this).apply { id = View.generateViewId(); setText(R.string.google) }
        val which = RadioGroup(this).apply {
            orientation = LinearLayout.HORIZONTAL
            addView(ours)
            addView(smooth)
            addView(google)
            setOnCheckedChangeListener { _, id ->
                show(
                    when (id) {
                        google.id -> GoogleInk(context)
                        smooth.id -> OurInk.smooth(context)
                        else -> OurInk.board(context)
                    },
                )
            }
        }
        val bar = LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(which)
            addView(predict)
            addView(Button(context).apply { setText(R.string.clear); setOnClickListener { surface?.clear() } })
            addView(info)
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(page, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
            setOnApplyWindowInsetsListener { v, insets ->
                @Suppress("DEPRECATION")
                v.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop, insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
                insets
            }
        }
        setContentView(root)
        ours.isChecked = true
    }

    private fun show(next: InkSurface) {
        page.removeAllViews()
        next.prediction = predict.isChecked
        surface = next
        page.addView(next.view, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
    }

    /** The screen's rate now: the system may lower it, and a film at 60 Hz proves nothing. */
    private val showRate = object : Runnable {
        override fun run() {
            val hz = page.display?.refreshRate ?: 0f
            info.text = "${Build.MODEL} · Android ${Build.VERSION.RELEASE} · %.0f Hz".format(hz)
            page.postDelayed(this, 1000)
        }
    }

    override fun onResume() {
        super.onResume()
        page.post(showRate)
    }

    override fun onPause() {
        page.removeCallbacks(showRate)
        super.onPause()
    }
}
