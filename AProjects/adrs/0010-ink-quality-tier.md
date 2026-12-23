# ADR 0010 — Ink quality stays on the current Canvas stack (Tier A)

**Status:** Accepted (2026-08-19)

## Context

Stylus pressure was already stored on every sample, but the board felt
thin compared with native drawing apps: one Pointer Event per frame,
full-scene redraws while inking, distance-only thinning, and straight
segments. We considered a WebGL stamp engine or waiting for the native
Android client (P4) before investing in feel.

apeSketch remains an ink **bridge** (ADR 0002), not an illustration
product. Feel still matters: agents and humans look at the same strokes.

## Decision

1. **Stay on Canvas 2D + vanilla `board.js` + Python Document.** Do not
   add a GPU ink engine until measurements show the browser is the
   ceiling.
2. **Tier A (this tree):** coalesced Pointer Events, packed open-stroke
   buffer, pressure-aware commit decimation, dedicated live-stroke layer,
   display-only spline / velocity / fountain inertia / short prediction.
   Document/ops stay raw `[x, y, t, pressure]`.
3. **Tier B (later, still web):** stamp atlas, calibration UI, richer
   brushes — only after `scripts/bench_draw.mjs` shows Tier A is stable.
4. **Tier C (later):** native Android/iOS capture (existing P4). Required
   for Procreate-class latency on iPad; not a prerequisite for Tier A.

Quality gates for Tier A (headless draw bench, medium tier):

| Metric | Target |
|---|---|
| `live_stroke_ms` p95 | &lt; 4 ms |
| `input_to_glass_ms` p95 (first frame / base capture) | &lt; 25 ms |
| `coalesced_per_frame` (simulated) | &gt; 1 |

## Alternatives rejected

| Rejected | Why |
|---|---|
| WebGL / stamp engine now | Costly; Canvas 2D still has headroom |
| Native-only ink quality | Delays every capture client; Document already has pressure |
| Put splines in the Op log | Replay and agents should see captured samples; display can densify |

## Consequences

Tune feel in `host/static/brush.js`. Change capture/commit in `board.js`.
Do not widen `InkPoint` (tilt, twist) until a client actually captures it.
SVG export may stay per-segment pressure widths; canvas is the live truth.

## Amendment A1 — a frame costs what is new (2026-12-22)

Still Tier A: Canvas 2D, raw ops, the same gates. What changed is how the
live stroke reaches the screen.

- **Pieces.** All but the last two curve segments of a stroke are final once
  the next point is in. `ink.js` (`createLiveInk`) paints those once onto the
  live layer and only repaints the tail. The result must equal painting the
  whole stroke (`tests/test_live_ink.py`).
- **Pen down and up do not re-bake.** The page's baked ink stays valid while a
  stroke is open; when it ends, only that stroke is added (`appendInk`).
- **Frames are composed off screen** and copied to the visible canvas, so that
  canvas may skip the browser's compositor (`desynchronized`) without showing
  a half-drawn frame. On for touch devices; `USE_LOW_LATENCY` in `brush.js` or
  `?lowlatency=0` turns it off.
- **Prediction** uses the browser's (`getPredictedEvents`), else the straight
  guess. Caps are in screen px, and a tip nothing confirms is taken back after
  50 ms.

## Amendment A2 — a real pen paints one smooth ribbon (2026-12-23)

Written with the S Pen, the board felt fine but less polished than a native
notes app: the line showed the digitizer's jitter, and its ends were blunt.

- **The smooth brush** (`ribbon.js`; its numbers are `apeSketchBrush.ribbon` in
  `brush.js`). Samples are averaged over a symmetric window, no sample moving
  more than 0.5 page px, so the line gains no lag and keeps its corners. The
  stroke is the filled hull of a line of circles. Its ends taper by pen speed: a
  slow stop stays round, a flick runs out fine.
- **Who gets it:** kind pen, tip round, and pressures that are not all equal.
  Mouse, finger and agent strokes have constant pressure and keep their look, as
  do the other kinds and tips. A dashed, headed or closed pen stroke is drawn at
  the ribbon's width for its mean pressure.
- **A tap is a dot** in every brush. It used to draw nothing.
- **Exports draw the same brush** (`kinds/_ribbon.py`). This replaces "SVG export
  may stay per-segment" for these strokes. `tests/test_ribbon.py` compares the
  two implementations, so change both together.
- **The Document is unchanged:** raw samples, no new field. Old pen strokes
  therefore look slightly different when opened. Thinning at commit now follows
  the zoom, so strokes written zoomed in keep more samples.
- **Pieces (A1) stay.** A ribbon settles circles instead of segments. Fill at
  most 64 hulls per path: one path for a 5 s scribble froze the page for a third
  of a second, which the benches, with 180-sample strokes, do not show.

Accepted for now: an end cut by the partial eraser tapers as if flicked, because
the samples next to the cut are fast. A blunt cut would need a mark in the
Document. A cut piece of a few samples that share one pressure falls back to the
plain brush.
