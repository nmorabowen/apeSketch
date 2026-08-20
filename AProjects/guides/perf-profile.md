# Guide — continuous performance monitoring

## Strategy

apeSketch collects board metrics **continuously while the Session host runs**.
The HUD is optional; the recorder is not.

```
board (1 Hz snapshot)
   ├── localStorage ring (~3 min)
   └── POST /api/perf every 5 s → .apeSketch/perf/board-YYYY-MM-DD.jsonl
                                      └── GET /api/perf/summary
```

Use this as features land: denser ink, new tools, Android client. Compare
today’s JSONL (or Export) to an earlier export when something feels slower.

## Enable HUD

- Toolbar **Perf**, or **`P`**, or `?perf=1`
- **Export perf** now includes `live` + `history` + `server_summary`

Monitoring keeps running even with the HUD closed.

## Artifacts

| Location | Contents |
|---|---|
| Browser `localStorage` key `apeSketch.perf.history.v1` | Last ~180 one-second samples |
| `.apeSketch/perf/board-*.jsonl` (gitignored) | Append-only day files on the host machine |
| `GET /api/perf/summary` | Rolling averages for the current day file |

## Metrics

Same as before (`fps`, `redraw_ms`, `stamp_ms`, `commit_ms`, `emit_ms`,
scene size), plus:

- **trend** lines on the HUD (`vs ~30s`) for redraw/stamp/commit
- **server day** line from `/api/perf/summary`
- Fixed **fps** via a dedicated rAF loop (not “redraws per second”)
- **coalesce** — samples ingested per `pointermove` via `getCoalescedEvents()` (stylus often >1)
- **live_stroke_ms** — open-stroke layer paint + blit (should stay quiet while drawing)

## Erase hot path (client)

Partial / stroke erase should stay snappy as scenes grow. Current tactics:

**High**
1. **Overlay canvas** — eraser cursor moves without re-painting ink
2. **AABB culling** — stamp / hit-test skip strokes far from the brush
3. **Path stamping** — interpolate stamps along fast eraser moves
4. **Cached partial runs** — rebuild carved polylines only for touched strokes
5. **Ink bitmap cache** — blit stable strokes; live-draw only open / session ink
6. **Nearby-only partial session** — adopt strokes near the brush, grow as it moves
7. **Batched commit** — one WebSocket `ops` message for the lift

**Medium**
8. **Spatial hash** — cell index for stroke-erase / adopt queries
9. **Point decimation** — drop near-duplicate samples on capture and erase commit
10. **Grid layer cache** — blit cached grid (invalidates on pan/zoom/background)

## Draw capture (client)

Ink `pointermove` now consumes **coalesced** Pointer Events, not one sample
per frame. Stylus hardware often queues several `(x, y, t, pressure)` samples
between animation frames; skipping them made fast strokes look polygonal.

- `getCoalescedEvents()` when the browser provides it; otherwise the current event
- Duplicate `(x, y, t)` samples (including the `pointerdown` sample echoed on first move) are dropped
- HUD **coalesce** line: samples per move-event. Stylus should sit above `1`; mouse stays near `1`
- Open stroke lives in a packed `Float32Array` (`[x,y,t,p,…]`) that grows by doubling; live paint reads it in place
- Network `append_points` still runs at 32 ms, but **commit decimation** keeps pressure jumps and extrema, not only distance
- While the pen is down, a **base frame** (grid + committed ink + images/text) is cached; each move only redraws the open stroke (`live_ms` on the HUD)
- Display synthesis (canvas only): centripetal Catmull-Rom on long segments, velocity taper, fountain pressure inertia, optional 1-frame predicted tip (faded). Raw samples still go to the Document.

Targets (medium tier, `bench:draw`): **`live_ms` p95 &lt; 4 ms**, first-frame **`input_to_glass` p95 &lt; 25 ms**, simulated **coalesce &gt; 1** / move.

## Desktop vs tablet feel

Tablets often feel smoother because the canvas is smaller. Desktop lag was
dominated by **rebuilding the full ink/grid bitmaps on every pan pixel** and
uncapped devicePixelRatio. Current mitigations:

- Cap canvas DPR at 1.5
- Pan by **offset-blitting** cached layers; rebuild only on pan end / zoom
- Live stroke preview without reallocating the point array each move
- Continuous FPS rAF only while the Perf HUD is open

```bash
python -m apeSketch --port 9972 --no-browser
node scripts/bench_erase.mjs
node scripts/bench_draw.mjs
```

Draw bench writes `.apeSketch/perf/_bench_draw.json` (`live_stroke_*`,
`input_to_glass_*`, `coalesced_per_frame`, `points_raw` vs `points_committed`).
Erase bench still writes `_bench_high_medium.json`.

## Workflow while developing

1. Leave the host running during normal use.
2. When a change might affect ink/erase/pan, glance at Perf HUD trends.
3. If something regresses, Export perf and keep the JSON next to the PR/ADR note.
4. Optimize the dominant timer (`stamp_ms` vs `redraw_ms` vs `commit_ms`).

## Out of scope (for now)

- CI perf budgets / automated flamegraphs
- Multi-machine aggregation
- Agent-facing MCP for perf (easy later: read the JSONL)
