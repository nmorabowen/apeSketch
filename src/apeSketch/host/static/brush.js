/**
 * Ink display presets (IQ-1 PR4).
 * Document/ops still store raw [x,y,t,pressure]; these curves only affect canvas paint.
 */
globalThis.apeSketchBrush = {
  USE_INK_PREDICT: true,
  /** px/ms at which the velocity taper saturates */
  SPEED_REF: 3,
  /** Subdivide segments longer than this (page px) */
  SPLIT_PX: 3,
  STEP_PX: 1.5,
  MAX_SPLITS: 8,
  /**
   * Predicted tip: horizon (ms) and longest extra length (screen px), for our
   * own straight guess and for the browser's prediction.
   */
  PREDICT_MS: 16,
  PREDICT_MAX_PX: 8,
  NATIVE_MAX_PX: 24,
  /** Touch devices: let ink skip the browser's compositor (board.js). */
  USE_LOW_LATENCY: true,
  pen: {
    round: { pressure: [0.35, 1.3], velocity: -0.15, inertia: 1 },
    square: { pressure: [0.4, 1.2], velocity: -0.1, inertia: 1 },
    chisel: { pressure: [0.5, 1.0], velocity: -0.05, inertia: 1 },
  },
  /**
   * The smooth brush (ribbon.js): what a round pen paints once its pressure
   * varies. Lengths in page px, speeds in px/ms. kinds/_ribbon.py has the same
   * numbers for the exports.
   */
  ribbon: {
    /** Samples averaged on each side, and how far that may move one. */
    WINDOW: 4,
    MAX_SHIFT_PX: 0.5,
    /** The press that gives the full width: a hand uses little of the pen's range. */
    FULL_PRESSURE: 0.45,
    CURVE: 0.8,
    /** Share of the width with no press, and what a full one adds. */
    WIDTH: [0.25, 0.9],
    MIN_RADIUS: 0.4,
    STEP_PX: 1.5,
    MAX_SPLITS: 8,
    /** Speeds at an end of a careful stop and of a flick, over this many steps. */
    SLOW: 0.08,
    FAST: 0.6,
    SPEED_SAMPLES: 4,
    /** Taper length, and share of the width left at the tip: careful stop, flick. */
    TAPER_PX: [2.5, 12],
    TAPER_TIP: [0.8, 0.15],
    /** A pen lands blunter than it leaves. */
    START_SHARE: 0.7,
    /** Smoothing can shorten the open end a little: ink settles this far from the taper. */
    MARGIN_PX: 4,
  },
  fountain: {
    round: { pressure: [0.45, 1.8], velocity: -0.2, inertia: 0.35 },
    square: { pressure: [0.45, 1.8], velocity: -0.2, inertia: 0.35 },
    chisel: { pressure: [0.45, 1.8], velocity: -0.15, inertia: 0.35 },
  },
  chalk: {
    round: { pressure: [0.55, 1.05], velocity: -0.08, inertia: 1 },
    square: { pressure: [0.55, 1.05], velocity: -0.08, inertia: 1 },
    chisel: { pressure: [0.55, 1.05], velocity: -0.06, inertia: 1 },
  },
};
