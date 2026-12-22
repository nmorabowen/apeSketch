import {
  DEFAULT_TEXT_FONT,
  MIN_TEXT_SIZE,
  ensureTextBlocks,
  loadTextFonts,
  measureContentHeight,
  textFontCss,
} from "./textwrap.js";
import {
  blocksForEditor,
  blocksFromEditor,
  createMathClient,
  demoteFailedMath,
  mathRunsOf,
} from "./mathclient.js";
import { createEquationEditor } from "./equationeditor.js";
import { equationMath } from "./kinds/equation.js";
import { typedAnswer } from "./kinds/answers.js";
import { pointInBox as pointInImage, setBox } from "./kinds/box.js";
import Kinds from "./kinds/index.js";
import { dashArray, drawHeads, endDirection, headParts, isDecorated, styleExtras } from "./kinds/linestyle.js";
import {
  bboxHitsCircle,
  dist2,
  distPointSeg2,
  pointAsList,
  strokeBBox,
} from "./kinds/stroke.js";
import { innerOf, insideShape, layoutShape, outlinePath } from "./kinds/shape.js";
import { flattenBlocksPlain } from "./kinds/text.js";
import { blocksToFragment, splitBlocks } from "./editordom.js";
import { createSaveAlert, createUndoToast } from "./savealert.js";
import { createResync } from "./resync.js";
import { createFingerChoice, createPenGuard } from "./penguard.js";
import { createPresence, drawCursors } from "./presence.js";
import { applyRollback, inFlight } from "./rollback.js";
import { JOURNAL_WINDOW, createAgentPanel, objectLabel } from "./agentpanel.js";
import { createShapeDock } from "./shapedock.js";
import { createHistoryPanel } from "./historypanel.js";
import { createConnectorDock } from "./connectordock.js";
import { createConnectorTool } from "./connectortool.js";
import { createDimensionDock } from "./dimensiondock.js";
import { createDimensionTool } from "./dimensiontool.js";
import { useZVersion as useDimensionZVersion } from "./kinds/dimension.js";
import { effectivePxPerM } from "./kinds/scale.js";
import {
  LABEL_SIZE as CONNECTOR_LABEL_SIZE,
  LABEL_WIDTH as CONNECTOR_LABEL_WIDTH,
  layoutLabel,
  routed as routedConnector,
  usePages as useConnectorPages,
} from "./kinds/connector.js";
import { midpoint as routeMidpoint } from "./kinds/routing.js";
import { cellAt as tableCellAt, resetLayouts as resetTableLayouts } from "./kinds/table.js";
import { createTableTool, tidyBlocks as tidyCellBlocks } from "./tabletool.js";
import {
  PAGE_OPS,
  applyPageOp,
  applyPageStructure,
  createPageStrip,
  formatDeepLink,
  hardenPages,
  pageAfterDelete,
  pageLabel,
  pageOrder,
  parseDeepLink,
  rememberPage,
  storedPage,
  structureDrops,
  takesPage,
} from "./pages.js";
import { createViewSuggestions } from "./viewsuggestions.js";

(() => {
  const canvas = document.getElementById("board");
  const ctx = canvas.getContext("2d", { alpha: false });
  const overlay = document.getElementById("overlay");
  const octx = overlay.getContext("2d");
  const statusEl = document.getElementById("status");
  const zoomLabel = document.getElementById("zoom-label");
  const btnPan = document.getElementById("btn-pan");
  const btnPen = document.getElementById("btn-pen");
  const btnSelect = document.getElementById("btn-select");
  const btnEraseStroke = document.getElementById("btn-erase-stroke");
  const btnErasePartial = document.getElementById("btn-erase-partial");
  const btnRule = document.getElementById("btn-rule");
  const btnText = document.getElementById("btn-text");
  const btnShape = document.getElementById("btn-shape");
  const btnEquation = document.getElementById("btn-equation");
  const dockShape = document.getElementById("dock-shape");
  const btnConnector = document.getElementById("btn-connector");
  const dockConnector = document.getElementById("dock-connector");
  const btnDimension = document.getElementById("btn-dimension");
  const btnScale = document.getElementById("btn-scale");
  const dockDimension = document.getElementById("dock-dimension");
  const btnTable = document.getElementById("btn-table");
  const dockTable = document.getElementById("dock-table");
  const tableMenu = document.getElementById("table-menu");
  const textEditor = document.getElementById("text-editor");
  const dockStyle = document.getElementById("dock-style");
  const dockSelect = document.getElementById("dock-select");
  const dockEraser = document.getElementById("dock-eraser");
  const dockRule = document.getElementById("dock-rule");
  const dockText = document.getElementById("dock-text");
  const dockExport = document.getElementById("dock-export");
  const dockSessions = document.getElementById("dock-sessions");
  const sessionTitleInput = document.getElementById("session-title");
  const sessionListEl = document.getElementById("session-list");
  const inkWidthInput = document.getElementById("ink-width");
  const inkWidthLabel = document.getElementById("ink-width-label");
  const eraserSizeInput = document.getElementById("eraser-size");
  const eraserSizeLabel = document.getElementById("eraser-size-label");
  const textSizeInput = document.getElementById("text-size");
  const textSizeLabel = document.getElementById("text-size-label");
  const btnTextBold = document.getElementById("btn-text-bold");
  const btnTextItalic = document.getElementById("btn-text-italic");
  const btnTextBullet = document.getElementById("btn-text-bullet");
  const btnTextNumber = document.getElementById("btn-text-number");
  const btnTextIndent = document.getElementById("btn-text-indent");
  const btnTextOutdent = document.getElementById("btn-text-outdent");
  const fileImageInput = document.getElementById("file-image");
  const fileOpenInput = document.getElementById("file-open");
  const btnRecord = document.getElementById("btn-record");
  const btnPickTap = document.getElementById("btn-pick-tap");
  const btnPickRect = document.getElementById("btn-pick-rect");
  const btnPickLasso = document.getElementById("btn-pick-lasso");
  // Arrange row of the selection dock (spec item 10); each may be absent.
  const ARRANGE_BUTTONS = {
    "btn-sel-lock": () => toggleSelectionLock(),
    "btn-sel-group": () => groupSelection(),
    "btn-sel-ungroup": () => ungroupSelection(),
    "btn-sel-front": () => reorderSelection("front"),
    "btn-sel-forward": () => reorderSelection("forward"),
    "btn-sel-backward": () => reorderSelection("backward"),
    "btn-sel-back": () => reorderSelection("back"),
    "btn-sel-frame": () => frameSelection(),
    "btn-sel-fold": () => toggleFrameFold(),
    "btn-sel-title": () => renameFrame(),
  };
  const Sel = window.ApeSketchSelection;
  const History = window.ApeSketchHistory;
  // Undo builds each kind's inverses through the kind registry (kinds/index.js).
  History.useKinds(Kinds);

  let pair = null;
  let ws = null;
  /**
   * The room token, sent on every write (ADR 0016 §6). This machine's board
   * reads it from GET /api/pair (loopback only); a paired tablet reads it from
   * the QR URL's fragment (#room=&token=&ws=), kept per origin for reloads.
   * @type {string | null}
   */
  let authToken = null;
  const PAIR_STORAGE_KEY = "apeSketch.pair";
  let documentState = null;
  // The page this device shows (spec item 17): the device's own, never an op
  // (ADR 0006). Every op and read of the board goes through pageId().
  let viewPageId = null;
  let viewPageBoard = null; // the session viewPageId belongs to

  /** The page this device shows: its own choice while that page exists, else the default page. */
  function pageId() {
    const pages = documentState && documentState.pages;
    if (viewPageId && pages && pages[viewPageId]) return viewPageId;
    return (documentState && documentState.active_page_id) || "p0";
  }
  /**
   * Agents' "working here" regions (spec 0.7, ADR 0016 §9): drawn as dashed,
   * labelled boxes on the overlay; display only, nothing here enforces them.
   * `until` is a performance.now() deadline from the host's relative `expires_in`.
   * @type {Array<{claim_id: string, actor: string, page_id: string,
   *   region: {x: number, y: number, width: number, height: number},
   *   note: string, until: number}>}
   */
  let claims = [];
  let claimTimer = null;
  /**
   * Agents' cursors (spec item 15): display only, painted on the overlay, never
   * on the board canvas, so no export, recording or save can carry them.
   */
  const presence = createPresence();
  let presenceTimer = null;
  let currentStrokeId = null;
  let flushTimer = null;
  /**
   * Packed open-stroke capture buffer (IQ-1).
   * @type {null | {
   *   strokeId: string,
   *   raw: Float32Array,
   *   rawCount: number,
   *   flushedCount: number,
   *   lastSampleKey: string,
   * }}
   */
  let openStroke = null;
  const livePackedView = { packed: null, count: 0 };
  const OPEN_STROKE_INITIAL = 256;
  const MIN_PRESSURE_DELTA = 0.08;
  const MIN_PRESSURE_EXTREMA = 0.04;
  const author = `web-${Math.random().toString(36).slice(2, 8)}`;
  let activeSessionId = null;
  let activeSessionTitle = "Untitled";
  let sessionCatalog = [];
  let sessionsDockOpen = false;
  // Page-space boxes the history panel highlights (the objects of the revision it shows).
  let historyBoxes = [];
  let historyPanel = null;

  const view = { x: 0, y: 0, scale: 1 };
  const MIN_SCALE = 0.1;
  const MAX_SCALE = 8;
  const ZOOM_STEP = 1.15;

  /** @type {"pen"|"erase-stroke"|"erase-partial"|"text"|"select"|"rule"} */
  let tool = "pen";
  let viewSuggestions = null; // view suggestions: the list and the person's own camera move
  let toolBeforeEraserTip = "pen";
  let eraserTipActive = false;

  const DEFAULT_RULER_LENGTH = 420;
  const RULE_SNAP_SCREEN_PX = 16;
  const RULER_BODY_SCREEN_PX = 52;

  /**
   * Per-client drawing rule (ADR 0009). Not synced; not in Document.
   * @type {null | {
   *   kind: "ruler"|"guide",
   *   snapEnabled: boolean,
   *   locked?: boolean,
   *   cx?: number, cy?: number, angle?: number, length?: number,
   *   x1?: number, y1?: number, x2?: number, y2?: number
   * }}
   */
  let rule = null;

  /** @type {null | {
   *   mode: string,
   *   startX: number, startY: number,
   *   orig: object,
   *   pointerId: number
   * }} */
  let ruleGesture = null;

  let ruleDockOpen = false;
  let inkLockedToRule = false;

  /** @type {"pen"|"fountain"|"chalk"} */
  let inkKind = "pen";
  let inkTip = "round";
  let inkColor = "#000000";
  let inkWidth = 2.5;
  // Line style of the next stroke (and of a selection when one is picked).
  let inkDash = "solid";
  let inkHeadStart = "none";
  let inkHeadEnd = "none";
  let inkClosed = false;
  let inkFill = "none";
  let pageBackground = "#fafaf7";
  let styleDockOpen = false;
  let eraserDockOpen = false;
  let textDockOpen = false;
  let exportDockOpen = false;
  const imageElCache = new Map();
  let mediaRecorder = null;
  let recordChunks = [];
  let recording = false;
  let selectedImageId = null;
  let imageGesture = null;
  let imagePress = null;
  let selectedTextId = null;
  let textGesture = null;
  let textPress = null;
  /** @type {Set<string>} */
  const selectedIds = new Set();
  /** @type {"tap"|"rect"|"lasso"} */
  let pickMode = "rect";
  let selectDrag = null;
  let selectionMoveGesture = null;
  let selectionResizeGesture = null;
  let selectDockOpen = false;
  let editingTextId = null;
  let editingTextBaseline = "";
  /** @type {{ textId: string, selectAll: boolean } | null} */
  let pendingTextEdit = null;
  /** @type {{ startX: number, startY: number, curX: number, curY: number, pointerId: number } | null} */
  let textCreateDrag = null;
  /** @type {{ startX: number, startY: number, curX: number, curY: number, pointerId: number } | null} */
  let shapeCreateDrag = null;
  /** What the next shape is made with; the shape dock sets it while the shape tool is on. */
  const shapeDefaults = {
    shape: "rect",
    fill: null,
    stroke: "#111111",
    stroke_width: 2,
    dash: "solid",
    opacity: 1,
    align: "center",
    valign: "middle",
    auto_grow: true,
  };
  /** The shape dock's controller (shapedock.js), made once the board is up. */
  let shapeDock = null;
  const SHAPE_STYLE_KEYS = ["shape", "fill", "stroke", "stroke_width", "dash", "opacity"];
  const SHAPE_TEXT_KEYS = ["align", "valign", "auto_grow"];
  const DEFAULT_SHAPE_WIDTH = 160;
  const DEFAULT_SHAPE_HEIGHT = 100;
  const SHAPE_CREATE_DRAG_MIN = 12;
  /** What a new connector looks like (the connector dock changes it). */
  const connectorDefaults = {
    route: "straight",
    color: "#111111",
    width: 2,
    dash: "solid",
    head_start: "none",
    head_end: "arrow",
    opacity: 1,
  };
  const CONNECTOR_STYLE_KEYS = Object.keys(connectorDefaults);
  let connectorDock = null;
  let connectorTool = null;
  /** What a new dimension looks like (the dimension panel changes it); spec item 18. */
  const dimensionDefaults = { units: "auto", precision: null, style: "arrow", text: "" };
  let dimensionDock = null;
  let dimensionTool = null;
  /** The units the set-scale panel last used for a typed length. */
  let scaleLengthUnits = "m";
  /** Tables (spec item 13): the tool, the gestures and the panel (tabletool.js). */
  let tableTool = null;
  /** The cell the text editor is on, {rowId, colId}, while editingKind is "table". */
  let editingCell = null;
  /** Live ink: the ops that never erase, so need no connector pin / release. */
  const PEN_OPS = new Set(["begin_stroke", "append_points", "end_stroke"]);
  /** Which kind the text editor is on: a text box ("text") or a shape's text ("shape"). */
  let editingKind = "text";
  /** The last press of the select tool, for a double tap on a shape (edit its text). */
  let lastSelectPress = null;
  const DOUBLE_TAP_MS = 400;
  let ignoreTextEditorBlur = false;
  const MIN_IMAGE_SIZE = 24;
  const DEFAULT_TEXT_WIDTH = 240;
  const DEFAULT_TEXT_HEIGHT = 72;
  const TEXT_CREATE_DRAG_MIN = 12;
  let textFontSize = DEFAULT_TEXT_FONT;
  let textBold = false;
  let textItalic = false;
  const IMAGE_HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
  const IMAGE_CORNER_HANDLES = new Set(["nw", "ne", "se", "sw"]);
  const LONG_PRESS_MS = 550;
  const LONG_PRESS_MOVE_PX = 10;

  let panMode = false;
  let spaceHeld = false;
  let isPanning = false;
  let panLast = null;
  let dpr = 1;
  const MAX_DPR = 1.5;
  let eraserCursor = null;
  let redrawPending = false;
  let overlayPending = false;
  let provisionalDraw = null;
  let lastZoomText = "";
  let eraserRadiusWorld = 14;
  const ERASER_STEP_RATIO = 0.45;
  const ERASER_MAX_SEG_STAMPS = 24;
  const ERASER_ADOPT_RATIO = 3.5;
  function eraserStep() {
    return eraserRadiusWorld * ERASER_STEP_RATIO;
  }
  function eraserAdoptRadius() {
    return eraserRadiusWorld * ERASER_ADOPT_RATIO;
  }
  const MIN_POINT_DIST = 1.25;
  const SPATIAL_CELL = 48;
  /** high | medium — stamped into perf samples for A/B cuts */
  let OPT_TIER = "medium";
  let USE_SPATIAL = true;
  let USE_DECIMATE = true;
  const erasedStrokeIds = new Set();
  const pendingSyncOps = [];

  /**
   * @type {null | {
   *   originals: Map<string, any>,
   *   alive: Map<string, Uint8Array>,
   *   runs: Map<string, any[]>,
   *   touched: Set<string>,
   *   lastX: number,
   *   lastY: number
   * }}
   */
  let partialSession = null;

  // What this board sent and when (rollback.js inFlight): each op with the
  // newest revision the board had heard of then. A rollback re-applies the
  // ones still on their way to the host; a snapshot clears it.
  const SENT_LOG_LIMIT = 256;
  /** @type {{op: object, seen: number}[]} */
  const sentLog = [];
  let seenRev = 0;
  // True while the board applies what the host sent (not what this device does).
  let applyingRemote = false;

  // Strokes are baked into cached layers, one per run of consecutive strokes
  // in the page's z_order; images and text between runs are drawn directly.
  // Runs past MAX_INK_LAYERS are drawn straight to the canvas each frame.
  const MAX_INK_LAYERS = 4;
  /** @type {{canvas: HTMLCanvasElement, ctx: CanvasRenderingContext2D}[]} */
  const inkLayers = [];
  const gridLayer = document.createElement("canvas");
  const gridCtx = gridLayer.getContext("2d");
  const baseLayer = document.createElement("canvas");
  const baseCtx = baseLayer.getContext("2d", { alpha: false });
  const liveLayer = document.createElement("canvas");
  const liveCtx = liveLayer.getContext("2d");
  let inkDirty = true;
  let inkViewKey = "";
  let inkBake = { x: 0, y: 0, scale: 1 };
  let gridDirty = true;
  let gridViewKey = "";
  let gridBake = { x: 0, y: 0, scale: 1 };
  let baseFrameValid = false;
  let livePaintPending = false;
  let docRevision = 0;
  let spatialIndex = null;
  let spatialRev = -1;

  const pointers = new Map();
  let pinch = null;

  const perfHud = document.getElementById("perf-hud");
  const btnPerf = document.getElementById("btn-perf");
  const btnPerfExport = document.getElementById("btn-perf-export");
  const PERF_WINDOW = 120;
  const PERF_HISTORY = 180; // ~3 min at 1 Hz
  const PERF_TICK_MS = 1000;
  const PERF_POST_EVERY = 5; // seconds between server posts
  const PERF_LS_KEY = "apeSketch.perf.history.v1";

  const Perf = {
    // Continuous collection is always on; HUD is optional.
    hud: new URLSearchParams(location.search).has("perf"),
    monitor: true,
    fps: 0,
    _fpsFrames: 0,
    _fpsLast: performance.now(),
    _fpsRaf: 0,
    _tickTimer: 0,
    _postClock: 0,
    room: null,
    history: [],
    serverSummary: null,
    samples: {
      redraw_ms: [],
      stamp_ms: [],
      commit_ms: [],
      emit_ms: [],
      frame_ms: [],
      live_stroke_ms: [],
    },
    counters: {
      stamps: 0,
      commits: 0,
      emits: 0,
      redraws: 0,
      coalesced_frames: 0,
      coalesced_samples: 0,
    },
    lastGesture: null,
    mark(name, ms) {
      const arr = this.samples[name];
      if (!arr) return;
      arr.push(ms);
      if (arr.length > PERF_WINDOW) arr.splice(0, arr.length - PERF_WINDOW);
    },
    stats(name) {
      const arr = this.samples[name];
      if (!arr || !arr.length) return { n: 0, avg: 0, p95: 0, last: 0 };
      const sorted = arr.slice().sort((a, b) => a - b);
      const sum = sorted.reduce((a, b) => a + b, 0);
      const idx = Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95));
      return {
        n: sorted.length,
        avg: sum / sorted.length,
        p95: sorted[idx],
        last: arr[arr.length - 1],
      };
    },
    scene() {
      const page = documentState && documentState.pages && documentState.pages[pageId()];
      if (!page) return { strokes: 0, points: 0 };
      let points = 0;
      const sids = strokeIdsOf(page);
      for (const sid of sids) {
        const s = page.strokes[sid];
        if (s && s.points) points += s.points.length;
      }
      return { strokes: sids.length, points };
    },
    snapshot() {
      const scene = this.scene();
      return {
        t: new Date().toISOString(),
        source: "board",
        opt_tier: OPT_TIER,
        room: this.room,
        fps: this.fps,
        scene,
        pending_sync_ops: pendingSyncOps.length,
        partial_active: Boolean(partialSession),
        tool,
        scale: view.scale,
        counters: { ...this.counters },
        timings: {
          redraw_ms: this.stats("redraw_ms"),
          stamp_ms: this.stats("stamp_ms"),
          commit_ms: this.stats("commit_ms"),
          emit_ms: this.stats("emit_ms"),
          frame_ms: this.stats("frame_ms"),
          live_stroke_ms: this.stats("live_stroke_ms"),
        },
        last_gesture: this.lastGesture,
      };
    },
    loadHistory() {
      try {
        const raw = localStorage.getItem(PERF_LS_KEY);
        if (!raw) return;
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) this.history = parsed.slice(-PERF_HISTORY);
      } catch (_) {}
    },
    saveHistory() {
      try {
        localStorage.setItem(PERF_LS_KEY, JSON.stringify(this.history.slice(-PERF_HISTORY)));
      } catch (_) {}
    },
    trend(key) {
      const vals = this.history
        .map((row) => {
          const block = row.timings && row.timings[key];
          return block ? block.avg : null;
        })
        .filter((v) => typeof v === "number");
      if (vals.length < 2) return "n/a";
      const a = vals[vals.length - 1];
      const b = vals[Math.max(0, vals.length - 31)];
      const d = a - b;
      const sign = d > 0.01 ? "+" : d < -0.01 ? "" : "±";
      return `${sign}${d.toFixed(2)} vs ~30s`;
    },
    renderHud() {
      if (!this.hud) return;
      const s = this.snapshot();
      const fmt = (st) =>
        st.n ? `${st.avg.toFixed(2)} / p95 ${st.p95.toFixed(2)} (n=${st.n})` : "—";
      const sum = this.serverSummary;
      perfHud.textContent = [
        "apeSketch perf · continuous",
        `fps           ${s.fps.toFixed(0)}`,
        `strokes/pts   ${s.scene.strokes} / ${s.scene.points}`,
        `redraw_ms     ${fmt(s.timings.redraw_ms)}  ${this.trend("redraw_ms")}`,
        `stamp_ms      ${fmt(s.timings.stamp_ms)}  ${this.trend("stamp_ms")}`,
        `commit_ms     ${fmt(s.timings.commit_ms)}  ${this.trend("commit_ms")}`,
        `emit_ms       ${fmt(s.timings.emit_ms)}`,
        `frame_ms      ${fmt(s.timings.frame_ms)}`,
        `live_ms       ${fmt(s.timings.live_stroke_ms)}  ${this.trend("live_stroke_ms")}`,
        `history       ${this.history.length} samples (1 Hz)`,
        `sync_queue    ${s.pending_sync_ops}`,
        `stamps/commits ${s.counters.stamps} / ${s.counters.commits}`,
        s.last_gesture
          ? `last_partial  stamps=${s.last_gesture.stamps} commit=${s.last_gesture.commit_ms.toFixed(2)}ms ops=${s.last_gesture.ops}`
          : "last_partial  —",
        sum
          ? `server day    n=${sum.sample_count} redraw≈${(sum.redraw_ms_avg || 0).toFixed(2)} stamp≈${(sum.stamp_ms_avg || 0).toFixed(2)}`
          : "server day    —",
      ].join("\n");
    },
    setHud(on) {
      this.hud = on;
      perfHud.classList.toggle("on", on);
      btnPerf.classList.toggle("active", on);
      btnPerfExport.hidden = !on;
      if (on) {
        this.startFpsLoop();
        this.renderHud();
      } else {
        this.stopFpsLoop();
      }
    },
    startFpsLoop() {
      if (this._fpsRaf) return;
      const tick = (now) => {
        this._fpsFrames += 1;
        if (now - this._fpsLast >= 500) {
          this.fps = (this._fpsFrames * 1000) / (now - this._fpsLast);
          this._fpsFrames = 0;
          this._fpsLast = now;
        }
        // Only keep the rAF heartbeat while the HUD is open; otherwise sample
        // fps from redraw cadence to avoid a permanent second animation loop.
        if (this.hud) this._fpsRaf = requestAnimationFrame(tick);
        else this._fpsRaf = 0;
      };
      this._fpsRaf = requestAnimationFrame(tick);
    },
    stopFpsLoop() {
      if (this._fpsRaf) cancelAnimationFrame(this._fpsRaf);
      this._fpsRaf = 0;
    },
    async refreshServerSummary() {
      try {
        const res = await fetch("/api/perf/summary", { headers: authHeaders() });
        if (!res.ok) return;
        this.serverSummary = await res.json();
      } catch (_) {}
    },
    async postSample(sample) {
      try {
        await fetch("/api/perf", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(sample),
        });
      } catch (_) {}
    },
    tick() {
      if (!this.monitor) return;
      const sample = this.snapshot();
      this.history.push(sample);
      if (this.history.length > PERF_HISTORY) {
        this.history.splice(0, this.history.length - PERF_HISTORY);
      }
      this.saveHistory();
      this._postClock += 1;
      if (this._postClock >= PERF_POST_EVERY) {
        this._postClock = 0;
        this.postSample(sample);
        this.refreshServerSummary();
      }
      if (this.hud) this.renderHud();
    },
    start() {
      this.loadHistory();
      if (this._tickTimer) clearInterval(this._tickTimer);
      this._tickTimer = setInterval(() => this.tick(), PERF_TICK_MS);
      this.refreshServerSummary();
      this.setHud(this.hud);
    },
  };

  function clampScale(s) {
    return Math.min(MAX_SCALE, Math.max(MIN_SCALE, s));
  }

  function setTool(next) {
    if (editingTextId) commitTextEditor();
    if (textCreateDrag) {
      textCreateDrag = null;
      scheduleOverlay();
    }
    if (shapeCreateDrag) {
      shapeCreateDrag = null;
      scheduleOverlay();
    }
    if (connectorTool) connectorTool.cancel();
    if (dimensionTool) dimensionTool.cancel();
    if (tableTool) tableTool.cancel();
    if (next !== "rule") ruleGesture = null;
    if (selectDrag) {
      selectDrag = null;
      scheduleOverlay();
    }
    tool = next;
    btnPen.classList.toggle("active", tool === "pen");
    if (btnSelect) btnSelect.classList.toggle("active", tool === "select");
    btnEraseStroke.classList.toggle("active", tool === "erase-stroke");
    btnErasePartial.classList.toggle("active", tool === "erase-partial");
    if (btnRule) btnRule.classList.toggle("active", tool === "rule");
    if (btnText) btnText.classList.toggle("active", tool === "text");
    if (btnShape) btnShape.classList.toggle("active", tool === "shape");
    if (btnConnector) btnConnector.classList.toggle("active", tool === "connector");
    if (btnDimension) btnDimension.classList.toggle("active", tool === "dimension");
    if (btnScale) btnScale.classList.toggle("active", tool === "scale");
    if (btnTable) btnTable.classList.toggle("active", tool === "table");
    if (btnEquation) btnEquation.classList.toggle("active", tool === "equation");
    if (equationEditor && equationEditor.isOpen) equationEditor.close();
    if (tool === "select") setSelectDockOpen(true);
    else setSelectDockOpen(false);
    if (tool === "text") setTextDockOpen(true);
    else setTextDockOpen(false);
    if (tool === "rule") {
      ensureRule();
      setSelectedImage(null);
      setSelectedText(null);
    } else {
      setRuleDockOpen(false);
    }
    updateCursor();
    syncShapeDock();
    syncConnectorDock();
    syncDimensionDock();
    if (tableTool) tableTool.sync();
    scheduleOverlay();
  }

  function cloneRuleState(src) {
    return { ...src };
  }

  function ensureRule() {
    if (rule) return rule;
    const c = viewportCenterWorld();
    rule = {
      kind: "ruler",
      cx: c.x,
      cy: c.y,
      angle: 0,
      length: DEFAULT_RULER_LENGTH,
      snapEnabled: true,
      locked: false,
    };
    scheduleOverlay();
    return rule;
  }

  function rulerEndpoints(r) {
    const half = r.length / 2;
    const cos = Math.cos(r.angle);
    const sin = Math.sin(r.angle);
    return {
      a: { x: r.cx - half * cos, y: r.cy - half * sin },
      b: { x: r.cx + half * cos, y: r.cy + half * sin },
    };
  }

  function snapToleranceWorld() {
    return RULE_SNAP_SCREEN_PX / view.scale;
  }

  function rulerGeometry(r) {
    const { a, b } = rulerEndpoints(r);
    const ux = Math.cos(r.angle);
    const uy = Math.sin(r.angle);
    return {
      a,
      b,
      ux,
      uy,
      nx: -uy,
      ny: ux,
      body: RULER_BODY_SCREEN_PX / view.scale,
      length: Math.max(40, r.length),
    };
  }

  function worldToRulerLocal(x, y, g) {
    const dx = x - g.a.x;
    const dy = y - g.a.y;
    return { along: dx * g.ux + dy * g.uy, across: dx * g.nx + dy * g.ny };
  }

  function rulerCloseLocal(g) {
    return {
      along: g.length - 16 / view.scale,
      across: g.body * 0.5,
      r: 10 / view.scale,
    };
  }

  function rulerLockLocal(g) {
    const size = 22 / view.scale;
    return {
      along: g.length - 42 / view.scale,
      across: (g.body - size) * 0.5,
      size,
    };
  }

  function toggleRuleLock() {
    if (!rule) return;
    rule.locked = !rule.locked;
    ruleGesture = null;
    scheduleOverlay();
    setStatus(rule.locked ? "ruler locked" : "ruler unlocked");
  }

  function pointOnRulerInk(x, y) {
    if (!rule) return false;
    if (rule.kind === "ruler") {
      const g = rulerGeometry(rule);
      const loc = worldToRulerLocal(x, y, g);
      const pad = snapToleranceWorld();
      return (
        loc.along >= -pad &&
        loc.along <= g.length + pad &&
        loc.across >= -pad &&
        loc.across <= g.body + pad
      );
    }
    const tol = snapToleranceWorld();
    return distPointSeg2(x, y, rule.x1, rule.y1, rule.x2, rule.y2) <= tol * tol;
  }

  function hideRule() {
    const wasRuleTool = tool === "rule";
    rule = null;
    ruleGesture = null;
    inkLockedToRule = false;
    setRuleDockOpen(false);
    scheduleOverlay();
    setStatus("ruler off");
    if (wasRuleTool) setTool("pen");
  }

  function toggleRule() {
    if (rule) {
      hideRule();
      return;
    }
    setTool("rule");
    ensureRule();
  }

  function projectOntoSegment(px, py, ax, ay, bx, by) {
    const abx = bx - ax;
    const aby = by - ay;
    const len2 = abx * abx + aby * aby;
    if (len2 < 1e-9) {
      const d2 = dist2(px, py, ax, ay);
      return { x: ax, y: ay, dist2: d2 };
    }
    let t = ((px - ax) * abx + (py - ay) * aby) / len2;
    t = Math.max(0, Math.min(1, t));
    const x = ax + t * abx;
    const y = ay + t * aby;
    return { x, y, dist2: dist2(px, py, x, y) };
  }

  function projectOntoLine(px, py, ax, ay, bx, by) {
    const abx = bx - ax;
    const aby = by - ay;
    const len2 = abx * abx + aby * aby;
    if (len2 < 1e-9) {
      return { x: ax, y: ay, dist2: dist2(px, py, ax, ay) };
    }
    const t = ((px - ax) * abx + (py - ay) * aby) / len2;
    const x = ax + t * abx;
    const y = ay + t * aby;
    return { x, y, dist2: dist2(px, py, x, y) };
  }

  function constrainInkPoint(p) {
    if (!rule || !rule.snapEnabled) return p;
    if (tool !== "pen" && !currentStrokeId) return p;
    const glued = inkLockedToRule && currentStrokeId;
    if (!glued && !pointOnRulerInk(p.x, p.y)) return p;
    let proj;
    if (rule.kind === "ruler") {
      const { a, b } = rulerEndpoints(rule);
      proj = projectOntoSegment(p.x, p.y, a.x, a.y, b.x, b.y);
    } else {
      proj = projectOntoLine(p.x, p.y, rule.x1, rule.y1, rule.x2, rule.y2);
    }
    inkLockedToRule = true;
    return { ...p, x: proj.x, y: proj.y };
  }

  function syncRuleFromEndpoints(a, b) {
    rule.cx = (a.x + b.x) / 2;
    rule.cy = (a.y + b.y) / 2;
    rule.angle = Math.atan2(b.y - a.y, b.x - a.x);
    rule.length = Math.max(40, Math.hypot(b.x - a.x, b.y - a.y));
  }

  function setRuleKind(kind) {
    ensureRule();
    if (kind === "guide" && rule.kind === "ruler") {
      const { a, b } = rulerEndpoints(rule);
      rule = {
        kind: "guide",
        x1: a.x,
        y1: a.y,
        x2: b.x,
        y2: b.y,
        snapEnabled: rule.snapEnabled,
        locked: !!rule.locked,
      };
    } else if (kind === "ruler" && rule.kind === "guide") {
      const cx = (rule.x1 + rule.x2) / 2;
      const cy = (rule.y1 + rule.y2) / 2;
      const angle = Math.atan2(rule.y2 - rule.y1, rule.x2 - rule.x1);
      const length = Math.max(40, Math.hypot(rule.x2 - rule.x1, rule.y2 - rule.y1));
      rule = {
        kind: "ruler",
        cx,
        cy,
        angle,
        length,
        snapEnabled: rule.snapEnabled,
        locked: !!rule.locked,
      };
    }
    syncRuleDockControls();
    scheduleOverlay();
  }

  function setRuleSnapEnabled(on) {
    ensureRule();
    rule.snapEnabled = !!on;
    syncRuleDockControls();
    setStatus(rule.snapEnabled ? "rule snap on" : "rule snap off");
    scheduleOverlay();
  }

  function syncRuleDockControls() {
    if (!dockRule) return;
    const kind = rule ? rule.kind : "ruler";
    const snapOn = rule ? rule.snapEnabled : true;
    for (const btn of dockRule.querySelectorAll("[data-rule-kind]")) {
      btn.classList.toggle("active", btn.getAttribute("data-rule-kind") === kind);
    }
    const snapBtn = document.getElementById("btn-rule-snap");
    if (snapBtn) snapBtn.classList.toggle("active", snapOn);
  }

  function setRuleDockOpen(open) {
    ruleDockOpen = !!open;
    if (!dockRule) return;
    dockRule.classList.toggle("open", ruleDockOpen);
    if (ruleDockOpen) {
      dockRule.removeAttribute("hidden");
      setStyleDockOpen(false);
      setEraserDockOpen(false);
      setSelectDockOpen(false);
      setTextDockOpen(false);
      setExportDockOpen(false);
      setSessionsDockOpen(false);
      syncRuleDockControls();
    } else {
      dockRule.setAttribute("hidden", "");
    }
  }

  function toggleRuleDock() {
    setRuleDockOpen(!ruleDockOpen);
  }

  function hitRuleLock(x, y) {
    if (!rule) return false;
    if (rule.kind === "ruler") {
      const g = rulerGeometry(rule);
      const loc = worldToRulerLocal(x, y, g);
      const lock = rulerLockLocal(g);
      return (
        loc.along >= lock.along &&
        loc.along <= lock.along + lock.size &&
        loc.across >= lock.across &&
        loc.across <= lock.across + lock.size
      );
    }
    const mx = (rule.x1 + rule.x2) / 2;
    const my = (rule.y1 + rule.y2) / 2;
    const size = 22 / view.scale;
    return x >= mx - size && x <= mx && y >= my - size / 2 && y <= my + size / 2;
  }

  function hitRuleClose(x, y) {
    if (!rule) return false;
    if (rule.kind === "ruler") {
      const g = rulerGeometry(rule);
      const loc = worldToRulerLocal(x, y, g);
      const c = rulerCloseLocal(g);
      return (loc.along - c.along) ** 2 + (loc.across - c.across) ** 2 <= c.r * c.r;
    }
    const mx = (rule.x1 + rule.x2) / 2;
    const my = (rule.y1 + rule.y2) / 2;
    const r = 12 / view.scale;
    return dist2(x, y, mx, my) <= r * r;
  }

  function hitRuleTarget(x, y) {
    if (!rule) return null;
    if (hitRuleClose(x, y)) return { mode: "close" };
    const hr = handleHitRadius();
    const hr2 = hr * hr;
    if (rule.kind === "ruler") {
      const g = rulerGeometry(rule);
      if (dist2(x, y, g.a.x, g.a.y) <= hr2) return { mode: "end-a" };
      if (dist2(x, y, g.b.x, g.b.y) <= hr2) return { mode: "end-b" };
      const loc = worldToRulerLocal(x, y, g);
      const pad = 6 / view.scale;
      if (loc.along >= -pad && loc.along <= g.length + pad && loc.across >= -pad && loc.across <= g.body + pad) {
        return { mode: "move" };
      }
      return null;
    }
    if (dist2(x, y, rule.x1, rule.y1) <= hr2) return { mode: "guide-a" };
    if (dist2(x, y, rule.x2, rule.y2) <= hr2) return { mode: "guide-b" };
    const band = 14 / view.scale;
    if (distPointSeg2(x, y, rule.x1, rule.y1, rule.x2, rule.y2) <= band * band) {
      return { mode: "move-guide" };
    }
    return null;
  }

  function applyRuleGesture(p) {
    if (!ruleGesture || !rule || rule.locked) return;
    const dx = p.x - ruleGesture.startX;
    const dy = p.y - ruleGesture.startY;
    const orig = ruleGesture.orig;
    if (rule.kind === "ruler") {
      if (ruleGesture.mode === "move") {
        rule.cx = orig.cx + dx;
        rule.cy = orig.cy + dy;
      } else {
        const ends = rulerEndpoints(orig);
        const fixed = ruleGesture.mode === "end-a" ? ends.b : ends.a;
        const moved = ruleGesture.mode === "end-a"
          ? { x: ends.a.x + dx, y: ends.a.y + dy }
          : { x: ends.b.x + dx, y: ends.b.y + dy };
        const a = ruleGesture.mode === "end-a" ? moved : fixed;
        const b = ruleGesture.mode === "end-b" ? moved : fixed;
        syncRuleFromEndpoints(a, b);
      }
    } else if (ruleGesture.mode === "move-guide") {
      rule.x1 = orig.x1 + dx;
      rule.y1 = orig.y1 + dy;
      rule.x2 = orig.x2 + dx;
      rule.y2 = orig.y2 + dy;
    } else if (ruleGesture.mode === "guide-a") {
      rule.x1 = orig.x1 + dx;
      rule.y1 = orig.y1 + dy;
    } else if (ruleGesture.mode === "guide-b") {
      rule.x2 = orig.x2 + dx;
      rule.y2 = orig.y2 + dy;
    }
  }

  function drawRuleOverlay() {
    if (!rule) return;
    const lw = 1 / view.scale;
    const handleR = Math.max(7 / view.scale, 5);

    if (rule.kind === "ruler") {
      const g = rulerGeometry(rule);
      octx.save();
      octx.translate(g.a.x, g.a.y);
      octx.rotate(rule.angle);
      const rad = Math.min(6 / view.scale, g.body * 0.18);
      octx.beginPath();
      octx.moveTo(rad, 0);
      octx.lineTo(g.length - rad, 0);
      octx.arcTo(g.length, 0, g.length, rad, rad);
      octx.lineTo(g.length, g.body - rad);
      octx.arcTo(g.length, g.body, g.length - rad, g.body, rad);
      octx.lineTo(rad, g.body);
      octx.arcTo(0, g.body, 0, g.body - rad, rad);
      octx.lineTo(0, rad);
      octx.arcTo(0, 0, rad, 0, rad);
      octx.closePath();
      octx.fillStyle = "rgba(236, 214, 160, 0.92)";
      octx.fill();
      octx.strokeStyle = "rgba(92, 64, 40, 0.88)";
      octx.lineWidth = 1.4 * lw;
      octx.stroke();

      octx.beginPath();
      octx.moveTo(0, 0);
      octx.lineTo(g.length, 0);
      octx.strokeStyle = "rgba(47, 32, 18, 0.95)";
      octx.lineWidth = 2.2 * lw;
      octx.stroke();

      const minor = 8 / view.scale;
      const majorEvery = 5;
      let i = 0;
      octx.strokeStyle = "rgba(70, 48, 28, 0.85)";
      octx.fillStyle = "rgba(70, 48, 28, 0.9)";
      octx.font = `${Math.max(9 / view.scale, 7)}px "Segoe UI", system-ui, sans-serif`;
      octx.textAlign = "center";
      octx.textBaseline = "top";
      for (let t = 0; t <= g.length - 28 / view.scale; t += minor) {
        const major = i % majorEvery === 0;
        const h = (major ? g.body * 0.42 : g.body * 0.22);
        octx.beginPath();
        octx.moveTo(t, 0);
        octx.lineTo(t, h);
        octx.lineWidth = (major ? 1.4 : 1) * lw;
        octx.stroke();
        if (major && i > 0) {
          octx.fillText(String(i / majorEvery), t, h + 2 / view.scale);
        }
        i += 1;
      }

      const lock = rulerLockLocal(g);
      drawPadlockAt(lock.along, lock.across, lock.size, !!rule.locked);

      const c = rulerCloseLocal(g);
      octx.beginPath();
      octx.arc(c.along, c.across, c.r, 0, Math.PI * 2);
      octx.fillStyle = "rgba(252, 248, 236, 0.96)";
      octx.fill();
      octx.strokeStyle = "rgba(92, 64, 40, 0.9)";
      octx.lineWidth = 1.3 * lw;
      octx.stroke();
      const arm = c.r * 0.45;
      octx.beginPath();
      octx.moveTo(c.along - arm, c.across - arm);
      octx.lineTo(c.along + arm, c.across + arm);
      octx.moveTo(c.along + arm, c.across - arm);
      octx.lineTo(c.along - arm, c.across + arm);
      octx.stroke();
      octx.restore();

      if (!rule.locked) {
        for (const pt of [g.a, g.b]) {
          octx.beginPath();
          octx.arc(pt.x, pt.y, handleR, 0, Math.PI * 2);
          octx.fillStyle = "rgba(252, 248, 236, 0.96)";
          octx.fill();
          octx.strokeStyle = "rgba(92, 64, 40, 0.9)";
          octx.lineWidth = 1.4 * lw;
          octx.stroke();
        }
      }
    } else {
      const dx = rule.x2 - rule.x1;
      const dy = rule.y2 - rule.y1;
      const len = Math.hypot(dx, dy) || 1;
      const ux = dx / len;
      const uy = dy / len;
      const extend = 2400;
      octx.setLineDash([8 / view.scale, 6 / view.scale]);
      octx.strokeStyle = "rgba(92, 64, 40, 0.75)";
      octx.lineWidth = 1.25 * lw;
      octx.beginPath();
      octx.moveTo(rule.x1 - ux * extend, rule.y1 - uy * extend);
      octx.lineTo(rule.x2 + ux * extend, rule.y2 + uy * extend);
      octx.stroke();
      octx.setLineDash([]);
      octx.beginPath();
      octx.moveTo(rule.x1, rule.y1);
      octx.lineTo(rule.x2, rule.y2);
      octx.lineWidth = 2.5 * lw;
      octx.stroke();
      for (const pt of [{ x: rule.x1, y: rule.y1 }, { x: rule.x2, y: rule.y2 }]) {
        octx.beginPath();
        octx.arc(pt.x, pt.y, handleR, 0, Math.PI * 2);
        octx.fillStyle = "rgba(252, 248, 236, 0.96)";
        octx.fill();
        octx.strokeStyle = "rgba(92, 64, 40, 0.9)";
        octx.stroke();
      }
      const mx = (rule.x1 + rule.x2) / 2;
      const my = (rule.y1 + rule.y2) / 2;
      const cr = 10 / view.scale;
      const lockSize = 22 / view.scale;
      drawPadlockAt(mx - lockSize - 4 / view.scale, my - lockSize / 2, lockSize, !!rule.locked);
      octx.beginPath();
      octx.arc(mx, my, cr, 0, Math.PI * 2);
      octx.fillStyle = "rgba(252, 248, 236, 0.96)";
      octx.fill();
      octx.stroke();
      const arm = cr * 0.45;
      octx.beginPath();
      octx.moveTo(mx - arm, my - arm);
      octx.lineTo(mx + arm, my + arm);
      octx.moveTo(mx + arm, my - arm);
      octx.lineTo(mx - arm, my + arm);
      octx.stroke();
    }

    if (!rule.snapEnabled) {
      octx.save();
      octx.font = `${Math.max(10 / view.scale, 8)}px "Segoe UI", system-ui, sans-serif`;
      octx.fillStyle = "rgba(138, 59, 43, 0.9)";
      octx.textAlign = "center";
      if (rule.kind === "ruler") {
        octx.fillText("snap off", rule.cx, rule.cy);
      } else {
        octx.fillText("snap off", (rule.x1 + rule.x2) / 2, (rule.y1 + rule.y2) / 2 - 18 / view.scale);
      }
      octx.restore();
    }
  }

  function drawPadlockAt(x, y, s, locked) {
    octx.fillStyle = locked ? "rgba(47, 93, 80, 0.95)" : "rgba(252, 248, 236, 0.96)";
    octx.strokeStyle = "rgba(47, 93, 80, 0.95)";
    octx.lineWidth = 1.4 / view.scale;
    const rad = Math.max(3 / view.scale, 2);
    octx.beginPath();
    octx.moveTo(x + rad, y);
    octx.arcTo(x + s, y, x + s, y + s, rad);
    octx.arcTo(x + s, y + s, x, y + s, rad);
    octx.arcTo(x, y + s, x, y, rad);
    octx.arcTo(x, y, x + s, y, rad);
    octx.closePath();
    octx.fill();
    octx.stroke();
    const cx = x + s / 2;
    const cy = y + s / 2;
    const bodyW = s * 0.38;
    const bodyH = s * 0.28;
    const bodyY = cy - bodyH * 0.1;
    octx.fillStyle = locked ? "rgba(252, 251, 247, 0.95)" : "rgba(47, 93, 80, 0.95)";
    octx.strokeStyle = octx.fillStyle;
    octx.lineWidth = Math.max(1.6 / view.scale, 1.1);
    octx.beginPath();
    octx.rect(cx - bodyW / 2, bodyY, bodyW, bodyH);
    octx.fill();
    octx.beginPath();
    octx.arc(cx, bodyY, bodyW * 0.42, Math.PI, 0, false);
    if (!locked) {
      octx.moveTo(cx + bodyW * 0.42, bodyY);
      octx.lineTo(cx + bodyW * 0.42, bodyY - bodyH * 0.15);
    }
    octx.stroke();
  }

  function setSelectDockOpen(open) {
    selectDockOpen = !!open;
    if (!dockSelect) return;
    dockSelect.classList.toggle("open", selectDockOpen);
    if (selectDockOpen) {
      dockSelect.removeAttribute("hidden");
      setStyleDockOpen(false);
      setEraserDockOpen(false);
      setRuleDockOpen(false);
      setTextDockOpen(false);
      setExportDockOpen(false);
      setSessionsDockOpen(false);
      syncPickModeButtons();
    } else {
      dockSelect.setAttribute("hidden", "");
    }
  }

  function syncPickModeButtons() {
    if (btnPickTap) btnPickTap.classList.toggle("active", pickMode === "tap");
    if (btnPickRect) btnPickRect.classList.toggle("active", pickMode === "rect");
    if (btnPickLasso) btnPickLasso.classList.toggle("active", pickMode === "lasso");
  }

  function setPickMode(mode) {
    pickMode = mode === "tap" || mode === "lasso" ? mode : "rect";
    syncPickModeButtons();
    setStatus(`pick: ${pickMode}`);
  }

  function setStyleDockOpen(open) {
    styleDockOpen = !!open;
    if (!dockStyle) return;
    dockStyle.classList.toggle("open", styleDockOpen);
    if (styleDockOpen) {
      dockStyle.removeAttribute("hidden");
      setEraserDockOpen(false);
      setRuleDockOpen(false);
      setSelectDockOpen(false);
      setTextDockOpen(false);
      setExportDockOpen(false);
      setSessionsDockOpen(false);
    } else {
      dockStyle.setAttribute("hidden", "");
    }
  }

  function toggleStyleDock() {
    setStyleDockOpen(!styleDockOpen);
  }

  function setEraserDockOpen(open) {
    eraserDockOpen = !!open;
    if (!dockEraser) return;
    dockEraser.classList.toggle("open", eraserDockOpen);
    if (eraserDockOpen) {
      dockEraser.removeAttribute("hidden");
      setStyleDockOpen(false);
      setRuleDockOpen(false);
      setSelectDockOpen(false);
      setTextDockOpen(false);
      setExportDockOpen(false);
      setSessionsDockOpen(false);
    } else {
      dockEraser.setAttribute("hidden", "");
    }
  }

  function toggleEraserDock() {
    setEraserDockOpen(!eraserDockOpen);
  }

  function setTextDockOpen(open) {
    textDockOpen = !!open;
    if (!dockText) return;
    dockText.classList.toggle("open", textDockOpen);
    if (textDockOpen) {
      dockText.removeAttribute("hidden");
      setStyleDockOpen(false);
      setEraserDockOpen(false);
      setRuleDockOpen(false);
      setSelectDockOpen(false);
      setExportDockOpen(false);
      setSessionsDockOpen(false);
      syncTextStyleControls();
    } else {
      dockText.setAttribute("hidden", "");
    }
  }

  function toggleTextDock() {
    setTextDockOpen(!textDockOpen);
  }

  function setExportDockOpen(open) {
    exportDockOpen = !!open;
    if (!dockExport) return;
    dockExport.classList.toggle("open", exportDockOpen);
    if (exportDockOpen) {
      dockExport.removeAttribute("hidden");
      setStyleDockOpen(false);
      setEraserDockOpen(false);
      setRuleDockOpen(false);
      setSelectDockOpen(false);
      setTextDockOpen(false);
      setSessionsDockOpen(false);
    } else {
      dockExport.setAttribute("hidden", "");
    }
  }

  function toggleExportDock() {
    setExportDockOpen(!exportDockOpen);
  }

  function setSessionsDockOpen(open) {
    sessionsDockOpen = !!open;
    if (!dockSessions) return;
    dockSessions.classList.toggle("open", sessionsDockOpen);
    if (sessionsDockOpen) {
      dockSessions.removeAttribute("hidden");
      setStyleDockOpen(false);
      setEraserDockOpen(false);
      setRuleDockOpen(false);
      setSelectDockOpen(false);
      setTextDockOpen(false);
      setExportDockOpen(false);
      refreshSessions().catch(() => {});
    } else {
      dockSessions.setAttribute("hidden", "");
    }
  }

  function toggleSessionsDock() {
    setSessionsDockOpen(!sessionsDockOpen);
  }

  function formatSessionWhen(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function applySessionInfo(info) {
    if (!info) return;
    if (typeof info.active_id === "string" || info.active_id === null) {
      activeSessionId = info.active_id || null;
    }
    if (typeof info.title === "string") {
      activeSessionTitle = info.title || "Untitled";
    }
    if (Array.isArray(info.sessions)) {
      sessionCatalog = info.sessions;
    }
    if (sessionTitleInput && document.activeElement !== sessionTitleInput) {
      sessionTitleInput.value = activeSessionTitle;
    }
    renderSessionList();
  }

  function renderSessionList() {
    if (!sessionListEl) return;
    sessionListEl.innerHTML = "";
    if (!sessionCatalog.length) {
      const empty = document.createElement("div");
      empty.className = "label";
      empty.textContent = "No saved sessions yet";
      sessionListEl.appendChild(empty);
      return;
    }
    for (const item of sessionCatalog) {
      const row = document.createElement("div");
      row.className = "session-item" + (item.id === activeSessionId ? " active" : "");
      row.setAttribute("role", "listitem");

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.style.cssText =
        "flex:1;min-width:0;border:0;background:transparent;color:inherit;text-align:left;cursor:pointer;padding:0;font:inherit;";
      openBtn.title = "Open session";
      const meta = document.createElement("span");
      meta.className = "meta";
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = item.title || "Untitled";
      const when = document.createElement("span");
      when.className = "when";
      when.textContent = formatSessionWhen(item.updated_at);
      meta.appendChild(name);
      meta.appendChild(when);
      openBtn.appendChild(meta);
      openBtn.onclick = () => {
        loadSession(item.id).catch((err) => setStatus(String(err.message || err)));
      };

      const del = document.createElement("button");
      del.type = "button";
      del.className = "del";
      del.title = "Delete";
      del.textContent = "×";
      del.disabled = item.id === activeSessionId;
      del.onclick = (ev) => {
        ev.stopPropagation();
        deleteSession(item.id).catch((err) => setStatus(String(err.message || err)));
      };

      row.appendChild(openBtn);
      row.appendChild(del);
      sessionListEl.appendChild(row);
    }
  }

  async function refreshSessions() {
    const res = await fetch("/api/sessions", { headers: authHeaders() });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `sessions failed (${res.status})`);
    applySessionInfo(data);
    return data;
  }

  async function postSession(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {}),
    });
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok) {
      throw new Error((data && data.error) || `request failed (${res.status})`);
    }
    applySessionInfo(data);
    if (data && data.snapshot) applySnapshotMessage(data.snapshot);
    return data;
  }

  async function saveSessionNow() {
    const title = sessionTitleInput ? sessionTitleInput.value.trim() : activeSessionTitle;
    const data = await postSession("/api/sessions/save", { title: title || "Untitled" });
    setStatus(`saved · ${data.session && data.session.title ? data.session.title : "session"}`);
  }

  async function newSession() {
    const title = sessionTitleInput ? sessionTitleInput.value.trim() : "";
    await postSession("/api/sessions/new", title ? { title } : {});
    setStatus("new session");
  }

  async function loadSession(id) {
    if (!id || id === activeSessionId) return;
    await postSession("/api/sessions/load", { id });
    setStatus(`opened · ${activeSessionTitle}`);
  }

  async function openDocumentFile(file) {
    if (!file) return;
    let parsed;
    try {
      parsed = JSON.parse(await file.text());
    } catch (_) {
      throw new Error("invalid JSON file");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("document JSON must be an object");
    }
    await postSession("/api/sessions/open", {
      document: parsed,
      filename: file.name,
    });
    setStatus(`opened · ${activeSessionTitle}`);
  }

  function openDocumentFilePicker() {
    if (fileOpenInput) fileOpenInput.click();
  }

  async function deleteSession(id) {
    if (!id || id === activeSessionId) return;
    const gone = sessionCatalog.find((item) => item.id === id);
    const title = (gone && gone.title) || "Untitled";
    await postSession("/api/sessions/delete", { id });
    undoToast.show(`Deleted "${title}"`, () => {
      postSession("/api/sessions/restore", { id })
        .then(() => setStatus(`restored · ${title}`))
        .catch((err) => setStatus(String(err.message || err)));
    });
  }

  async function renameActiveSession() {
    if (!activeSessionId || !sessionTitleInput) return;
    const title = sessionTitleInput.value.trim() || "Untitled";
    await postSession("/api/sessions/rename", { id: activeSessionId, title });
  }

  function applySnapshotMessage(msg) {
    if (!msg || !msg.document) return;
    // Page ids off the wire key a map without a prototype (pages.js hardenPages).
    documentState = hardenPages(msg.document);
    seenRev = typeof msg.rev === "number" ? msg.rev : 0;
    sentLog.length = 0;
    setClaims(msg.claims);
    if (documentState.pages) {
      for (const pid of Object.keys(documentState.pages)) ensureZOrder(documentState.pages[pid]);
    }
    touchZ();
    undoHistory.clear();
    if (historyPanel) historyPanel.pageChanged();
    if (msg.session) {
      activeSessionId = msg.session.id || null;
      activeSessionTitle = msg.session.title || "Untitled";
      if (sessionTitleInput && document.activeElement !== sessionTitleInput) {
        sessionTitleInput.value = activeSessionTitle;
      }
    }
    setSelectedImage(null);
    setSelectedText(null);
    clearSelection();
    if (textEditor && !textEditor.hidden) {
      textEditor.hidden = true;
      textEditor.setAttribute("hidden", "");
      textEditor.innerHTML = "";
    }
    editingTextId = null;
    editingTextBaseline = "";
    currentStrokeId = null;
    openStroke = null;
    baseFrameValid = false;
    // This device's page: a deep link, else the page it showed last, else the default.
    const kept = viewPageBoard === activeSessionId ? viewPageId : null;
    const wanted = (pendingDeepLink && pendingDeepLink.page) || kept || storedPage(activeSessionId);
    viewPageId = wanted && documentState.pages && documentState.pages[wanted] ? wanted : null;
    viewPageBoard = activeSessionId;
    if (viewPageId) rememberPage(activeSessionId, viewPageId);
    const page =
      documentState &&
      documentState.pages &&
      documentState.pages[pageId()];
    if (page && page.background) {
      applyPageBackground(page.background);
    }
    if (page) loadKinds(page);
    if (historyPanel) historyPanel.pageChanged();
    renderPageStrip();
    revealDeepLink();
    scheduleRedraw();
  }

  /** Let each kind set up what it loads with a page (images, math). */
  function loadKinds(page) {
    for (const kind of Kinds.KINDS) {
      if (!kind.onLoad) continue;
      const objs = Kinds.objectsOf(page, kind);
      for (const id of idsOfKind(page, kind.name)) {
        if (objs[id]) kind.onLoad(objs[id], kindServices);
      }
    }
  }

  // ---------------------------------------------------------------- pages (spec item 17)

  // A deep link (#page=..&obj=..&region=x,y,w,h), read before loadPair clears
  // the address; applied once the snapshot it names has arrived.
  let pendingDeepLink = parseDeepLink(location.hash);
  // (A QR fragment, #room=&token=, is loadPair's to clear.)
  if (pendingDeepLink && !readPairFragment()) history.replaceState(null, "", location.pathname + location.search);
  window.addEventListener("hashchange", () => {
    const link = parseDeepLink(location.hash);
    if (!link) return;
    history.replaceState(null, "", location.pathname + location.search);
    pendingDeepLink = link;
    if (link.page && link.page !== pageId()) showPage(link.page);
    revealDeepLink();
  });

  const pageStrip = createPageStrip({
    el: document.getElementById("dock-pages"),
    doc: () => documentState,
    current: () => pageId(),
    show: (pid) => showPage(pid),
    send: (op) => sendOp(op),
    status: (msg) => setStatus(msg),
    link: (pid) => `${location.origin}${location.pathname}${formatDeepLink({ page: pid })}`,
  });

  function renderPageStrip() {
    if (documentState) pageStrip.render();
  }

  /** A page's label in the strip, also for a page just deleted (its place in `order`). */
  function pageLabelOf(pid, order) {
    const page = documentState && documentState.pages && documentState.pages[pid];
    if (page) return pageLabel(documentState, pid);
    const at = order.indexOf(pid);
    return at >= 0 ? `Page ${at + 1}` : pid;
  }

  /**
   * Show page `pid` on this device (never an op: ADR 0006). The stroke and the
   * text being edited finish on the page they began on; the selection clears.
   */
  function showPage(pid, { why = "", force = false } = {}) {
    const page = pid && documentState && documentState.pages && documentState.pages[pid];
    if (!page) return;
    if (force || pid !== pageId() || viewPageId !== pid) {
      endStrokeIfAny();
      if (partialSession) commitPartialSession();
      if (editingTextId) commitTextEditor();
      viewPageId = pid;
      setSelectedImage(null);
      setSelectedText(null);
      clearSelection();
      ensureZOrder(page);
      touchZ();
      baseFrameValid = false;
      applyPageBackground(page.background);
      loadKinds(page);
      invalidateSpatial();
      invalidateInk();
      invalidateGrid();
      if (historyPanel) historyPanel.pageChanged();
    }
    rememberPage(activeSessionId, pid);
    renderPageStrip();
    scheduleRedraw();
    scheduleOverlay();
    if (why) setStatus(`${why}: now on "${pageLabel(documentState, pid)}"`);
  }

  /** Select and frame what a deep link names on the page shown, once. */
  function revealDeepLink() {
    const link = pendingDeepLink;
    if (!link || !documentState) return;
    pendingDeepLink = null;
    if (link.page && link.page !== pageId()) {
      setStatus(`no page "${link.page}" on this board`);
      return;
    }
    const page = getPage();
    let box = link.region
      ? { minX: link.region.x, minY: link.region.y, maxX: link.region.x + link.region.width, maxY: link.region.y + link.region.height }
      : null;
    if (link.obj && page) {
      const kind = Kinds.kindOf(page, link.obj);
      if (kind) {
        setSelection([Sel.refKey(kind.name, link.obj)]);
        if (!box) box = kind.bounds(page[kind.collection][link.obj]);
      } else {
        setStatus(`no object "${link.obj}" on this page`);
      }
    }
    if (box) frameBox(box);
  }

  /** Pan and zoom this device's camera so `box` (page px) fills most of the view. */
  function frameBox(box) {
    const w = Math.max(1, box.maxX - box.minX);
    const h = Math.max(1, box.maxY - box.minY);
    const cw = canvas.clientWidth || 1;
    const ch = canvas.clientHeight || 1;
    view.scale = clampScale(Math.min((cw * 0.8) / w, (ch * 0.8) / h, 2));
    view.x = cw / 2 - (box.minX + w / 2) * view.scale;
    view.y = ch / 2 - (box.minY + h / 2) * view.scale;
    invalidateInk();
    invalidateGrid();
    scheduleRedraw();
    scheduleOverlay();
  }

  function syncInkKindButtons() {
    for (const btn of document.querySelectorAll(".pen-kind")) {
      btn.classList.toggle("active", btn.getAttribute("data-kind") === inkKind);
    }
  }

  function syncTipButtons() {
    for (const btn of document.querySelectorAll(".tip-shape")) {
      btn.classList.toggle("active", btn.getAttribute("data-tip") === inkTip);
    }
  }

  function syncColorButtons() {
    for (const btn of document.querySelectorAll("#color-swatches .swatch")) {
      btn.classList.toggle("active", btn.getAttribute("data-color") === inkColor);
    }
  }

  function syncLineStyleButtons() {
    for (const btn of document.querySelectorAll(".dash-btn")) {
      btn.classList.toggle("active", btn.getAttribute("data-dash") === inkDash);
    }
    for (const btn of document.querySelectorAll(".head-btn")) {
      const current = btn.getAttribute("data-end") === "start" ? inkHeadStart : inkHeadEnd;
      btn.classList.toggle("active", btn.getAttribute("data-head") === current);
    }
    for (const btn of document.querySelectorAll(".fill-swatch")) {
      btn.classList.toggle("active", btn.getAttribute("data-fill") === inkFill);
    }
    const closedBtn = document.getElementById("btn-closed");
    if (closedBtn) closedBtn.classList.toggle("active", inkClosed);
  }

  /** Set line-style fields; on a selection they restyle it, otherwise they shape the next stroke. */
  function setLineStyle(partial) {
    if (partial.dash != null) inkDash = partial.dash;
    if (partial.head_start != null) inkHeadStart = partial.head_start;
    if (partial.head_end != null) inkHeadEnd = partial.head_end;
    if (partial.closed != null) inkClosed = !!partial.closed;
    if (partial.fill != null) inkFill = partial.fill;
    syncLineStyleButtons();
    if (tool === "select" && selectedIds.size > 0) {
      pushSelectionStyle(partial);
      return;
    }
    if (tool !== "pen" && tool !== "select") setTool("pen");
  }

  function syncBgButtons() {
    const bg = normalizeHex(pageBackground);
    for (const btn of document.querySelectorAll(".bg-swatch")) {
      btn.classList.toggle("active", normalizeHex(btn.getAttribute("data-bg")) === bg);
    }
  }

  function syncSizeControls() {
    if (inkWidthInput) inkWidthInput.value = String(inkWidth);
    if (inkWidthLabel) inkWidthLabel.textContent = String(inkWidth);
    if (eraserSizeInput) eraserSizeInput.value = String(eraserRadiusWorld);
    if (eraserSizeLabel) eraserSizeLabel.textContent = String(eraserRadiusWorld);
  }

  function normalizeHex(color) {
    const raw = String(color || "").trim().toLowerCase();
    if (/^#[0-9a-f]{6}$/.test(raw)) return raw;
    if (/^[0-9a-f]{6}$/.test(raw)) return `#${raw}`;
    return raw;
  }

  function applyChromeTheme(color) {
    const hex = normalizeHex(color) || "#fafaf7";
    document.documentElement.style.setProperty("--paper", hex);
    document.body.classList.toggle("theme-dark", isDarkBackground(hex));
  }

  function applyPageBackground(color) {
    const hex = normalizeHex(color) || "#fafaf7";
    pageBackground = hex;
    const page =
      documentState &&
      documentState.pages &&
      documentState.pages[pageId()];
    if (page) page.background = hex;
    syncBgButtons();
    applyChromeTheme(hex);
    invalidateGrid();
    invalidateInk();
  }

  function setInkKind(kind) {
    inkKind = kind;
    if (tool !== "pen") setTool("pen");
    syncInkKindButtons();
  }

  function setInkTip(tip) {
    inkTip = tip === "square" || tip === "chisel" ? tip : "round";
    if (tool !== "pen") setTool("pen");
    syncTipButtons();
  }

  function setInkWidth(width) {
    const next = Math.min(24, Math.max(1, Number(width) || 2.5));
    inkWidth = Math.round(next * 2) / 2;
    syncSizeControls();
  }

  function setEraserRadius(radius) {
    const next = Math.min(48, Math.max(4, Math.round(Number(radius) || 14)));
    eraserRadiusWorld = next;
    syncSizeControls();
    scheduleOverlay();
  }

  function setInkColor(color) {
    inkColor = color;
    syncColorButtons();
    if (tool === "select" && selectedIds.size > 0) {
      pushSelectionStyle({ color });
      return;
    }
    if (tool !== "pen" && tool !== "select") setTool("pen");
    syncColorButtons();
  }

  function setBackground(color) {
    const hex = normalizeHex(color) || "#fafaf7";
    sendOp({ op: "set_background", color: hex, page_id: pageId() });
  }

  function updateCursor() {
    const erasing = tool === "erase-stroke" || tool === "erase-partial";
    canvas.classList.toggle("panning", panMode || spaceHeld || isPanning);
    canvas.classList.toggle("dragging", isPanning);
    canvas.classList.toggle("erasing", erasing && !panMode && !spaceHeld && !isPanning);
    canvas.classList.toggle("selecting", tool === "select" && !panMode && !spaceHeld && !isPanning);
  }

  function isStylusEraser(ev) {
    if (ev.pointerType !== "pen") return false;
    if (ev.button === 5) return true;
    if (ev.buttons & 32) return true;
    return false;
  }

  function scheduleRedraw(provisional) {
    if (provisional !== undefined) provisionalDraw = provisional;
    if (redrawPending) return;
    redrawPending = true;
    const scheduledAt = performance.now();
    requestAnimationFrame(() => {
      redrawPending = false;
      const frameStart = performance.now();
      Perf.mark("frame_ms", frameStart - scheduledAt);
      redraw(provisionalDraw);
      provisionalDraw = null;
      drawOverlay();
      if (Perf.hud) Perf.renderHud();
    });
  }

  function scheduleLivePaint() {
    if (redrawPending) return;
    if (livePaintPending) return;
    livePaintPending = true;
    const scheduledAt = performance.now();
    requestAnimationFrame(() => {
      livePaintPending = false;
      if (redrawPending) return;
      if (!openStroke || !baseFrameValid) {
        scheduleRedraw();
        return;
      }
      const t0 = performance.now();
      paintOpenStrokeLayer();
      compositeLiveFrame();
      Perf.mark("live_stroke_ms", performance.now() - t0);
      Perf.mark("frame_ms", performance.now() - scheduledAt);
      drawOverlay();
      if (Perf.hud) Perf.renderHud();
    });
  }


  function ensureScratchSize(layer) {
    if (layer.width !== canvas.width || layer.height !== canvas.height) {
      layer.width = canvas.width;
      layer.height = canvas.height;
      return true;
    }
    return false;
  }


  function captureBaseFrame() {
    if (ensureScratchSize(baseLayer)) baseFrameValid = false;
    baseCtx.setTransform(1, 0, 0, 1, 0, 0);
    baseCtx.drawImage(canvas, 0, 0);
    baseFrameValid = true;
  }


  function paintOpenStrokeLayer() {
    ensureScratchSize(liveLayer);
    liveCtx.setTransform(1, 0, 0, 1, 0, 0);
    liveCtx.clearRect(0, 0, liveLayer.width, liveLayer.height);
    const pts = livePackedPoints();
    if (!pts) return;
    const page =
      documentState && documentState.pages
        ? documentState.pages[pageId()]
        : null;
    const stroke = page && page.strokes && page.strokes[openStroke.strokeId];
    const style = stroke
      ? strokeStyleOf(stroke)
      : {
          color: inkColor,
          width: inkWidth,
          kind: inkKind,
          tip: inkTip,
        };
    applyWorldTransform(liveCtx);
    drawStrokePoints(pts, style, { ctx: liveCtx, fast: true, predict: true });
  }


  function compositeLiveFrame() {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(baseLayer, 0, 0);
    ctx.drawImage(liveLayer, 0, 0);
  }


  function inkSampleKey(p) {
    return `${p.x.toFixed(3)}:${p.y.toFixed(3)}:${p.t.toFixed(1)}`;
  }


  function createOpenStroke(strokeId) {
    return {
      strokeId,
      raw: new Float32Array(OPEN_STROKE_INITIAL * 4),
      rawCount: 0,
      flushedCount: 0,
      lastSampleKey: "",
    };
  }


  function growOpenStroke(os) {
    const next = new Float32Array(os.raw.length * 2);
    next.set(os.raw);
    os.raw = next;
  }


  function appendOpenStrokeSample(p) {
    const os = openStroke;
    if (!os) return;
    if ((os.rawCount + 1) * 4 > os.raw.length) growOpenStroke(os);
    const o = os.rawCount * 4;
    os.raw[o] = p.x;
    os.raw[o + 1] = p.y;
    os.raw[o + 2] = p.t;
    os.raw[o + 3] = p.pressure;
    os.rawCount += 1;
  }


  function livePackedPoints() {
    if (!openStroke || openStroke.rawCount < 1) return null;
    livePackedView.packed = openStroke.raw;
    livePackedView.count = openStroke.rawCount;
    return livePackedView;
  }


  function packedRangeToList(raw, start, end) {
    const out = [];
    for (let i = start; i < end; i++) {
      const o = i * 4;
      out.push([raw[o], raw[o + 1], raw[o + 2], raw[o + 3]]);
    }
    return out;
  }

  /**
   * Recover high-rate stylus samples between frames.
   * Falls back to the current event when getCoalescedEvents is missing or empty.
   */

  function collectCoalescedSamples(ev) {
    let raw = null;
    try {
      if (typeof ev.getCoalescedEvents === "function") raw = ev.getCoalescedEvents();
    } catch (_) {
      raw = null;
    }
    if (!raw || !raw.length) raw = [ev];
    const samples = [];
    let lastKey = openStroke ? openStroke.lastSampleKey : "";
    for (let i = 0; i < raw.length; i++) {
      const p = pointerWorld(raw[i]);
      const key = inkSampleKey(p);
      if (key === lastKey) continue;
      lastKey = key;
      samples.push(p);
    }
    if (openStroke) openStroke.lastSampleKey = lastKey;
    return samples;
  }


  function setClaims(list) {
    const now = performance.now();
    claims = (Array.isArray(list) ? list : [])
      .filter((c) => c && c.region && Number(c.expires_in) > 0)
      .map((c) => ({ ...c, until: now + 1000 * Number(c.expires_in) }));
    scheduleClaimExpiry();
    scheduleOverlay();
  }

  function scheduleClaimExpiry() {
    if (claimTimer !== null) clearTimeout(claimTimer);
    claimTimer = null;
    if (!claims.length) return;
    const next = Math.min(...claims.map((c) => c.until));
    claimTimer = setTimeout(() => {
      const now = performance.now();
      claims = claims.filter((c) => c.until > now);
      scheduleClaimExpiry();
      scheduleOverlay();
    }, Math.max(0, next - performance.now()) + 20);
  }

  function pageClaims() {
    if (!claims.length) return claims;
    const pid = pageId();
    const now = performance.now();
    return claims.filter((c) => c.page_id === pid && c.until > now);
  }

  function setPresence(list) {
    presence.set(list);
    schedulePresenceExpiry();
    paintPresence();
  }

  function schedulePresenceExpiry() {
    if (presenceTimer !== null) clearTimeout(presenceTimer);
    presenceTimer = null;
    const wait = presence.nextExpiry();
    if (wait === null) return;
    presenceTimer = setTimeout(() => {
      presenceTimer = null;
      schedulePresenceExpiry();
      paintPresence();
    }, wait + 20);
  }

  /** Repaint the overlay for a cursor, but never while a stroke is being drawn (IQ-1). */
  function paintPresence() {
    if (!currentStrokeId) scheduleOverlay();
  }

  function pageCursors() {
    return presence.size ? presence.live(pageId()) : [];
  }

  function drawClaims(list) {
    const px = 1 / view.scale;
    octx.save();
    octx.font = textFontCss(12 * px, true, false);
    octx.textBaseline = "bottom";
    for (const c of list) {
      const r = c.region;
      octx.setLineDash([8 * px, 5 * px]);
      octx.lineWidth = 1.5 * px;
      octx.strokeStyle = "rgba(176, 106, 0, 0.9)";
      octx.fillStyle = "rgba(176, 106, 0, 0.06)";
      octx.fillRect(r.x, r.y, r.width, r.height);
      octx.strokeRect(r.x, r.y, r.width, r.height);
      octx.setLineDash([]);
      const label = c.note ? `${c.actor} · ${c.note}` : c.actor;
      const w = octx.measureText(label).width + 8 * px;
      const h = 16 * px;
      octx.fillStyle = "rgba(176, 106, 0, 0.9)";
      octx.fillRect(r.x, r.y - h, w, h);
      octx.fillStyle = "#ffffff";
      octx.fillText(label, r.x + 4 * px, r.y - 2 * px);
    }
    octx.restore();
  }

  /** The objects a revision touched, as the history panel shows it: a terracotta box each. */
  function drawHistoryBoxes(boxes) {
    const px = 1 / view.scale;
    octx.save();
    octx.lineWidth = 2 * px;
    octx.strokeStyle = "rgba(198, 74, 26, 0.95)";
    octx.fillStyle = "rgba(198, 74, 26, 0.10)";
    const pad = 3 * px;
    for (const b of boxes) {
      octx.fillRect(b.minX - pad, b.minY - pad, b.maxX - b.minX + 2 * pad, b.maxY - b.minY + 2 * pad);
      octx.strokeRect(b.minX - pad, b.minY - pad, b.maxX - b.minX + 2 * pad, b.maxY - b.minY + 2 * pad);
    }
    octx.restore();
  }

  function scheduleOverlay() {
    if (overlayPending || redrawPending) return;
    overlayPending = true;
    requestAnimationFrame(() => {
      overlayPending = false;
      if (redrawPending) return;
      drawOverlay();
    });
  }

  function resize() {
    dpr = Math.min(MAX_DPR, window.devicePixelRatio || 1);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    const bw = Math.floor(w * dpr);
    const bh = Math.floor(h * dpr);
    canvas.width = bw;
    canvas.height = bh;
    overlay.width = bw;
    overlay.height = bh;
    baseFrameValid = false;
    invalidateInk();
    invalidateGrid();
    scheduleRedraw();
  }

  function setStatus(text) {
    statusEl.textContent = text;
  }

  // The board's own copy as a file: what "Open file" reads back in.
  function downloadBoardCopy() {
    if (!documentState) return;
    const name = (activeSessionTitle || "board").replace(/[\\/:*?"<>|]+/g, "-");
    const blob = new Blob([JSON.stringify(documentState, null, 2)], { type: "application/json" });
    downloadBlob(blob, `${name}.ape`);
    setStatus("copy downloaded · open it with Sessions, Open file");
  }

  const saveAlert = createSaveAlert({
    el: document.getElementById("save-alert"),
    copy: downloadBoardCopy,
    reload: () => location.reload(),
  });
  const undoToast = createUndoToast({ el: document.getElementById("undo-toast") });
  window.addEventListener("beforeunload", (ev) => {
    if (saveAlert.on && saveAlert.unsaved) ev.preventDefault();
  });

  function screenToWorld(sx, sy) {
    return {
      x: (sx - view.x) / view.scale,
      y: (sy - view.y) / view.scale,
    };
  }

  function pointerScreen(ev) {
    const rect = canvas.getBoundingClientRect();
    return {
      sx: ev.clientX - rect.left,
      sy: ev.clientY - rect.top,
    };
  }

  /**
   * The pressure an event draws with. A pen's is taken as it is: 0 is a pen
   * that has only just touched, and reading it as 0.5 started light strokes
   * with a blob. A finger's is noise on most devices, so it draws evenly.
   */
  function inkPressure(ev) {
    if (ev.pointerType === "pen") return Math.max(0, Math.min(1, ev.pressure || 0));
    if (ev.pointerType === "touch") return 0.5;
    return ev.pressure > 0 ? ev.pressure : 0.5;
  }

  function pointerWorldRaw(ev) {
    const { sx, sy } = pointerScreen(ev);
    const w = screenToWorld(sx, sy);
    return {
      x: w.x,
      y: w.y,
      t: ev.timeStamp || performance.now(),
      pressure: inkPressure(ev),
      sx,
      sy,
    };
  }

  function pointerWorld(ev) {
    return constrainInkPoint(pointerWorldRaw(ev));
  }

  function applyViewTransform() {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.translate(view.x, view.y);
    ctx.scale(view.scale, view.scale);
  }

  function viewportCenterWorld() {
    return screenToWorld(canvas.clientWidth / 2, canvas.clientHeight / 2);
  }

  function fitImageSize(naturalW, naturalH, maxSide) {
    const cap = maxSide || 640;
    const scale = Math.min(1, cap / Math.max(naturalW, naturalH, 1));
    return {
      width: Math.max(1, naturalW * scale),
      height: Math.max(1, naturalH * scale),
    };
  }

  function ensureImageAsset(assetId) {
    if (!assetId) return null;
    let img = imageElCache.get(assetId);
    if (img) return img;
    img = new Image();
    img.decoding = "async";
    img.onload = () => scheduleRedraw();
    img.onerror = () => setStatus(`asset missing ${assetId}`);
    img.src = assetUrl(assetId);
    imageElCache.set(assetId, img);
    return img;
  }

  /** A math render's <img> once it has loaded, else null (and its download starts). */
  function mathImage(assetId) {
    const img = ensureImageAsset(assetId);
    return img && img.complete && img.naturalWidth ? img : null;
  }

  // Math is rendered by the host (spec 11): renders the layout and the kinds
  // need are asked for in batches; their answers repaint the page.
  const math = createMathClient({
    authHeaders: (extra) => authHeaders(extra),
    onChange: () => scheduleRedraw(),
  });
  const equationPanel = document.getElementById("equation-editor");
  const equationEditor = equationPanel
    ? createEquationEditor({ panel: equationPanel, math, assetUrl: (id) => assetUrl(id) })
    : null;

  /** Open the equation editor on a new equation at (worldX, worldY). */
  function placeEquationAt(worldX, worldY) {
    if (!equationEditor) return;
    const at = worldToScreen(worldX, worldY);
    const color = inkColor || "#111111";
    equationEditor.open({
      sx: at.sx,
      sy: at.sy,
      font_size: textFontSize || DEFAULT_TEXT_FONT,
      color,
      onCommit({ source, font_size, info }) {
        const equationId = `eq-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
        sendOp({
          op: "add_equation",
          equation_id: equationId,
          source,
          x: worldX,
          y: worldY,
          font_size,
          color,
          width: info.width,
          height: info.height,
          author,
          page_id: pageId(),
        });
        setTool("select");
        setSelection([Sel.refKey("equation", equationId)]);
        scheduleOverlay();
      },
    });
  }

  /** Open the equation editor on equation `id`; a new source keeps its scale. */
  function editEquation(id) {
    const eq = getObject("equation", id);
    if (!eq || !equationEditor) return;
    if (eq.locked) {
      setStatus("equation locked");
      return;
    }
    const at = worldToScreen(eq.x, eq.y + eq.height + 6 / view.scale);
    const before = equationMath(eq);
    const scale = before ? eq.width / before.width : 1;
    equationEditor.open({
      sx: at.sx,
      sy: at.sy,
      source: eq.source,
      font_size: eq.font_size,
      color: eq.color,
      onCommit({ source, font_size, info }) {
        const now = getObject("equation", id);
        if (!now || (source === now.source && font_size === now.font_size)) return;
        sendOp({
          op: "set_equation_source",
          equation_id: id,
          source,
          font_size,
          width: info.width * scale,
          height: info.height * scale,
          page_id: pageId(),
        });
      },
    });
  }

  // Text waits for its fonts: no frame is painted in a fallback font.
  let textFontsReady = false;
  loadTextFonts().then(() => {
    textFontsReady = true;
    resetTableLayouts();
    scheduleRedraw();
  });

  // Blocks -> editor DOM: editordom.js builds nodes, never an HTML string, so
  // a run's colour or text can never become markup.

  /** "rgb(198, 74, 26)" (how the browser reports a colour) -> "#c64a1a"; null otherwise. */
  function cssColorToHex(value) {
    const m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)$/.exec(String(value).trim());
    if (!m) return /^#[0-9a-f]{6}$/i.test(String(value).trim()) ? String(value).trim().toLowerCase() : null;
    const hex = (n) => Math.max(0, Math.min(255, Number(n))).toString(16).padStart(2, "0");
    const alpha = m[4] != null && Number(m[4]) < 1 ? hex(Math.round(Number(m[4]) * 255)) : "";
    return `#${hex(m[1])}${hex(m[2])}${hex(m[3])}${alpha}`;
  }

  function parseInlineRuns(node, inherited) {
    const runs = [];
    function walk(n, style) {
      if (n.nodeType === Node.TEXT_NODE) {
        const t = n.textContent || "";
        if (!t) return;
        runs.push({
          text: t,
          font_size: style.font_size,
          bold: style.bold,
          italic: style.italic,
          color: style.color,
        });
        return;
      }
      if (n.nodeType !== Node.ELEMENT_NODE) return;
      const tag = n.tagName.toLowerCase();
      if (tag === "br") {
        runs.push({ text: "\n", ...style });
        return;
      }
      const next = { ...style };
      if (tag === "b" || tag === "strong") next.bold = true;
      if (tag === "i" || tag === "em") next.italic = true;
      if (n.hasAttribute && n.hasAttribute("data-fs")) {
        const fs = Number(n.getAttribute("data-fs"));
        if (fs > 0) next.font_size = fs;
      }
      if (n.style && n.style.fontSize) {
        const fs = parseFloat(n.style.fontSize);
        if (fs > 0) next.font_size = fs;
      }
      if (n.style && n.style.fontWeight) {
        const w = n.style.fontWeight;
        if (w === "bold" || Number(w) >= 600) next.bold = true;
        if (w === "normal" || Number(w) < 600) next.bold = false;
      }
      if (n.style && n.style.fontStyle === "italic") next.italic = true;
      if (n.style && n.style.fontStyle === "normal") next.italic = false;
      // A run's colour survives an edit (the browser reads it back as rgb()).
      if (n.style && n.style.color) {
        const color = cssColorToHex(n.style.color);
        if (color) next.color = color;
      }
      for (const child of n.childNodes) walk(child, next);
    }
    walk(node, inherited);
    if (!runs.length) runs.push({ text: "" });
    // Merge adjacent identical styles
    const merged = [];
    for (const run of runs) {
      const prev = merged[merged.length - 1];
      if (
        prev &&
        prev.font_size === run.font_size &&
        prev.bold === run.bold &&
        prev.italic === run.italic &&
        prev.color === run.color &&
        !prev.text.includes("\n") &&
        !run.text.includes("\n")
      ) {
        prev.text += run.text;
      } else {
        merged.push({ ...run });
      }
    }
    return merged;
  }

  function htmlToBlocks(root, defaults) {
    const blocks = [];
    const base = {
      font_size: null,
      bold: null,
      italic: null,
      color: null,
    };

    function pushParagraph(el, indent) {
      const runs = parseInlineRuns(el, base);
      // Split on hard newlines into multiple p blocks
      let current = [];
      const flush = () => {
        blocks.push({
          kind: "p",
          indent: Math.min(6, Math.max(0, indent || 0)),
          runs: current.length ? current : [{ text: "" }],
        });
        current = [];
      };
      for (const run of runs) {
        const parts = String(run.text).split("\n");
        for (let i = 0; i < parts.length; i++) {
          if (i > 0) flush();
          if (parts[i] || i === 0) {
            current.push({
              text: parts[i],
              font_size: run.font_size,
              bold: run.bold,
              italic: run.italic,
              color: run.color,
            });
          }
        }
      }
      flush();
    }

    function listIndent(el) {
      const ml = el.style && el.style.marginLeft ? parseFloat(el.style.marginLeft) : 0;
      if (ml > 0) return Math.min(6, Math.round(ml / 18));
      return 0;
    }

    for (const { kind, el, from, depth } of splitBlocks(root)) {
      const indent = Math.min(6, listIndent(from) + depth);
      if (kind === "p") {
        pushParagraph(el, indent);
        continue;
      }
      const runs = parseInlineRuns(el, base);
      blocks.push({ kind, indent, runs: runs.length ? runs : [{ text: "" }] });
    }
    return blocks.length ? blocks : [{ kind: "p", indent: 0, runs: [{ text: "" }] }];
  }

  function editorHasSelection() {
    if (!textEditor || textEditor.hidden) return false;
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0) return false;
    if (sel.isCollapsed) return false;
    return textEditor.contains(sel.anchorNode);
  }

  function applyFontSizeToSelection(size) {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return false;
    if (!textEditor || !textEditor.contains(sel.anchorNode)) return false;
    const range = sel.getRangeAt(0);
    const span = document.createElement("span");
    span.setAttribute("data-fs", String(size));
    span.style.fontSize = `${size}px`;
    try {
      range.surroundContents(span);
    } catch (_) {
      const frag = range.extractContents();
      if (frag.querySelectorAll) {
        frag.querySelectorAll("[data-fs]").forEach((el) => {
          const parent = el.parentNode;
          if (!parent) return;
          while (el.firstChild) parent.insertBefore(el.firstChild, el);
          el.remove();
        });
      }
      span.appendChild(frag);
      range.insertNode(span);
    }
    sel.removeAllRanges();
    const next = document.createRange();
    next.selectNodeContents(span);
    sel.addRange(next);
    return true;
  }

  function syncTextStyleControls() {
    // Don't fight the user while they drag the size slider.
    if (textSizeInput && document.activeElement !== textSizeInput) {
      textSizeInput.value = String(textFontSize);
    }
    if (textSizeLabel) textSizeLabel.textContent = String(Math.round(textFontSize));
    if (btnTextBold) btnTextBold.classList.toggle("active", textBold);
    if (btnTextItalic) btnTextItalic.classList.toggle("active", textItalic);
  }

  function applyTextStyleToEditor() {
    if (!textEditor || textEditor.hidden) return;
    const text = editingTextId ? editableText(editingTextId) : null;
    const size = (text && text.font_size) || textFontSize;
    textEditor.style.fontSize = `${Math.max(12, size * view.scale)}px`;
    textEditor.style.fontWeight = (text ? text.bold : textBold) ? "700" : "400";
    textEditor.style.fontStyle = (text ? text.italic : textItalic) ? "italic" : "normal";
    if (text) textEditor.style.color = text.color || "#111111";
  }

  function styledTextTargetId() {
    if (editingTextId) return editingTextId;
    if (selectedTextId) return selectedTextId;
    return null;
  }

  function commitTextFontSize(size) {
    const next = Math.max(12, Math.min(96, Number(size) || DEFAULT_TEXT_FONT));
    textFontSize = next;
    if (textSizeLabel) textSizeLabel.textContent = String(Math.round(next));

    if (editingTextId && textEditor && !textEditor.hidden && editorHasSelection()) {
      applyFontSizeToSelection(next);
      return;
    }

    const textId = styledTextTargetId();
    if (textId) {
      const text = textOrShapeView(textId);
      if (!text || text.locked) {
        setStatus("text locked");
        return;
      }
      if (text.font_size === next) {
        applyTextStyleToEditor();
        return;
      }
      sendOp(textStyleOp(textId, { font_size: next }));
      applyTextStyleToEditor();
      scheduleRedraw();
      return;
    }
    syncTextStyleControls();
  }

  function pushTextStyle(partial) {
    // While editing with a selection, apply to selection (DOM only until commit).
    if (editingTextId && textEditor && !textEditor.hidden) {
      if (partial.bold != null && editorHasSelection()) {
        document.execCommand("bold");
        return;
      }
      if (partial.italic != null && editorHasSelection()) {
        document.execCommand("italic");
        return;
      }
      if (partial.font_size != null) {
        commitTextFontSize(partial.font_size);
        return;
      }
      if ((partial.bold != null || partial.italic != null) && !editorHasSelection()) {
        document.execCommand(partial.bold != null ? "bold" : "italic");
        return;
      }
    }

    if (partial.font_size != null) {
      commitTextFontSize(partial.font_size);
      return;
    }

    const textId = styledTextTargetId();
    if (textId && !editingTextId) {
      const text = getText(textId);
      if (!text || text.locked) {
        setStatus("text locked");
        return;
      }
      sendOp(textStyleOp(textId, partial));
      loadTextStyleFromObject(text);
      scheduleRedraw();
      return;
    }
    if (partial.bold != null) textBold = partial.bold;
    if (partial.italic != null) textItalic = partial.italic;
    syncTextStyleControls();
  }

  function loadTextStyleFromObject(text) {
    if (!text) return;
    textFontSize = text.font_size || DEFAULT_TEXT_FONT;
    textBold = !!text.bold;
    textItalic = !!text.italic;
    syncTextStyleControls();
  }

  function getText(textId) {
    const page = getPage();
    return page && page.texts ? page.texts[textId] : null;
  }

  /** A shape's text as the editor sees it: a text-like record over the shape's inner rectangle. */
  function shapeTextView(shape) {
    if (!shape) return null;
    const [x, y, width, height] = innerOf(shape);
    return {
      x,
      y,
      width,
      height,
      font_size: shape.font_size,
      bold: shape.bold,
      italic: shape.italic,
      color: shape.text_color,
      locked: shape.locked,
      blocks: shape.blocks,
      content: shape.content,
    };
  }

  /** The text box `id`, or the text view of the shape or connector label `id`, or null. */
  function textOrShapeView(id) {
    if (editingKind === "table" && editingTextId === id) return tableCellView(id, editingCell);
    return (
      getText(id) ||
      shapeTextView(getObject("shape", id)) ||
      connectorTextView(getObject("connector", id))
    );
  }

  /** What the text editor is working on, as a text-like record. */
  function editableText(id) {
    if (editingKind === "table") return tableCellView(id, editingCell);
    if (editingKind === "connector") return connectorTextView(getObject("connector", id));
    return editingKind === "shape" ? shapeTextView(getObject("shape", id)) : getText(id);
  }

  /** The op that styles the text box or shape `id` (a shape's text defaults live on set_shape_text). */
  function textStyleOp(id, partial) {
    if (getObject("table", id)) {
      // A table's text defaults: its size and colour (bold and italic are per run).
      const op = { op: "set_table_style", table_id: id, page_id: pageId() };
      if (partial.font_size != null) op.font_size = partial.font_size;
      if (partial.color != null) op.text_color = partial.color;
      return op;
    }
    if (getObject("connector", id)) {
      // A label's defaults: its size and colour (bold and italic are per run).
      const op = { op: "set_connector_style", connector_id: id, page_id: pageId() };
      if (partial.font_size != null) op.label_size = partial.font_size;
      if (partial.color != null) op.label_color = partial.color;
      return op;
    }
    if (getObject("shape", id)) {
      const op = { op: "set_shape_text", shape_id: id, page_id: pageId() };
      for (const [key, value] of Object.entries(partial)) {
        op[key === "color" ? "text_color" : key] = value;
      }
      return op;
    }
    return { op: "set_text_style", text_id: id, page_id: pageId(), ...partial };
  }

  function setSelectedText(textId) {
    if (textId) {
      if (editingTextId) commitTextEditor();
      setSelection([Sel.refKey("text", textId)]);
      loadTextStyleFromObject(getText(textId));
    } else {
      for (const key of [...selectedIds]) {
        if (key.startsWith("text:")) selectedIds.delete(key);
      }
      syncLegacySelectionIds();
      scheduleOverlay();
    }
  }

  function setSelectedImage(imageId) {
    if (imageId) {
      if (editingTextId) commitTextEditor();
      setSelection([Sel.refKey("image", imageId)]);
    } else {
      for (const key of [...selectedIds]) {
        if (key.startsWith("image:")) selectedIds.delete(key);
      }
      syncLegacySelectionIds();
      scheduleOverlay();
    }
  }

  function syncLegacySelectionIds() {
    selectedImageId = null;
    selectedTextId = null;
    for (const key of selectedIds) {
      const { kind, id } = Sel.parseRef(key);
      if (kind === "image") selectedImageId = id;
      else if (kind === "text") selectedTextId = id;
    }
  }

  function clearSelection() {
    selectedIds.clear();
    selectedImageId = null;
    selectedTextId = null;
    scheduleOverlay();
  }

  /**
   * `keys` with every member of each group a key's object is in (spec item 10:
   * a group is selected, moved, locked and erased as one).
   */
  function withGroups(keys) {
    const page = getPage();
    if (!page || !keys.length) return keys;
    const groups = Kinds.groupsOf(page);
    if (!groups.size) return keys;
    const out = [];
    const seen = new Set();
    for (const key of keys) {
      const { kind: kindName, id } = Sel.parseRef(key);
      const obj = getObject(kindName, id);
      const ids = obj && obj.group_id != null ? groups.get(obj.group_id) || [id] : [id];
      for (const member of ids) {
        const kind = Kinds.kindOf(page, member);
        const memberKey = kind ? Sel.refKey(kind.name, member) : key;
        if (!seen.has(memberKey)) {
          seen.add(memberKey);
          out.push(memberKey);
        }
      }
    }
    return out;
  }

  /** The selected object ids (any kind), in selection order. */
  function selectedObjectIds() {
    return [...selectedIds].map((key) => Sel.parseRef(key).id);
  }

  function setSelection(keys, { additive = false } = {}) {
    if (!additive) selectedIds.clear();
    for (const k of withGroups(keys)) selectedIds.add(k);
    syncLegacySelectionIds();
    if (selectedTextId) loadTextStyleFromObject(getText(selectedTextId));
    scheduleOverlay();
  }

  function toggleSelectionKey(key) {
    const keys = withGroups([key]);
    if (selectedIds.has(key)) for (const k of keys) selectedIds.delete(k);
    else for (const k of keys) selectedIds.add(k);
    syncLegacySelectionIds();
    if (selectedTextId) loadTextStyleFromObject(getText(selectedTextId));
    scheduleOverlay();
  }

  function removeSelectionKey(key) {
    if (!selectedIds.has(key)) return;
    selectedIds.delete(key);
    syncLegacySelectionIds();
    scheduleOverlay();
  }

  function placeTextAt(worldX, worldY, width, height) {
    const textId = `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    const fontSize = textFontSize || DEFAULT_TEXT_FONT;
    const blocks = [{ kind: "p", indent: 0, runs: [{ text: "" }] }];
    // A click in a question's zone types an answer to it (spec item 14, kinds/answers.js).
    const answer = width == null ? typedAnswer(getPage(), worldX, worldY, DEFAULT_TEXT_WIDTH, MIN_TEXT_SIZE) : null;
    const w = Math.max(MIN_TEXT_SIZE, answer ? answer.width : width != null ? width : DEFAULT_TEXT_WIDTH);
    const h = Math.max(
      MIN_TEXT_SIZE,
      height != null ? height : Math.max(fontSize * 2.2, DEFAULT_TEXT_HEIGHT)
    );
    sendOp({
      op: "add_text",
      text_id: textId,
      content: "",
      x: worldX,
      y: worldY,
      width: w,
      height: h,
      font_size: fontSize,
      color: inkColor || "#111111",
      bold: textBold,
      italic: textItalic,
      blocks,
      author,
      ...(answer ? { answer_of: answer.answer_of } : {}),
      page_id: pageId(),
    });
    setSelectedText(textId);
    return textId;
  }

  function normalizeCreateRect(x0, y0, x1, y1) {
    const x = Math.min(x0, x1);
    const y = Math.min(y0, y1);
    const width = Math.abs(x1 - x0);
    const height = Math.abs(y1 - y0);
    return { x, y, width, height };
  }

  function finishTextCreateDrag() {
    if (!textCreateDrag) return null;
    const drag = textCreateDrag;
    textCreateDrag = null;
    const rect = normalizeCreateRect(drag.startX, drag.startY, drag.curX, drag.curY);
    const dragged =
      rect.width >= TEXT_CREATE_DRAG_MIN || rect.height >= TEXT_CREATE_DRAG_MIN;
    let textId;
    if (dragged) {
      textId = placeTextAt(
        rect.x,
        rect.y,
        Math.max(MIN_TEXT_SIZE, rect.width),
        Math.max(MIN_TEXT_SIZE, rect.height)
      );
    } else {
      textId = placeTextAt(drag.startX, drag.startY);
    }
    scheduleOverlay();
    return textId;
  }

  /** Pointer up of the shape tool: add the shape, select it, and go back to the select tool. */
  function finishShapeCreateDrag() {
    if (!shapeCreateDrag) return null;
    const drag = shapeCreateDrag;
    shapeCreateDrag = null;
    let rect = normalizeCreateRect(drag.startX, drag.startY, drag.curX, drag.curY);
    if (rect.width < SHAPE_CREATE_DRAG_MIN && rect.height < SHAPE_CREATE_DRAG_MIN) {
      // A click: a default-sized shape centred on the point.
      rect = {
        x: drag.startX - DEFAULT_SHAPE_WIDTH / 2,
        y: drag.startY - DEFAULT_SHAPE_HEIGHT / 2,
        width: DEFAULT_SHAPE_WIDTH,
        height: DEFAULT_SHAPE_HEIGHT,
      };
    } else {
      rect.width = Math.max(MIN_IMAGE_SIZE, rect.width);
      rect.height = Math.max(MIN_IMAGE_SIZE, rect.height);
    }
    const shapeId = `sh-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    sendOp({
      op: "add_shape",
      shape_id: shapeId,
      ...shapeDefaults,
      ...rect,
      content: "",
      author,
      page_id: pageId(),
    });
    setTool("select");
    setSelection([Sel.refKey("shape", shapeId)]);
    scheduleOverlay();
    return shapeId;
  }

  /** The shapes in the selection, in selection order. */
  function selectedShapes() {
    const out = [];
    for (const key of selectedIds) {
      const { kind, id } = Sel.parseRef(key);
      const shape = kind === "shape" ? getObject("shape", id) : null;
      if (shape) out.push(shape);
    }
    return out;
  }

  shapeDock = dockShape ? createShapeDock(dockShape, { onChange: onShapeDockChange }) : null;

  /** Show the shape dock for the shape tool (the defaults) or a selected shape (its values). */
  function syncShapeDock() {
    if (!shapeDock) return;
    const shapes = tool === "select" ? selectedShapes() : [];
    const show = tool === "shape" || shapes.length > 0;
    shapeDock.sync(show, shapes.length ? shapes[0] : shapeDefaults, tool === "shape" ? "New shapes" : "Selection");
  }

  /** The shape dock changed a field: the defaults of the shape tool, or the selected shapes. */
  function onShapeDockChange(partial) {
    const shapes = tool === "shape" ? [] : selectedShapes().filter((shape) => !shape.locked);
    if (!shapes.length) {
      Object.assign(shapeDefaults, partial);
      syncShapeDock();
      return;
    }
    const style = {};
    const text = {};
    for (const [key, value] of Object.entries(partial)) {
      if (SHAPE_STYLE_KEYS.includes(key)) style[key] = value;
      else if (SHAPE_TEXT_KEYS.includes(key)) text[key] = value;
    }
    const ops = [];
    for (const shape of shapes) {
      if (Object.keys(style).length) {
        ops.push({ op: "set_shape_style", shape_id: shape.shape_id, page_id: pageId(), ...style });
      }
      if (Object.keys(text).length) {
        ops.push({ op: "set_shape_text", shape_id: shape.shape_id, page_id: pageId(), ...text });
      }
    }
    if (ops.length) sendOps(ops, { paint: true });
    syncShapeDock();
  }

  // ---- connectors (spec item 8): the tool, the end handles and the dock.

  /** The connectors in the selection, in selection order. */
  function selectedConnectors() {
    const out = [];
    for (const key of selectedIds) {
      const { kind, id } = Sel.parseRef(key);
      const conn = kind === "connector" ? getObject("connector", id) : null;
      if (conn) out.push(conn);
    }
    return out;
  }

  /** The id of the one selected object when it is a connector (its ends get handles), else null. */
  function soleSelectedConnectorId() {
    if (selectedIds.size !== 1) return null;
    const { kind, id } = Sel.parseRef([...selectedIds][0]);
    return kind === "connector" && getObject("connector", id) ? id : null;
  }

  connectorDock = dockConnector
    ? createConnectorDock(dockConnector, { onChange: onConnectorDockChange })
    : null;

  /** Show the connector dock for the tool (the defaults) or a selected connector (its values). */
  function syncConnectorDock() {
    if (!connectorDock) return;
    const conns = tool === "select" ? selectedConnectors() : [];
    const show = tool === "connector" || conns.length > 0;
    connectorDock.sync(
      show,
      conns.length ? conns[0] : connectorDefaults,
      tool === "connector" ? "New connectors" : "Connector"
    );
  }

  /** The connector dock changed a field: the tool's defaults, or the selected connectors. */
  function onConnectorDockChange(partial) {
    const conns = tool === "connector" ? [] : selectedConnectors().filter((c) => !c.locked);
    if (!conns.length) {
      for (const [key, value] of Object.entries(partial)) {
        if (CONNECTOR_STYLE_KEYS.includes(key)) connectorDefaults[key] = value;
      }
      syncConnectorDock();
      scheduleOverlay();
      return;
    }
    const ops = conns.map((c) => ({
      op: "set_connector_style",
      connector_id: c.connector_id,
      page_id: pageId(),
      ...partial,
    }));
    sendOps(ops, { paint: true });
    syncConnectorDock();
  }

  connectorTool = createConnectorTool({
    page: () => getPage(),
    pageId: () => pageId(),
    scale: () => view.scale,
    hidden: (page) => hiddenOn(page),
    sendOp: (op) => sendOp(op),
    author: () => author,
    defaults: () => ({ ...connectorDefaults }),
    created(id) {
      setTool("select");
      setSelection([Sel.refKey("connector", id)]);
      scheduleOverlay();
    },
    status: (msg) => setStatus(msg),
    overlay: () => scheduleOverlay(),
    redraw: () => scheduleRedraw(),
  });

  // Connectors find the page they are on to read their bound objects' boxes.
  useConnectorPages(() => (documentState && documentState.pages ? Object.values(documentState.pages) : []));

  // ---- dimensions and scales (spec item 18): the tools, the point handles and the panel.

  /** The selected objects of kind `name` ("dimension" or "scale"), in selection order. */
  function selectedOfKind(name) {
    const out = [];
    for (const key of selectedIds) {
      const { kind, id } = Sel.parseRef(key);
      const obj = kind === name ? getObject(name, id) : null;
      if (obj) out.push(obj);
    }
    return out;
  }

  /** The id of the one selected object when it is a dimension (its points get handles), else null. */
  function soleSelectedDimensionId() {
    if (selectedIds.size !== 1) return null;
    const { kind, id } = Sel.parseRef([...selectedIds][0]);
    return kind === "dimension" && getObject("dimension", id) ? id : null;
  }

  dimensionDock = dockDimension
    ? createDimensionDock(dockDimension, {
        onChange: onDimensionDockChange,
        onLength(metres, units) {
          scaleLengthUnits = units;
          dimensionTool.applyLength(metres, units);
          syncDimensionDock();
        },
        onCancel() {
          dimensionTool.cancel();
          setStatus("scale cancelled");
          syncDimensionDock();
        },
      })
    : null;

  /** The panel's face: the length prompt, the tool's defaults, a selected dimension or scale. */
  function syncDimensionDock() {
    if (!dimensionDock || !dimensionTool) return;
    const line = dimensionTool.pendingLine();
    if (line) {
      dimensionDock.sync("length", { px: line.px, units: scaleLengthUnits }, "Set scale");
      return;
    }
    if (tool === "dimension") {
      dimensionDock.sync("dimension", dimensionDefaults, "New dimensions");
      return;
    }
    if (tool === "select") {
      const dims = selectedOfKind("dimension");
      if (dims.length) {
        dimensionDock.sync("dimension", dims[0], "Dimension");
        return;
      }
      const scales = selectedOfKind("scale");
      if (scales.length) {
        const s = scales[0];
        const values = { units: s.units, precision: s.precision, bar: s.bar, px_per_m_now: effectivePxPerM(s, getPage()) };
        dimensionDock.sync("scale", values, "Scale");
        return;
      }
    }
    dimensionDock.sync("", null, "");
  }

  /** The panel changed a field: the tool's defaults, or the selected dimensions or scales. */
  function onDimensionDockChange(partial) {
    if (tool === "dimension") {
      Object.assign(dimensionDefaults, partial);
      syncDimensionDock();
      scheduleOverlay();
      return;
    }
    const dims = selectedOfKind("dimension").filter((d) => !d.locked);
    const ops = dims.map((d) => ({ op: "set_dimension", dimension_id: d.dimension_id, page_id: pageId(), ...partial }));
    if (!dims.length) {
      const keep = ["units", "precision", "bar"];
      for (const s of selectedOfKind("scale").filter((one) => !one.locked)) {
        const op = { op: "set_scale", scale_id: s.scale_id, page_id: pageId() };
        for (const key of keep) if (partial[key] !== undefined && partial[key] !== null) op[key] = partial[key];
        if (Object.keys(op).length > 3) ops.push(op);
      }
    }
    if (ops.length) sendOps(ops, { paint: true });
    syncDimensionDock();
  }

  dimensionTool = createDimensionTool({
    page: () => getPage(),
    pageId: () => pageId(),
    scale: () => view.scale,
    hidden: (page) => hiddenOn(page),
    sendOp: (op) => sendOp(op),
    author: () => author,
    defaults: () => {
      const out = { style: dimensionDefaults.style, units: dimensionDefaults.units, text: dimensionDefaults.text };
      if (dimensionDefaults.precision != null) out.precision = dimensionDefaults.precision;
      return out;
    },
    created(id) {
      setTool("select");
      setSelection([Sel.refKey("dimension", id)]);
      scheduleOverlay();
    },
    askLength() {
      syncDimensionDock();
    },
    status: (msg) => setStatus(msg),
    overlay: () => scheduleOverlay(),
    redraw: () => scheduleRedraw(),
  });

  /** A connector's label as the text editor sees it: a box label_width wide on the route's midpoint. */
  function connectorTextView(conn) {
    if (!conn) return null;
    const page = getPage();
    const [mx, my] = routeMidpoint(routedConnector(conn, page).points);
    const size = conn.label_size || CONNECTOR_LABEL_SIZE;
    const width = conn.label_width || CONNECTOR_LABEL_WIDTH;
    const laid = layoutLabel(conn);
    // Room for the editor's paragraph margins (0.15em each side) as well as the lines.
    const height = Math.max(laid.height + size * 0.3, size * 1.6 + 10);
    return {
      x: mx - width / 2,
      y: my - height / 2,
      width,
      height,
      font_size: size,
      bold: false,
      italic: false,
      color: conn.label_color || "#111111",
      locked: conn.locked,
      blocks: conn.label_blocks,
      content: conn.label || "",
    };
  }

  // ---- tables (spec item 13): the tool, cell editing and the panel (tabletool.js).

  /** The tables in the selection, in selection order. */
  function selectedTables() {
    const out = [];
    for (const key of selectedIds) {
      const { kind, id } = Sel.parseRef(key);
      const table = kind === "table" ? getObject("table", id) : null;
      if (table) out.push(table);
    }
    return out;
  }

  tableTool = createTableTool({
    page: () => getPage(),
    pageId: () => pageId(),
    scale: () => view.scale,
    tool: () => tool,
    selectedTables,
    sendOp: (op) => sendOp(op),
    sendOps: (ops) => sendOps(ops, { paint: true }),
    author: () => author,
    created(id, cell) {
      setTool("select");
      setSelection([Sel.refKey("table", id)]);
      scheduleOverlay();
      requestAnimationFrame(() => openTextEditor(id, true, "table", cell));
    },
    editCell: (id, cell) => openTextEditor(id, true, "table", cell),
    editing: () =>
      editingKind === "table" && editingTextId && editingCell
        ? { tableId: editingTextId, ...editingCell }
        : null,
    commitEdit: () => commitTextEditor(),
    cursor(name) {
      canvas.style.cursor = name;
    },
    status: (msg) => setStatus(msg),
    overlay: () => scheduleOverlay(),
    redraw: () => scheduleRedraw(),
    dock: dockTable,
    menu: tableMenu,
  });

  /** A table's cell as the text editor sees it: a text-like record over the cell. */
  function tableCellView(tableId, cell) {
    return tableTool.cellView(getObject("table", tableId), cell);
  }

  /** Tab, Shift+Tab or Enter in a cell: commit it and edit the next one (Tab at the end adds a row). */
  function moveTableEdit(dir) {
    const tableId = editingTextId;
    const cell = editingCell;
    if (!tableId || !cell) return;
    commitTextEditor();
    const next = tableTool.step(tableId, cell, dir);
    if (next) openTextEditor(tableId, true, "table", next);
    else tableTool.setFocus(tableId, cell);
  }

  function worldToScreen(x, y) {
    return { sx: x * view.scale + view.x, sy: y * view.scale + view.y };
  }

  function isTypingInTextEditor() {
    return Boolean(
      editingTextId &&
        textEditor &&
        !textEditor.hidden &&
        (document.activeElement === textEditor || textEditor.contains(document.activeElement))
    );
  }

  function isTypingTarget(el) {
    if (!el || el === document.body || el === document.documentElement || el === canvas) {
      return false;
    }
    if (el === textEditor || (textEditor && textEditor.contains(el))) {
      return isTypingInTextEditor();
    }
    const tag = el.tagName;
    if (tag === "TEXTAREA") return true;
    if (tag === "INPUT") {
      const type = String(el.type || "text").toLowerCase();
      return type === "text" || type === "search" || type === "password" || type === "number";
    }
    return false;
  }

  function shortcutKey(ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return "";
    const code = ev.code || "";
    if (code.indexOf("Key") === 0) return code.slice(3).toLowerCase();
    return String(ev.key || "").toLowerCase();
  }

  function openTextEditor(textId, selectAll, kind = "text", cell = null) {
    const shape = kind === "shape" ? getObject("shape", textId) : null;
    const conn = kind === "connector" ? getObject("connector", textId) : null;
    // A cell being typed in is sent first: its row may grow, and so move this one.
    if (kind === "table" && editingTextId) commitTextEditor();
    const inCell = kind === "table" ? tableCellView(textId, cell) : null;
    const text =
      kind === "table"
        ? inCell
        : shape
          ? shapeTextView(shape)
          : conn
            ? connectorTextView(conn)
            : getText(textId);
    if (!text || !textEditor) return;
    if (text.locked) {
      setStatus(
        inCell ? "table locked" : shape ? "shape locked" : conn ? "connector locked" : "text locked"
      );
      return;
    }
    if (editingTextId && editingTextId !== textId) {
      commitTextEditor();
    }
    editingKind = kind;
    editingTextId = textId;
    editingCell = inCell ? { rowId: cell.rowId, colId: cell.colId } : null;
    if (inCell) tableTool.setFocus(textId, editingCell);
    const blocks = ensureTextBlocks(text);
    editingTextBaseline = canonicalJson(inCell ? tidyCellBlocks(blocks) : blocks);
    loadTextStyleFromObject(text);
    const topLeft = worldToScreen(text.x, text.y);
    textEditor.removeAttribute("hidden");
    textEditor.hidden = false;
    // A header cell is bold through the editor itself, not through a <b> around
    // each run: read back, that would write the header's weight into the runs.
    const editorDefaults = inCell ? { ...text, bold: false } : text;
    textEditor.replaceChildren(blocksToFragment(document, blocksForEditor(blocks), editorDefaults));
    textEditor.style.left = `${Math.max(8, topLeft.sx)}px`;
    textEditor.style.top = `${Math.max(8, topLeft.sy)}px`;
    textEditor.style.width = `${Math.max(80, text.width * view.scale)}px`;
    textEditor.style.height = `${Math.max(40, text.height * view.scale)}px`;
    textEditor.style.fontSize = `${Math.max(12, (text.font_size || DEFAULT_TEXT_FONT) * view.scale)}px`;
    textEditor.style.fontWeight = text.bold ? "700" : "400";
    textEditor.style.fontStyle = text.italic ? "italic" : "normal";
    textEditor.style.color = text.color || "#111111";
    textEditor.style.pointerEvents = "auto";
    if (shape) {
      // The editor sits on the shape's inner rectangle, aligned as the shape aligns its text.
      textEditor.style.textAlign = shape.align || "center";
      const laid = layoutShape(shape);
      const room = Math.max(0, text.height - laid.textHeight);
      const offset = shape.valign === "top" ? 0 : shape.valign === "bottom" ? room : room / 2;
      textEditor.style.paddingTop = `${4 + offset * view.scale}px`;
      // The editor's 1.5px border is inside its box: grow it so the text wraps where the shape's does.
      textEditor.style.left = `${topLeft.sx - 1.5}px`;
      textEditor.style.top = `${topLeft.sy - 1.5}px`;
      textEditor.style.width = `${text.width * view.scale + 3}px`;
      textEditor.style.height = `${Math.max(24, text.height * view.scale) + 3}px`;
    }
    if (conn) {
      // A label is centred on the route's midpoint, each line centred.
      textEditor.style.textAlign = "center";
      textEditor.style.left = `${topLeft.sx}px`;
      textEditor.style.top = `${topLeft.sy}px`;
      // Plus the editor's own padding and border, which do not scale with the view.
      textEditor.style.height = `${Math.max(40, text.height * view.scale + 11)}px`;
      growLabelEditor();
    }
    if (inCell) {
      // The editor covers the cell; its padding is the cell's (and the text's own
      // 4 px), so the words wrap where the table wraps them, aligned as the column.
      const inset = Math.max(0, (inCell.padding + 4) * view.scale - 1.5);
      textEditor.style.textAlign = inCell.align;
      textEditor.style.padding = `${inset}px`;
      textEditor.style.left = `${topLeft.sx - 1.5}px`;
      textEditor.style.top = `${topLeft.sy - 1.5}px`;
      textEditor.style.width = `${Math.max(48, text.width * view.scale + 3)}px`;
      textEditor.style.height = `${Math.max(24, text.height * view.scale + 3)}px`;
      growLabelEditor();
    }
    setTextDockOpen(true);
    ignoreTextEditorBlur = true;
    scheduleRedraw();
    const focusEditor = () => {
      textEditor.focus({ preventScroll: true });
      if (selectAll) {
        const range = document.createRange();
        range.selectNodeContents(textEditor);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
      }
    };
    // From cell to cell (Tab, Enter) the keys keep coming: no frame may pass unfocused.
    if (inCell) focusEditor();
    requestAnimationFrame(() => {
      if (!inCell) focusEditor();
      ignoreTextEditorBlur = false;
    });
  }

  /** A label editor grows with what is in it: a `$...$` source is longer than its render. */
  function growLabelEditor() {
    if ((editingKind !== "connector" && editingKind !== "table") || !textEditor || textEditor.hidden) {
      return;
    }
    const need = textEditor.scrollHeight + 3; // plus its 1.5px border (border-box)
    if (need > textEditor.offsetHeight) textEditor.style.height = `${need}px`;
  }

  function commitTextEditor() {
    if (!editingTextId || !textEditor) return;
    const textId = editingTextId;
    const kind = editingKind;
    const cell = editingCell;
    const text =
      kind === "shape" || kind === "connector" || kind === "table"
        ? getObject(kind, textId)
        : getText(textId);
    const read = blocksFromEditor(htmlToBlocks(textEditor, text || {}));
    const edited = kind === "table" ? tidyCellBlocks(read) : read;
    const baseline = editingTextBaseline;
    const view =
      kind === "shape"
        ? shapeTextView(text)
        : kind === "connector"
          ? connectorTextView(text)
          : kind === "table"
            ? tableCellView(textId, cell)
            : text;
    const needs = text && view ? mathRunsOf(edited, view) : [];
    if (!needs.length) {
      finishTextCommit(textId, kind, text, edited, baseline, false, cell);
      return;
    }
    // Inline math: its renders size the layout, so they come before the ops.
    closeTextEditorDom(kind);
    math.ensure(needs).then((infos) => {
      const failed = new Set();
      const reasons = [];
      infos.forEach((info, i) => {
        if (!info || info.error) {
          failed.add(needs[i].run);
          reasons.push((info && info.error) || "no render");
        }
      });
      if (reasons.length) setStatus(`math kept as text: ${reasons[0]}`);
      finishTextCommit(textId, kind, text, demoteFailedMath(edited, failed), baseline, true, cell);
    });
  }

  /** Hide and empty the editor (the commit may finish later). */
  function closeTextEditorDom(kind) {
    editingTextId = null;
    editingKind = "text";
    editingCell = null;
    editingTextBaseline = "";
    textEditor.hidden = true;
    textEditor.setAttribute("hidden", "");
    textEditor.innerHTML = "";
    textEditor.style.textAlign = "";
    textEditor.style.padding = "";
    textEditor.style.paddingTop = "";
    if ((kind === "shape" || kind === "connector" || kind === "table") && tool === "select") {
      setSelectDockOpen(true);
    }
  }

  function finishTextCommit(textId, kind, text, blocks, baseline, closed = false, cell = null) {
    const content = flattenBlocksPlain(blocks);
    if (closed) {
      // The object may have changed or gone while the renders came.
      text =
        kind === "shape" || kind === "connector" || kind === "table"
          ? getObject(kind, textId)
          : getText(textId);
    }
    if (!closed) closeTextEditorDom(kind);
    if (kind === "table") {
      // The row or column may have been deleted by someone else meanwhile: then
      // there is no cell to write (the host would refuse the op).
      const there = text && cell && !text.locked && tableCellView(textId, cell);
      if (there && canonicalJson(blocks) !== baseline) {
        sendOp({
          op: "set_cell",
          table_id: textId,
          row_id: cell.rowId,
          col_id: cell.colId,
          blocks,
          page_id: pageId(),
        });
      } else {
        scheduleRedraw();
      }
      return;
    }
    if (kind === "connector") {
      if (text && canonicalJson(blocks) !== baseline) {
        sendOp({ op: "set_connector_style", connector_id: textId, label: content, label_blocks: blocks, page_id: pageId() });
      } else {
        scheduleRedraw();
      }
      return;
    }
    if (kind === "shape") {
      // The host (and this board's mirror) grow the shape to fit; only the text is sent.
      if (text && canonicalJson(blocks) !== baseline) {
        sendOp({ op: "set_shape_text", shape_id: textId, content, blocks, page_id: pageId() });
      } else {
        scheduleRedraw();
      }
      return;
    }
    if (!text) {
      scheduleRedraw();
      return;
    }
    if (!content.trim() && !text.locked) {
      // Nothing but blank lines is no text: a box left so is taken away, not
      // kept as an invisible object (Phase 2 acceptance).
      if (selectedTextId === textId) setSelectedText(null);
      sendOp({ op: "erase_text", text_id: textId, page_id: pageId() });
      return;
    }
    const needed = measureContentHeight({ ...text, blocks, content });
    if (needed > text.height) {
      sendOp({
        op: "transform_text",
        text_id: textId,
        x: text.x,
        y: text.y,
        width: text.width,
        height: needed,
        page_id: pageId(),
      });
    }
    const serialized = canonicalJson(blocks);
    if (serialized !== baseline) {
      sendOp({
        op: "set_text_content",
        text_id: textId,
        content,
        blocks,
        page_id: pageId(),
      });
    } else {
      scheduleRedraw();
    }
  }

  /** JSON with sorted keys: an edit that only reorders a run's keys is no edit. */
  function canonicalJson(value) {
    return JSON.stringify(value, (key, v) =>
      v && typeof v === "object" && !Array.isArray(v)
        ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, v[k]]))
        : v
    );
  }

  function applyTextBoxLocal(textId, box) {
    setBox(getText(textId), box);
  }

  function commitTextTransform(textId, orig = null) {
    commitBoxTransform(Kinds.KIND_BY_NAME.get("text"), textId, orig);
  }

  function toggleTextLock(textId) {
    toggleBoxLock(Kinds.KIND_BY_NAME.get("text"), textId);
  }

  function getPage() {
    return documentState && documentState.pages
      ? documentState.pages[pageId()]
      : null;
  }

  function getImage(imageId) {
    const page = getPage();
    return page && page.images ? page.images[imageId] : null;
  }

  /** The object `id` of the kind called `kindName` on the active page, or null. */
  function getObject(kindName, id) {
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    const page = getPage();
    return kind && page ? Kinds.objectsOf(page, kind)[id] || null : null;
  }

  // ---- page z_order (schema v1): one list of every object id, bottom first.
  // The per-kind maps (page[kind.collection], kinds/index.js) hold the objects;
  // z_order is the only draw order. Every change to a z_order goes through these
  // helpers, which bump zVersion so the per-kind id lists below are recomputed.

  let zVersion = 0;
  useDimensionZVersion(() => zVersion); // a dimension's scale lookup keeps its z index per version
  /** @type {{page: any, version: number, lists: Record<string, string[]>} | null} */
  let zKindCache = null;

  function touchZ() {
    zVersion += 1;
  }

  /** Give a page its z_order; a v0-shaped page maps to images, then text, then strokes. */
  function ensureZOrder(page) {
    if (!page) return page;
    Kinds.ensureCollections(page);
    if (!Array.isArray(page.z_order)) {
      page.z_order = [];
      for (const kind of Kinds.V0_KINDS) {
        page.z_order.push(...(page[kind.legacyOrderKey] || Object.keys(page[kind.collection])));
      }
      touchZ();
    }
    for (const kind of Kinds.V0_KINDS) {
      if (kind.legacyOrderKey in page) delete page[kind.legacyOrderKey];
    }
    return page;
  }

  function zOrderOf(page) {
    return page && Array.isArray(page.z_order) ? page.z_order : [];
  }

  function zKindLists(page) {
    if (zKindCache && zKindCache.page === page && zKindCache.version === zVersion) {
      return zKindCache.lists;
    }
    const lists = {};
    for (const kind of Kinds.KINDS) lists[kind.name] = [];
    for (const id of zOrderOf(page)) {
      const kind = Kinds.kindOf(page, id);
      if (kind) lists[kind.name].push(id);
    }
    zKindCache = { page, version: zVersion, lists };
    return lists;
  }

  /** Ids of one kind in draw order (a view of z_order; do not mutate). */
  function idsOfKind(page, kindName) {
    return page ? zKindLists(page)[kindName] || [] : [];
  }

  function strokeIdsOf(page) {
    return idsOfKind(page, "stroke");
  }

  function pageObjectOf(page, id) {
    return Kinds.objectOf(page, id);
  }

  /**
   * Mirror of Page.add: put obj on top of the stack with the envelope fields.
   * Returns false, adding nothing, when the id is already on the page (the
   * host refuses such an add too).
   */
  function pushZ(page, id, kindName, obj) {
    ensureZOrder(page);
    if (pageObjectOf(page, id)) return false;
    const order = page.z_order;
    const top = order.length ? pageObjectOf(page, order[order.length - 1]) : null;
    obj.id = id;
    obj.kind = kindName;
    obj.z = top && typeof top.z === "number" ? top.z + 1 : order.length;
    if (obj.group_id === undefined) obj.group_id = null;
    if (obj.locked === undefined) obj.locked = false;
    order.push(id);
    page[Kinds.KIND_BY_NAME.get(kindName).collection][id] = obj;
    touchZ();
    return true;
  }

  /**
   * Mirror of Page.insert_above: put obj directly above refId in the z_order,
   * renumbering z. Returns false, adding nothing, when the id is taken or refId
   * is not on the page (the host refuses such an add too).
   */
  function insertZAbove(page, id, kindName, obj, refId) {
    ensureZOrder(page);
    if (pageObjectOf(page, id)) return false;
    const at = page.z_order.indexOf(refId);
    if (at < 0) return false;
    obj.id = id;
    obj.kind = kindName;
    if (obj.group_id === undefined) obj.group_id = null;
    if (obj.locked === undefined) obj.locked = false;
    page.z_order.splice(at + 1, 0, id);
    page[Kinds.KIND_BY_NAME.get(kindName).collection][id] = obj;
    page.z_order.forEach((oid, z) => {
      const o = pageObjectOf(page, oid);
      if (o) o.z = z;
    });
    touchZ();
    return true;
  }

  function dropZ(page, id) {
    if (Array.isArray(page.z_order)) page.z_order = page.z_order.filter((other) => other !== id);
    // Objects that name it (a frame's children) let it go, as Page.remove does.
    for (const kind of Kinds.KINDS) {
      if (typeof kind.forget !== "function") continue;
      for (const obj of Object.values(Kinds.objectsOf(page, kind))) kind.forget(obj, id);
    }
    touchZ();
  }

  /** Mirror of Page.restack: `order` (a permutation of z_order) becomes the draw order. */
  function setZOrder(page, order) {
    page.z_order = order.slice();
    page.z_order.forEach((oid, z) => {
      const o = pageObjectOf(page, oid);
      if (o) o.z = z;
    });
    touchZ();
  }

  /** Take any object off the page (the generic erase ops). */
  function removeObject(page, id) {
    const kind = Kinds.kindOf(page, id);
    if (!kind) return;
    delete page[kind.collection][id];
    dropZ(page, id);
    kindServices.objectErased(kind.name, id);
  }

  /** Ids a collapsed frame hides: not drawn, picked or erased. */
  function hiddenOn(page) {
    return page ? Kinds.hiddenIds(page) : new Set();
  }

  /** The topmost object of one kind under (x, y), or null. */
  function hitTopOfKind(kindName, x, y, radius) {
    const page = getPage();
    if (!page) return null;
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    const objs = Kinds.objectsOf(page, kind);
    const ids = idsOfKind(page, kindName);
    for (let i = ids.length - 1; i >= 0; i--) {
      const obj = objs[ids[i]];
      if (obj && kind.hit(obj, x, y, radius)) return ids[i];
    }
    return null;
  }

  function hitTopTextAt(x, y) {
    return hitTopOfKind("text", x, y, 0);
  }

  function hitTopImageAt(x, y) {
    return hitTopOfKind("image", x, y, 0);
  }

  /** The topmost object under (x, y) in the page's z_order, any kind. */
  function pickTopObjectAt(x, y) {
    const page = getPage();
    if (!page) return null;
    const r = Math.max(4 / view.scale, 3);
    const order = zOrderOf(page);
    const hidden = hiddenOn(page);
    for (let i = order.length - 1; i >= 0; i--) {
      const id = order[i];
      if (hidden.has(id)) continue;
      const kind = Kinds.kindOf(page, id);
      if (kind && kind.hit(page[kind.collection][id], x, y, r)) return Sel.refKey(kind.name, id);
    }
    return null;
  }

  /**
   * The shape a double tap at (x, y) edits: the topmost object there, if it is a shape,
   * counting the inside of an unfilled one (a tap alone only hits its outline).
   */
  function pickShapeToEditAt(x, y) {
    const page = getPage();
    if (!page) return null;
    const r = Math.max(4 / view.scale, 3);
    const order = zOrderOf(page);
    const hidden = hiddenOn(page);
    for (let i = order.length - 1; i >= 0; i--) {
      const id = order[i];
      const kind = Kinds.kindOf(page, id);
      if (!kind || hidden.has(id)) continue;
      const obj = page[kind.collection][id];
      if (kind.name === "shape") {
        if (insideShape(obj, x, y)) return Sel.refKey("shape", id);
      } else if (kind.name === "connector") {
        if (kind.hit(obj, x, y, r)) return Sel.refKey("connector", id);
      } else if (kind.hit(obj, x, y, r)) {
        return null;
      }
    }
    return null;
  }

  // Marquee and lasso report boxes first, then ink (Kinds.PICK_ORDER), so the
  // order of a selection, and of the ops it sends, is as it was.
  function queryObjectsInRect(x0, y0, x1, y1) {
    const page = getPage();
    const keys = [];
    if (!page) return keys;
    const pickRect = Sel.normalizeRect(x0, y0, x1, y1);
    const hidden = hiddenOn(page);

    for (const kind of Kinds.PICK_ORDER) {
      const objs = Kinds.objectsOf(page, kind);
      if (kind.ink) {
        // Ink is found through the spatial index, cell by cell.
        const cx0 = Math.floor(pickRect.minX / SPATIAL_CELL);
        const cx1 = Math.floor(pickRect.maxX / SPATIAL_CELL);
        const cy0 = Math.floor(pickRect.minY / SPATIAL_CELL);
        const cy1 = Math.floor(pickRect.maxY / SPATIAL_CELL);
        const index = ensureSpatial(page);
        const seen = new Set();
        for (let cx = cx0; cx <= cx1; cx++) {
          for (let cy = cy0; cy <= cy1; cy++) {
            const bucket = index.get(`${cx}:${cy}`);
            if (!bucket) continue;
            for (const sid of bucket) {
              if (seen.has(sid)) continue;
              seen.add(sid);
              const obj = objs[sid];
              if (!obj || hidden.has(sid)) continue;
              if (Sel.rectsIntersect(pickRect, kind.pickBounds(obj))) {
                keys.push(Sel.refKey(kind.name, sid));
              }
            }
          }
        }
        continue;
      }
      for (const id of idsOfKind(page, kind.name)) {
        const obj = objs[id];
        if (obj && !hidden.has(id) && Sel.rectsIntersect(pickRect, kind.pickBounds(obj))) {
          keys.push(Sel.refKey(kind.name, id));
        }
      }
    }
    return keys;
  }

  function queryObjectsInPolygon(poly) {
    const page = getPage();
    const keys = [];
    if (!page || !poly || poly.length < 3) return keys;
    const hidden = hiddenOn(page);

    for (const kind of Kinds.PICK_ORDER) {
      const objs = Kinds.objectsOf(page, kind);
      for (const id of idsOfKind(page, kind.name)) {
        const obj = objs[id];
        if (obj && !hidden.has(id) && Sel.bboxCenterInPolygon(kind.pickBounds(obj), poly)) {
          keys.push(Sel.refKey(kind.name, id));
        }
      }
    }
    return keys;
  }

  function boundsOfSelectionKey(key) {
    const { kind: kindName, id } = Sel.parseRef(key);
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    const obj = kind ? getObject(kindName, id) : null;
    return obj ? kind.bounds(obj) : null;
  }

  function getSelectionBounds() {
    const boxes = [];
    for (const key of selectedIds) {
      const bb = boundsOfSelectionKey(key);
      if (bb) boxes.push(bb);
    }
    return Sel.unionBounds(boxes);
  }

  /** The selected object when exactly one box-kind object is selected. */
  function getSingleBoxSelection() {
    if (selectedIds.size !== 1) return null;
    const key = [...selectedIds][0];
    const { kind: kindName, id } = Sel.parseRef(key);
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    const obj = kind && kind.box ? getObject(kindName, id) : null;
    // A box that cannot be resized as it is (a collapsed frame) gets no handles.
    if (obj && typeof kind.resizable === "function" && !kind.resizable(obj)) return null;
    return obj;
  }

  /**
   * What a selection drag starts from: per kind name, [id, snapshot] pairs in
   * selection order (kind.move.capture; a locked box is left out).
   */
  function captureSelectionSnapshots() {
    const snaps = {};
    for (const kind of Kinds.KINDS) snaps[kind.name] = [];
    const page = getPage();
    const selected = selectedObjectIds();
    // What moves: the selection plus what it carries (a frame's children, the
    // rest of a group). When that is more than the selection, the drag commits
    // one generic `move`, which refuses a locked object anywhere in it.
    const moving = page ? Kinds.carried(page, selected) : selected;
    const chosen = new Set(selected);
    snaps.generic = moving.some((id) => !chosen.has(id));
    if (snaps.generic) {
      const locked = Kinds.lockedAmong(page, moving);
      if (locked.length) snaps.blocked = locked;
    }
    for (const id of moving) {
      const kind = page ? Kinds.kindOf(page, id) : null;
      const obj = kind ? page[kind.collection][id] : null;
      if (!obj || obj.locked) continue; // a locked object stays put
      const snap = kind.move.capture(obj);
      if (snap) snaps[kind.name].push([id, snap]);
    }
    return snaps;
  }

  /** Move the board's copy of the selection to its start plus (dx, dy). */
  function applySelectionSnapshots(orig, dx, dy) {
    const page = getPage();
    if (!page) return;
    for (const kind of Kinds.KINDS) {
      const objs = Kinds.objectsOf(page, kind);
      for (const [id, snap] of orig[kind.name] || []) {
        const obj = objs[id];
        if (obj) kind.move.apply(obj, snap, dx, dy);
      }
    }
  }

  function commitSelectionMove(gesture) {
    const dx = gesture.dx;
    const dy = gesture.dy;
    if (dx === 0 && dy === 0) return;
    const page = getPage();
    if (!page) return;
    if (gesture.orig.generic) {
      // Put everything back at the start, then one relative move carries it all.
      applySelectionSnapshots(gesture.orig, 0, 0);
      const ids = [];
      for (const kind of Kinds.KINDS) for (const [id] of gesture.orig[kind.name] || []) ids.push(id);
      if (!ids.length) return;
      const op = { op: "move", ids, dx, dy, page_id: pageId() };
      sendOps([op], { paint: true, undo: inversesAgainst([op], page) });
      return;
    }
    const ops = [];
    const before = {};
    for (const kind of Kinds.KINDS) {
      const entries = gesture.orig[kind.name] || [];
      if (!entries.length) continue;
      // A relative op (move_strokes) puts the board's copy back first, or this
      // tab would move it twice; absolute boxes need no reset (ADR 0015).
      ops.push(...kind.move.commit(entries, Kinds.objectsOf(page, kind), pageId(), dx, dy));
      const states = Object.create(null); // keyed by wire ids (kinds/index.js safeMap)
      for (const [id, snap] of entries) states[id] = kind.move.before(snap);
      before[kind.collection] = states;
    }
    if (!ops.length) return;
    const undo = inversesAgainst(ops, pageWith(before));
    sendOps(ops, { paint: true, undo });
  }

  function pushSelectionStyle(partial) {
    const page = getPage();
    const ids = {};
    for (const kind of Kinds.KINDS) ids[kind.name] = [];
    for (const key of selectedIds) {
      const { kind: kindName, id } = Sel.parseRef(key);
      // A locked object refuses a style change; the host would refuse them all.
      const obj = getObject(kindName, id);
      if (ids[kindName] && obj && !obj.locked) ids[kindName].push(id);
    }
    const ops = [];
    for (const kind of Kinds.KINDS) {
      ops.push(...kind.styleOps(ids[kind.name], partial, Kinds.objectsOf(page, kind), pageId()));
    }
    if (ops.length) sendOps(ops, { paint: true });
    setStatus(`updated ${selectedIds.size} selected`);
  }

  /**
   * Erasing a frame that holds objects asks what to do (spec item 10): the
   * frame only (the default: its objects stay), or the frame and everything
   * in it. Resolves to "frame", "all" or null (cancelled).
   */
  function askFrameErase(frameCount, objectCount) {
    return new Promise((resolve) => {
      const box = document.createElement("div");
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-label", "Erase frame");
      box.style.cssText =
        "position:fixed;left:50%;top:30%;transform:translate(-50%,-50%);z-index:50;" +
        "background:#fcfbf7;color:#1f2a26;border:1px solid rgba(47,93,80,.5);border-radius:10px;" +
        "box-shadow:0 8px 28px rgba(0,0,0,.18);padding:14px 16px;font:14px system-ui,sans-serif;" +
        "display:flex;flex-direction:column;gap:10px;max-width:360px";
      const frames = frameCount === 1 ? "this frame" : `these ${frameCount} frames`;
      const msg = document.createElement("div");
      msg.textContent = `Erase ${frames}? It holds ${objectCount} object${objectCount === 1 ? "" : "s"}.`;
      const row = document.createElement("div");
      row.style.cssText = "display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap";
      const make = (label, answer) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = label;
        btn.style.cssText = "padding:6px 10px;border-radius:7px;border:1px solid rgba(47,93,80,.45);" +
          "background:#fff;cursor:pointer";
        btn.addEventListener("click", () => done(answer));
        row.appendChild(btn);
        return btn;
      };
      const onKey = (ev) => {
        if (ev.key === "Escape") done(null);
        else if (ev.key === "Enter") done("frame");
        else return;
        ev.preventDefault();
        ev.stopPropagation();
      };
      const done = (answer) => {
        document.removeEventListener("keydown", onKey, true);
        box.remove();
        resolve(answer);
      };
      const frameOnly = make("Frame only", "frame");
      make("Frame and contents", "all");
      make("Cancel", null);
      frameOnly.style.fontWeight = "600";
      box.append(msg, row);
      document.body.appendChild(box);
      document.addEventListener("keydown", onKey, true);
      frameOnly.focus();
    });
  }

  async function deleteSelection() {
    if (!selectedIds.size) return;
    const page = getPage();
    if (!page) return;
    const keys = [...selectedIds];
    // A locked object, or a child of a locked frame, refuses an erase (the
    // host would refuse the whole batch).
    const locked = keys.filter((key) => {
      const { kind, id } = Sel.parseRef(key);
      return getObject(kind, id) && !Kinds.erasable(page, id);
    });
    const unlocked = keys.filter((key) => !locked.includes(key));
    const holders = unlocked.filter((key) => {
      const { kind: kindName, id } = Sel.parseRef(key);
      const kind = Kinds.KIND_BY_NAME.get(kindName);
      const obj = getObject(kindName, id);
      return kind && obj && typeof kind.children === "function" && kind.children(obj).length;
    });
    let withContents = false;
    let gone = new Set();
    if (holders.length) {
      const holderIds = holders.map((key) => Sel.parseRef(key).id);
      const contents = Kinds.carried(page, holderIds).filter((id) => !holderIds.includes(id));
      const answer = await askFrameErase(holders.length, contents.length);
      if (answer === null) {
        setStatus("erase cancelled");
        return;
      }
      withContents = answer === "all";
      if (withContents) {
        const lockedInside = Kinds.lockedAmong(page, contents);
        if (lockedInside.length) {
          setStatus(`${lockedInside.length} locked object(s) in the frame: unlock them first`);
          return;
        }
        gone = new Set(contents);
      }
    }
    const ops = [];
    for (const key of unlocked) {
      const { kind: kindName, id } = Sel.parseRef(key);
      const kind = Kinds.KIND_BY_NAME.get(kindName);
      if (!kind || gone.has(id) || !getObject(kindName, id)) continue;
      ops.push(kind.eraseOp(id, pageId(), { children: withContents && holders.includes(key) }));
    }
    if (ops.length) {
      sendOps(ops, { paint: true });
      // What was locked stays selected (and shows its padlock).
      setSelection(locked);
    }
    setStatus(locked.length ? `${locked.length} locked object(s) kept` : `erased ${ops.length}`);
  }

  // ---- arrange: lock, group, z-order, frames (spec item 10) ------------------------

  /** Lock the selection, or unlock it when every selected object is locked already. */
  function toggleSelectionLock() {
    const page = getPage();
    const ids = selectedObjectIds();
    if (!page || !ids.length) {
      setStatus("select something to lock");
      return;
    }
    const next = !ids.every((id) => {
      const obj = Kinds.objectOf(page, id);
      return obj && obj.locked;
    });
    sendOp({ op: "set_lock", ids, locked: next, page_id: pageId() });
    setStatus(`${next ? "locked" : "unlocked"} ${ids.length}`);
    scheduleOverlay();
  }

  function groupSelection() {
    const page = getPage();
    const ids = selectedObjectIds();
    if (!page || ids.length < 2) {
      setStatus("select two or more objects to group");
      return;
    }
    const groups = new Set(ids.map((id) => Kinds.objectOf(page, id).group_id).filter((g) => g != null));
    if (groups.size) {
      // Groups do not nest: regroup the members of the selected groups as one.
      sendOp({ op: "ungroup", ids: [...groups], page_id: pageId() });
    }
    const groupId = `g-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    sendOp({ op: "group", group_id: groupId, ids, page_id: pageId() });
    setStatus(`grouped ${ids.length}`);
    scheduleOverlay();
  }

  function ungroupSelection() {
    const page = getPage();
    const ids = selectedObjectIds();
    if (!page) return;
    const groups = [...new Set(ids.map((id) => Kinds.objectOf(page, id).group_id).filter((g) => g != null))];
    if (!groups.length) {
      setStatus("nothing grouped in the selection");
      return;
    }
    sendOp({ op: "ungroup", ids: groups, page_id: pageId() });
    setStatus(`ungrouped ${groups.length}`);
    scheduleOverlay();
  }

  function reorderSelection(to) {
    const ids = selectedObjectIds();
    if (!ids.length) {
      setStatus("select something first");
      return;
    }
    // forward / backward go out resolved to explicit places, so every device
    // and the host stack the same way (structure.js reorderOps).
    const ops = Kinds.reorderOps(getPage(), ids, to, pageId());
    if (!ops.length) {
      setStatus(`nothing to move ${to}`);
      return;
    }
    sendOps(ops);
    setStatus(`moved ${to}`);
  }

  /** Put the selection in a new frame (or place an empty one mid-view). */
  function frameSelection() {
    const page = getPage();
    if (!page) return;
    const selected = selectedObjectIds();
    // Only the outermost: what a selected frame holds goes along with it.
    const inside = new Set();
    for (const id of selected) {
      for (const sub of Kinds.carried(page, [id])) if (sub !== id) inside.add(sub);
    }
    // A locked frame keeps its children: those stay where they are (the host
    // refuses taking them out).
    const outermost = selected.filter((id) => !inside.has(id));
    const children = outermost.filter((id) => !Kinds.heldByLocked(page, id));
    const heldBack = outermost.length - children.length;
    const TITLE = 28;
    const PAD = 24;
    let box;
    const bounds = selected.length ? getSelectionBounds() : null;
    if (bounds) {
      box = {
        x: bounds.x - PAD,
        y: bounds.y - PAD - TITLE,
        width: bounds.width + 2 * PAD,
        height: bounds.height + 2 * PAD + TITLE,
      };
    } else {
      const c = viewportCenterWorld();
      box = { x: c.x - 200, y: c.y - 150, width: 400, height: 300 };
    }
    const frameId = `f-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    const ops = [{
      op: "add_frame",
      frame_id: frameId,
      ...box,
      title: "Frame",
      collapsed: false,
      children,
      author,
      layer: "frames",
      page_id: pageId(),
    }];
    // Objects that all sat in one frame: the new frame goes in that frame.
    const holders = new Set(children.map((id) => Kinds.containerOf(page, id)));
    if (children.length && holders.size === 1) {
      const [holder] = holders;
      const outer = holder ? Kinds.objectOf(page, holder) : null;
      if (outer && !outer.locked) {
        ops.push({ op: "set_frame", frame_id: holder, add: [frameId], remove: [], page_id: pageId() });
      }
    }
    sendOps(ops, { paint: true });
    setSelection([Sel.refKey("frame", frameId)]);
    const note = heldBack ? ` (${heldBack} kept by a locked frame)` : "";
    setStatus((children.length ? `framed ${children.length}` : "frame added") + note);
  }

  function selectedFrames() {
    const page = getPage();
    return selectedObjectIds()
      .map((id) => (page && page.frames ? page.frames[id] : null))
      .filter((frame) => frame);
  }

  function toggleFrameFold() {
    const frames = selectedFrames().filter((frame) => !frame.locked);
    if (!frames.length) {
      setStatus("select an unlocked frame");
      return;
    }
    const collapsed = !frames.every((frame) => frame.collapsed);
    sendOps(frames.map((frame) => ({
      op: "set_frame", frame_id: frame.frame_id, collapsed, add: [], remove: [], page_id: pageId(),
    })), { paint: true });
    setStatus(collapsed ? "frame collapsed" : "frame expanded");
    scheduleOverlay();
  }

  function renameFrame() {
    const [frame] = selectedFrames();
    if (!frame || frame.locked) {
      setStatus("select an unlocked frame");
      return;
    }
    const title = window.prompt("Frame title", frame.title || "");
    if (title === null || title === frame.title) return;
    sendOp({ op: "set_frame", frame_id: frame.frame_id, title, add: [], remove: [], page_id: pageId() });
  }

  /** Send a box kind's transform from its current box; undo goes back to `orig`. */
  function commitBoxTransform(kind, id, orig = null) {
    const obj = getObject(kind.name, id);
    if (!obj || obj.locked) return;
    const op = kind.transformOp(id, obj, pageId());
    const undo = orig
      ? inversesAgainst([op], pageWith({ [kind.collection]: { [id]: orig } }))
      : null;
    sendOp(op, { undo });
  }

  function toggleBoxLock(kind, id) {
    const obj = getObject(kind.name, id);
    if (!obj) return;
    // sendOp applies the op locally first, so read the new state before it.
    const next = !obj.locked;
    sendOp(kind.lockOp(id, next, pageId()));
    setStatus(next ? `${kind.name} locked` : `${kind.name} unlocked`);
  }

  function tryBeginSelectionTransform(p) {
    const singleBox = getSingleBoxSelection();
    if (singleBox && hitImageLockIcon(singleBox, p.x, p.y)) {
      // The padlock unlocks too, not only locks.
      const { kind: kindName, id } = Sel.parseRef([...selectedIds][0]);
      toggleBoxLock(Kinds.KIND_BY_NAME.get(kindName), id);
      return true;
    }
    if (singleBox && !singleBox.locked) {
      const handle = hitImageHandle(singleBox, p.x, p.y);
      if (handle) {
        selectionResizeGesture = {
          key: [...selectedIds][0],
          handle,
          keepAspect: false,
          startX: p.x,
          startY: p.y,
          orig: {
            x: singleBox.x,
            y: singleBox.y,
            width: singleBox.width,
            height: singleBox.height,
          },
        };
        return true;
      }
    }

    const bounds = getSelectionBounds();
    if (bounds && selectedIds.size > 0 && Sel.pointInRect(p.x, p.y, bounds)) {
      const orig = captureSelectionSnapshots();
      if (orig.blocked) {
        // A frame or group carries a locked object: the host refuses the move.
        setStatus(`${orig.blocked.length} locked object(s) would move: unlock first`);
        return true;
      }
      selectionMoveGesture = {
        startX: p.x,
        startY: p.y,
        dx: 0,
        dy: 0,
        orig,
      };
      return true;
    }
    return false;
  }

  function commitSelectionResize(gesture) {
    const { kind: kindName, id } = Sel.parseRef(gesture.key);
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    if (kind && kind.box) commitBoxTransform(kind, id, gesture.orig);
  }

  /** Put a resized box (or its start, on cancel) into the board's copy. */
  function applySelectionBoxLocal(key, box) {
    const { kind: kindName, id } = Sel.parseRef(key);
    const kind = Kinds.KIND_BY_NAME.get(kindName);
    if (kind && kind.box) setBox(getObject(kindName, id), box);
  }

  function applySelectionResizeLocal(gesture, p) {
    const dx = p.x - gesture.startX;
    const dy = p.y - gesture.startY;
    const box = resizeFromHandle(gesture.orig, gesture.handle, dx, dy, gesture.keepAspect);
    applySelectionBoxLocal(gesture.key, box);
  }

  function finishSelectDrag() {
    if (!selectDrag) return;
    const drag = selectDrag;
    selectDrag = null;
    let keys = [];
    if (drag.mode === "rect") {
      keys = queryObjectsInRect(drag.startX, drag.startY, drag.curX, drag.curY);
    } else if (drag.mode === "lasso") {
      keys = queryObjectsInPolygon(drag.points);
    }
    if (drag.additive) {
      for (const k of withGroups(keys)) selectedIds.add(k);
      syncLegacySelectionIds();
      if (selectedTextId) loadTextStyleFromObject(getText(selectedTextId));
    } else {
      setSelection(keys);
    }
    setStatus(keys.length ? `selected ${selectedIds.size}` : "selection cleared");
    scheduleOverlay();
  }

  function imageHandlePoints(image) {
    const x = image.x;
    const y = image.y;
    const w = image.width;
    const h = image.height;
    return {
      nw: { x, y },
      n: { x: x + w / 2, y },
      ne: { x: x + w, y },
      e: { x: x + w, y: y + h / 2 },
      se: { x: x + w, y: y + h },
      s: { x: x + w / 2, y: y + h },
      sw: { x, y: y + h },
      w: { x, y: y + h / 2 },
    };
  }

  function handleHitRadius() {
    return Math.max(10 / view.scale, 8);
  }

  function hitImageHandle(image, x, y) {
    const r = handleHitRadius();
    const points = imageHandlePoints(image);
    for (const id of IMAGE_HANDLES) {
      const p = points[id];
      if (Math.abs(x - p.x) <= r && Math.abs(y - p.y) <= r) return id;
    }
    return null;
  }

  function clampImageBox(box) {
    let { x, y, width, height } = box;
    if (width < MIN_IMAGE_SIZE) width = MIN_IMAGE_SIZE;
    if (height < MIN_IMAGE_SIZE) height = MIN_IMAGE_SIZE;
    return { x, y, width, height };
  }

  function resizeFromHandle(orig, handle, dx, dy, keepAspect) {
    const aspect = orig.width / Math.max(orig.height, 1e-6);
    const isCorner = IMAGE_CORNER_HANDLES.has(handle);
    if (keepAspect && isCorner) {
      let x = orig.x;
      let y = orig.y;
      let w = orig.width;
      let h = orig.height;
      // Project drag onto the diagonal that preserves aspect.
      if (handle === "se") {
        const candW = Math.max(MIN_IMAGE_SIZE, orig.width + dx);
        const candH = Math.max(MIN_IMAGE_SIZE, orig.height + dy);
        if (candW / aspect >= candH) {
          w = candW;
          h = candW / aspect;
        } else {
          h = candH;
          w = candH * aspect;
        }
      } else if (handle === "nw") {
        const candW = Math.max(MIN_IMAGE_SIZE, orig.width - dx);
        const candH = Math.max(MIN_IMAGE_SIZE, orig.height - dy);
        if (candW / aspect >= candH) {
          w = candW;
          h = candW / aspect;
        } else {
          h = candH;
          w = candH * aspect;
        }
        x = orig.x + orig.width - w;
        y = orig.y + orig.height - h;
      } else if (handle === "ne") {
        const candW = Math.max(MIN_IMAGE_SIZE, orig.width + dx);
        const candH = Math.max(MIN_IMAGE_SIZE, orig.height - dy);
        if (candW / aspect >= candH) {
          w = candW;
          h = candW / aspect;
        } else {
          h = candH;
          w = candH * aspect;
        }
        y = orig.y + orig.height - h;
      } else if (handle === "sw") {
        const candW = Math.max(MIN_IMAGE_SIZE, orig.width - dx);
        const candH = Math.max(MIN_IMAGE_SIZE, orig.height + dy);
        if (candW / aspect >= candH) {
          w = candW;
          h = candW / aspect;
        } else {
          h = candH;
          w = candH * aspect;
        }
        x = orig.x + orig.width - w;
      }
      return clampImageBox({ x, y, width: w, height: h });
    }

    let x = orig.x;
    let y = orig.y;
    let w = orig.width;
    let h = orig.height;
    if (handle.indexOf("w") !== -1) {
      x += dx;
      w -= dx;
    }
    if (handle.indexOf("e") !== -1) w += dx;
    if (handle.indexOf("n") !== -1) {
      y += dy;
      h -= dy;
    }
    if (handle.indexOf("s") !== -1) h += dy;

    if (w < MIN_IMAGE_SIZE) {
      if (handle.indexOf("w") !== -1) x = orig.x + orig.width - MIN_IMAGE_SIZE;
      w = MIN_IMAGE_SIZE;
    }
    if (h < MIN_IMAGE_SIZE) {
      if (handle.indexOf("n") !== -1) y = orig.y + orig.height - MIN_IMAGE_SIZE;
      h = MIN_IMAGE_SIZE;
    }
    return clampImageBox({ x, y, width: w, height: h });
  }

  function imageLockIconRect(image) {
    const size = Math.max(22 / view.scale, 16);
    const pad = Math.max(8 / view.scale, 6);
    return {
      x: image.x + image.width - size - pad,
      y: image.y + pad,
      size,
    };
  }

  function hitImageLockIcon(image, x, y) {
    const r = imageLockIconRect(image);
    return x >= r.x && x <= r.x + r.size && y >= r.y && y <= r.y + r.size;
  }

  function drawLockIcon(image) {
    const r = imageLockIconRect(image);
    const s = r.size;
    const locked = !!image.locked;
    octx.save();
    octx.fillStyle = locked ? "rgba(47, 93, 80, 0.95)" : "rgba(252, 251, 247, 0.95)";
    octx.strokeStyle = "rgba(47, 93, 80, 0.95)";
    octx.lineWidth = 1.4 / view.scale;
    const rad = Math.max(3 / view.scale, 2);
    octx.beginPath();
    octx.moveTo(r.x + rad, r.y);
    octx.arcTo(r.x + s, r.y, r.x + s, r.y + s, rad);
    octx.arcTo(r.x + s, r.y + s, r.x, r.y + s, rad);
    octx.arcTo(r.x, r.y + s, r.x, r.y, rad);
    octx.arcTo(r.x, r.y, r.x + s, r.y, rad);
    octx.closePath();
    octx.fill();
    octx.stroke();

    const cx = r.x + s / 2;
    const cy = r.y + s / 2;
    const bodyW = s * 0.38;
    const bodyH = s * 0.28;
    const bodyY = cy - bodyH * 0.1;
    octx.fillStyle = locked ? "rgba(252, 251, 247, 0.95)" : "rgba(47, 93, 80, 0.95)";
    octx.strokeStyle = octx.fillStyle;
    octx.lineWidth = Math.max(1.6 / view.scale, 1.1);
    octx.beginPath();
    octx.rect(cx - bodyW / 2, bodyY, bodyW, bodyH);
    octx.fill();
    octx.beginPath();
    octx.arc(cx, bodyY, bodyW * 0.42, Math.PI, 0, false);
    if (!locked) {
      // Open shackle: leave a gap on the right.
      octx.moveTo(cx + bodyW * 0.42, bodyY);
      octx.lineTo(cx + bodyW * 0.42, bodyY - bodyH * 0.15);
    }
    octx.stroke();
    octx.restore();
  }

  function clearImagePress() {
    if (imagePress && imagePress.timer) clearTimeout(imagePress.timer);
    imagePress = null;
  }

  function clearTextPress() {
    if (textPress && textPress.timer) clearTimeout(textPress.timer);
    textPress = null;
  }

  function toggleImageLock(imageId) {
    toggleBoxLock(Kinds.KIND_BY_NAME.get("image"), imageId);
  }

  function beginStrokeAt(p) {
    currentStrokeId = `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    sendOp({
      op: "begin_stroke",
      stroke_id: currentStrokeId,
      author,
      page_id: pageId(),
      style: {
        color: inkColor,
        width: inkKind === "chalk" ? inkWidth * 1.35 : inkKind === "fountain" ? inkWidth * 1.1 : inkWidth,
        kind: inkKind,
        tip: inkTip,
        ...styleExtras({
          dash: inkDash,
          head_start: inkHeadStart,
          head_end: inkHeadEnd,
          closed: inkClosed,
          fill: inkFill === "none" ? null : inkFill,
        }),
      },
    });
    openStroke = createOpenStroke(currentStrokeId);
    appendOpenStrokeSample(p);
    openStroke.lastSampleKey = inkSampleKey(p);
    scheduleRedraw();
    if (flushTimer) clearInterval(flushTimer);
    flushTimer = setInterval(flushPoints, 32);
  }

  function applyImageBoxLocal(imageId, box) {
    setBox(getImage(imageId), box);
  }

  function commitImageTransform(imageId, orig = null) {
    commitBoxTransform(Kinds.KIND_BY_NAME.get("image"), imageId, orig);
  }

  function cursorForImageHandle(handle) {
    if (handle === "n" || handle === "s") return "ns-resize";
    if (handle === "e" || handle === "w") return "ew-resize";
    if (handle === "ne" || handle === "sw") return "nesw-resize";
    if (handle === "nw" || handle === "se") return "nwse-resize";
    return "move";
  }

  function updateImageHoverCursor(x, y) {
    if (tool !== "pen" || panMode || spaceHeld) return;
    const selected = selectedImageId ? getImage(selectedImageId) : null;
    if (selected) {
      if (hitImageLockIcon(selected, x, y)) {
        canvas.style.cursor = "pointer";
        return;
      }
      if (!selected.locked) {
        const handle = hitImageHandle(selected, x, y);
        if (handle) {
          canvas.style.cursor = cursorForImageHandle(handle);
          return;
        }
        if (pointInImage(selected, x, y)) {
          canvas.style.cursor = "move";
          return;
        }
      } else if (pointInImage(selected, x, y)) {
        canvas.style.cursor = "default";
        return;
      }
    }
    if (hitTopImageAt(x, y)) {
      canvas.style.cursor = "pointer";
      return;
    }
    canvas.style.cursor = "";
  }

  function bytesToBase64(bytes) {
    const chunk = 0x8000;
    let binary = "";
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  function sniffImageMime(bytes) {
    if (!bytes || bytes.length < 12) return "";
    if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47) {
      return "image/png";
    }
    if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
      return "image/jpeg";
    }
    if (bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46) {
      return "image/gif";
    }
    if (
      bytes[0] === 0x52 &&
      bytes[1] === 0x49 &&
      bytes[2] === 0x46 &&
      bytes[3] === 0x46 &&
      bytes[8] === 0x57 &&
      bytes[9] === 0x45 &&
      bytes[10] === 0x42 &&
      bytes[11] === 0x50
    ) {
      return "image/webp";
    }
    return "";
  }

  function normalizeImageBlob(blob, preferredMime) {
    const mime =
      (preferredMime && preferredMime.startsWith("image/") && preferredMime) ||
      (blob && blob.type && blob.type.startsWith("image/") && blob.type) ||
      "image/png";
    if (blob && blob.type === mime) return blob;
    return new Blob([blob], { type: mime });
  }

  async function uploadAssetBlob(blob, preferredMime) {
    const normalized = normalizeImageBlob(blob, preferredMime);
    const buf = await normalized.arrayBuffer();
    const bytes = new Uint8Array(buf);
    const sniffed = sniffImageMime(bytes);
    const mime = sniffed || normalized.type || "image/png";
    if (!bytes.length) throw new Error("empty image");
    const data_base64 = bytesToBase64(bytes);
    const res = await fetch("/api/asset", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ mime, data_base64 }),
    });
    let payload = null;
    try {
      payload = await res.json();
    } catch (_) {
      throw new Error(
        res.ok
          ? "invalid asset response"
          : `upload failed (${res.status}) — restart apeSketch host`
      );
    }
    if (!res.ok) throw new Error((payload && payload.error) || `upload failed (${res.status})`);
    return payload;
  }

  function loadImageElement(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("failed to decode image"));
      img.src = url;
    });
  }

  async function placeImageFromBlob(blob, preferredMime) {
    const normalized = normalizeImageBlob(blob, preferredMime);
    const uploaded = await uploadAssetBlob(normalized, preferredMime);
    ensureImageAsset(uploaded.asset_id);
    // An SVG is sized from the stored copy: the sanitiser gives it a width and
    // height, which the file as sent may lack (then a browser reports 0 x 0).
    const isSvg = uploaded.mime === "image/svg+xml";
    const objectUrl = isSvg ? null : URL.createObjectURL(normalized);
    let natural;
    try {
      const decoded = await loadImageElement(objectUrl || assetUrl(uploaded.asset_id));
      natural = fitImageSize(decoded.naturalWidth, decoded.naturalHeight, 720);
    } finally {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    }
    const center = viewportCenterWorld();
    const imageId = `img-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    sendOp({
      op: "add_image",
      image_id: imageId,
      asset_id: uploaded.asset_id,
      x: center.x - natural.width / 2,
      y: center.y - natural.height / 2,
      width: natural.width,
      height: natural.height,
      author,
      page_id: pageId(),
    });
    setSelectedImage(imageId);
    setStatus(`image added · ${uploaded.mime}`);
  }

  async function importImageBlobs(entries) {
    const list = (entries || [])
      .map((entry) => {
        if (!entry) return null;
        if (entry instanceof Blob) return { blob: entry, mime: entry.type || "" };
        if (entry.blob instanceof Blob) {
          return { blob: entry.blob, mime: entry.mime || entry.blob.type || "" };
        }
        return null;
      })
      .filter(Boolean);
    if (!list.length) {
      setStatus("no image on clipboard");
      return;
    }
    for (const item of list) {
      try {
        await placeImageFromBlob(item.blob, item.mime);
      } catch (err) {
        setStatus(String(err.message || err));
      }
    }
  }

  async function importImageFiles(fileList) {
    const files = [...(fileList || [])].filter(
      (f) => f && (!f.type || f.type.startsWith("image/"))
    );
    if (!files.length) {
      setStatus("no image files");
      return;
    }
    await importImageBlobs(files.map((f) => ({ blob: f, mime: f.type || "" })));
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportViewportPng() {
    canvas.toBlob((blob) => {
      if (!blob) {
        setStatus("png export failed");
        return;
      }
      downloadBlob(blob, `apesketch-${Date.now()}.png`);
      setStatus("exported PNG");
    }, "image/png");
  }

  async function exportFromApi(path, filename) {
    const res = await fetch(path, { headers: authHeaders() });
    if (!res.ok) {
      const body = await res.text();
      throw new Error(body || `export failed (${res.status})`);
    }
    const blob = await res.blob();
    downloadBlob(blob, filename);
  }

  function syncRecordButton() {
    if (!btnRecord) return;
    btnRecord.textContent = recording ? "Stop" : "Start";
    btnRecord.classList.toggle("recording", recording);
  }

  function stopRecording() {
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      mediaRecorder.stop();
    }
  }

  function startRecording() {
    if (!canvas.captureStream) {
      setStatus("recording not supported here");
      return;
    }
    recordChunks = [];
    const stream = canvas.captureStream(30);
    let mime = "video/webm;codecs=vp9";
    if (typeof MediaRecorder === "undefined") {
      setStatus("MediaRecorder unavailable");
      return;
    }
    if (!MediaRecorder.isTypeSupported(mime)) mime = "video/webm";
    if (!MediaRecorder.isTypeSupported(mime)) {
      setStatus("no MediaRecorder mime support");
      return;
    }
    mediaRecorder = new MediaRecorder(stream, { mimeType: mime });
    mediaRecorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size) recordChunks.push(ev.data);
    };
    mediaRecorder.onstop = () => {
      recording = false;
      syncRecordButton();
      const blob = new Blob(recordChunks, { type: mime });
      recordChunks = [];
      if (blob.size) {
        downloadBlob(blob, `apesketch-${Date.now()}.webm`);
        setStatus("recording saved");
      } else {
        setStatus("empty recording");
      }
      mediaRecorder = null;
    };
    mediaRecorder.start(500);
    recording = true;
    syncRecordButton();
    setStatus("recording…");
  }

  function toggleRecording() {
    if (recording) stopRecording();
    else startRecording();
  }

  function niceGridStep(worldPxTarget) {
    const exp = Math.floor(Math.log10(Math.max(worldPxTarget, 1e-6)));
    const base = Math.pow(10, exp);
    const candidates = [base, 2 * base, 5 * base, 10 * base];
    let best = candidates[0];
    let bestDist = Infinity;
    for (const c of candidates) {
      const d = Math.abs(c - worldPxTarget);
      if (d < bestDist) {
        best = c;
        bestDist = d;
      }
    }
    return best;
  }

  function isDarkBackground(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return false;
    const n = parseInt(m[1], 16);
    const r = (n >> 16) & 255;
    const g = (n >> 8) & 255;
    const b = n & 255;
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 110;
  }

  function drawGrid(screenW, screenH) {
    const minor = niceGridStep(40 / view.scale);
    const major = minor * 5;
    const left = screenToWorld(0, 0).x;
    const top = screenToWorld(0, 0).y;
    const right = screenToWorld(screenW, screenH).x;
    const bottom = screenToWorld(screenW, screenH).y;
    const startX = Math.floor(left / minor) * minor;
    const startY = Math.floor(top / minor) * minor;
    const dark = isDarkBackground(pageBackground);
    const minorStroke = dark ? "rgba(230, 230, 220, 0.07)" : "rgba(80, 70, 55, 0.08)";
    const majorStroke = dark ? "rgba(230, 230, 220, 0.14)" : "rgba(80, 70, 55, 0.18)";
    const axisStroke = dark ? "rgba(180, 210, 190, 0.28)" : "rgba(47, 93, 80, 0.35)";

    ctx.save();
    applyViewTransform();
    ctx.lineWidth = 1 / view.scale;
    for (let x = startX; x <= right; x += minor) {
      const isMajor = Math.abs(x / major - Math.round(x / major)) < 1e-9;
      ctx.strokeStyle = isMajor ? majorStroke : minorStroke;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, bottom);
      ctx.stroke();
    }
    for (let y = startY; y <= bottom; y += minor) {
      const isMajor = Math.abs(y / major - Math.round(y / major)) < 1e-9;
      ctx.strokeStyle = isMajor ? majorStroke : minorStroke;
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(right, y);
      ctx.stroke();
    }
    ctx.strokeStyle = axisStroke;
    ctx.beginPath();
    ctx.moveTo(0, top);
    ctx.lineTo(0, bottom);
    ctx.moveTo(left, 0);
    ctx.lineTo(right, 0);
    ctx.stroke();
    ctx.restore();
  }

  function strokeStyleOf(stroke) {
    return {
      color: (stroke.style && stroke.style.color) || "#111111",
      width: (stroke.style && stroke.style.width) || 2,
      kind: (stroke.style && stroke.style.kind) || "pen",
      tip: (stroke.style && stroke.style.tip) || "round",
      ...styleExtras(stroke.style),
    };
  }

  function strokeLen(points) {
    if (!points) return 0;
    if (points.packed) return points.count | 0;
    return points.length;
  }

  const _ptA = { x: 0, y: 0, t: 0, pressure: 0.5 };
  const _ptB = { x: 0, y: 0, t: 0, pressure: 0.5 };

  function strokeAt(points, i, out) {
    if (points.packed) {
      const o = i * 4;
      out.x = points.packed[o];
      out.y = points.packed[o + 1];
      out.t = points.packed[o + 2];
      out.pressure = points.packed[o + 3];
      return out;
    }
    const p = points[i];
    if (Array.isArray(p)) {
      out.x = p[0];
      out.y = p[1];
      out.t = p[2] || 0;
      out.pressure = p.length > 3 ? p[3] : 0.5;
    } else {
      out.x = p.x;
      out.y = p.y;
      out.t = p.t || 0;
      out.pressure = typeof p.pressure === "number" ? p.pressure : 0.5;
    }
    return out;
  }

  function brushTable() {
    return window.apeSketchBrush || {
      USE_INK_PREDICT: true,
      SPEED_REF: 3,
      SPLIT_PX: 3,
      STEP_PX: 1.5,
      MAX_SPLITS: 8,
      PREDICT_MS: 16,
      PREDICT_MAX_PX: 8,
      pen: {
        round: { pressure: [0.35, 1.3], velocity: -0.15, inertia: 1 },
        square: { pressure: [0.4, 1.2], velocity: -0.1, inertia: 1 },
        chisel: { pressure: [0.5, 1.0], velocity: -0.05, inertia: 1 },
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
  }

  function brushConfig(kind, tip) {
    const table = brushTable();
    const group = table[kind] || table.pen;
    return (group && (group[tip] || group.round)) || table.pen.round;
  }

  /** Map stylus pressure + speed to line width. */
  function widthAtSample(baseWidth, pressure, speed, kind, tip) {
    const cfg = brushConfig(kind, tip);
    const p = Math.max(0, Math.min(1, pressure));
    const lo = cfg.pressure[0];
    const span = cfg.pressure[1];
    let w = baseWidth * (lo + p * span);
    const ref = brushTable().SPEED_REF || 3;
    const sat = Math.min(Math.max(speed, 0) / ref, 1);
    w *= 1 + (cfg.velocity || 0) * sat;
    return w;
  }

  function segmentSpeed(a, b) {
    const dt = Math.max(b.t - a.t, 0.5);
    return Math.hypot(b.x - a.x, b.y - a.y) / dt;
  }

  const synth = { packed: new Float32Array(1024), count: 0, predicted: 0 };
  const _c0 = { x: 0, y: 0, t: 0, pressure: 0.5 };
  const _c1 = { x: 0, y: 0, t: 0, pressure: 0.5 };
  const _c2 = { x: 0, y: 0, t: 0, pressure: 0.5 };
  const _c3 = { x: 0, y: 0, t: 0, pressure: 0.5 };
  const _cr = { x: 0, y: 0 };

  function synthPush(x, y, t, pressure) {
    const need = (synth.count + 1) * 4;
    if (need > synth.packed.length) {
      const next = new Float32Array(Math.max(need, synth.packed.length * 2));
      next.set(synth.packed);
      synth.packed = next;
    }
    const o = synth.count * 4;
    synth.packed[o] = x;
    synth.packed[o + 1] = y;
    synth.packed[o + 2] = t;
    synth.packed[o + 3] = pressure;
    synth.count += 1;
  }

  function distPts(a, b) {
    return Math.hypot(b.x - a.x, b.y - a.y);
  }

  const _mA1 = { x: 0, y: 0 };
  const _mA2 = { x: 0, y: 0 };
  const _mA3 = { x: 0, y: 0 };
  const _mB1 = { x: 0, y: 0 };
  const _mB2 = { x: 0, y: 0 };

  function mix2(ax, ay, bx, by, ta, tb, tq, out) {
    if (Math.abs(tb - ta) < 1e-9) {
      out.x = ax;
      out.y = ay;
      return out;
    }
    const u = (tq - ta) / (tb - ta);
    out.x = ax + (bx - ax) * u;
    out.y = ay + (by - ay) * u;
    return out;
  }

  /** Centripetal Catmull-Rom between p1 and p2; t in [0,1]. Writes _cr. */
  function catmullCentripetal(p0, p1, p2, p3, t) {
    const d01 = Math.pow(distPts(p0, p1), 0.5);
    const d12 = Math.pow(distPts(p1, p2), 0.5);
    const d23 = Math.pow(distPts(p2, p3), 0.5);
    const t0 = 0;
    const t1 = t0 + Math.max(d01, 1e-6);
    const t2 = t1 + Math.max(d12, 1e-6);
    const t3 = t2 + Math.max(d23, 1e-6);
    const tt = t1 + t * (t2 - t1);
    mix2(p0.x, p0.y, p1.x, p1.y, t0, t1, tt, _mA1);
    mix2(p1.x, p1.y, p2.x, p2.y, t1, t2, tt, _mA2);
    mix2(p2.x, p2.y, p3.x, p3.y, t2, t3, tt, _mA3);
    mix2(_mA1.x, _mA1.y, _mA2.x, _mA2.y, t0, t2, tt, _mB1);
    mix2(_mA2.x, _mA2.y, _mA3.x, _mA3.y, t1, t3, tt, _mB2);
    return mix2(_mB1.x, _mB1.y, _mB2.x, _mB2.y, t1, t2, tt, _cr);
  }

  function controlAt(points, i, n, extra, out) {
    if (i < 0) return strokeAt(points, 0, out);
    if (i >= n) {
      if (extra && i === n) {
        out.x = extra.x;
        out.y = extra.y;
        out.t = extra.t;
        out.pressure = extra.pressure;
        return out;
      }
      return strokeAt(points, n - 1, out);
    }
    return strokeAt(points, i, out);
  }

  function predictedTail(points, n) {
    const table = brushTable();
    if (!table.USE_INK_PREDICT || n < 2) return null;
    strokeAt(points, n - 2, _c0);
    strokeAt(points, n - 1, _c1);
    const dt = Math.max(_c1.t - _c0.t, 1);
    let dx = ((_c1.x - _c0.x) / dt) * (table.PREDICT_MS || 16);
    let dy = ((_c1.y - _c0.y) / dt) * (table.PREDICT_MS || 16);
    const mag = Math.hypot(dx, dy);
    const cap = table.PREDICT_MAX_PX || 8;
    if (mag > cap) {
      dx = (dx / mag) * cap;
      dy = (dy / mag) * cap;
    }
    if (mag < 0.4) return null;
    return {
      x: _c1.x + dx,
      y: _c1.y + dy,
      t: _c1.t + (table.PREDICT_MS || 16),
      pressure: _c1.pressure,
    };
  }

  /**
   * Display-only densification: inertia on pressure, centripetal spline,
   * optional predicted tip. Does not mutate Document points.
   */
  function synthesizeDisplayPoints(points, opts) {
    const n = strokeLen(points);
    synth.count = 0;
    synth.predicted = 0;
    if (n < 1) return synth;
    const kind = (opts && opts.kind) || "pen";
    const tip = (opts && opts.tip) || "round";
    const cfg = brushConfig(kind, tip);
    const table = brushTable();
    const extra = opts && opts.predict ? predictedTail(points, n) : null;
    const end = n + (extra ? 1 : 0);
    const alpha = cfg.inertia == null ? 1 : cfg.inertia;
    const splitPx = table.SPLIT_PX || 3;
    const stepPx = table.STEP_PX || 1.5;
    const maxSplits = table.MAX_SPLITS || 8;

    strokeAt(points, 0, _c1);
    let pDisp = _c1.pressure;
    synthPush(_c1.x, _c1.y, _c1.t, pDisp);

    for (let i = 0; i < end - 1; i++) {
      controlAt(points, i - 1, n, extra, _c0);
      controlAt(points, i, n, extra, _c1);
      controlAt(points, i + 1, n, extra, _c2);
      controlAt(points, i + 2, n, extra, _c3);
      const rawP = _c2.pressure;
      pDisp = pDisp + (rawP - pDisp) * alpha;
      const len = distPts(_c1, _c2);
      const sharp =
        (_c1.x - _c0.x) * (_c2.x - _c1.x) + (_c1.y - _c0.y) * (_c2.y - _c1.y) < 0;
      let splits = 1;
      if (!sharp && len > splitPx) {
        splits = Math.min(maxSplits, Math.max(1, Math.ceil(len / stepPx)));
      }
      for (let s = 1; s <= splits; s++) {
        const u = s / splits;
        if (splits > 1) catmullCentripetal(_c0, _c1, _c2, _c3, u);
        const x = splits > 1 ? _cr.x : _c1.x + (_c2.x - _c1.x) * u;
        const y = splits > 1 ? _cr.y : _c1.y + (_c2.y - _c1.y) * u;
        const t = _c1.t + (_c2.t - _c1.t) * u;
        const pr = pDisp;
        if (s === splits) {
          synthPush(_c2.x, _c2.y, _c2.t, pr);
        } else {
          synthPush(x, y, t, pr);
        }
      }
    }
    if (extra) synth.predicted = 1;
    return synth;
  }

  function drawPressureSegments(points, style, target, kind, tip, alpha) {
    const n = strokeLen(points);
    const pred = (points && points.predicted) || 0;
    applyTipCaps(target, tip);
    target.strokeStyle = style.color;
    const baseA = alpha == null ? 1 : alpha;
    for (let i = 1; i < n; i++) {
      const a = strokeAt(points, i - 1, _ptA);
      const b = strokeAt(points, i, _ptB);
      target.globalAlpha = pred && i === n - 1 ? baseA * 0.6 : baseA;
      target.beginPath();
      target.lineWidth = widthAtSample(
        style.width,
        (a.pressure + b.pressure) * 0.5,
        segmentSpeed(a, b),
        kind,
        tip
      );
      target.moveTo(a.x, a.y);
      target.lineTo(b.x, b.y);
      target.stroke();
    }
    target.globalAlpha = 1;
  }

  function applyTipCaps(target, tip) {
    if (tip === "square") {
      target.lineCap = "square";
      target.lineJoin = "miter";
    } else if (tip === "chisel") {
      target.lineCap = "butt";
      target.lineJoin = "bevel";
    } else {
      target.lineCap = "round";
      target.lineJoin = "round";
    }
  }

  /**
   * A committed stroke with a dash, heads or a closed outline: one continuous
   * path at its mean pressure (so the pattern runs on), then fill, heads. Never
   * used for the live stroke (opts.fast), so drawing costs nothing extra.
   */
  function drawDecoratedStroke(points, style, target) {
    const kind = style.kind || "pen";
    const tip = style.tip || "round";
    const display = synthesizeDisplayPoints(points, { kind, tip, predict: false });
    const n = strokeLen(display);
    if (!n) return;
    const xy = [];
    let sumP = 0;
    for (let i = 0; i < n; i++) {
      const p = strokeAt(display, i, _ptA);
      xy.push([p.x, p.y]);
      sumP += p.pressure;
    }
    const width = widthAtSample(style.width, sumP / n, 0, kind, tip);
    const alpha = kind === "chalk" ? 0.7 : 1;
    const closed = !!style.closed && n >= 3;
    target.save();
    target.globalAlpha = alpha;
    applyTipCaps(target, tip);
    if (style.dash === "dotted" || style.dash === "dashdot") target.lineCap = "round";
    target.lineWidth = width;
    target.strokeStyle = style.color;
    target.setLineDash(dashArray(style.dash, width));
    target.beginPath();
    target.moveTo(xy[0][0], xy[0][1]);
    for (let i = 1; i < n; i++) target.lineTo(xy[i][0], xy[i][1]);
    if (closed) {
      target.closePath();
      if (style.fill) {
        target.fillStyle = style.fill;
        target.fill();
      }
    }
    target.stroke();
    target.restore();
    if (!style.closed) {
      target.save();
      target.globalAlpha = alpha;
      for (const [name, atStart] of [[style.head_start, true], [style.head_end, false]]) {
        const end = name && name !== "none" ? endDirection(xy, atStart) : null;
        if (end) drawHeads(target, headParts(name, end[0], end[1], end[2], end[3], width), style.color, width);
      }
      target.restore();
    }
  }

  function drawStrokePoints(points, style, opts) {
    if (!(opts && opts.fast) && isDecorated(style)) {
      drawDecoratedStroke(points, style, (opts && opts.ctx) || ctx);
      return;
    }
    const kind = style.kind || "pen";
    const tip = style.tip || "round";
    const display = synthesizeDisplayPoints(points, {
      kind,
      tip,
      predict: !!(opts && opts.predict),
    });
    const n = strokeLen(display);
    if (!n) return;
    const target = (opts && opts.ctx) || ctx;
    const fast = opts && opts.fast;
    const renderKind = fast && kind === "chalk" ? "pen" : kind;
    const pred = display.predicted || 0;

    if (renderKind === "fountain") {
      drawPressureSegments(display, style, target, "fountain", tip, 0.92);
      return;
    }
    if (renderKind === "chalk") {
      applyTipCaps(target, tip);
      target.strokeStyle = style.color;
      const passDefs = [
        { ox: 0, oy: 0, wMul: 1.7, a: 0.38 },
        { ox: 0.8, oy: -0.6, wMul: 1.1, a: 0.28 },
        { ox: -0.7, oy: 0.5, wMul: 0.9, a: 0.22 },
      ];
      for (const pass of passDefs) {
        for (let i = 1; i < n; i++) {
          const a = strokeAt(display, i - 1, _ptA);
          const b = strokeAt(display, i, _ptB);
          const segP = (a.pressure + b.pressure) * 0.5;
          const baseW = widthAtSample(style.width, segP, segmentSpeed(a, b), "chalk", tip);
          target.globalAlpha = (pred && i === n - 1 ? 0.6 : 1) * pass.a;
          target.beginPath();
          target.lineWidth = baseW * pass.wMul;
          const j0 = ((i - 1) % 3) - 1;
          const j1 = (i % 3) - 1;
          target.moveTo(a.x + pass.ox + j0 * 0.35, a.y + pass.oy + j1 * 0.35);
          target.lineTo(b.x + pass.ox + j1 * 0.35, b.y + pass.oy + ((i + 1) % 3 - 1) * 0.35);
          target.stroke();
        }
      }
      target.globalAlpha = 1;
      return;
    }
    if (tip === "chisel") {
      target.strokeStyle = style.color;
      applyTipCaps(target, "chisel");
      for (let i = 1; i < n; i++) {
        const a = strokeAt(display, i - 1, _ptA);
        const b = strokeAt(display, i, _ptB);
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const len = Math.hypot(dx, dy) || 1;
        const w = widthAtSample(
          style.width,
          (a.pressure + b.pressure) * 0.5,
          segmentSpeed(a, b),
          "pen",
          "chisel"
        );
        const nx = (-dy / len) * w * 0.55;
        const ny = (dx / len) * w * 0.55;
        target.globalAlpha = pred && i === n - 1 ? 0.6 : 1;
        target.beginPath();
        target.lineWidth = w * 0.35;
        target.moveTo(a.x - nx, a.y - ny);
        target.lineTo(a.x + nx, a.y + ny);
        target.lineTo(b.x + nx, b.y + ny);
        target.lineTo(b.x - nx, b.y - ny);
        target.closePath();
        target.fillStyle = style.color;
        target.fill();
      }
      target.globalAlpha = 1;
      return;
    }
    drawPressureSegments(display, style, target, "pen", tip, 1);
  }

  function runsFromAlive(points, alive) {
    const runs = [];
    let run = [];
    for (let i = 0; i < points.length; i++) {
      if (alive[i]) run.push(points[i]);
      else if (run.length) {
        if (run.length >= 2) runs.push(run);
        run = [];
      }
    }
    if (run.length >= 2) runs.push(run);
    return runs;
  }

  function cachedPartialRuns(sid, orig, alive) {
    let runs = partialSession.runs.get(sid);
    if (runs) return runs;
    runs = runsFromAlive(orig.points, alive);
    partialSession.runs.set(sid, runs);
    return runs;
  }

  function drawOverlay() {
    syncShapeDock();
    syncConnectorDock();
    syncDimensionDock();
    if (tableTool) tableTool.sync();
    const screenW = overlay.clientWidth;
    const screenH = overlay.clientHeight;
    octx.setTransform(dpr, 0, 0, dpr, 0, 0);
    octx.clearRect(0, 0, screenW, screenH);
    const singleBox = getSingleBoxSelection();
    const groupBounds = selectedIds.size > 0 ? getSelectionBounds() : null;
    const hasSelectionUi =
      selectedIds.size > 0 || selectDrag || singleBox || selectedImageId || selectedTextId;
    const shownClaims = pageClaims();
    const shownCursors = pageCursors();
    if (
      !hasSelectionUi &&
      !eraserCursor &&
      !textCreateDrag &&
      !shapeCreateDrag &&
      !rule &&
      !shownClaims.length &&
      !historyBoxes.length &&
      !shownCursors.length &&
      !(connectorTool && connectorTool.showing()) &&
      !(dimensionTool && dimensionTool.showing()) &&
      !(tableTool && tableTool.showing())
    ) {
      return;
    }
    octx.save();
    octx.translate(view.x, view.y);
    octx.scale(view.scale, view.scale);

    if (shownClaims.length) drawClaims(shownClaims);
    if (historyBoxes.length) drawHistoryBoxes(historyBoxes);
    if (shownCursors.length) drawCursors(octx, shownCursors, view.scale, (size) => textFontCss(size, true, false));

    if (textCreateDrag) {
      const rect = normalizeCreateRect(
        textCreateDrag.startX,
        textCreateDrag.startY,
        textCreateDrag.curX,
        textCreateDrag.curY
      );
      octx.strokeStyle = "rgba(47, 93, 80, 0.85)";
      octx.fillStyle = "rgba(47, 93, 80, 0.08)";
      octx.lineWidth = 1.5 / view.scale;
      octx.setLineDash([6 / view.scale, 4 / view.scale]);
      octx.fillRect(rect.x, rect.y, rect.width, rect.height);
      octx.strokeRect(rect.x, rect.y, rect.width, rect.height);
      octx.setLineDash([]);
    }

    if (shapeCreateDrag) {
      const rect = normalizeCreateRect(
        shapeCreateDrag.startX,
        shapeCreateDrag.startY,
        shapeCreateDrag.curX,
        shapeCreateDrag.curY
      );
      octx.strokeStyle = "rgba(47, 93, 80, 0.85)";
      octx.fillStyle = "rgba(47, 93, 80, 0.08)";
      octx.lineWidth = 1.5 / view.scale;
      octx.setLineDash([6 / view.scale, 4 / view.scale]);
      outlinePath(octx, { ...rect, shape: shapeDefaults.shape });
      octx.fill();
      octx.stroke();
      octx.setLineDash([]);
    }

    // The connector tool's anchors and preview, and a selected connector's end handles.
    if (connectorTool) connectorTool.draw(octx, tool === "select" ? soleSelectedConnectorId() : null);
    // The dimension tool's snap and preview, a calibration line, a selected dimension's handles.
    if (dimensionTool) dimensionTool.draw(octx, tool === "select" ? soleSelectedDimensionId() : null);
    // The table tool's preview, a column being resized and the selected table's focus cell.
    if (tableTool) tableTool.draw(octx);

    if (selectDrag) {
      octx.lineWidth = 1.5 / view.scale;
      octx.setLineDash([6 / view.scale, 4 / view.scale]);
      if (selectDrag.mode === "rect") {
        const rect = Sel.normalizeRect(
          selectDrag.startX,
          selectDrag.startY,
          selectDrag.curX,
          selectDrag.curY
        );
        octx.strokeStyle = "rgba(47, 93, 80, 0.9)";
        octx.fillStyle = "rgba(47, 93, 80, 0.1)";
        octx.fillRect(rect.x, rect.y, rect.width, rect.height);
        octx.strokeRect(rect.x, rect.y, rect.width, rect.height);
      } else if (selectDrag.mode === "lasso" && selectDrag.points.length > 1) {
        octx.strokeStyle = "rgba(47, 93, 80, 0.9)";
        octx.fillStyle = "rgba(47, 93, 80, 0.08)";
        octx.beginPath();
        for (let i = 0; i < selectDrag.points.length; i++) {
          const pt = selectDrag.points[i];
          if (i === 0) octx.moveTo(pt.x, pt.y);
          else octx.lineTo(pt.x, pt.y);
        }
        octx.closePath();
        octx.fill();
        octx.stroke();
      }
      octx.setLineDash([]);
    }

    for (const key of selectedIds) {
      const bb = boundsOfSelectionKey(key);
      if (!bb) continue;
      const kind = Kinds.KIND_BY_NAME.get(Sel.parseRef(key).kind);
      if (kind && !kind.box) {
        octx.fillStyle = "rgba(47, 93, 80, 0.1)";
        octx.strokeStyle = "rgba(47, 93, 80, 0.5)";
        octx.lineWidth = 1 / view.scale;
        octx.fillRect(bb.minX, bb.minY, bb.maxX - bb.minX, bb.maxY - bb.minY);
        octx.strokeRect(bb.minX, bb.minY, bb.maxX - bb.minX, bb.maxY - bb.minY);
      }
    }

    if (groupBounds && selectedIds.size > 1) {
      octx.strokeStyle = "rgba(47, 93, 80, 0.85)";
      octx.lineWidth = 1.5 / view.scale;
      octx.setLineDash([5 / view.scale, 4 / view.scale]);
      octx.strokeRect(
        groupBounds.x,
        groupBounds.y,
        groupBounds.width,
        groupBounds.height
      );
      octx.setLineDash([]);
    }

    // Handles and the clickable padlock belong to one selected box only. (With
    // several selected this used to fall back to the legacy selectedImageId.)
    const handleTarget = singleBox;
    if (selectedIds.size > 1 || (selectedIds.size === 1 && !singleBox)) {
      // Every locked object in the selection shows a padlock (any kind).
      for (const key of selectedIds) {
        const { kind: kindName, id } = Sel.parseRef(key);
        const obj = getObject(kindName, id);
        if (!obj || !obj.locked) continue;
        const bb = boundsOfSelectionKey(key);
        if (bb) drawLockIcon({ x: bb.minX, y: bb.minY, width: bb.maxX - bb.minX, locked: true });
      }
    }
    if (handleTarget) {
      const hs = Math.max(7 / view.scale, 5);
      octx.strokeStyle = handleTarget.locked
        ? "rgba(138, 59, 43, 0.9)"
        : "rgba(47, 93, 80, 0.95)";
      octx.fillStyle = "rgba(252, 251, 247, 0.95)";
      octx.lineWidth = 1.5 / view.scale;
      octx.setLineDash(handleTarget.locked ? [6 / view.scale, 4 / view.scale] : []);
      octx.strokeRect(handleTarget.x, handleTarget.y, handleTarget.width, handleTarget.height);
      octx.setLineDash([]);
      if (!handleTarget.locked) {
        const points = imageHandlePoints(handleTarget);
        for (const id of IMAGE_HANDLES) {
          const pt = points[id];
          octx.fillRect(pt.x - hs / 2, pt.y - hs / 2, hs, hs);
          octx.strokeStyle = "rgba(47, 93, 80, 0.95)";
          octx.strokeRect(pt.x - hs / 2, pt.y - hs / 2, hs, hs);
        }
      }
      drawLockIcon(handleTarget);
    }

    if (eraserCursor) {
      octx.beginPath();
      octx.arc(eraserCursor.x, eraserCursor.y, eraserRadiusWorld, 0, Math.PI * 2);
      octx.strokeStyle = "rgba(160, 40, 40, 0.7)";
      octx.fillStyle = "rgba(160, 40, 40, 0.08)";
      octx.lineWidth = 1.5 / view.scale;
      octx.fill();
      octx.stroke();
    }

    if (rule) drawRuleOverlay();

    octx.restore();
  }

  function updateZoomLabel() {
    const text = `${Math.round(view.scale * 100)}%`;
    if (text === lastZoomText) return;
    lastZoomText = text;
    zoomLabel.textContent = text;
  }

  function invalidateInk() {
    inkDirty = true;
  }

  function invalidateGrid() {
    gridDirty = true;
  }

  function invalidateSpatial() {
    spatialIndex = null;
    spatialRev = -1;
  }

  function bumpDoc(opName, strokeId) {
    docRevision += 1;
    invalidateSpatial();
    if (opName === "set_background" || opName === "clear_page") invalidateGrid();
    // Open stroke is painted live (excluded from ink bake); avoid thrashing the cache.
    if (opName === "append_points" && strokeId && strokeId === currentStrokeId) return;
    if (opName === "begin_stroke") return;
    invalidateInk();
  }

  function viewStableKey() {
    // Pan-independent. Translation is applied as a blit offset.
    return [
      view.scale.toFixed(4),
      canvas.width,
      canvas.height,
      dpr,
      pageBackground,
    ].join("|");
  }

  function applyWorldTransform(target) {
    target.setTransform(dpr, 0, 0, dpr, 0, 0);
    target.translate(view.x, view.y);
    target.scale(view.scale, view.scale);
  }

  function rebuildGridLayer(screenW, screenH) {
    if (gridLayer.width !== canvas.width || gridLayer.height !== canvas.height) {
      gridLayer.width = canvas.width;
      gridLayer.height = canvas.height;
    }
    gridCtx.setTransform(1, 0, 0, 1, 0, 0);
    gridCtx.clearRect(0, 0, gridLayer.width, gridLayer.height);
    // drawGrid uses ctx + applyViewTransform — temporarily draw via ink-style
    const prevApply = applyViewTransform;
    // Inline grid onto gridCtx
    const minor = niceGridStep(40 / view.scale);
    const major = minor * 5;
    const left = screenToWorld(0, 0).x;
    const top = screenToWorld(0, 0).y;
    const right = screenToWorld(screenW, screenH).x;
    const bottom = screenToWorld(screenW, screenH).y;
    const startX = Math.floor(left / minor) * minor;
    const startY = Math.floor(top / minor) * minor;
    const dark = isDarkBackground(pageBackground);
    const minorStroke = dark ? "rgba(230, 230, 220, 0.07)" : "rgba(80, 70, 55, 0.08)";
    const majorStroke = dark ? "rgba(230, 230, 220, 0.14)" : "rgba(80, 70, 55, 0.18)";
    const axisStroke = dark ? "rgba(180, 210, 190, 0.28)" : "rgba(47, 93, 80, 0.35)";
    applyWorldTransform(gridCtx);
    gridCtx.lineWidth = 1 / view.scale;
    for (let x = startX; x <= right; x += minor) {
      const isMajor = Math.abs(x / major - Math.round(x / major)) < 1e-9;
      gridCtx.strokeStyle = isMajor ? majorStroke : minorStroke;
      gridCtx.beginPath();
      gridCtx.moveTo(x, top);
      gridCtx.lineTo(x, bottom);
      gridCtx.stroke();
    }
    for (let y = startY; y <= bottom; y += minor) {
      const isMajor = Math.abs(y / major - Math.round(y / major)) < 1e-9;
      gridCtx.strokeStyle = isMajor ? majorStroke : minorStroke;
      gridCtx.beginPath();
      gridCtx.moveTo(left, y);
      gridCtx.lineTo(right, y);
      gridCtx.stroke();
    }
    gridCtx.strokeStyle = axisStroke;
    gridCtx.beginPath();
    gridCtx.moveTo(0, top);
    gridCtx.lineTo(0, bottom);
    gridCtx.moveTo(left, 0);
    gridCtx.lineTo(right, 0);
    gridCtx.stroke();
    void prevApply;
    gridDirty = false;
    gridViewKey = viewStableKey();
    gridBake = { x: view.x, y: view.y, scale: view.scale };
  }

  /**
   * Split the page's z_order into draw segments: runs of consecutive strokes
   * ({kind: "ink", ids}) and single objects of every other kind
   * ({kind: <name>, def: <kind module>, id}), which draw themselves. Strokes in
   * skipIds are painted live elsewhere and left out.
   */
  function drawSegments(page, skipIds) {
    const segs = [];
    if (!page) return segs;
    let run = null;
    const hidden = hiddenOn(page);
    for (const id of zOrderOf(page)) {
      const kind = Kinds.kindOf(page, id);
      if (!kind || hidden.has(id)) continue;
      if (kind.ink) {
        if (skipIds && skipIds.has(id)) continue;
        if (!run) {
          run = { kind: "ink", ids: [] };
          segs.push(run);
        }
        run.ids.push(id);
      } else {
        segs.push({ kind: kind.name, def: kind, id });
        run = null;
      }
    }
    return segs;
  }

  /** Changes whenever a stroke run starts, ends or changes length. */
  function segmentsKey(segs) {
    return segs.map((seg) => (seg.kind === "ink" ? seg.ids.length : seg.kind)).join(",");
  }

  let segCache = { page: null, version: -1, skip: "", segs: [] };

  function cachedSegments(page, skipIds, skipKey) {
    if (segCache.page === page && segCache.version === zVersion && segCache.skip === skipKey) {
      return segCache.segs;
    }
    const segs = drawSegments(page, skipIds);
    segCache = { page, version: zVersion, skip: skipKey, segs };
    return segs;
  }

  function inkLayerAt(i) {
    while (inkLayers.length <= i) {
      const layerCanvas = document.createElement("canvas");
      inkLayers.push({ canvas: layerCanvas, ctx: layerCanvas.getContext("2d") });
    }
    return inkLayers[i];
  }

  function rebuildInkLayers(page, segs) {
    let used = 0;
    if (page) {
      for (const seg of segs) {
        if (seg.kind !== "ink") continue;
        if (used >= MAX_INK_LAYERS) break;
        const layer = inkLayerAt(used);
        used += 1;
        if (layer.canvas.width !== canvas.width || layer.canvas.height !== canvas.height) {
          layer.canvas.width = canvas.width;
          layer.canvas.height = canvas.height;
        }
        layer.ctx.setTransform(1, 0, 0, 1, 0, 0);
        layer.ctx.clearRect(0, 0, layer.canvas.width, layer.canvas.height);
        applyWorldTransform(layer.ctx);
        for (const sid of seg.ids) {
          const stroke = page.strokes[sid];
          if (!stroke) continue;
          drawStrokePoints(stroke.points || [], strokeStyleOf(stroke), { ctx: layer.ctx });
        }
      }
    }
    // Release layers no run needs any more.
    for (let i = used; i < inkLayers.length; i++) {
      inkLayers[i].canvas.width = 0;
      inkLayers[i].canvas.height = 0;
    }
    inkLayers.length = used;
    inkDirty = false;
    inkBake = { x: view.x, y: view.y, scale: view.scale };
  }

  function ensureSpatial(page) {
    if (spatialIndex && spatialRev === docRevision) return spatialIndex;
    const index = new Map();
    if (page) {
      for (const sid of strokeIdsOf(page)) {
        const stroke = page.strokes[sid];
        if (!stroke || !stroke.points || stroke.points.length < 2) continue;
        const bb = strokeBBox(stroke, 0);
        const x0 = Math.floor(bb.minX / SPATIAL_CELL);
        const x1 = Math.floor(bb.maxX / SPATIAL_CELL);
        const y0 = Math.floor(bb.minY / SPATIAL_CELL);
        const y1 = Math.floor(bb.maxY / SPATIAL_CELL);
        for (let cx = x0; cx <= x1; cx++) {
          for (let cy = y0; cy <= y1; cy++) {
            const key = cx + ":" + cy;
            let bucket = index.get(key);
            if (!bucket) {
              bucket = [];
              index.set(key, bucket);
            }
            bucket.push(sid);
          }
        }
      }
    }
    spatialIndex = index;
    spatialRev = docRevision;
    return index;
  }

  function querySpatialIds(page, cx, cy, r) {
    const index = ensureSpatial(page);
    const ids = new Set();
    const x0 = Math.floor((cx - r) / SPATIAL_CELL);
    const x1 = Math.floor((cx + r) / SPATIAL_CELL);
    const y0 = Math.floor((cy - r) / SPATIAL_CELL);
    const y1 = Math.floor((cy + r) / SPATIAL_CELL);
    for (let gx = x0; gx <= x1; gx++) {
      for (let gy = y0; gy <= y1; gy++) {
        const bucket = index.get(gx + ":" + gy);
        if (!bucket) continue;
        for (const sid of bucket) ids.add(sid);
      }
    }
    return ids;
  }

  function decimateForCommit(points) {
    if (!points || points.length <= 2) return points;
    const min2 = MIN_POINT_DIST * MIN_POINT_DIST;
    const out = [points[0]];
    let last = points[0];
    const lastIdx = points.length - 1;
    for (let i = 1; i < lastIdx; i++) {
      const p = points[i];
      const dx = p[0] - last[0];
      const dy = p[1] - last[1];
      const curP = p[3] ?? 0.5;
      const lastP = last[3] ?? 0.5;
      const prevP = points[i - 1][3] ?? 0.5;
      const nextP = points[i + 1][3] ?? 0.5;
      const extremum =
        ((curP <= prevP && curP <= nextP) || (curP >= prevP && curP >= nextP)) &&
        (Math.abs(curP - prevP) >= MIN_PRESSURE_EXTREMA ||
          Math.abs(curP - nextP) >= MIN_PRESSURE_EXTREMA);
      if (dx * dx + dy * dy >= min2 || Math.abs(curP - lastP) > MIN_PRESSURE_DELTA || extremum) {
        out.push(p);
        last = p;
      }
    }
    out.push(points[lastIdx]);
    return out.length >= 2 ? out : points;
  }


  function decimatePoints(points) {
    if (!points || points.length <= 2) return points;
    const min2 = MIN_POINT_DIST * MIN_POINT_DIST;
    const out = [points[0]];
    let last = points[0];
    for (let i = 1; i < points.length - 1; i++) {
      const p = points[i];
      const dx = p[0] - last[0];
      const dy = p[1] - last[1];
      if (dx * dx + dy * dy >= min2) {
        out.push(p);
        last = p;
      }
    }
    out.push(points[points.length - 1]);
    return out.length >= 2 ? out : points;
  }

  function redraw(provisional) {
    const t0 = performance.now();
    const screenW = canvas.clientWidth;
    const screenH = canvas.clientHeight;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, screenW, screenH);
    const page =
      documentState && documentState.pages
        ? documentState.pages[pageId()]
        : null;
    pageBackground = (page && page.background) || pageBackground || "#fafaf7";
    ctx.fillStyle = pageBackground;
    ctx.fillRect(0, 0, screenW, screenH);

    const stable = viewStableKey();
    // Keep the grid visible while erasing — cached blit is cheap.
    if (gridDirty || gridViewKey !== stable) rebuildGridLayer(screenW, screenH);
    {
      const gdx = (view.x - gridBake.x) * dpr;
      const gdy = (view.y - gridBake.y) * dpr;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(gridLayer, gdx, gdy);
    }

    const bakeSkip = new Set();
    if (partialSession) {
      for (const sid of partialSession.originals.keys()) bakeSkip.add(sid);
    }
    if (currentStrokeId) bakeSkip.add(currentStrokeId);
    if (provisional && provisional.strokeId) bakeSkip.add(provisional.strokeId);
    const skipKey = [...bakeSkip].sort().join(",");
    const segs = cachedSegments(page, bakeSkip.size ? bakeSkip : null, skipKey);
    const wantKey = stable + "#" + skipKey + "#" + segmentsKey(segs);
    if (inkDirty || inkViewKey !== wantKey) {
      rebuildInkLayers(page, segs);
      inkViewKey = wantKey;
    }

    // Every object in z_order: images and text directly, stroke runs from
    // their cached layer (blitted with the pan offset since the bake).
    const idx = (view.x - inkBake.x) * dpr;
    const idy = (view.y - inkBake.y) * dpr;
    applyViewTransform();
    let inkRun = 0;
    for (const seg of segs) {
      if (seg.def) {
        const obj = page[seg.def.collection][seg.id];
        if (obj) seg.def.draw(ctx, obj, kindServices);
      } else if (inkRun < inkLayers.length) {
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.drawImage(inkLayers[inkRun].canvas, idx, idy);
        applyViewTransform();
        inkRun += 1;
      } else {
        for (const sid of seg.ids) {
          const stroke = page.strokes[sid];
          if (stroke) drawStrokePoints(stroke.points || [], strokeStyleOf(stroke));
        }
        inkRun += 1;
      }
    }

    applyViewTransform();
    if (partialSession) {
      for (const [sid, orig] of partialSession.originals) {
        const alive = partialSession.alive.get(sid);
        const runs = cachedPartialRuns(sid, orig, alive);
        const style = strokeStyleOf(orig);
        for (const run of runs) drawStrokePoints(run, style, { fast: true });
      }
    }
    if (openStroke) {
      captureBaseFrame();
      paintOpenStrokeLayer();
      compositeLiveFrame();
    } else {
      baseFrameValid = false;
    }

    updateZoomLabel();
    if (viewSuggestions) viewSuggestions.refresh();
    Perf.counters.redraws += 1;
    Perf.mark("redraw_ms", performance.now() - t0);
    if (!Perf.hud) {
      // Lightweight fps estimate from redraw cadence when HUD loop is off.
      Perf._fpsFrames = (Perf._fpsFrames || 0) + 1;
      const now = performance.now();
      if (!Perf._fpsLast) Perf._fpsLast = now;
      if (now - Perf._fpsLast >= 500) {
        Perf.fps = (Perf._fpsFrames * 1000) / (now - Perf._fpsLast);
        Perf._fpsFrames = 0;
        Perf._fpsLast = now;
      }
    }
  }

  function zoomAt(sx, sy, factor) {
    const before = screenToWorld(sx, sy);
    view.scale = clampScale(view.scale * factor);
    view.x = sx - before.x * view.scale;
    view.y = sy - before.y * view.scale;
    invalidateInk();
    invalidateGrid();
    scheduleRedraw();
  }

  function zoomByButton(factor) {
    zoomAt(canvas.clientWidth / 2, canvas.clientHeight / 2, factor);
  }

  function resetView() {
    view.x = 0;
    view.y = 0;
    view.scale = 1;
    invalidateInk();
    invalidateGrid();
    scheduleRedraw();
  }

  function wantsPan(ev) {
    if (isPanning) return true;
    if (panMode) return true;
    if (spaceHeld) return true;
    if (ev.buttons === 4 || ev.button === 1) return true;
    if (ev.pointerType === "touch") return !penGuard.draws(ev);
    return false;
  }

  function bboxOfPoints(pts, pad) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < pts.length; i++) {
      const x = pts[i][0];
      const y = pts[i][1];
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }
    if (!Number.isFinite(minX)) {
      return { minX: 0, minY: 0, maxX: 0, maxY: 0 };
    }
    return {
      minX: minX - pad,
      minY: minY - pad,
      maxX: maxX + pad,
      maxY: maxY + pad,
    };
  }

  function emptyPage(pageId) {
    return Kinds.ensureCollections({ page_id: pageId, z_order: [] });
  }

  /**
   * Kind services: what a kind module (kinds/<kind>.js) may ask of the board
   * when it draws, loads or mirrors an op. Tool UI (the text editor, the image
   * picker, the pen) stays in this file and is reached only through these.
   */
  const kindServices = {
    pushZ,
    insertZAbove,
    dropZ,
    setZOrder,
    removeObject,
    touchZ,
    pageObjectOf,
    ensureImageAsset: (assetId) => ensureImageAsset(assetId),
    /** A math render's loaded <img>, or null (textwrap.drawLineRuns, kinds/equation.js). */
    mathImage: (assetId) => mathImage(assetId),
    /** An object left the page: drop it from the selection and the editor. */
    objectErased(kindName, id) {
      if (selectedImageId === id) setSelectedImage(null);
      if (selectedTextId === id) setSelectedText(null);
      removeSelectionKey(Sel.refKey(kindName, id));
      if (editingTextId === id) {
        editingTextId = null;
        editingCell = null;
        if (textEditor) textEditor.hidden = true;
      }
    },
    /** A text's style changed: keep the editor and the text dock in step. */
    textStyleChanged(textId, text) {
      if (editingTextId === textId || selectedTextId === textId) {
        if (document.activeElement !== textSizeInput) {
          loadTextStyleFromObject(text);
        }
        applyTextStyleToEditor();
      }
    },
    get editingTextId() {
      return editingTextId;
    },
    /** The cell of table `editingTextId` in the editor, {rowId, colId}, or null (kinds/table.js). */
    get editingCell() {
      return editingKind === "table" ? editingCell : null;
    },
    get textFontsReady() {
      return textFontsReady;
    },
    /** The camera's zoom: a kind that keeps one screen size at any zoom (view suggestions). */
    get viewScale() {
      return view.scale;
    },
    /** The page being drawn, and the z_order's version: a question card counts its answers (kinds/question.js). */
    currentPage: () => getPage(),
    get zVersion() {
      return zVersion;
    },
  };

  viewSuggestions = createViewSuggestions({
    view,
    canvas,
    getPage: () => currentPage(),
    getPageId: () => pageId(),
    getTool: () => tool,
    clampScale: (s) => clampScale(s),
    sendOp: (op) => sendOp(op),
    invalidate() {
      invalidateInk();
      invalidateGrid();
    },
    scheduleRedraw: () => scheduleRedraw(),
    setStatus: (msg) => setStatus(msg),
  });

  /**
   * The local mirror of the Document's ops (schema v1: one z_order per page).
   * Page ops are handled here; every other op by its kind (Kinds.OP_HANDLERS).
   */
  function applyLocalOp(op, { paint = true } = {}) {
    if (!documentState) {
      documentState = hardenPages({ active_page_id: "p0", pages: { p0: emptyPage("p0") } });
    }
    if (PAGE_OPS.has(op.op)) {
      applyLocalPageOp(op);
      return;
    }
    const opPage = op.page_id || "p0";
    if (!documentState.pages[opPage]) {
      documentState.pages[opPage] = emptyPage(opPage);
    }
    const page = ensureZOrder(documentState.pages[opPage]);
    // An op on a page this device does not show changes only the copy: no
    // cache, selection or paint here (pages.js; showPage reloads on switch).
    if (opPage !== pageId()) {
      applyOffPage(page, op);
      return;
    }
    const handler = Kinds.OP_HANDLERS[op.op];
    // A connector end bound to an object this op erases is freed where it was
    // drawn, as the host does (kinds/connector.js). Only an op that erases
    // something bound pins anything (live ink and edits erase nothing).
    const pins = PEN_OPS.has(op.op) ? null : Kinds.pinErased(page, op);
    if (handler) {
      handler(page, op, kindServices);
    } else if (op.op === "clear_page") {
      // Locked objects, and what locked frames hold, stay (as the host). Only
      // what went leaves the selection; the editor closes only if its text went.
      const kept = Kinds.keptByClear(page);
      const erased = [];
      for (const id of page.z_order) {
        const kind = Kinds.kindOf(page, id);
        if (kind && !kept.has(id)) erased.push([kind.name, id]);
      }
      Kinds.clearPage(page, kindServices);
      touchZ();
      for (const [kindName, id] of erased) kindServices.objectErased(kindName, id);
    } else if (op.op === "set_background") {
      applyPageBackground(op.color);
    }
    if (pins) Kinds.releaseBindings(page, pins);
    if (paint) scheduleRedraw();
    bumpDoc(op.op, op.stroke_id);
  }

  /** Kind services for a page this device does not show: the page changes, the board does not. */
  const offPageServices = {
    ...kindServices,
    touchZ() {},
    objectErased() {},
    textStyleChanged() {},
    get editingTextId() {
      return null;
    },
    get editingCell() {
      return null;
    },
    get textFontsReady() {
      return textFontsReady;
    },
  };

  /** An op on a page this device does not show (another device drew there). */
  function applyOffPage(page, op) {
    const handler = Kinds.OP_HANDLERS[op.op];
    const pins = PEN_OPS.has(op.op) ? null : Kinds.pinErased(page, op);
    if (handler) handler(page, op, offPageServices);
    else if (op.op === "clear_page") Kinds.clearPage(page, offPageServices);
    else if (op.op === "set_background") page.background = normalizeHex(op.color) || "#fafaf7";
    if (pins) Kinds.releaseBindings(page, pins);
  }

  /**
   * add_page .. delete_page (pages.js applyPageOp). This device stays on its
   * page; a device on a page another device deleted moves to the page now in
   * its place.
   */
  function applyLocalPageOp(op) {
    const shown = pageId();
    if (takesPage(documentState, op, shown)) {
      // What is in progress on the page goes first: this device's own delete
      // sends it before the delete_page; another device's delete already took
      // the page off the host, so it is dropped here, never sent there.
      if (applyingRemote) dropPageWork();
      else finishPageWork();
    }
    const result = applyPageOp(documentState, op, emptyPage);
    if (result && result.deleted && result.deleted === shown) {
      showPage(pageAfterDelete(result.before, shown, pageOrder(documentState)), {
        why: `page "${pageLabelOf(result.deleted, result.before)}" was deleted`,
      });
      return;
    }
    renderPageStrip();
  }

  /** The stroke, erase or text edit in progress on this device's page, sent now. */
  function finishPageWork() {
    endStrokeIfAny();
    if (partialSession) commitPartialSession();
    if (editingTextId) commitTextEditor();
    flushSyncOps();
  }

  /**
   * The stroke, erase or text edit in progress on this device's page, dropped:
   * the page is gone on the host, so ending them there would only be refused
   * (and a refusal reloads the board).
   */
  function dropPageWork() {
    const gone = pageId();
    if (currentStrokeId) {
      if (flushTimer) clearInterval(flushTimer);
      flushTimer = null;
      currentStrokeId = null;
      openStroke = null;
      baseFrameValid = false;
      inkLockedToRule = false;
    }
    partialSession = null;
    if (editingTextId) closeTextEditorDom(editingKind);
    for (let i = pendingSyncOps.length - 1; i >= 0; i--) {
      if ((pendingSyncOps[i].page_id || "p0") === gone) pendingSyncOps.splice(i, 1);
    }
  }

  /** A page this device added that the host has not applied yet (rollback.js inFlight). */
  function pagePending(msg) {
    const later = inFlight(sentLog, msg);
    return (pid) => later.some(({ op }) => op.op === "add_page" && op.page_id === pid);
  }

  /** A rollback's `structure` (pages.js applyPageStructure); this device's page follows. */
  function applyRollbackStructure(headers, keep = () => false) {
    const before = applyPageStructure(documentState, headers, emptyPage, keep);
    // The page this device showed was taken away: the page now in its place.
    if (before && viewPageId && !documentState.pages[viewPageId]) {
      viewPageId = pageAfterDelete(before, viewPageId, pageOrder(documentState));
    }
    renderPageStrip();
  }

  /** Apply a `rollback` message to the board's copy (rollback.js). */
  function applyRollbackMessage(msg) {
    if (!documentState) return;
    const shown = pageId();
    // Pages it added, renamed, moved or took away come first (spec item 17); a
    // page this device just added and the host has not applied yet stays.
    if (Array.isArray(msg.structure)) {
      const keep = pagePending(msg);
      if (structureDrops(msg.structure, shown, keep)) dropPageWork();
      applyRollbackStructure(msg.structure, keep);
    }
    // A patch for a page this board no longer has (taken away since) is dropped;
    // one for a page it does not show changes only the copy (no selection, no paint).
    const here = (patch) => patch.page_id === pageId();
    const known = (msg.pages || []).filter((patch) => documentState.pages[patch.page_id]);
    // This device's ops still on their way land after the rollback: they apply
    // again on what it set (rollback.js inFlight).
    const off = applyRollback(
      Kinds,
      documentState,
      { ...msg, pages: known.filter((patch) => !here(patch)) },
      offPageServices,
      emptyPage,
      sentLog
    );
    const { backgrounds, touched } = applyRollback(
      Kinds,
      documentState,
      { ...msg, pages: known.filter(here) },
      kindServices,
      emptyPage,
      sentLog
    );
    touched.push(...off.touched);
    if (backgrounds[pageId()]) applyPageBackground(backgrounds[pageId()]);
    if (!documentState.pages[shown]) {
      showPage(pageId(), { why: "the page this device showed was taken away", force: true });
    }
    bumpDoc("rollback");
    scheduleRedraw();
    setStatus(
      `${msg.author || "someone"} ${msg.restore ? "restored the page to" : "undid"} r${msg.reverts}` +
        (touched.length ? ` · ${touched.length} changed` : "")
    );
  }

  // A refusal from the host reloads the board (resync.js): the sender never
  // gets its own ops back, so a refused op would leave this copy ahead.
  const resync = createResync({
    reload: reloadFromHost,
    applyLocal: (op) => applyLocalOp(op, { paint: false }),
    send(ops) {
      for (const op of ops) emitOps([op]);
      scheduleRedraw();
    },
    status: setStatus,
  });

  /** Drop the connection and start again from a snapshot of the host's Document. */
  function reloadFromHost() {
    const old = ws;
    ws = null;
    if (old) {
      old.onopen = null;
      old.onclose = null;
      old.onerror = null;
      old.onmessage = null;
      try {
        old.close();
      } catch (_) {
        // already closed
      }
    }
    if (pair && pair.ws) {
      connectWs();
      return;
    }
    fetch("/api/snapshot", { headers: authHeaders() })
      .then((res) => (res.ok ? res.json() : null))
      .then((msg) => {
        if (!msg) throw new Error("no snapshot");
        applySnapshotMessage(msg);
        saveAlert.clear();
        resync.snapshot();
        setStatus("reloaded from the host");
      })
      .catch(() => resync.failed());
  }

  function emitOps(ops) {
    if (!ops.length) return;
    if (saveAlert.on) saveAlert.lost(ops.length);
    if (resync.hold(ops)) return;
    resync.sent(ops.length);
    for (const op of ops) {
      if (PEN_OPS.has(op.op)) continue;
      sentLog.push({ op, seen: seenRev });
    }
    if (sentLog.length > SENT_LOG_LIMIT) sentLog.splice(0, sentLog.length - SENT_LOG_LIMIT);
    const t0 = performance.now();
    if (ws && ws.readyState === WebSocket.OPEN) {
      if (ops.length === 1) {
        ws.send(JSON.stringify({ type: "op", op: ops[0] }));
      } else {
        ws.send(JSON.stringify({ type: "ops", ops }));
      }
    } else {
      for (const op of ops) {
        fetch("/api/op", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(op),
        })
          .then(async (res) => {
            if (res.ok) return;
            let body = null;
            try {
              body = await res.json();
            } catch (_) {
              body = null;
            }
            // Our credentials are no longer good: the host restarted.
            if (res.status === 401 || res.status === 403) {
              saveAlert.raise();
              saveAlert.lost();
            }
            resync.refused(body || { message: `HTTP ${res.status}` });
          })
          .catch(() => {
            saveAlert.raise();
            saveAlert.lost();
          });
      }
    }
    Perf.counters.emits += 1;
    Perf.mark("emit_ms", performance.now() - t0);
  }

  // Undo history (ADR 0015). Every op this board sends is recorded with its
  // inverse before it applies. Pass `undo` when the local copy already moved
  // during a gesture, so the inverse has to come from the gesture's start.
  function sendOp(op, { paint = true, undo = null } = {}) {
    if (undo) undoHistory.recordInverse(undo);
    else undoHistory.record(op);
    applyLocalOp(op, { paint });
    emitOps([op]);
  }

  function sendOps(ops, { paint = true, undo = null } = {}) {
    if (undo) undoHistory.recordInverse(undo);
    for (const op of ops) {
      if (!undo) undoHistory.record(op);
      applyLocalOp(op, { paint: false });
    }
    if (paint) scheduleRedraw();
    emitOps(ops);
  }

  function queueSyncOp(op) {
    undoHistory.recordQueued(op);
    pendingSyncOps.push(op);
    applyLocalOp(op, { paint: false });
  }

  function flushSyncOps() {
    if (!pendingSyncOps.length) return;
    const batch = pendingSyncOps.splice(0, pendingSyncOps.length);
    emitOps(batch);
    undoHistory.flushQueued();
    scheduleRedraw();
  }

  /** Headers for a request to the host: the room token when we have one. */
  function authHeaders(extra) {
    const headers = Object.assign({}, extra || {});
    if (authToken) headers["X-ApeSketch-Token"] = authToken;
    return headers;
  }

  /** An image's URL. An <img> sends no header, so off this machine it carries the token. */
  function assetUrl(assetId) {
    const url = `/api/asset/${encodeURIComponent(assetId)}`;
    if (!authToken || (pair && pair.onHost)) return url;
    return `${url}?token=${encodeURIComponent(authToken)}`;
  }

  /** The QR's credentials: #room=..&token=..&ws=.. (a fragment never reaches a server). */
  function readPairFragment() {
    const hash = location.hash.replace(/^#/, "");
    if (!hash) return null;
    const params = new URLSearchParams(hash);
    const room = params.get("room");
    const token = params.get("token");
    if (!room || !token) return null;
    return { room, token, ws: params.get("ws") || "" };
  }

  function storedPair() {
    try {
      const raw = localStorage.getItem(PAIR_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : null;
      return parsed && parsed.room && parsed.token ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  /** A tablet's pair record, from the QR fragment or kept from an earlier visit. */
  function tabletPair(found) {
    const wsPort = found.ws ? Number(found.ws) : 0;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const query = `room=${encodeURIComponent(found.room)}&token=${encodeURIComponent(found.token)}`;
    return {
      room: found.room,
      token: found.token,
      ws: wsPort ? `${scheme}://${location.hostname}:${wsPort}/ws?${query}` : null,
      onHost: false,
    };
  }

  /** Undo ops for `ops`, built against `page` instead of the live page. */
  function inversesAgainst(ops, page) {
    const out = [];
    for (let i = ops.length - 1; i >= 0; i--) out.push(...History.invert(ops[i], page));
    return out;
  }

  /**
   * The live page with some objects swapped for their state at a gesture's
   * start: `before` maps a kind's collection ("images") to {id: fields}.
   */
  function pageWith(before = {}) {
    const page = currentPage() || {};
    const merge = (live, changed) => {
      if (!changed) return live || Object.create(null);
      const out = Kinds.safeMap(null);
      Object.assign(out, live || {});
      for (const [id, value] of Object.entries(changed)) out[id] = { ...(out[id] || {}), ...value };
      return out;
    };
    const out = { ...page };
    for (const kind of Kinds.KINDS) {
      out[kind.collection] = merge(page[kind.collection], before[kind.collection]);
    }
    return out;
  }

  function currentPage() {
    return (
      documentState &&
      documentState.pages &&
      documentState.pages[pageId()]
    ) || null;
  }

  const undoHistory = History.create({
    // Each op's own page (history.js), so undo stays right across page switches.
    page: (pid) => (documentState && documentState.pages && documentState.pages[pid || pageId()]) || null,
    doc: () => documentState,
    applyLocal: (op) => applyLocalOp(op, { paint: false }),
    emit: (ops) => emitOps(ops),
    repaint: () => scheduleRedraw(),
    onChange: syncUndoButtons,
  });

  function syncUndoButtons(state) {
    const undoBtn = document.getElementById("btn-undo");
    const redoBtn = document.getElementById("btn-redo");
    if (undoBtn) undoBtn.disabled = !state.canUndo;
    if (redoBtn) redoBtn.disabled = !state.canRedo;
  }

  function runHistory(which) {
    if (currentStrokeId || partialSession) return; // finish the stroke first
    if (editingTextId) commitTextEditor();
    const result = which === "redo" ? undoHistory.redo() : undoHistory.undo();
    if (!result) {
      setStatus(which === "redo" ? "nothing to redo" : "nothing to undo");
      return;
    }
    clearSelection();
    setSelectedImage(null);
    setSelectedText(null);
    // A step on another page changes that page; say where (pages.js).
    const elsewhere = (result.pages || []).filter((pid) => pid !== pageId() && documentState.pages[pid]);
    const where = elsewhere.length ? ` on "${pageLabel(documentState, elsewhere[0])}"` : "";
    setStatus(
      result.applied < result.total
        ? `${which}${where}: part of this step was changed elsewhere and was skipped`
        : `${which}${where}`
    );
    scheduleOverlay();
  }

  async function loadPair() {
    const fromQr = readPairFragment();
    if (fromQr) {
      try {
        localStorage.setItem(PAIR_STORAGE_KEY, JSON.stringify(fromQr));
      } catch (_) {}
      // Keep the token off the address bar (and out of a shared screenshot).
      history.replaceState(null, "", location.pathname + location.search);
      pair = tabletPair(fromQr);
    } else {
      // This machine: the host hands the room token to loopback peers only.
      const res = await fetch("/api/pair");
      if (res.ok) {
        pair = await res.json();
        pair.onHost = true;
      } else {
        const kept = storedPair();
        if (!kept) throw new Error("not paired: scan the QR code on the host computer again");
        pair = tabletPair(kept);
      }
    }
    authToken = pair.token || null;
    Perf.room = pair.room || null;
    setStatus(`room ${pair.room}`);
    return pair;
  }

  function connectWs() {
    if (!pair || !pair.ws) return;
    let wsUrl = pair.ws;
    if (location.hostname === "127.0.0.1" || location.hostname === "localhost") {
      const u = new URL(pair.ws);
      u.hostname = location.hostname;
      wsUrl = u.toString();
    }
    ws = new WebSocket(wsUrl);
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "hello", author, role: "capture" }));
      setStatus(`room ${pair.room} · live`);
    };
    ws.onclose = (ev) => {
      resync.failed();
      // Without the socket, ops go over HTTP: that still saves while the host
      // answers, so only a refused or silent host is "not saving".
      if (ev.code === 4401 || ev.code === 4403) saveAlert.raise();
      else fetch("/api/host", { cache: "no-store" }).catch(() => saveAlert.raise());
      if (ev.code === 4401) setStatus(`room ${pair.room} · not paired: scan the QR again`);
      else if (ev.code === 4403) setStatus(`room ${pair.room} · pairing is off`);
      else setStatus(`room ${pair.room} · disconnected`);
    };
    ws.onerror = () => setStatus(`room ${pair.room} · ws error`);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "snapshot") {
        const wasReloading = resync.reloading;
        applySnapshotMessage(msg);
        saveAlert.clear();
        resync.snapshot();
        if (wasReloading) setStatus(`room ${pair.room} · live · reloaded from the host (undo history cleared)`);
        return;
      }
      // The host refused an op or batch of ours: say why and reload (resync.js).
      if (msg.type === "error") {
        resync.refused(msg);
        return;
      }
      if (msg.type === "claims") {
        setClaims(msg.claims);
        return;
      }
      if (msg.type === "presence") {
        setPresence(msg.cursors);
        return;
      }
      // The host forgot its history (a person asked, here or on another board):
      // this device's undo steps hold the same erased objects, so they go too.
      if (msg.type === "history_purged") {
        undoHistory.clear();
        if (historyPanel) historyPanel.purged();
        agentPanel.heard({});
        setStatus(`room ${pair.room} · live · history forgotten (undo history cleared)`);
        return;
      }
      // A rollback that puts objects back (ADR 0016 A2): applied in place, like a
      // batch. No snapshot, so a stroke or edit in progress and this device's undo
      // history stay as they are (rollback.js).
      if (msg.type === "rollback") {
        heardRemote(msg, () => applyRollbackMessage(msg));
        agentPanel.heard(msg);
        return;
      }
      if (msg.type === "op" && msg.op) {
        heardRemote(msg, () => applyLocalOp(msg.op));
        return;
      }
      // A batch is one revision: every op of it through the same local path.
      if ((msg.type === "batch" || msg.type === "ops") && Array.isArray(msg.ops)) {
        heardRemote(msg, () => {
          for (const op of msg.ops) {
            applyLocalOp(op, { paint: false });
          }
        });
        scheduleRedraw();
        if (msg.type === "batch") agentPanel.heard(msg);
      }
    };
  }

  /** Apply what the host sent (a revision `msg.rev`), marked as remote. */
  function heardRemote(msg, apply) {
    applyingRemote = true;
    try {
      apply();
    } finally {
      applyingRemote = false;
    }
    if (typeof msg.rev === "number" && msg.rev > seenRev) seenRev = msg.rev;
  }

  function flushPoints() {
    if (!currentStrokeId || !openStroke) return;
    const start = openStroke.flushedCount;
    const end = openStroke.rawCount;
    if (end <= start) return;
    let points = packedRangeToList(openStroke.raw, start, end);
    if (USE_DECIMATE) points = decimateForCommit(points);
    openStroke.flushedCount = end;
    if (!points.length) return;
    sendOp({
      op: "append_points",
      stroke_id: currentStrokeId,
      page_id: pageId(),
      points,
    }, { paint: false });
  }

  function endStrokeIfAny() {
    if (!currentStrokeId) return;
    flushPoints();
    if (flushTimer) clearInterval(flushTimer);
    flushTimer = null;
    const sid = currentStrokeId;
    currentStrokeId = null;
    openStroke = null;
    baseFrameValid = false;
    sendOp({ op: "end_stroke", stroke_id: sid, page_id: pageId() });
    inkLockedToRule = false;
  }

  /** Erase the topmost object under (x, y) in the page's z_order, any kind. */
  function eraseWholeAt(x, y) {
    const page = documentState && documentState.pages[pageId()];
    if (!page) return false;
    const candidates = USE_SPATIAL
      ? querySpatialIds(page, x, y, eraserRadiusWorld)
      : null;
    const order = zOrderOf(page);
    const hidden = hiddenOn(page);
    for (let i = order.length - 1; i >= 0; i--) {
      const id = order[i];
      const kind = Kinds.kindOf(page, id);
      if (!kind || hidden.has(id)) continue;
      // A locked object, or a child of a locked frame, refuses an erase (spec
      // item 10): the eraser passes over it.
      if (!Kinds.erasable(page, id)) continue;
      if (kind.ink) {
        // Ink: only what the spatial index puts near the eraser, each once a drag.
        if (candidates && !candidates.has(id)) continue;
        if (erasedStrokeIds.has(id)) continue;
      }
      if (!kind.hit(page[kind.collection][id], x, y, eraserRadiusWorld)) continue;
      if (kind.ink) erasedStrokeIds.add(id);
      queueSyncOp(kind.eraseOp(id, pageId()));
      return true;
    }
    return false;
  }

  function adoptStrokeIntoSession(sid, stroke) {
    if (!partialSession || partialSession.originals.has(sid)) return false;
    if (!stroke || !stroke.points || stroke.points.length < 2) return false;
    const points = stroke.points.map(pointAsList);
    partialSession.originals.set(sid, {
      points,
      style: stroke.style || { color: "#111111", width: 2, kind: "pen" },
      author: stroke.author || "",
      layer: stroke.layer || "default",
      bbox: bboxOfPoints(points, eraserRadiusWorld),
    });
    partialSession.alive.set(sid, new Uint8Array(points.length).fill(1));
    invalidateInk();
    return true;
  }

  let hiddenCache = { page: null, version: -1, ids: new Set() };

  function hiddenStrokes(page) {
    if (hiddenCache.page !== page || hiddenCache.version !== zVersion) {
      hiddenCache = { page, version: zVersion, ids: hiddenOn(page) };
    }
    return hiddenCache.ids;
  }

  function adoptNearby(cx, cy) {
    if (!partialSession) return false;
    const page = documentState && documentState.pages[pageId()];
    if (!page) return false;
    const margin = eraserAdoptRadius();
    const candidates = USE_SPATIAL
      ? querySpatialIds(page, cx, cy, margin)
      : null;
    let added = false;
    for (const sid of strokeIdsOf(page)) {
      if (candidates && !candidates.has(sid)) continue;
      if (partialSession.originals.has(sid)) continue;
      const stroke = page.strokes[sid];
      // A locked stroke, or one a locked frame holds (a partial erase may remove it), is left alone.
      if (!stroke || stroke.locked || hiddenStrokes(page).has(sid) || Kinds.heldByLocked(page, sid)) continue;
      if (!bboxHitsCircle(strokeBBox(stroke, margin), cx, cy, margin)) continue;
      if (adoptStrokeIntoSession(sid, stroke)) added = true;
    }
    return added;
  }

  function beginPartialSession(cx, cy) {
    Perf.counters.stamps = 0;
    partialSession = {
      originals: new Map(),
      alive: new Map(),
      runs: new Map(),
      touched: new Set(),
      lastX: NaN,
      lastY: NaN,
    };
    adoptNearby(cx, cy);
  }

  function stampPartial(cx, cy) {
    if (!partialSession) return false;
    const t0 = performance.now();
    const r = eraserRadiusWorld;
    const r2 = r * r;
    let changed = false;
    for (const [sid, orig] of partialSession.originals) {
      if (!bboxHitsCircle(orig.bbox, cx, cy, r)) continue;
      const flags = partialSession.alive.get(sid);
      const pts = orig.points;
      let strokeChanged = false;
      for (let i = 0; i < pts.length; i++) {
        if (!flags[i]) continue;
        const x = pts[i][0];
        const y = pts[i][1];
        if (dist2(cx, cy, x, y) <= r2) {
          flags[i] = 0;
          strokeChanged = true;
          continue;
        }
        if (i > 0) {
          const px = pts[i - 1][0];
          const py = pts[i - 1][1];
          if (distPointSeg2(cx, cy, px, py, x, y) <= r2) {
            flags[i] = 0;
            if (flags[i - 1]) flags[i - 1] = 0;
            strokeChanged = true;
          }
        }
      }
      if (strokeChanged) {
        changed = true;
        partialSession.touched.add(sid);
        partialSession.runs.delete(sid);
      }
    }
    Perf.counters.stamps += 1;
    Perf.mark("stamp_ms", performance.now() - t0);
    return changed;
  }

  function maybeStampPartial(x, y, force) {
    if (!partialSession) return;
    if (adoptNearby(x, y)) {
      // new strokes entered the live set; ink cache rebuilds on next redraw
    }
    const lastX = partialSession.lastX;
    const lastY = partialSession.lastY;
    let changed = false;

    if (!force && Number.isFinite(lastX)) {
      const travel = Math.hypot(x - lastX, y - lastY);
      if (travel < eraserStep()) {
        scheduleOverlay();
        return;
      }
      const steps = Math.min(ERASER_MAX_SEG_STAMPS, Math.max(1, Math.ceil(travel / eraserStep())));
      for (let i = 1; i <= steps; i++) {
        const t = i / steps;
        if (stampPartial(lastX + (x - lastX) * t, lastY + (y - lastY) * t)) changed = true;
      }
    } else if (stampPartial(x, y)) {
      changed = true;
    }

    partialSession.lastX = x;
    partialSession.lastY = y;
    if (changed) scheduleRedraw();
    else scheduleOverlay();
  }

  function commitPartialSession() {
    if (!partialSession) return;
    const t0 = performance.now();
    const { originals, alive, touched } = partialSession;
    const stamps = Perf.counters.stamps;
    partialSession = null;
    const outOps = [];

    for (const sid of touched) {
      const orig = originals.get(sid);
      if (!orig) continue;
      const flags = alive.get(sid);
      let runs = runsFromAlive(orig.points, flags);
      if (USE_DECIMATE) {
        runs = runs.map((run) => decimatePoints(run));
      }

      if (runs.length === 0) {
        outOps.push({ op: "erase_stroke", stroke_id: sid, page_id: pageId() });
        continue;
      }

      outOps.push({
        op: "replace_stroke_points",
        stroke_id: sid,
        page_id: pageId(),
        points: runs[0],
      });

      // Each piece goes directly above the previous one, the first above the
      // original, so the pieces stay in place under images and text that were
      // above the stroke (an add_stroke without "above" lands on top).
      let below = sid;
      const pieces = [];
      // The pieces still answer the stroke's question (spec item 14).
      const answerPage = getPage();
      const answerOf = answerPage && answerPage.strokes && answerPage.strokes[sid]
        ? answerPage.strokes[sid].answer_of : null;
      for (let r = 1; r < runs.length; r++) {
        const newId = `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
        outOps.push({
          op: "add_stroke",
          stroke_id: newId,
          page_id: pageId(),
          author: orig.author || author,
          layer: orig.layer || "default",
          // Every style field (colour, width, dash, heads, closed, fill: item 9).
          style: { ...orig.style },
          points: runs[r],
          above: below,
          ...(answerOf ? { answer_of: answerOf } : {}),
        });
        below = newId;
        pieces.push(newId);
      }
      // The pieces stay in the stroke's group and frame (spec item 10).
      const livePage = getPage();
      const live = livePage && livePage.strokes ? livePage.strokes[sid] : null;
      if (pieces.length && live && live.group_id != null) {
        outOps.push({ op: "group", group_id: live.group_id, ids: pieces, page_id: pageId() });
      }
      const holder = pieces.length && livePage ? Kinds.containerOf(livePage, sid) : null;
      // A locked frame refuses set_frame: the pieces then stay outside it.
      if (holder && !Kinds.objectOf(livePage, holder).locked) outOps.push({ op: "set_frame", frame_id: holder, add: pieces, remove: [], page_id: pageId() });
    }

    const before = Object.create(null); // keyed by wire ids (kinds/index.js safeMap)
    for (const sid of touched) {
      const orig = originals.get(sid);
      if (orig) before[sid] = { ...orig, stroke_id: sid };
    }
    sendOps(outOps, { paint: true, undo: inversesAgainst(outOps, pageWith({ strokes: before })) });
    const commitMs = performance.now() - t0;
    Perf.counters.commits += 1;
    Perf.mark("commit_ms", commitMs);
    Perf.lastGesture = {
      stamps,
      commit_ms: commitMs,
      ops: outOps.length,
      scene: Perf.scene(),
    };
    Perf.counters.stamps = 0;
  }

  const fingerChoice = createFingerChoice({
    onPen: (changed) => {
      syncFingerButton();
      if (changed) setStatus("pen found: fingers now move the page");
    },
  });

  function syncFingerButton() {
    const btn = document.getElementById("btn-finger-draws");
    if (!btn) return;
    btn.classList.toggle("active", fingerChoice.draws);
    btn.setAttribute("aria-pressed", String(fingerChoice.draws));
  }

  const penGuard = createPenGuard({
    down: onDown,
    move: onMove,
    up: onUp,
    drop(ids) {
      for (const id of ids) pointers.delete(id);
      pinch = null;
      isPanning = false;
      panLast = null;
      updateCursor();
    },
    discard() {
      if (!currentStrokeId) return;
      endStrokeIfAny();
      undoHistory.undo();
    },
    getView: () => ({ x: view.x, y: view.y, scale: view.scale }),
    setView(was) {
      if (was.x === view.x && was.y === view.y && was.scale === view.scale) return;
      Object.assign(view, was);
      invalidateInk();
      invalidateGrid();
      scheduleRedraw();
    },
    fingerDraws: () => fingerChoice.draws && !panMode && !spaceHeld,
    penSeen: () => fingerChoice.penSeen(),
  });

  function onDown(ev) {
    pointers.set(ev.pointerId, pointerScreen(ev));

    if (isStylusEraser(ev)) {
      eraserTipActive = true;
      toolBeforeEraserTip = tool === "pen" ? tool : toolBeforeEraserTip;
      setTool("erase-stroke");
    }

    if (pointers.size === 2) {
      endStrokeIfAny();
      if (partialSession) commitPartialSession();
      const pts = [...pointers.values()];
      const dx = pts[1].sx - pts[0].sx;
      const dy = pts[1].sy - pts[0].sy;
      pinch = {
        dist: Math.hypot(dx, dy) || 1,
        scale: view.scale,
        midX: (pts[0].sx + pts[1].sx) / 2,
        midY: (pts[0].sy + pts[1].sy) / 2,
        viewX: view.x,
        viewY: view.y,
      };
      isPanning = false;
      return;
    }

    if (wantsPan(ev)) {
      endStrokeIfAny();
      if (partialSession) commitPartialSession();
      isPanning = true;
      panLast = pointerScreen(ev);
      updateCursor();
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      ev.preventDefault();
      return;
    }

    if (ev.pointerType === "touch" && !penGuard.draws(ev)) return;

    if (typeof canvas.focus === "function") {
      try {
        canvas.focus({ preventScroll: true });
      } catch (_) {
        canvas.focus();
      }
    }

    const raw = pointerWorldRaw(ev);
    const p = constrainInkPoint(raw);
    eraserCursor =
      tool === "erase-stroke" || tool === "erase-partial" ? { x: p.x, y: p.y } : null;

    if (rule) {
      if (hitRuleLock(raw.x, raw.y)) {
        toggleRuleLock();
        ev.preventDefault();
        return;
      }
      if (hitRuleClose(raw.x, raw.y)) {
        hideRule();
        ev.preventDefault();
        return;
      }
      if (tool === "rule" && !rule.locked) {
        const hit = hitRuleTarget(raw.x, raw.y);
        if (hit && hit.mode !== "close") {
          try {
            canvas.setPointerCapture(ev.pointerId);
          } catch (_) {}
          ruleGesture = {
            mode: hit.mode,
            startX: raw.x,
            startY: raw.y,
            orig: cloneRuleState(rule),
            pointerId: ev.pointerId,
          };
          setStatus("adjust ruler");
          ev.preventDefault();
          return;
        }
      }
    }

    if (tool === "rule") {
      ev.preventDefault();
      return;
    }

    // Text tool: drag to size a new box, or click existing to edit.
    if (tool === "text") {
      if (editingTextId) {
        // A click away from the box being typed in finishes it; it does not
        // start another box there too (Phase 2 acceptance).
        commitTextEditor();
        ev.preventDefault();
        return;
      }
      const hitText = hitTopTextAt(p.x, p.y);
      if (hitText) {
        setSelectedText(hitText);
        pendingTextEdit = { textId: hitText, selectAll: false };
        ev.preventDefault();
        return;
      }
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      textCreateDrag = {
        startX: p.x,
        startY: p.y,
        curX: p.x,
        curY: p.y,
        pointerId: ev.pointerId,
      };
      scheduleOverlay();
      setStatus("drag to size text box");
      ev.preventDefault();
      return;
    }

    // Connector tool: drag from an object (or empty paper) to another (or empty paper).
    if (tool === "connector") {
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      connectorTool.begin(raw, ev.pointerId);
      ev.preventDefault();
      return;
    }

    // Dimension and set-scale tools (spec item 18): two points, then the offset; a line, then its length.
    if (tool === "dimension" || tool === "scale") {
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      dimensionTool.begin(raw, ev.pointerId, tool);
      ev.preventDefault();
      return;
    }

    // Table tool: drag to set the new table's width (a click makes a default one).
    if (tool === "table") {
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      tableTool.begin(p, ev.pointerId);
      ev.preventDefault();
      return;
    }

    // Equation tool: a click opens the equation editor there (on an equation: edits it).
    if (tool === "equation") {
      const hit = pickTopObjectAt(p.x, p.y);
      const ref = hit ? Sel.parseRef(hit) : null;
      if (ref && ref.kind === "equation") editEquation(ref.id);
      else placeEquationAt(p.x, p.y);
      ev.preventDefault();
      return;
    }

    // Shape tool: drag to size a new shape (a click makes a default one).
    if (tool === "shape") {
      try {
        canvas.setPointerCapture(ev.pointerId);
      } catch (_) {}
      shapeCreateDrag = {
        startX: p.x,
        startY: p.y,
        curX: p.x,
        curY: p.y,
        pointerId: ev.pointerId,
      };
      scheduleOverlay();
      setStatus("drag to size shape");
      ev.preventDefault();
      return;
    }

    try {
      canvas.setPointerCapture(ev.pointerId);
    } catch (_) {}

    if (tool === "erase-stroke") {
      erasedStrokeIds.clear();
      if (eraseWholeAt(p.x, p.y)) scheduleRedraw();
      else scheduleOverlay();
      ev.preventDefault();
      return;
    }
    if (tool === "erase-partial") {
      beginPartialSession(p.x, p.y);
      maybeStampPartial(p.x, p.y, true);
      ev.preventDefault();
      return;
    }

    if (tool === "select") {
      const additive = ev.shiftKey;
      // A double tap on a shape edits its text (the press before it is only remembered).
      const now = performance.now();
      const prev = lastSelectPress;
      lastSelectPress = { t: now, x: p.x, y: p.y };
      if (
        prev &&
        now - prev.t < DOUBLE_TAP_MS &&
        Math.hypot(p.x - prev.x, p.y - prev.y) < 10 / view.scale
      ) {
        const top = pickTopObjectAt(p.x, p.y);
        const topRef = top ? Sel.parseRef(top) : null;
        if (topRef && topRef.kind === "equation") {
          lastSelectPress = null;
          if (selectDrag) selectDrag = null;
          setSelection([top]);
          editEquation(topRef.id);
          ev.preventDefault();
          return;
        }
        if (topRef && topRef.kind === "table") {
          // A double tap on a table edits the cell under it.
          const cell = tableCellAt(getObject("table", topRef.id), p.x, p.y);
          if (cell) {
            lastSelectPress = null;
            if (selectDrag) selectDrag = null;
            setSelection([top]);
            pendingTextEdit = { textId: topRef.id, selectAll: true, kind: "table", cell };
            ev.preventDefault();
            return;
          }
        }
        const hit = pickShapeToEditAt(p.x, p.y);
        const ref = hit ? Sel.parseRef(hit) : null;
        if (ref) {
          lastSelectPress = null;
          if (selectDrag) selectDrag = null;
          setSelection([hit]);
          pendingTextEdit = { textId: ref.id, selectAll: true, kind: ref.kind };
          ev.preventDefault();
          return;
        }
      }
      // A selected table: drag a column border to resize the column (a press in a
      // cell is remembered: released without a drag, it edits the cell).
      if (!additive && ev.button === 0 && tableTool.down(p, ev.pointerId)) {
        ev.preventDefault();
        return;
      }
      // The end handles of a selected connector: drag one to bind it or free it.
      const soleConnector = soleSelectedConnectorId();
      if (soleConnector && connectorTool.beginEnd(raw, ev.pointerId, soleConnector)) {
        try {
          canvas.setPointerCapture(ev.pointerId);
        } catch (_) {}
        ev.preventDefault();
        return;
      }
      // The point and text handles of a selected dimension: bind / free a point, or set the offset.
      const soleDimension = soleSelectedDimensionId();
      if (soleDimension && dimensionTool.beginEdit(raw, ev.pointerId, soleDimension)) {
        try {
          canvas.setPointerCapture(ev.pointerId);
        } catch (_) {}
        ev.preventDefault();
        return;
      }
      if (tryBeginSelectionTransform(p)) {
        ev.preventDefault();
        return;
      }
      if (pickMode === "tap") {
        const hit = pickTopObjectAt(p.x, p.y);
        if (hit) {
          if (additive) toggleSelectionKey(hit);
          else setSelection([hit]);
          setStatus("selected");
        } else if (!additive) {
          clearSelection();
        }
        ev.preventDefault();
        return;
      }
      selectDrag = {
        mode: pickMode,
        startX: p.x,
        startY: p.y,
        curX: p.x,
        curY: p.y,
        points: [{ x: p.x, y: p.y }],
        additive,
        pointerId: ev.pointerId,
      };
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (tool === "pen") {
      const selectedImg = selectedImageId ? getImage(selectedImageId) : null;
      const selectedTxt = selectedTextId ? getText(selectedTextId) : null;

      if (selectedTxt) {
        if (hitImageLockIcon(selectedTxt, p.x, p.y)) {
          toggleTextLock(selectedTextId);
          ev.preventDefault();
          return;
        }
        if (!selectedTxt.locked) {
          const handle = hitImageHandle(selectedTxt, p.x, p.y);
          if (handle) {
            textGesture = {
              mode: "resize",
              textId: selectedTextId,
              handle,
              keepAspect: false,
              startX: p.x,
              startY: p.y,
              orig: {
                x: selectedTxt.x,
                y: selectedTxt.y,
                width: selectedTxt.width,
                height: selectedTxt.height,
              },
            };
            ev.preventDefault();
            return;
          }
          if (pointInImage(selectedTxt, p.x, p.y)) {
            if (ev.detail >= 2) {
              try {
                canvas.releasePointerCapture(ev.pointerId);
              } catch (_) {}
              pendingTextEdit = { textId: selectedTextId, selectAll: false };
              ev.preventDefault();
              return;
            }
            textGesture = {
              mode: "move",
              textId: selectedTextId,
              startX: p.x,
              startY: p.y,
              orig: {
                x: selectedTxt.x,
                y: selectedTxt.y,
                width: selectedTxt.width,
                height: selectedTxt.height,
              },
            };
            ev.preventDefault();
            return;
          }
        } else if (pointInImage(selectedTxt, p.x, p.y)) {
          ev.preventDefault();
          return;
        }
      }

      if (selectedImg) {
        if (hitImageLockIcon(selectedImg, p.x, p.y)) {
          toggleImageLock(selectedImageId);
          ev.preventDefault();
          return;
        }
        if (!selectedImg.locked) {
          const handle = hitImageHandle(selectedImg, p.x, p.y);
          if (handle) {
            imageGesture = {
              mode: "resize",
              imageId: selectedImageId,
              handle,
              keepAspect: IMAGE_CORNER_HANDLES.has(handle),
              startX: p.x,
              startY: p.y,
              orig: {
                x: selectedImg.x,
                y: selectedImg.y,
                width: selectedImg.width,
                height: selectedImg.height,
              },
            };
            ev.preventDefault();
            return;
          }
          if (pointInImage(selectedImg, p.x, p.y)) {
            imageGesture = {
              mode: "move",
              imageId: selectedImageId,
              startX: p.x,
              startY: p.y,
              orig: {
                x: selectedImg.x,
                y: selectedImg.y,
                width: selectedImg.width,
                height: selectedImg.height,
              },
            };
            ev.preventDefault();
            return;
          }
        } else if (pointInImage(selectedImg, p.x, p.y)) {
          ev.preventDefault();
          return;
        }
      }

      const hitTextId = hitTopTextAt(p.x, p.y);
      if (hitTextId) {
        const screen = pointerScreen(ev);
        clearImagePress();
        textPress = {
          textId: hitTextId,
          startX: p.x,
          startY: p.y,
          sx: screen.sx,
          sy: screen.sy,
          pointerId: ev.pointerId,
          t: p.t,
          pressure: p.pressure,
          armed: false,
        };
        textPress.timer = setTimeout(() => {
          if (!textPress || textPress.pointerId !== ev.pointerId) return;
          textPress.armed = true;
          setSelectedText(textPress.textId);
          setStatus("text selected");
          scheduleOverlay();
        }, LONG_PRESS_MS);
        ev.preventDefault();
        return;
      }

      const hitId = hitTopImageAt(p.x, p.y);
      if (hitId) {
        const screen = pointerScreen(ev);
        clearImagePress();
        imagePress = {
          imageId: hitId,
          startX: p.x,
          startY: p.y,
          sx: screen.sx,
          sy: screen.sy,
          pointerId: ev.pointerId,
          t: p.t,
          pressure: p.pressure,
          armed: false,
        };
        imagePress.timer = setTimeout(() => {
          if (!imagePress || imagePress.pointerId !== ev.pointerId) return;
          imagePress.armed = true;
          setSelectedImage(imagePress.imageId);
          setStatus("image selected");
          scheduleOverlay();
        }, LONG_PRESS_MS);
        ev.preventDefault();
        return;
      }
      clearSelection();
    }

    beginStrokeAt(p);
    ev.preventDefault();
  }

  function onMove(ev) {
    if (pointers.has(ev.pointerId)) {
      pointers.set(ev.pointerId, pointerScreen(ev));
    }

    if (pointers.size === 2 && pinch) {
      const pts = [...pointers.values()];
      const dx = pts[1].sx - pts[0].sx;
      const dy = pts[1].sy - pts[0].sy;
      const dist = Math.hypot(dx, dy) || 1;
      const midX = (pts[0].sx + pts[1].sx) / 2;
      const midY = (pts[0].sy + pts[1].sy) / 2;
      const nextScale = clampScale(pinch.scale * (dist / pinch.dist));
      const world = {
        x: (pinch.midX - pinch.viewX) / pinch.scale,
        y: (pinch.midY - pinch.viewY) / pinch.scale,
      };
      view.scale = nextScale;
      view.x = midX - world.x * view.scale;
      view.y = midY - world.y * view.scale;
      view.x += midX - pinch.midX;
      view.y += midY - pinch.midY;
      pinch.midX = midX;
      pinch.midY = midY;
      pinch.viewX = view.x;
      pinch.viewY = view.y;
      pinch.scale = view.scale;
      pinch.dist = dist;
      invalidateInk();
      invalidateGrid();
      scheduleRedraw();
      ev.preventDefault();
      return;
    }

    if (isPanning && panLast) {
      const now = pointerScreen(ev);
      view.x += now.sx - panLast.sx;
      view.y += now.sy - panLast.sy;
      panLast = now;
      // Pan only: blit cached layers with offset — no full rebuild mid-drag.
      scheduleRedraw();
      ev.preventDefault();
      return;
    }
    // The finger left over from a pinch uses no tool.
    if (ev.pointerType === "touch" && !penGuard.draws(ev)) return;

    const raw = pointerWorldRaw(ev);
    const p = constrainInkPoint(raw);

    if (connectorTool && connectorTool.move(raw, ev.pointerId, tool === "connector")) {
      ev.preventDefault();
      return;
    }
    if (dimensionTool && dimensionTool.move(raw, ev.pointerId, tool)) {
      ev.preventDefault();
      return;
    }

    if (tableTool) {
      if (tableTool.move(p, ev.pointerId)) {
        ev.preventDefault();
        return;
      }
      if (ev.buttons === 0) tableTool.hover(p);
    }

    if (ruleGesture && ruleGesture.pointerId === ev.pointerId) {
      applyRuleGesture(raw);
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (imagePress && imagePress.pointerId === ev.pointerId) {
      const screen = pointerScreen(ev);
      const moved = Math.hypot(screen.sx - imagePress.sx, screen.sy - imagePress.sy);
      if (moved > LONG_PRESS_MOVE_PX) {
        const start = {
          x: imagePress.startX,
          y: imagePress.startY,
          t: imagePress.t,
          pressure: imagePress.pressure,
        };
        clearImagePress();
        beginStrokeAt(start);
        // Continue with current point as first move sample below.
      } else {
        ev.preventDefault();
        return;
      }
    }

    if (textPress && textPress.pointerId === ev.pointerId) {
      const screen = pointerScreen(ev);
      const moved = Math.hypot(screen.sx - textPress.sx, screen.sy - textPress.sy);
      if (moved > LONG_PRESS_MOVE_PX) {
        const start = {
          x: textPress.startX,
          y: textPress.startY,
          t: textPress.t,
          pressure: textPress.pressure,
        };
        clearTextPress();
        beginStrokeAt(start);
      } else {
        ev.preventDefault();
        return;
      }
    }

    if (textCreateDrag && textCreateDrag.pointerId === ev.pointerId) {
      textCreateDrag.curX = p.x;
      textCreateDrag.curY = p.y;
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (shapeCreateDrag && shapeCreateDrag.pointerId === ev.pointerId) {
      shapeCreateDrag.curX = p.x;
      shapeCreateDrag.curY = p.y;
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (selectDrag && selectDrag.pointerId === ev.pointerId) {
      selectDrag.curX = p.x;
      selectDrag.curY = p.y;
      if (selectDrag.mode === "lasso") {
        selectDrag.points.push({ x: p.x, y: p.y });
      }
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (selectionMoveGesture) {
      selectionMoveGesture.dx = p.x - selectionMoveGesture.startX;
      selectionMoveGesture.dy = p.y - selectionMoveGesture.startY;
      applySelectionSnapshots(
        selectionMoveGesture.orig,
        selectionMoveGesture.dx,
        selectionMoveGesture.dy
      );
      scheduleRedraw();
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (selectionResizeGesture) {
      applySelectionResizeLocal(selectionResizeGesture, p);
      scheduleRedraw();
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (textGesture) {
      const dx = p.x - textGesture.startX;
      const dy = p.y - textGesture.startY;
      const orig = textGesture.orig;
      let box;
      if (textGesture.mode === "resize") {
        // Box is a window: geometry only — never scale font with the frame.
        box = resizeFromHandle(orig, textGesture.handle, dx, dy, false);
      } else {
        box = {
          x: orig.x + dx,
          y: orig.y + dy,
          width: orig.width,
          height: orig.height,
        };
      }
      applyTextBoxLocal(textGesture.textId, box);
      scheduleRedraw();
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (imageGesture) {
      const dx = p.x - imageGesture.startX;
      const dy = p.y - imageGesture.startY;
      const orig = imageGesture.orig;
      let box;
      if (imageGesture.mode === "resize") {
        box = resizeFromHandle(
          orig,
          imageGesture.handle,
          dx,
          dy,
          !!imageGesture.keepAspect
        );
      } else {
        box = {
          x: orig.x + dx,
          y: orig.y + dy,
          width: orig.width,
          height: orig.height,
        };
      }
      applyImageBoxLocal(imageGesture.imageId, box);
      scheduleRedraw();
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (tool === "pen" && ev.buttons === 0) {
      updateImageHoverCursor(p.x, p.y);
    }

    if (tool === "erase-stroke" || tool === "erase-partial") {
      eraserCursor = { x: p.x, y: p.y };
      if (ev.buttons > 0) {
        if (tool === "erase-stroke") {
          if (eraseWholeAt(p.x, p.y)) scheduleRedraw();
          else scheduleOverlay();
        } else {
          maybeStampPartial(p.x, p.y, false);
        }
      } else {
        scheduleOverlay();
      }
      ev.preventDefault();
      return;
    }

    if (!currentStrokeId) return;
    const samples = collectCoalescedSamples(ev);
    Perf.counters.coalesced_frames += 1;
    Perf.counters.coalesced_samples += samples.length;
    if (!samples.length) {
      ev.preventDefault();
      return;
    }
    for (let i = 0; i < samples.length; i++) appendOpenStrokeSample(samples[i]);
    scheduleLivePaint();
    ev.preventDefault();
  }

  function onUp(ev) {
    pointers.delete(ev.pointerId);
    if (pointers.size < 2) pinch = null;

    if (connectorTool && connectorTool.up(ev.pointerId)) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      ev.preventDefault();
      return;
    }
    if (dimensionTool && dimensionTool.up(ev.pointerId)) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      syncDimensionDock();
      ev.preventDefault();
      return;
    }

    if (tableTool && tableTool.up(ev.pointerId)) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      ev.preventDefault();
      return;
    }
    // A press in a cell of the selected table, released without a drag: edit that cell.
    const tableTap = tableTool && !pendingTextEdit ? tableTool.tapped(ev.pointerId) : null;

    if (textCreateDrag && textCreateDrag.pointerId === ev.pointerId) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      const textId = finishTextCreateDrag();
      if (textId) {
        pendingTextEdit = { textId, selectAll: true };
        requestAnimationFrame(() => {
          openTextEditor(textId, true);
          pendingTextEdit = null;
        });
      }
      ev.preventDefault();
      return;
    }

    if (shapeCreateDrag && shapeCreateDrag.pointerId === ev.pointerId) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      finishShapeCreateDrag();
      ev.preventDefault();
      return;
    }

    if (selectDrag && selectDrag.pointerId === ev.pointerId) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      finishSelectDrag();
      ev.preventDefault();
      return;
    }

    if (selectionMoveGesture) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      const stayed = selectionMoveGesture.dx === 0 && selectionMoveGesture.dy === 0;
      commitSelectionMove(selectionMoveGesture);
      selectionMoveGesture = null;
      scheduleOverlay();
      if (tableTap && stayed) {
        requestAnimationFrame(() => {
          openTextEditor(tableTap.tableId, true, "table", tableTap);
        });
      }
      ev.preventDefault();
      return;
    }

    if (selectionResizeGesture) {
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      commitSelectionResize(selectionResizeGesture);
      selectionResizeGesture = null;
      scheduleOverlay();
      ev.preventDefault();
      return;
    }

    if (pendingTextEdit) {
      const pending = pendingTextEdit;
      pendingTextEdit = null;
      try {
        canvas.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      requestAnimationFrame(() => {
        openTextEditor(pending.textId, pending.selectAll, pending.kind || "text", pending.cell || null);
      });
      ev.preventDefault();
      return;
    }

    if (imageGesture) {
      const imageId = imageGesture.imageId;
      const orig = imageGesture.orig;
      imageGesture = null;
      commitImageTransform(imageId, orig);
      scheduleOverlay();
      updateCursor();
      ev.preventDefault();
      return;
    }

    if (textGesture) {
      const textId = textGesture.textId;
      const orig = textGesture.orig;
      textGesture = null;
      commitTextTransform(textId, orig);
      scheduleOverlay();
      updateCursor();
      ev.preventDefault();
      return;
    }

    if (ruleGesture && ruleGesture.pointerId === ev.pointerId) {
      ruleGesture = null;
      scheduleOverlay();
      updateCursor();
      ev.preventDefault();
      return;
    }

    if (imagePress && imagePress.pointerId === ev.pointerId) {
      const wasArmed = imagePress.armed;
      clearImagePress();
      if (wasArmed) setStatus("image selected");
      ev.preventDefault();
      return;
    }

    if (textPress && textPress.pointerId === ev.pointerId) {
      const wasArmed = textPress.armed;
      clearTextPress();
      if (wasArmed) setStatus("text selected");
      ev.preventDefault();
      return;
    }

    if (eraserTipActive && !isStylusEraser(ev) && (ev.buttons & 32) === 0) {
      eraserTipActive = false;
      setTool(toolBeforeEraserTip || "pen");
    }

    if (isPanning && pointers.size === 0) {
      isPanning = false;
      panLast = null;
      updateCursor();
      invalidateInk();
      invalidateGrid();
      scheduleRedraw();
      ev.preventDefault();
      return;
    }

    if (tool === "erase-partial" && partialSession) {
      commitPartialSession();
      eraserCursor = null;
      scheduleRedraw();
      ev.preventDefault();
      return;
    }

    if (tool === "erase-stroke") {
      flushSyncOps();
      erasedStrokeIds.clear();
      eraserCursor = null;
      scheduleOverlay();
      scheduleRedraw();
      ev.preventDefault();
      return;
    }

    if (!currentStrokeId) return;
    endStrokeIfAny();
    ev.preventDefault();
  }

  canvas.addEventListener(
    "wheel",
    (ev) => {
      ev.preventDefault();
      const { sx, sy } = pointerScreen(ev);
      zoomAt(sx, sy, ev.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP);
    },
    { passive: false }
  );

  window.addEventListener("keydown", (ev) => {
    if (isTypingTarget(ev.target) || isTypingTarget(document.activeElement)) {
      if (ev.key === "Escape" && editingTextId) {
        commitTextEditor();
        ev.preventDefault();
      }
      return;
    }
    const key = shortcutKey(ev);
    if (ev.code === "Space" && !ev.repeat) {
      spaceHeld = true;
      updateCursor();
      ev.preventDefault();
    }
    if (ev.key === "Escape") {
      if (editingTextId) {
        commitTextEditor();
        ev.preventDefault();
        return;
      }
      if (textCreateDrag) {
        textCreateDrag = null;
        scheduleOverlay();
        setStatus("text create cancelled");
        ev.preventDefault();
        return;
      }
      if (shapeCreateDrag) {
        shapeCreateDrag = null;
        scheduleOverlay();
        setStatus("shape cancelled");
        ev.preventDefault();
        return;
      }
      if (connectorTool && connectorTool.cancel()) {
        setStatus("connector cancelled");
        ev.preventDefault();
        return;
      }
      if (dimensionTool && dimensionTool.cancel()) {
        setStatus(tool === "scale" ? "scale cancelled" : "dimension cancelled");
        syncDimensionDock();
        ev.preventDefault();
        return;
      }
      if (tableTool && tableTool.cancel()) {
        setStatus("table cancelled");
        ev.preventDefault();
        return;
      }
      if (selectDrag) {
        selectDrag = null;
        scheduleOverlay();
        ev.preventDefault();
        return;
      }
      if (selectionMoveGesture) {
        applySelectionSnapshots(selectionMoveGesture.orig, 0, 0);
        selectionMoveGesture = null;
        scheduleRedraw();
      }
      if (selectionResizeGesture) {
        const g = selectionResizeGesture;
        applySelectionBoxLocal(g.key, g.orig);
        selectionResizeGesture = null;
        scheduleRedraw();
      }
      if (imageGesture) imageGesture = null;
      if (textGesture) textGesture = null;
      if (ruleGesture) ruleGesture = null;
      if (rule) {
        hideRule();
        ev.preventDefault();
        return;
      }
      if (selectedIds.size > 0 || selectedImageId || selectedTextId) {
        clearSelection();
        ev.preventDefault();
      }
    }
    if (
      (ev.key === "Delete" || ev.key === "Backspace") &&
      !ev.ctrlKey &&
      !ev.metaKey
    ) {
      if (selectedIds.size > 0) {
        deleteSelection();
        ev.preventDefault();
        return;
      }
      if (selectedTextId) {
        const textId = selectedTextId;
        if (getText(textId) && getText(textId).locked) {
          setStatus("text locked");
          ev.preventDefault();
          return;
        }
        sendOp({ op: "erase_text", text_id: textId, page_id: pageId() });
        setSelectedText(null);
        ev.preventDefault();
        return;
      }
      if (selectedImageId) {
        const imageId = selectedImageId;
        if (getImage(imageId) && getImage(imageId).locked) {
          setStatus("image locked");
          ev.preventDefault();
          return;
        }
        sendOp({ op: "erase_image", image_id: imageId, page_id: pageId() });
        setSelectedImage(null);
        ev.preventDefault();
      }
    }
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.code === "KeyG") {
      if (ev.shiftKey) ungroupSelection();
      else groupSelection();
      ev.preventDefault();
      return;
    }
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && (ev.code === "BracketRight" || ev.code === "BracketLeft")) {
      const up = ev.code === "BracketRight";
      reorderSelection(ev.shiftKey ? (up ? "front" : "back") : up ? "forward" : "backward");
      ev.preventDefault();
      return;
    }
    if (key === "e") {
      setTool(tool === "erase-stroke" ? "erase-partial" : "erase-stroke");
      ev.preventDefault();
    }
    if (key === "b") {
      setTool("pen");
      ev.preventDefault();
    }
    if (key === "v") {
      setTool("select");
      ev.preventDefault();
    }
    if (key === "r") {
      if (tool === "select") setPickMode("rect");
      else toggleRule();
      ev.preventDefault();
    }
    if (key === "l" && tool === "select") {
      setPickMode("lasso");
      ev.preventDefault();
    }
    if (key === "t") {
      setTool("text");
      ev.preventDefault();
    }
    if (key === "s") {
      setTool("shape");
      ev.preventDefault();
    }
    if (key === "c") {
      setTool("connector");
      ev.preventDefault();
    }
    if (key === "d") {
      setTool("dimension");
      ev.preventDefault();
    }
    if (key === "k") {
      setTool("scale");
      ev.preventDefault();
    }
    if (key === "m") {
      setTool("equation");
      ev.preventDefault();
    }
    if (key === "p") {
      Perf.setHud(!Perf.hud);
      ev.preventDefault();
    }
    if ((ev.key === "+" || ev.key === "=") && (ev.ctrlKey || ev.metaKey)) {
      zoomByButton(ZOOM_STEP);
      ev.preventDefault();
    }
    if (ev.key === "-" && (ev.ctrlKey || ev.metaKey)) {
      zoomByButton(1 / ZOOM_STEP);
      ev.preventDefault();
    }
    if (ev.key === "o" && (ev.ctrlKey || ev.metaKey)) {
      openDocumentFilePicker();
      ev.preventDefault();
    }
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && (ev.code === "KeyZ" || ev.code === "KeyY")) {
      const redo = ev.code === "KeyY" || ev.shiftKey;
      runHistory(redo ? "redo" : "undo");
      ev.preventDefault();
    }
    if (ev.key === "0" && (ev.ctrlKey || ev.metaKey)) {
      resetView();
      ev.preventDefault();
    }
  });

  window.addEventListener("keyup", (ev) => {
    if (
      textEditor &&
      (document.activeElement === textEditor ||
        (ev.target && (ev.target.tagName === "TEXTAREA" || ev.target.tagName === "INPUT")))
    ) {
      return;
    }
    if (ev.code === "Space") {
      spaceHeld = false;
      updateCursor();
    }
  });

  document.getElementById("btn-clear").onclick = () => {
    if (partialSession) partialSession = null;
    flushSyncOps();
    sendOp({ op: "clear_page", page_id: pageId() });
  };

  document.getElementById("btn-undo").onclick = () => runHistory("undo");
  document.getElementById("btn-redo").onclick = () => runHistory("redo");
  syncUndoButtons({ canUndo: false, canRedo: false });

  document.getElementById("btn-pair").onclick = async () => {
    // Open the LAN for tablets (ADR 0016 §6); the pair page shows the QR.
    try {
      const res = await fetch("/api/pair/start", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: "{}",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        setStatus((body && (body.message || body.error)) || `pairing failed (${res.status})`);
      }
    } catch (err) {
      setStatus(String(err.message || err));
    }
    location.href = "/pair";
  };

  // The history panel (historypanel.js): lazy, nothing runs until it is opened.
  const dockHistory = document.getElementById("dock-history");
  const btnHistory = document.getElementById("btn-history");
  historyPanel =
    dockHistory && btnHistory
      ? createHistoryPanel({
          root: dockHistory,
          me: author,
          getPageId: () => pageId(),
          pageLabel: (pid) => `"${pageLabelOf(pid, documentState ? pageOrder(documentState) : [])}"`,
          request: async (method, path, body) => {
            const res = await fetch(path, {
              method,
              headers: authHeaders(body ? { "Content-Type": "application/json" } : {}),
              body: body ? JSON.stringify(body) : undefined,
            });
            return { status: res.status, body: await res.json().catch(() => null) };
          },
          boundsOf: (id) => {
            const page = getPage();
            const kind = page ? Kinds.kindOf(page, id) : null;
            const obj = kind ? Kinds.objectsOf(page, kind)[id] : null;
            return obj ? kind.bounds(obj) : null;
          },
          onHighlight: (boxes) => {
            historyBoxes = boxes;
            scheduleOverlay();
          },
          onOpenChange: (open) => btnHistory.classList.toggle("active", open),
        })
      : null;
  if (historyPanel) {
    btnHistory.onclick = () => historyPanel.toggle();
  }

  document.getElementById("btn-image").onclick = () => {
    if (fileImageInput) fileImageInput.click();
  };
  if (fileImageInput) {
    fileImageInput.onchange = () => {
      importImageFiles(fileImageInput.files);
      fileImageInput.value = "";
    };
  }
  if (fileOpenInput) {
    fileOpenInput.onchange = () => {
      const file = fileOpenInput.files && fileOpenInput.files[0];
      fileOpenInput.value = "";
      if (!file) return;
      openDocumentFile(file).catch((err) => setStatus(String(err.message || err)));
    };
  }

  document.getElementById("btn-export").onclick = () => toggleExportDock();
  const btnSessions = document.getElementById("btn-sessions");
  if (btnSessions) btnSessions.onclick = () => toggleSessionsDock();

  // ---- Agents panel (spec item 15): the recent agent batches, each with Undo.
  const dockAgents = document.getElementById("dock-agents");
  const btnAgents = document.getElementById("btn-agents");
  const agentPanel = createAgentPanel({
    list: document.getElementById("agent-list") || document.createElement("div"),
    note: document.getElementById("agent-note"),
    async fetchRevisions() {
      // The journal has no times: read the tail of it (the current revision first).
      const head = await fetch("/api/changes?since=2147483647", { headers: authHeaders() });
      if (!head.ok) throw new Error("no history");
      const current = (await head.json()).revision;
      const since = Math.max(0, current - JOURNAL_WINDOW);
      const res = await fetch(`/api/changes?since=${since}`, { headers: authHeaders() });
      if (!res.ok) throw new Error("no history");
      return (await res.json()).revisions || [];
    },
    async revert(rev) {
      const res = await fetch("/api/revert", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ rev, author }),
      });
      let body = {};
      try {
        body = await res.json();
      } catch (_) {
        // not JSON: refusalText falls back on the status
      }
      return { status: res.status, body };
    },
    labelOf: (id) => objectLabel(Kinds, getPage(), id),
    selectIds(ids) {
      const page = getPage();
      const keys = [];
      for (const id of ids) {
        const kind = page ? Kinds.kindOf(page, id) : null;
        if (kind) keys.push(Sel.refKey(kind.name, id));
      }
      if (keys.length) setSelection(keys);
      return keys.length;
    },
    status: setStatus,
  });

  function setAgentsDockOpen(open) {
    if (!dockAgents) return;
    dockAgents.classList.toggle("open", !!open);
    if (open) dockAgents.removeAttribute("hidden");
    else dockAgents.setAttribute("hidden", "");
    if (btnAgents) btnAgents.classList.toggle("active", !!open);
    agentPanel.setOpen(!!open);
  }
  if (btnAgents) {
    btnAgents.onclick = () => setAgentsDockOpen(dockAgents.hasAttribute("hidden"));
  }
  const btnSessionSave = document.getElementById("btn-session-save");
  const btnSessionNew = document.getElementById("btn-session-new");
  const btnSessionOpen = document.getElementById("btn-session-open");
  if (btnSessionSave) {
    btnSessionSave.onclick = () => {
      saveSessionNow().catch((err) => setStatus(String(err.message || err)));
    };
  }
  if (btnSessionNew) {
    btnSessionNew.onclick = () => {
      newSession().catch((err) => setStatus(String(err.message || err)));
    };
  }
  if (btnSessionOpen) {
    btnSessionOpen.onclick = () => openDocumentFilePicker();
  }
  if (sessionTitleInput) {
    sessionTitleInput.addEventListener("change", () => {
      renameActiveSession().catch((err) => setStatus(String(err.message || err)));
    });
    sessionTitleInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        sessionTitleInput.blur();
        ev.preventDefault();
      }
      ev.stopPropagation();
    });
  }
  document.getElementById("btn-export-png").onclick = () => exportViewportPng();
  document.getElementById("btn-export-svg").onclick = () => {
    exportFromApi(`/api/export/svg?fit=content&page=${encodeURIComponent(pageId())}`, `apesketch-${Date.now()}.svg`)
      .then(() => setStatus("exported SVG"))
      .catch((err) => setStatus(String(err.message || err)));
  };
  // PDF: the page shown, or every page in order, one PDF page each (spec item 17).
  // fit=content: the default is the page rectangle, which the board never draws,
  // so anything outside it would be cut without a word.
  for (const [id, query, what] of [
    ["btn-export-pdf", () => `page=${encodeURIComponent(pageId())}`, "PDF"],
    ["btn-export-pdf-all", () => "pages=all", "PDF of every page"],
  ]) {
    const btn = document.getElementById(id);
    if (!btn) continue;
    btn.onclick = () => {
      exportFromApi(`/api/export/pdf?fit=content&${query()}`, `apesketch-${Date.now()}.pdf`)
        .then(() => setStatus(`exported ${what}`))
        .catch((err) => setStatus(String(err.message || err)));
    };
  }
  document.getElementById("btn-export-json").onclick = () => {
    exportFromApi("/api/export/json", `apesketch-${Date.now()}.ape`)
      .then(() => setStatus("exported JSON"))
      .catch((err) => setStatus(String(err.message || err)));
  };
  if (btnRecord) btnRecord.onclick = () => toggleRecording();

  if (textEditor) {
    textEditor.addEventListener("input", growLabelEditor);
    textEditor.addEventListener("pointerdown", (ev) => {
      ev.stopPropagation();
    });
    textEditor.addEventListener("mousedown", (ev) => {
      ev.stopPropagation();
    });
    textEditor.addEventListener("blur", () => {
      if (ignoreTextEditorBlur) return;
      setTimeout(() => {
        if (ignoreTextEditorBlur) return;
        if (document.activeElement === textEditor || textEditor.contains(document.activeElement)) {
          return;
        }
        // Don't commit if focus moved to text dock controls.
        const active = document.activeElement;
        if (active && dockText && dockText.contains(active)) {
          ignoreTextEditorBlur = true;
          textEditor.focus({ preventScroll: true });
          ignoreTextEditorBlur = false;
          return;
        }
        commitTextEditor();
      }, 0);
    });
    textEditor.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        commitTextEditor();
        ev.preventDefault();
      }
      if (editingKind === "table" && !ev.isComposing) {
        // In a cell: Tab / Shift+Tab to the next / previous cell, Enter to the one
        // below (Shift+Enter is a new line in the cell).
        const dir =
          ev.key === "Tab" ? (ev.shiftKey ? "prev" : "next") : ev.key === "Enter" && !ev.shiftKey ? "down" : null;
        if (dir) {
          ev.preventDefault();
          ev.stopPropagation();
          moveTableEdit(dir);
          return;
        }
      }
      if (ev.key === "Tab") {
        ev.preventDefault();
        document.execCommand(ev.shiftKey ? "outdent" : "indent");
      }
      if ((ev.ctrlKey || ev.metaKey) && (ev.key === "b" || ev.key === "B")) {
        document.execCommand("bold");
        ev.preventDefault();
      }
      if ((ev.ctrlKey || ev.metaKey) && (ev.key === "i" || ev.key === "I")) {
        document.execCommand("italic");
        ev.preventDefault();
      }
      ev.stopPropagation();
    });
    textEditor.addEventListener("keyup", (ev) => ev.stopPropagation());
    textEditor.addEventListener("keypress", (ev) => ev.stopPropagation());
  }

  window.addEventListener("paste", (ev) => {
    if (isTypingInTextEditor()) return;
    const clip = ev.clipboardData;
    if (!clip) return;
    const images = [];
    if (clip.items) {
      for (const item of clip.items) {
        if (!item || !item.type || !item.type.startsWith("image/")) continue;
        const file = item.getAsFile();
        if (!file) continue;
        // Clipboard File objects often have an empty .type on Windows.
        images.push({
          blob: file,
          mime: item.type || file.type || "image/png",
        });
      }
    }
    if (!images.length && clip.files && clip.files.length) {
      for (const file of clip.files) {
        if (file && (!file.type || file.type.startsWith("image/"))) {
          images.push({ blob: file, mime: file.type || "image/png" });
        }
      }
    }
    if (!images.length) return;
    ev.preventDefault();
    importImageBlobs(images);
  });

  window.addEventListener("dragover", (ev) => {
    if (ev.dataTransfer && [...ev.dataTransfer.types].includes("Files")) {
      ev.preventDefault();
    }
  });
  window.addEventListener("drop", (ev) => {
    if (!ev.dataTransfer || !ev.dataTransfer.files || !ev.dataTransfer.files.length) return;
    const files = [...ev.dataTransfer.files].filter(
      (f) => f && (!f.type || f.type.startsWith("image/"))
    );
    if (!files.length) return;
    ev.preventDefault();
    importImageBlobs(files.map((f) => ({ blob: f, mime: f.type || "" })));
  });

  btnPerf.onclick = () => Perf.setHud(!Perf.hud);
  btnPerfExport.onclick = () => {
    const blob = new Blob(
      [
        JSON.stringify(
          {
            exported_at: new Date().toISOString(),
            live: Perf.snapshot(),
            history: Perf.history,
            server_summary: Perf.serverSummary,
          },
          null,
          2
        ),
      ],
      { type: "application/json" }
    );
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `apesketch-perf-${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  document.getElementById("btn-zoom-in").onclick = () => zoomByButton(ZOOM_STEP);
  document.getElementById("btn-zoom-out").onclick = () => zoomByButton(1 / ZOOM_STEP);
  document.getElementById("btn-zoom-reset").onclick = () => resetView();

  btnPen.onclick = () => setTool("pen");
  btnPen.ondblclick = (ev) => {
    ev.preventDefault();
    setTool("pen");
    toggleStyleDock();
  };
  if (btnSelect) {
    btnSelect.onclick = () => setTool("select");
    btnSelect.ondblclick = (ev) => {
      ev.preventDefault();
      setTool("select");
      toggleStyleDock();
    };
  }
  if (btnPickTap) btnPickTap.onclick = () => setPickMode("tap");
  if (btnPickRect) btnPickRect.onclick = () => setPickMode("rect");
  if (btnPickLasso) btnPickLasso.onclick = () => setPickMode("lasso");
  for (const [btnId, action] of Object.entries(ARRANGE_BUTTONS)) {
    const btn = document.getElementById(btnId);
    if (btn) btn.onclick = () => action();
  }
  if (btnText) {
    btnText.onclick = () => setTool("text");
    btnText.ondblclick = (ev) => {
      ev.preventDefault();
      setTool("text");
      toggleTextDock();
    };
  }
  if (btnShape) btnShape.onclick = () => setTool("shape");
  if (btnConnector) btnConnector.onclick = () => setTool("connector");
  if (btnDimension) btnDimension.onclick = () => setTool("dimension");
  if (btnScale) btnScale.onclick = () => setTool("scale");
  if (btnTable) btnTable.onclick = () => setTool("table");
  if (btnEquation) btnEquation.onclick = () => setTool("equation");
  if (textSizeInput) {
    textSizeInput.oninput = () => {
      const next = Math.max(12, Math.min(96, Number(textSizeInput.value) || DEFAULT_TEXT_FONT));
      // Preview only while dragging — no network ops / DOM rewrites per tick.
      textFontSize = next;
      if (textSizeLabel) textSizeLabel.textContent = String(Math.round(next));
      if (editingTextId && textEditor && !textEditor.hidden && !editorHasSelection()) {
        textEditor.style.fontSize = `${Math.max(12, next * view.scale)}px`;
      }
    };
    textSizeInput.onchange = () => {
      const next = Math.max(12, Math.min(96, Number(textSizeInput.value) || DEFAULT_TEXT_FONT));
      commitTextFontSize(next);
    };
  }
  if (btnTextBold) {
    btnTextBold.onclick = () => {
      if (editingTextId) {
        document.execCommand("bold");
        textEditor && textEditor.focus();
        return;
      }
      const id = styledTextTargetId();
      const text = id ? getText(id) : null;
      pushTextStyle({ bold: text ? !text.bold : !textBold });
      syncTextStyleControls();
    };
  }
  if (btnTextItalic) {
    btnTextItalic.onclick = () => {
      if (editingTextId) {
        document.execCommand("italic");
        textEditor && textEditor.focus();
        return;
      }
      const id = styledTextTargetId();
      const text = id ? getText(id) : null;
      pushTextStyle({ italic: text ? !text.italic : !textItalic });
      syncTextStyleControls();
    };
  }
  if (btnTextBullet) {
    btnTextBullet.onclick = () => {
      if (!editingTextId) setStatus("edit text to use lists");
      else {
        document.execCommand("insertUnorderedList");
        textEditor.focus();
      }
    };
  }
  if (btnTextNumber) {
    btnTextNumber.onclick = () => {
      if (!editingTextId) setStatus("edit text to use lists");
      else {
        document.execCommand("insertOrderedList");
        textEditor.focus();
      }
    };
  }
  if (btnTextIndent) {
    btnTextIndent.onclick = () => {
      if (!editingTextId) return;
      document.execCommand("indent");
      textEditor.focus();
    };
  }
  if (btnTextOutdent) {
    btnTextOutdent.onclick = () => {
      if (!editingTextId) return;
      document.execCommand("outdent");
      textEditor.focus();
    };
  }
  btnEraseStroke.onclick = () => setTool("erase-stroke");
  btnEraseStroke.ondblclick = (ev) => {
    ev.preventDefault();
    setTool("erase-stroke");
    toggleEraserDock();
  };
  btnErasePartial.onclick = () => setTool("erase-partial");
  btnErasePartial.ondblclick = (ev) => {
    ev.preventDefault();
    setTool("erase-partial");
    toggleEraserDock();
  };

  if (btnRule) {
    btnRule.onclick = () => toggleRule();
    btnRule.ondblclick = (ev) => {
      ev.preventDefault();
      setTool("rule");
      ensureRule();
      toggleRuleDock();
    };
  }
  for (const btn of document.querySelectorAll("[data-rule-kind]")) {
    btn.onclick = () => setRuleKind(btn.getAttribute("data-rule-kind") || "ruler");
  }
  const btnRuleSnap = document.getElementById("btn-rule-snap");
  if (btnRuleSnap) {
    btnRuleSnap.onclick = () => {
      ensureRule();
      setRuleSnapEnabled(!rule.snapEnabled);
    };
  }
  const btnRuleHide = document.getElementById("btn-rule-hide");
  if (btnRuleHide) {
    btnRuleHide.onclick = () => hideRule();
  }

  for (const btn of document.querySelectorAll(".pen-kind")) {
    btn.onclick = () => setInkKind(btn.getAttribute("data-kind") || "pen");
  }
  for (const btn of document.querySelectorAll(".tip-shape")) {
    btn.onclick = () => setInkTip(btn.getAttribute("data-tip") || "round");
  }
  for (const btn of document.querySelectorAll(".dash-btn")) {
    btn.onclick = () => setLineStyle({ dash: btn.getAttribute("data-dash") || "solid" });
  }
  for (const btn of document.querySelectorAll(".head-btn")) {
    btn.onclick = () => {
      const head = btn.getAttribute("data-head") || "none";
      setLineStyle(btn.getAttribute("data-end") === "start" ? { head_start: head } : { head_end: head });
    };
  }
  const btnClosed = document.getElementById("btn-closed");
  if (btnClosed) btnClosed.onclick = () => setLineStyle({ closed: !inkClosed });
  for (const btn of document.querySelectorAll(".fill-swatch")) {
    btn.onclick = () => {
      const fill = btn.getAttribute("data-fill") || "none";
      // Picking a fill closes the shape too, or it would not show.
      setLineStyle(fill !== "none" && !inkClosed ? { fill, closed: true } : { fill });
    };
  }
  for (const btn of document.querySelectorAll("#color-swatches .swatch")) {
    btn.onclick = () => setInkColor(btn.getAttribute("data-color") || "#000000");
  }
  for (const btn of document.querySelectorAll(".bg-swatch")) {
    btn.onclick = () => setBackground(btn.getAttribute("data-bg") || "#fafaf7");
  }
  if (inkWidthInput) {
    inkWidthInput.oninput = () => setInkWidth(inkWidthInput.value);
  }
  if (eraserSizeInput) {
    eraserSizeInput.oninput = () => setEraserRadius(eraserSizeInput.value);
  }

  btnPan.onclick = () => {
    panMode = !panMode;
    btnPan.classList.toggle("active", panMode);
    updateCursor();
  };

  window.addEventListener("resize", resize);
  canvas.addEventListener("pointerdown", penGuard.down);
  canvas.addEventListener("pointermove", penGuard.move);
  canvas.addEventListener("pointerup", penGuard.up);
  canvas.addEventListener("pointercancel", penGuard.up);
  const btnFinger = document.getElementById("btn-finger-draws");
  if (btnFinger) {
    document.getElementById("finger-row").hidden = !navigator.maxTouchPoints;
    btnFinger.onclick = () => {
      fingerChoice.set(!fingerChoice.draws);
      syncFingerButton();
      setStatus(fingerChoice.draws ? "one finger draws, two move the page" : "fingers move the page");
    };
    syncFingerButton();
  }
  canvas.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    // A right click on a table: the row / column menu for the cell under it.
    if (!tableTool || tool !== "select" || isPanning) return;
    const p = pointerWorldRaw(ev);
    const top = pickTopObjectAt(p.x, p.y);
    const ref = top ? Sel.parseRef(top) : null;
    if (!ref || ref.kind !== "table") return;
    if (editingTextId) commitTextEditor();
    setSelection([top]);
    tableTool.openMenu(ref.id, p, ev.clientX, ev.clientY);
  });

  resize();
  updateZoomLabel();
  setTool("pen");
  setStyleDockOpen(false);
  setEraserDockOpen(false);
  setExportDockOpen(false);
  syncRecordButton();
  syncInkKindButtons();
  syncTipButtons();
  syncColorButtons();
  syncLineStyleButtons();
  syncBgButtons();
  syncSizeControls();
  syncTextStyleControls();
  applyChromeTheme(pageBackground);
  Perf.start();
  loadPair()
    .then(connectWs)
    .then(() => refreshSessions().catch(() => {}))
    .catch((err) => {
      saveAlert.raise();
      setStatus(String(err));
    });

  window.__apeSketchBench = {
    getTier: () => OPT_TIER,

    collectCoalescedSamples,
    decimateForCommit,
    synthesizeDisplayPoints,
    widthAtSample,
    runDecimateCheck() {
      const nearDup = [
        [0, 0, 0, 0.2],
        [0.2, 0, 1, 0.2],
        [0.4, 0, 2, 0.21],
        [12, 0, 3, 0.21],
      ];
      const thinned = decimateForCommit(nearDup);
      const pressureJump = [
        [0, 0, 0, 0.2],
        [0.2, 0, 1, 0.9],
        [12, 0, 2, 0.9],
      ];
      const kept = decimateForCommit(pressureJump);
      const peak = [
        [0, 0, 0, 0.3],
        [0.4, 0, 1, 0.95],
        [0.8, 0, 2, 0.3],
        [12, 0, 3, 0.3],
      ];
      const peaked = decimateForCommit(peak);
      return {
        nearDupKept: thinned.length,
        pressureJumpKept: kept.some((p) => Math.abs(p[3] - 0.9) < 1e-6 && p[0] === 0.2),
        peakKept: peaked.some((p) => Math.abs(p[3] - 0.95) < 1e-6),
      };
    },
    /** Build a PointerEvent-like object with coalesced intermediates (for benches). */
    makeCoalescedEvent(points) {
      const list = points || [];
      const last = list[list.length - 1] || { clientX: 0, clientY: 0, timeStamp: 0, pressure: 0.5 };
      return {
        clientX: last.clientX,
        clientY: last.clientY,
        timeStamp: last.timeStamp || 0,
        pressure: last.pressure > 0 ? last.pressure : 0.5,
        getCoalescedEvents: () => list,
      };
    },
    simulateCoalescedMove(samples) {
      const list = samples || [];
      for (let i = 0; i < list.length; i++) appendOpenStrokeSample(list[i]);
      Perf.counters.coalesced_frames += 1;
      Perf.counters.coalesced_samples += list.length;
      const t0 = performance.now();
      if (openStroke && baseFrameValid) {
        paintOpenStrokeLayer();
        compositeLiveFrame();
      } else {
        redraw();
      }
      return performance.now() - t0;
    },
    async runDrawBench({
      sceneStrokes = 80,
      pointsPer = 24,
      strokes = 12,
      pointsPerStroke = 180,
      coalescedPerMove = 6,
    } = {}) {
      sendOp({ op: "clear_page", page_id: pageId() }, { paint: false });
      const seedOps = [];
      for (let s = 0; s < sceneStrokes; s++) {
        const sid = `bench-draw-bg-${s}`;
        const pts = [];
        const baseX = (s % 10) * 110;
        const baseY = Math.floor(s / 10) * 80;
        for (let i = 0; i < pointsPer; i++) {
          pts.push([baseX + i * 4, baseY + Math.sin(i / 3) * 18, i * 8, 0.5]);
        }
        seedOps.push({
          op: "add_stroke",
          stroke_id: sid,
          page_id: pageId(),
          author: "bench",
          style: { color: "#111111", width: 2.5, kind: "pen", tip: "round" },
          points: pts,
        });
      }
      sendOps(seedOps, { paint: true });
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));

      const avg = (arr) => (arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0);
      const p95 = (arr) => {
        if (!arr.length) return 0;
        const sorted = arr.slice().sort((a, b) => a - b);
        return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))];
      };

      Perf.counters.coalesced_frames = 0;
      Perf.counters.coalesced_samples = 0;
      const liveSamples = [];
      const glassSamples = [];
      let rawTotal = 0;
      let committedTotal = 0;

      function worldPoint(s, i) {
        return {
          x: 80 + i * 1.35 + (s % 7) * 6,
          y: 140 + Math.sin(i / 6) * 36 + (s % 5) * 10,
          t: performance.now() + i * 2,
          pressure: 0.22 + 0.7 * Math.abs(Math.sin(i / 9)),
          sx: 0,
          sy: 0,
        };
      }

      for (let s = 0; s < strokes; s++) {
        const tGlass0 = performance.now();
        beginStrokeAt(worldPoint(s, 0));
        redraw();
        glassSamples.push(performance.now() - tGlass0);

        let i = 1;
        while (i < pointsPerStroke) {
          const batch = [];
          const n = Math.min(coalescedPerMove, pointsPerStroke - i);
          for (let k = 0; k < n; k++, i++) batch.push(worldPoint(s, i));
          liveSamples.push(this.simulateCoalescedMove(batch));
        }
        rawTotal += openStroke ? openStroke.rawCount : 0;
        const sid = currentStrokeId;
        endStrokeIfAny();
        const page = documentState && documentState.pages && documentState.pages[pageId()];
        const stroke = page && page.strokes && page.strokes[sid];
        committedTotal += stroke && stroke.points ? stroke.points.length : 0;
      }

      const coalesceFrames = Perf.counters.coalesced_frames;
      const coalesceSamples = Perf.counters.coalesced_samples;
      const result = {
        tier: OPT_TIER,
        decimate: USE_DECIMATE,
        scene: Perf.scene(),
        strokes,
        pointsPerStroke,
        coalescedPerMove,
        live_stroke_avg_ms: avg(liveSamples),
        live_stroke_p95_ms: p95(liveSamples),
        input_to_glass_avg_ms: avg(glassSamples),
        input_to_glass_p95_ms: p95(glassSamples),
        coalesced_per_frame: coalesceFrames ? coalesceSamples / coalesceFrames : 0,
        points_raw: rawTotal,
        points_committed: committedTotal,
        commit_ratio: rawTotal ? committedTotal / rawTotal : 0,
        decimate_check: this.runDecimateCheck(),
      };
      await fetch("/api/perf", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          t: new Date().toISOString(),
          source: "bench-draw",
          opt_tier: OPT_TIER,
          fps: 0,
          scene: result.scene,
          timings: {
            live_stroke_ms: {
              n: liveSamples.length,
              avg: result.live_stroke_avg_ms,
              p95: result.live_stroke_p95_ms,
              last: liveSamples.at(-1) || 0,
            },
            redraw_ms: {
              n: glassSamples.length,
              avg: result.input_to_glass_avg_ms,
              p95: result.input_to_glass_p95_ms,
              last: glassSamples.at(-1) || 0,
            },
          },
          last_gesture: { kind: "draw-bench", strokes, points_raw: rawTotal, points_committed: committedTotal },
        }),
      }).catch(() => {});
      return result;
    },
    setTier(tier) {
      OPT_TIER = tier === "medium" ? "medium" : "high";
      USE_SPATIAL = OPT_TIER === "medium";
      USE_DECIMATE = OPT_TIER === "medium";
      return { OPT_TIER, USE_SPATIAL, USE_DECIMATE };
    },
    snapshot: () => Perf.snapshot(),
    async runEraseBench({ strokes = 80, pointsPer = 24, stamps = 120 } = {}) {
      sendOp({ op: "clear_page", page_id: pageId() }, { paint: false });
      const seedOps = [];
      for (let s = 0; s < strokes; s++) {
        const sid = `bench-${s}`;
        const pts = [];
        const baseX = (s % 10) * 110;
        const baseY = Math.floor(s / 10) * 80;
        for (let i = 0; i < pointsPer; i++) {
          pts.push([baseX + i * 4, baseY + Math.sin(i / 3) * 18, i * 8, 0.5]);
        }
        seedOps.push({
          op: "add_stroke",
          stroke_id: sid,
          page_id: pageId(),
          author: "bench",
          style: { color: "#111111", width: 2.5, kind: "pen" },
          points: pts,
        });
      }
      sendOps(seedOps, { paint: true });
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));

      const scene = Perf.scene();
      beginPartialSession(40, 40);
      const stampSamples = [];
      const redrawSamples = [];
      for (let i = 0; i < stamps; i++) {
        const x = 40 + (i % 40) * 12;
        const y = 40 + Math.floor(i / 40) * 20;
        adoptNearby(x, y);
        const t0 = performance.now();
        stampPartial(x, y);
        stampSamples.push(performance.now() - t0);
        const t1 = performance.now();
        redraw(null);
        redrawSamples.push(performance.now() - t1);
      }
      const tCommit = performance.now();
      commitPartialSession();
      const commitMs = performance.now() - tCommit;
      const avg = (arr) => (arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0);
      const result = {
        tier: OPT_TIER,
        spatial: USE_SPATIAL,
        decimate: USE_DECIMATE,
        scene,
        stamps,
        stamp_avg_ms: avg(stampSamples),
        stamp_max_ms: Math.max(...stampSamples, 0),
        redraw_avg_ms: avg(redrawSamples),
        redraw_max_ms: Math.max(...redrawSamples, 0),
        commit_ms: commitMs,
        session_strokes: null,
      };
      await fetch("/api/perf", {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          t: new Date().toISOString(),
          source: "bench",
          opt_tier: OPT_TIER,
          fps: 0,
          scene,
          timings: {
            stamp_ms: { n: stampSamples.length, avg: result.stamp_avg_ms, p95: result.stamp_max_ms, last: stampSamples.at(-1) || 0 },
            redraw_ms: { n: redrawSamples.length, avg: result.redraw_avg_ms, p95: result.redraw_max_ms, last: redrawSamples.at(-1) || 0 },
            commit_ms: { n: 1, avg: commitMs, p95: commitMs, last: commitMs },
          },
          last_gesture: Perf.lastGesture,
        }),
      }).catch(() => {});
      return result;
    },
  };

  window.__apeSketchRules = {
    getRule: () => (rule ? cloneRuleState(rule) : null),
    setRule: (state) => {
      rule = state ? cloneRuleState(state) : null;
      scheduleOverlay();
    },
    constrainPoint: (x, y) => {
      const p = constrainInkPoint({ x, y, t: 0, pressure: 0.5, sx: 0, sy: 0 });
      return { x: p.x, y: p.y };
    },
    projectSegment: projectOntoSegment,
    projectLine: projectOntoLine,
  };
})();
