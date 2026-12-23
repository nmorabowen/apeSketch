package apesketch.ink

import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SmoothInkTest {
    private fun wave(i: Int) = floatArrayOf(i * 1.4f, 40f + 20f * sin(i / 9f), i * 4f, 0.2f + 0.1f * sin(i / 5f))

    @Test
    fun `drawing in steps, with prediction, gives the stroke drawn at once`() {
        for (n in listOf(1, 2, 3, 7, 20, 45, 300)) {
            val points = Samples()
            val live = SmoothInk(points, 2.5)
            var kept = FloatArray(0)
            for (i in 0 until n) {
                wave(i).let { points.add(it[0], it[1], it[2], it[3]) }
                val tip = wave(i + 3)
                live.update(if (i % 2 == 0) Sample(tip[0].toDouble(), tip[1].toDouble(), 0.0, 0.3) else null)
                for (k in kept.indices) assertEquals("settled circles changed at $i", kept[k], live.data[k], 0f)
                kept = live.data.copyOf(live.settled * 3)
            }
            live.update(lifted = true)
            val whole = SmoothInk(points, 2.5).apply { update(lifted = true) }
            assertEquals("n=$n", whole.count, live.count)
            for (k in 0 until whole.count * 3) assertEquals("n=$n value $k", whole.data[k], live.data[k], 1e-3f)
            if (n == 300) assertTrue("nothing settles: every frame would repaint the stroke", kept.size > 600)
        }
    }

    @Test
    fun `a fast zigzag keeps its corners`() {
        val points = Samples()
        for (i in 0 until 12) points.add(i * 20f, if (i % 2 == 0) 0f else 70f, i * 4f, 0.3f)
        val ink = SmoothInk(points, 2.5).apply { update(lifted = true) }
        for (i in 0 until points.count) {
            val near = (0 until ink.count).minOf {
                hypot(ink.data[it * 3] - points.data[i * 4], ink.data[it * 3 + 1] - points.data[i * 4 + 1])
            }
            assertTrue("corner $i moved $near px", near <= 0.51f)
        }
    }

    @Test
    fun `the tip is where the pen is, and jitter shrinks`() {
        val points = Samples()
        for (i in 0 until 60) points.add(i * 1.5f, if (i % 2 == 0) 10.3f else 9.7f, i * 4f, 0.3f)
        val ink = SmoothInk(points, 2.5).apply { update() }
        val end = (ink.count - 1) * 3
        assertEquals(59 * 1.5f, ink.data[end], 0f)
        assertEquals(9.7f, ink.data[end + 1], 0f)
        for (k in 20 until ink.count - 20) assertTrue(abs(ink.data[k * 3 + 1] - 10f) < 0.06f)
    }
}
