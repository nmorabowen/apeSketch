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
 */

export const FONT_STACK = '"Archivo Narrow", "DejaVu Sans"';
export const DEFAULT_TEXT_FONT = 28;
/** Smallest text box side, and the floor of a box's content height. */
export const MIN_TEXT_SIZE = 40;
export const LINE_HEIGHT = 1.25;
export const INDENT_PX = 18;
export const MARKER_PX = 18;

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

/** Wrap a block's runs into visual lines of {runs, width, height}. */
export function wrapBlockRuns(targetCtx, block, text, maxWidth) {
  const lines = [];
  let lineRuns = [];
  let lineWidth = 0;
  let lineHeight = text.font_size || DEFAULT_TEXT_FONT;

  function pushLine() {
    if (!lineRuns.length) {
      lines.push({
        runs: [{ text: "", font_size: lineHeight, bold: false, italic: false, color: text.color }],
        width: 0,
        height: lineHeight * LINE_HEIGHT,
      });
    } else {
      lines.push({ runs: lineRuns, width: lineWidth, height: lineHeight * LINE_HEIGHT });
    }
    lineRuns = [];
    lineWidth = 0;
    lineHeight = text.font_size || DEFAULT_TEXT_FONT;
  }

  const allRuns = block.runs && block.runs.length ? block.runs : [{ text: "" }];
  for (const raw of allRuns) {
    const style = resolveRunStyle(raw, text);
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
      });
      lineWidth += partW;
      lineHeight = Math.max(lineHeight, style.font_size);
    }
  }
  pushLine();
  return lines;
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
