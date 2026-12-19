/**
 * Text wrap and measure: the board's rule, shared with Python (spec 0.3).
 *
 * `src/apeSketch/textlayout.py` implements the same rule over the same fonts;
 * `tests/fixtures/wrap_cases.json` holds them together (pytest, and
 * `tests/fixtures/wrap_harness.html` running this module in a browser).
 * The rule is written down in AProjects/specs/whiteboard-phases.md, appendix A.
 *
 * Pure functions over a 2D context: no board state, no DOM besides the probe
 * canvas `measureContentHeight` creates when it is given none.
 *
 * Inline math (a run with `math: true`, spec item 11): the run's text is a
 * Typst math source, one part that never breaks, as wide as the host's render.
 * The board fills the math table (`setMathInfo`) from `POST /api/math/render`;
 * a source not in it yet asks the requester (`setMathRequester`) and is laid
 * out, and drawn, as its source text until the answer comes (as is one the host
 * cannot render). A line holding math rises by `rise` (how far its tallest math
 * reaches above the text top) and is `rise + max(1.25 x font size, deepest
 * math bottom)` tall, exactly as textlayout.py computes it.
 */

export const FONT_STACK = '"Archivo Narrow", "DejaVu Sans"';
export const DEFAULT_TEXT_FONT = 28;
/** Smallest text box side, and the floor of a box's content height. */
export const MIN_TEXT_SIZE = 40;
export const LINE_HEIGHT = 1.25;
export const INDENT_PX = 18;
export const MARKER_PX = 18;
/**
 * Baseline below a part's top, in font sizes, with textBaseline "top"
 * (textlayout.py BASELINE_RATIO: Archivo Narrow's typo ascender share).
 */
export const BASELINE_RATIO = 1035 / 1347;

// ---------------------------------------------------------------- inline math

/** key -> {asset_id, width, height, baseline} | {error}: the host's renders. */
const MATH = new Map();
let mathGen = 0;
let mathRequester = null;

/** The key a render is filed under (mathrender.math_key on the host). */
export function mathKey(source, fontSize, color, display = false) {
  return `${display ? "display" : "inline"}|${Number(fontSize)}|${color || ""}|${source}`;
}

/** The host's answer for `key`: metrics, `{error}`, or undefined (not asked yet). */
export function mathInfo(key) {
  return MATH.get(key);
}

/** File the host's answer for `key`; layouts cached against `mathGeneration()` go stale. */
export function setMathInfo(key, info) {
  MATH.set(key, info);
  mathGen += 1;
}

/** Bumps whenever the math table changes: part of every cached layout's key. */
export function mathGeneration() {
  return mathGen;
}

/** `fn({key, source, font_size, color, display})` is called for each source not in the table. */
export function setMathRequester(fn) {
  mathRequester = fn;
}

/** The render's metrics for a source, or null (unknown yet, or it does not render). */
export function lookupMath(source, fontSize, color, display = false) {
  const key = mathKey(source, fontSize, color, display);
  const info = MATH.get(key);
  if (info === undefined) {
    if (mathRequester) mathRequester({ key, source, font_size: fontSize, color, display });
    return null;
  }
  return info && !info.error ? info : null;
}

/** The eight font faces `board.html` declares, as `document.fonts.load` specs. */
const FACE_SPECS = [];
for (const family of ['"Archivo Narrow"', '"DejaVu Sans"']) {
  for (const style of ["normal", "italic"]) {
    for (const weight of ["400", "700"]) FACE_SPECS.push(`${style} ${weight} 16px ${family}`);
  }
}

/** Canvas font for a run. Pair with `ctx.fontKerning = "none"` (Python measures no kerning). */
export function textFontCss(fontSize, bold, italic) {
  const style = italic ? "italic" : "normal";
  const weight = bold ? "700" : "400";
  return `${style} ${weight} ${fontSize}px ${FONT_STACK}`;
}

/** Set the context state text measuring and drawing rely on. */
export function prepareTextContext(targetCtx) {
  targetCtx.fontKerning = "none";
  return targetCtx;
}

/**
 * Resolves once every face of the stack has loaded (or failed), so the board
 * never paints a frame of text in a fallback font.
 */
export function loadTextFonts(fontSet = document.fonts) {
  return Promise.allSettled(FACE_SPECS.map((spec) => fontSet.load(spec))).then(
    () => fontSet.ready
  );
}

export function ensureTextBlocks(text) {
  if (!text) return [{ kind: "p", indent: 0, runs: [{ text: "" }] }];
  if (Array.isArray(text.blocks) && text.blocks.length) return text.blocks;
  const lines = String(text.content || "").split("\n");
  return lines.map((line) => ({
    kind: "p",
    indent: 0,
    runs: [{ text: line }],
  }));
}

export function resolveRunStyle(run, text) {
  return {
    text: run.text || "",
    font_size: run.font_size != null ? run.font_size : text.font_size || DEFAULT_TEXT_FONT,
    bold: run.bold != null ? !!run.bold : !!text.bold,
    italic: run.italic != null ? !!run.italic : !!text.italic,
    color: run.color != null ? run.color : text.color || "#111111",
    math: !!run.math,
  };
}

/** Width a block reserves for its list marker (ul/ol). */
export function blockMarkerWidth(block) {
  return block.kind === "ul" || block.kind === "ol" ? MARKER_PX : 0;
}

export function blockMaxWidth(block, boxWidth) {
  const indentPx = INDENT_PX * (block.indent || 0);
  return Math.max(8, boxWidth - 8 - indentPx - blockMarkerWidth(block));
}

/**
 * Wrap a block's runs into visual lines of {runs, width, height, rise}. Each
 * run carries its `width`; an inline-math run that renders carries `math`
 * (the host's metrics) and is drawn from them (`drawLineRuns`).
 */
export function wrapBlockRuns(targetCtx, block, text, maxWidth) {
  const lines = [];
  let lineRuns = [];
  let lineWidth = 0;
  let lineHeight = text.font_size || DEFAULT_TEXT_FONT;
  let rise = 0;
  let below = 0;

  function pushLine() {
    const height = rise + Math.max(lineHeight * LINE_HEIGHT, below);
    if (!lineRuns.length) {
      lines.push({
        runs: [{ text: "", font_size: lineHeight, bold: false, italic: false, color: text.color, width: 0 }],
        width: 0,
        height,
        rise,
      });
    } else {
      lines.push({ runs: lineRuns, width: lineWidth, height, rise });
    }
    lineRuns = [];
    lineWidth = 0;
    lineHeight = text.font_size || DEFAULT_TEXT_FONT;
    rise = 0;
    below = 0;
  }

  const allRuns = block.runs && block.runs.length ? block.runs : [{ text: "" }];
  for (const raw of allRuns) {
    const style = resolveRunStyle(raw, text);
    if (style.math) {
      // One unbreakable part: the render, or (none) the source as text.
      const part = style.text;
      if (!part) continue;
      const info = lookupMath(part, style.font_size, style.color);
      let partW;
      if (info) {
        partW = info.width;
      } else {
        targetCtx.font = textFontCss(style.font_size, false, false);
        partW = targetCtx.measureText(part).width;
      }
      if (lineRuns.length && lineWidth + partW > maxWidth) pushLine();
      if (info) {
        const textBase = BASELINE_RATIO * style.font_size;
        rise = Math.max(rise, info.baseline - textBase);
        below = Math.max(below, textBase + (info.height - info.baseline));
      }
      lineRuns.push({
        text: part,
        font_size: style.font_size,
        bold: false,
        italic: false,
        color: style.color,
        width: partW,
        math: info || null,
      });
      lineWidth += partW;
      lineHeight = Math.max(lineHeight, style.font_size);
      continue;
    }
    const parts = style.text.split(/(\s+)/);
    for (const part of parts) {
      if (!part) continue;
      targetCtx.font = textFontCss(style.font_size, style.bold, style.italic);
      const partW = targetCtx.measureText(part).width;
      if (lineRuns.length && lineWidth + partW > maxWidth && !/^\s+$/.test(part)) {
        pushLine();
      }
      lineRuns.push({
        text: part,
        font_size: style.font_size,
        bold: style.bold,
        italic: style.italic,
        color: style.color,
        width: partW,
      });
      lineWidth += partW;
      lineHeight = Math.max(lineHeight, style.font_size);
    }
  }
  pushLine();
  return lines;
}

/**
 * Paint one wrapped line's runs from `x`, the line's top at `top` (textBaseline
 * "top" is set here). Text parts and math parts sit `rise` lower; a math part's
 * baseline is where a text part of its size has its own. `mathImage(assetId)`
 * returns a loaded <img> or null (then nothing is drawn for it yet).
 */
export function drawLineRuns(ctx, runs, x, top, rise, mathImage) {
  ctx.textBaseline = "top";
  const y = top + (rise || 0);
  for (const run of runs) {
    if (run.math) {
      const img = mathImage ? mathImage(run.math.asset_id) : null;
      if (img) {
        const mathTop = y + BASELINE_RATIO * run.font_size - run.math.baseline;
        ctx.drawImage(img, x, mathTop, run.math.width, run.math.height);
      }
      x += run.width;
      continue;
    }
    ctx.font = textFontCss(run.font_size, run.bold, run.italic);
    ctx.fillStyle = run.color;
    ctx.fillText(run.text, x, y);
    x += run.width != null ? run.width : ctx.measureText(run.text).width;
  }
}

let probeCtx = null;
function probe() {
  if (!probeCtx) probeCtx = prepareTextContext(document.createElement("canvas").getContext("2d"));
  return probeCtx;
}

/**
 * Lay out a text box: per block its max width and lines {text, width, height},
 * the text height (8 + line heights + 2 per block, as textlayout.py's `text_height`)
 * and the content height the board grows the box to (text height, at least 40).
 */
export function layoutText(text, targetCtx = probe()) {
  prepareTextContext(targetCtx);
  let y = 8;
  const blocks = [];
  for (const block of ensureTextBlocks(text)) {
    const maxWidth = blockMaxWidth(block, text.width);
    const lines = wrapBlockRuns(targetCtx, block, text, maxWidth).map((line) => ({
      text: line.runs.map((r) => r.text).join(""),
      width: line.width,
      height: line.height,
    }));
    for (const line of lines) y += line.height;
    y += 2;
    blocks.push({ max_width: maxWidth, lines });
  }
  return { blocks, text_height: y, content_height: Math.max(MIN_TEXT_SIZE, y) };
}

/** The probe context the layout functions measure with (fonts and kerning set up). */
export function measureContext() {
  return probe();
}

/** Height the board grows a text box to so all its lines show. */
export function measureContentHeight(text, targetCtx = probe()) {
  return layoutText(text, targetCtx).content_height;
}
