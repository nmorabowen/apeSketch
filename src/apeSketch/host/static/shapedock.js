/**
 * The shape panel (#dock-shape in board.html): which shape, fill, line, dash,
 * opacity, and the text's alignment and auto-grow. It owns no state of its own:
 * board.js hands it the values to show (the shape tool's defaults, or the first
 * selected shape's) and gets back the one field the person changed, `onChange(
 * {fill: "#d6ecff"})`, which it applies to the defaults or sends as ops.
 */

const FIELD_ATTRS = [
  ["data-shape", "shape"],
  ["data-dash", "dash"],
  ["data-align", "align"],
  ["data-valign", "valign"],
];

/** A swatch's colour: "none" is no paint (null). */
function paintOf(raw) {
  return raw === "none" ? null : raw;
}

export function createShapeDock(root, { onChange }) {
  const widthInput = root.querySelector("#shape-width");
  const widthLabel = root.querySelector("#shape-width-label");
  const opacityInput = root.querySelector("#shape-opacity");
  const opacityLabel = root.querySelector("#shape-opacity-label");
  const growButton = root.querySelector("#btn-shape-grow");
  const title = root.querySelector("#shape-dock-title");
  let current = {};
  let lastKey = "";

  for (const [attr, field] of FIELD_ATTRS) {
    for (const button of root.querySelectorAll(`[${attr}]`)) {
      button.addEventListener("click", () => onChange({ [field]: button.getAttribute(attr) }));
    }
  }
  for (const [attr, field] of [
    ["data-fill", "fill"],
    ["data-stroke", "stroke"],
  ]) {
    for (const button of root.querySelectorAll(`[${attr}]`)) {
      button.addEventListener("click", () => onChange({ [field]: paintOf(button.getAttribute(attr)) }));
    }
  }
  if (widthInput) {
    // Preview the label while dragging; send one op when the slider is let go.
    widthInput.addEventListener("input", () => {
      widthLabel.textContent = String(Number(widthInput.value));
    });
    widthInput.addEventListener("change", () => {
      onChange({ stroke_width: Number(widthInput.value) });
    });
  }
  if (opacityInput) {
    opacityInput.addEventListener("input", () => {
      opacityLabel.textContent = `${Number(opacityInput.value)}%`;
    });
    opacityInput.addEventListener("change", () => {
      onChange({ opacity: Number(opacityInput.value) / 100 });
    });
  }
  if (growButton) {
    growButton.addEventListener("click", () => onChange({ auto_grow: !current.auto_grow }));
  }

  function mark(selector, active) {
    for (const el of root.querySelectorAll(selector)) {
      el.classList.toggle("active", active(el));
    }
  }

  return {
    /** Show or hide the panel, and show `values` (a shape, or the defaults) under `label`. */
    sync(show, values, label) {
      const key = show
        ? JSON.stringify([
            label,
            values.shape,
            values.fill,
            values.stroke,
            values.stroke_width,
            values.dash,
            values.opacity,
            values.align,
            values.valign,
            values.auto_grow,
          ])
        : "";
      if (key === lastKey) return;
      lastKey = key;
      root.classList.toggle("open", show);
      if (show) root.removeAttribute("hidden");
      else root.setAttribute("hidden", "");
      if (!show) return;
      current = values;
      if (title) title.textContent = label;
      mark("[data-shape]", (el) => el.getAttribute("data-shape") === values.shape);
      mark("[data-fill]", (el) => paintOf(el.getAttribute("data-fill")) === (values.fill ?? null));
      mark(
        "[data-stroke]",
        (el) => paintOf(el.getAttribute("data-stroke")) === (values.stroke ?? null)
      );
      mark("[data-dash]", (el) => el.getAttribute("data-dash") === values.dash);
      mark("[data-align]", (el) => el.getAttribute("data-align") === values.align);
      mark("[data-valign]", (el) => el.getAttribute("data-valign") === values.valign);
      if (growButton) growButton.classList.toggle("active", values.auto_grow !== false);
      if (widthInput && document.activeElement !== widthInput) {
        widthInput.value = String(values.stroke_width);
        widthLabel.textContent = String(values.stroke_width);
      }
      if (opacityInput && document.activeElement !== opacityInput) {
        const percent = Math.round((values.opacity == null ? 1 : values.opacity) * 100);
        opacityInput.value = String(percent);
        opacityLabel.textContent = `${percent}%`;
      }
    },
  };
}
