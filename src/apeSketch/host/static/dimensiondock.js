/**
 * The dimension panel (#dock-dimension in board.html), spec item 18. Three faces:
 *
 * - "dimension": units, precision, end style and text override, for the
 *   dimension tool's defaults or the first selected dimension;
 * - "scale": a selected scale's units, precision, scale bar on/off and its
 *   value now (read only);
 * - "length": the set-scale tool drew a line; type its length and Apply.
 *
 * Like the connector panel it owns no state: board.js hands it the values to
 * show and gets back the field the person changed, `onChange({units: "mm"})`,
 * or `onLength(metres, units)` / `onCancel()` for the length face.
 */

import { DIMENSION_UNITS, UNITS, fixed, parseLength } from "./kinds/measure.js";

export function createDimensionDock(root, { onChange, onLength, onCancel }) {
  const title = root.querySelector("#dimension-dock-title");
  const units = root.querySelector("#dimension-units");
  const precision = root.querySelector("#dimension-precision");
  const text = root.querySelector("#dimension-text");
  const bar = root.querySelector("#scale-bar");
  const readout = root.querySelector("#scale-readout");
  const lengthInput = root.querySelector("#scale-length");
  const lengthUnits = root.querySelector("#scale-length-units");
  const lengthHint = root.querySelector("#scale-length-hint");
  const apply = root.querySelector("#scale-apply");
  const cancel = root.querySelector("#scale-cancel");
  let face = "";
  let lastKey = "";

  function fill(select, values, auto) {
    if (!select) return;
    select.textContent = "";
    for (const value of values) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value === "auto" ? auto : value;
      select.appendChild(option);
    }
  }

  function fillPrecision(auto) {
    if (!precision) return;
    precision.textContent = "";
    const values = auto ? ["auto", "0", "1", "2", "3", "4"] : ["0", "1", "2", "3", "4"];
    for (const value of values) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value === "auto" ? "scale's" : value;
      precision.appendChild(option);
    }
  }

  fill(lengthUnits, UNITS);

  if (units) units.addEventListener("change", () => onChange({ units: units.value }));
  if (precision) {
    precision.addEventListener("change", () => {
      onChange({ precision: precision.value === "auto" ? null : Number(precision.value) });
    });
  }
  if (text) {
    text.addEventListener("change", () => onChange({ text: text.value }));
    text.addEventListener("keydown", (ev) => ev.stopPropagation());
  }
  for (const button of root.querySelectorAll("[data-dim-style]")) {
    button.addEventListener("click", () => onChange({ style: button.getAttribute("data-dim-style") }));
  }
  if (bar) bar.addEventListener("change", () => onChange({ bar: bar.checked }));

  function submitLength() {
    const metres = parseLength(lengthInput.value, lengthUnits.value);
    if (!(metres > 0)) {
      lengthHint.textContent = "type a length, e.g. 6, 600 cm or 19'-8\"";
      lengthInput.focus();
      return;
    }
    onLength(metres, lengthUnits.value);
  }
  if (apply) apply.addEventListener("click", submitLength);
  if (cancel) cancel.addEventListener("click", () => onCancel());
  if (lengthInput) {
    lengthInput.addEventListener("keydown", (ev) => {
      ev.stopPropagation(); // the board's shortcuts stay out of the field
      if (ev.key === "Enter") submitLength();
      if (ev.key === "Escape") onCancel();
    });
  }

  function mark(attr, value) {
    for (const el of root.querySelectorAll(`[${attr}]`)) {
      el.classList.toggle("active", el.getAttribute(attr) === value);
    }
  }

  return {
    /**
     * Show the panel's `mode` face ("dimension", "scale", "length" or "" to hide)
     * with `values` under `label`. For "length", values is {px, units}.
     */
    sync(mode, values, label) {
      const key = mode ? JSON.stringify([mode, label, values]) : "";
      if (key === lastKey) return;
      lastKey = key;
      const show = !!mode;
      if (mode !== "length" && lengthInput && document.activeElement === lengthInput) {
        // The length face is gone: give the keys back to the board, or the next
        // shortcut (D, V...) is typed into a field nobody sees.
        lengthInput.blur();
      }
      root.classList.toggle("open", show);
      if (show) root.removeAttribute("hidden");
      else root.setAttribute("hidden", "");
      if (!show) {
        face = "";
        return;
      }
      root.dataset.mode = mode;
      if (title) title.textContent = label;
      const enter = face !== mode;
      face = mode;
      if (mode === "dimension") {
        if (enter) {
          fill(units, DIMENSION_UNITS, "scale's");
          fillPrecision(true);
        }
        if (units) units.value = values.units || "auto";
        if (precision) precision.value = values.precision == null ? "auto" : String(values.precision);
        if (text && document.activeElement !== text) text.value = values.text || "";
        mark("data-dim-style", values.style || "arrow");
      } else if (mode === "scale") {
        if (enter) {
          fill(units, UNITS);
          fillPrecision(false);
        }
        if (units) units.value = values.units || "m";
        if (precision) precision.value = String(values.precision == null ? 2 : values.precision);
        if (bar) bar.checked = values.bar !== false;
        if (readout) readout.textContent = `${fixed(values.px_per_m_now || values.px_per_m || 0, 2)} px = 1 m`;
      } else if (mode === "length") {
        if (lengthUnits && values.units) lengthUnits.value = values.units;
        if (lengthHint) lengthHint.textContent = `the line is ${fixed(values.px || 0, 0)} px`;
        if (enter && lengthInput) {
          lengthInput.value = "";
          setTimeout(() => lengthInput.focus(), 0);
        }
      }
    },
  };
}
