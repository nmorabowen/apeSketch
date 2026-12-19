/**
 * The equation editor (spec item 11): a small panel where a person types the
 * Typst math of a display equation and sees the host's render as they type.
 *
 * board.js opens it for a new equation (the equation tool, a click on the page)
 * or an existing one (a double click). The preview is the host's render
 * (POST /api/math/render through mathclient.js), the same SVG the board and
 * export draw; a source Typst refuses shows the compiler's message and cannot
 * be committed. Enter commits (Shift+Enter is a new line), Escape cancels.
 */

/**
 * `panel` is the #equation-editor element (board.html); `math` the math client;
 * `assetUrl(id)` the URL of an asset. Returns {open, close, isOpen}.
 */
export function createEquationEditor({ panel, math, assetUrl }) {
  const input = panel.querySelector("#equation-source");
  const sizeInput = panel.querySelector("#equation-size");
  const preview = panel.querySelector("#equation-preview");
  const errorLine = panel.querySelector("#equation-error");
  const okButton = panel.querySelector("#equation-ok");
  const cancelButton = panel.querySelector("#equation-cancel");
  let session = null;
  let timer = null;
  let ticket = 0;

  function close() {
    session = null;
    clearTimeout(timer);
    panel.hidden = true;
    panel.setAttribute("hidden", "");
    preview.removeAttribute("src");
    preview.hidden = true;
    errorLine.textContent = "";
  }

  async function refresh() {
    if (!session) return null;
    const mine = ++ticket;
    const source = input.value;
    const size = Number(sizeInput.value) || 28;
    if (!source.trim()) {
      preview.hidden = true;
      errorLine.textContent = "";
      okButton.disabled = true;
      return null;
    }
    const info = await math.render(source, size, session.color, true);
    if (mine !== ticket || !session) return null;
    if (info.error) {
      preview.hidden = true;
      errorLine.textContent = info.error;
      okButton.disabled = true;
      return null;
    }
    errorLine.textContent = "";
    preview.src = assetUrl(info.asset_id);
    preview.hidden = false;
    okButton.disabled = false;
    return info;
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh, 150);
  }

  async function commit() {
    if (!session) return;
    const current = session;
    const info = await refresh();
    if (!info || session !== current) return;
    const source = input.value;
    const size = Number(sizeInput.value) || 28;
    close();
    current.onCommit({ source, font_size: size, info });
  }

  input.addEventListener("input", schedule);
  sizeInput.addEventListener("input", schedule);
  input.addEventListener("keydown", (ev) => {
    ev.stopPropagation(); // the board's shortcuts stay out of the editor
    if (ev.key === "Escape") {
      ev.preventDefault();
      close();
    } else if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      commit();
    }
  });
  sizeInput.addEventListener("keydown", (ev) => {
    ev.stopPropagation();
    if (ev.key === "Enter") {
      ev.preventDefault();
      commit();
    } else if (ev.key === "Escape") {
      close();
    }
  });
  okButton.addEventListener("click", commit);
  cancelButton.addEventListener("click", close);

  /**
   * Open at screen point (sx, sy) with {source, font_size, color}; `onCommit`
   * gets {source, font_size, info} (info: the render's metrics).
   */
  function open({ sx, sy, source = "", font_size = 28, color = "#111111", onCommit }) {
    session = { color, onCommit };
    input.value = source;
    sizeInput.value = String(font_size);
    panel.style.left = `${Math.max(8, Math.min(sx, window.innerWidth - 340))}px`;
    panel.style.top = `${Math.max(8, Math.min(sy, window.innerHeight - 220))}px`;
    panel.hidden = false;
    panel.removeAttribute("hidden");
    okButton.disabled = !source.trim();
    okButton.textContent = source ? "Update" : "Place";
    errorLine.textContent = math.available ? "" : "math is not available on this host (install apeSketch[math])";
    refresh();
    // After the pointer press that opened it has moved focus to the canvas
    // (a timer, not a frame: frames stop while the page is hidden).
    setTimeout(() => {
      input.focus({ preventScroll: true });
      input.select();
    }, 0);
  }

  return {
    open,
    close,
    get isOpen() {
      return !!session;
    },
  };
}
