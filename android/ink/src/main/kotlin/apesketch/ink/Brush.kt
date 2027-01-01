package apesketch.ink

import kotlin.math.max
import kotlin.math.min

/**
 * The display presets of `host/static/brush.js`, ported. Same numbers, same rule
 * (ADR 0017 §5): change them there first, regenerate `brush_cases.json`, then here.
 */
object Brush {
    const val SPEED_REF = 3.0
    const val SPLIT_PX = 3.0
    const val STEP_PX = 1.5
    const val MAX_SPLITS = 8
    const val PREDICT_MAX_PX = 24.0 // NATIVE_MAX_PX: the platform predicts, not we

    internal class Preset(val low: Double, val span: Double, val velocity: Double, val inertia: Double)

    private val presets = mapOf(
        "pen" to mapOf(
            "round" to Preset(0.35, 1.3, -0.15, 1.0),
            "square" to Preset(0.4, 1.2, -0.1, 1.0),
            "chisel" to Preset(0.5, 1.0, -0.05, 1.0),
        ),
        "fountain" to mapOf(
            "round" to Preset(0.45, 1.8, -0.2, 0.35),
            "square" to Preset(0.45, 1.8, -0.2, 0.35),
            "chisel" to Preset(0.45, 1.8, -0.15, 0.35),
        ),
        "chalk" to mapOf(
            "round" to Preset(0.55, 1.05, -0.08, 1.0),
            "square" to Preset(0.55, 1.05, -0.08, 1.0),
            "chisel" to Preset(0.55, 1.05, -0.06, 1.0),
        ),
    )

    internal fun preset(kind: String, tip: String): Preset {
        val group = presets[kind] ?: presets.getValue("pen")
        return group[tip] ?: group.getValue("round")
    }

    /** Line width for a pressure and a speed (page px per ms): `widthAtSample`. */
    fun width(base: Double, pressure: Double, speed: Double, kind: String, tip: String): Double {
        val p = preset(kind, tip)
        val w = base * (p.low + max(0.0, min(1.0, pressure)) * p.span)
        return w * (1 + p.velocity * min(max(speed, 0.0) / SPEED_REF, 1.0))
    }
}

/** How a stroke looks. `kind`: pen, fountain. `tip`: round, square. */
data class Style(val color: Int, val width: Double, val kind: String = "pen", val tip: String = "round")
