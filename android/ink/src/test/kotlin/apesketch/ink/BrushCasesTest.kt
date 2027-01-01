package apesketch.ink

import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** What `ink.js` paints is what this port paints (`tests/js/brush_cases.mjs` writes the cases). */
class BrushCasesTest {
    private val root: JsonObject =
        JsonParser.parseString(File(System.getProperty("fixtures"), "brush_cases.json").readText()).asJsonObject

    private fun numbers(a: JsonArray) = a.map { it.asDouble }

    private fun samples(raw: JsonArray, count: Int) = Samples(4).apply {
        for (i in 0 until count) {
            val p = numbers(raw[i].asJsonArray)
            add(p[0].toFloat(), p[1].toFloat(), p[2].toFloat(), p[3].toFloat())
        }
    }

    private fun check(name: String, want: JsonArray, got: List<Pieces>) {
        val flat = got.flatMap { it.data.take(it.count * Pieces.STRIDE) }
        assertEquals("$name: pieces", want.size(), flat.size / Pieces.STRIDE)
        want.forEachIndexed { i, piece ->
            numbers(piece.asJsonArray).forEachIndexed { j, v ->
                assertEquals("$name: piece $i field $j", v, flat[i * Pieces.STRIDE + j].toDouble(), 2e-3)
            }
        }
    }

    @Test
    fun strokesPaintAsTheBoardPaintsThem() {
        val cases = root.getAsJsonArray("cases")
        assertTrue(cases.size() >= 8)
        for (case in cases.map { it.asJsonObject }) {
            val name = case["name"].asString
            val raw = case.getAsJsonArray("points")
            val style = Style(0, case["width"].asDouble, case["kind"].asString, case["tip"].asString)
            val next = case["next"].takeIf { it.isJsonArray }?.let {
                val n = numbers(it.asJsonArray)
                Sample(n[0], n[1], n[2], n[3])
            }
            val want = case.getAsJsonArray("pieces")
            check(name, want, listOf(LiveInk(samples(raw, raw.size()), style).tail(next)))

            // The same stroke arriving frame by frame, settled as it grows.
            val growing = Samples(4)
            val live = LiveInk(growing, style)
            val settled = mutableListOf<Pieces>()
            raw.forEachIndexed { i, p ->
                val v = numbers(p.asJsonArray)
                growing.add(v[0].toFloat(), v[1].toFloat(), v[2].toFloat(), v[3].toFloat())
                if (i % 3 == 0) {
                    settled += live.settle()
                    live.tail(null)
                }
            }
            settled += live.settle()
            check("$name, live", want, settled + live.tail(next))
        }
    }

    @Test
    fun predictionsAreCappedAsOnTheBoard() {
        for (case in root.getAsJsonArray("trust").map { it.asJsonObject }) {
            val raw = case.getAsJsonArray("points")
            val p = numbers(case.getAsJsonArray("predicted"))
            val got = trustNext(samples(raw, raw.size()), p[0], p[1], p[2], case["scale"].asDouble)
            if (case["next"].isJsonNull) {
                assertNull(got)
                continue
            }
            val want = numbers(case.getAsJsonArray("next"))
            listOf(got!!.x, got.y, got.t, got.pressure).forEachIndexed { i, v -> assertEquals(want[i], v, 1e-3) }
        }
    }
}
