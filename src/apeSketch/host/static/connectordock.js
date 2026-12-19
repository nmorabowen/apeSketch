/**
 * The connector panel (#dock-connector in board.html): route, colour, width,
 * dash, the two heads and opacity, with the ink dock's line and head icons.
 * Like the shape panel (shapedock.js) it owns no state: board.js hands it the
 * values to show (the connector tool's defaults, or the first selected
 * connector's) and gets back the one field the person changed,
 * `onChange({dash: "dotted"})`, which it applies to the defaults or sends as
 * set_connector_style ops.
 */

const FIELD_ATTRS = [
  ["data-route", "route"],
  ["data-dash", "dash"],
  ["data-color", "color"],
  ["data-head-start", "head_start"],
  ["data-head-end", "head_end"],
];

export function createConnectorDock(root, { onChange }) {
  const widthInput = root.querySelector("#connector-width");
  const widthLabel = root.querySelector("#connector-width-label");
  const opacityInput = root.querySelector("#connector-opacity");
  const opacityLabel = root.querySelector("#connector-opacity-label");
  const title = root.querySelector("#connector-dock-title");
  let lastKey = "";

  for (const [attr, field] of FIELD_ATTRS) {
    for (const button of root.querySelectorAll(`[${attr}]`)) {
      button.addEventListener("click", () => onChange({ [field]: button.getAttribute(attr) }));
    }
  }
  if (widthInput) {
    // Preview the label while dragging; send one op when the slider is let go.
    widthInput.addEventListener("input", () => {
      widthLabel.textContent = String(Number(widthInput.value));
    });
    widthInput.addEventListener("change", () => onChange({ width: Number(widthInput.value) }));
  }
  if (opacityInput) {
    opacityInput.addEventListener("input", () => {
      opacityLabel.textContent = `${Number(opacityInput.value)}%`;
    });
    opacityInput.addEventListener("change", () => {
      onChange({ opacity: Number(opacityInput.value) / 100 });
    });
  }

  function mark(attr, value) {
    for (const el of root.querySelectorAll(`[${attr}]`)) {
      el.classList.toggle("active", el.getAttribute(attr) === value);
    }
  }

  return {
    /** Show or hide the panel, and show `values` (a connector, or the defaults) under `label`. */
    sync(show, values, label) {
      const key = show
        ? JSON.stringify([
            label,
            values.route,
            values.color,
            values.width,
            values.dash,
            values.head_start,
            values.head_end,
            values.opacity,
          ])
        : "";
      if (key === lastKey) return;
      lastKey = key;
      root.classList.toggle("open", show);
      if (show) root.removeAttribute("hidden");
      else root.setAttribute("hidden", "");
      if (!show) return;
      if (title) title.textContent = label;
      mark("data-route", values.route || "straight");
      mark("data-dash", values.dash || "solid");
      mark("data-color", values.color);
      mark("data-head-start", values.head_start || "none");
      mark("data-head-end", values.head_end || "arrow");
      if (widthInput && document.activeElement !== widthInput) {
        widthInput.value = String(values.width);
        widthLabel.textContent = String(values.width);
      }
      if (opacityInput && document.activeElement !== opacityInput) {
        const percent = Math.round((values.opacity == null ? 1 : values.opacity) * 100);
        opacityInput.value = String(percent);
        opacityLabel.textContent = `${percent}%`;
      }
    },
  };
}
