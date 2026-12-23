package apesketch.trial

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.RectF
import kotlin.math.min

/**
 * The finished ink, as square tiles. A tile is never drawn on once shown: a stroke
 * replaces the tiles it touches with new ones. So the render thread can read them
 * without a lock, and a short stroke sends it a few tiles, not the whole page.
 */
class Paper(val width: Int, val height: Int) {
    private class Tile(val bitmap: Bitmap, val x: Float, val y: Float)

    @Volatile private var tiles: List<Tile> = blank()

    private fun blank(): List<Tile> {
        val out = ArrayList<Tile>()
        for (y in 0 until height step SIZE) for (x in 0 until width step SIZE) {
            val b = Bitmap.createBitmap(min(SIZE, width - x), min(SIZE, height - y), Bitmap.Config.ARGB_8888)
            b.eraseColor(COLOR)
            out += Tile(b, x.toFloat(), y.toFloat())
        }
        return out
    }

    /** Draw on the page inside [box] (pixels). [paint] may run once per tile. */
    fun add(box: RectF, paint: (Canvas) -> Unit) {
        tiles = tiles.map { t ->
            if (!box.intersects(t.x, t.y, t.x + t.bitmap.width, t.y + t.bitmap.height)) return@map t
            val copy = t.bitmap.copy(Bitmap.Config.ARGB_8888, true)
            paint(Canvas(copy).apply { translate(-t.x, -t.y) })
            Tile(copy, t.x, t.y)
        }
    }

    fun clear() {
        tiles = blank()
    }

    fun draw(canvas: Canvas) {
        for (t in tiles) canvas.drawBitmap(t.bitmap, t.x, t.y, null)
    }

    companion object {
        const val SIZE = 256

        /** The board's paper. */
        val COLOR = Color.rgb(0xf4, 0xf0, 0xe6)
    }
}
