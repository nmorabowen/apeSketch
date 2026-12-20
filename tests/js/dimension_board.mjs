// The board side of spec item 18 (drawing scale and dimensions), run by
// tests/test_dimensions.py: kinds/scale.js, kinds/dimension.js, structure.js and
// history.js as in the browser, against the stand-in kind services of
// board_harness.mjs. For each case it runs the steps (send a batch, undo, redo)
// and prints, per case, what each dimension shows, the scales and dimensions as
// the board holds them, and every op the board sent (the batches and what undo
// and redo emitted), for the host to replay and compare.
//   node dimension_board.mjs <static dir> <cases.json>
import { readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = path.resolve(process.argv[2]);
const cases = JSON.parse(readFileSync(process.argv[3], "utf-8"));
const harness = await loadBoard(staticDir);
const dimension = await import(pathToFileURL(path.join(staticDir, "kinds", "dimension.js")).href);
const scale = await import(pathToFileURL(path.join(staticDir, "kinds", "scale.js")).href);
const measure = await import(pathToFileURL(path.join(staticDir, "kinds", "measure.js")).href);
const tool = await import(pathToFileURL(path.join(staticDir, "dimensiontool.js")).href);

function clone(v) {
  return JSON.parse(JSON.stringify(v));
}

function state(page) {
  const texts = {};
  const governing = {};
  const points = {};
  for (const [id, dim] of Object.entries(page.dimensions || {})) {
    const found = dimension.measured(dim, page);
    texts[id] = found.text;
    governing[id] = found.scaleId;
    points[id] = [found.p1, found.p2];
  }
  const scales = {};
  for (const [id, s] of Object.entries(page.scales || {})) {
    scales[id] = {
      px_per_m: s.px_per_m,
      image_id: s.image_id,
      ref_width: s.ref_width,
      ref_height: s.ref_height,
      x: s.x,
      y: s.y,
      ref_points: s.ref_points,
      ref_length: s.ref_length,
      units: s.units,
      precision: s.precision,
      bar: s.bar,
      locked: !!s.locked,
      effective: scale.effectivePxPerM(s, page),
    };
  }
  const dims = {};
  for (const [id, d] of Object.entries(page.dimensions || {})) {
    dims[id] = {
      start: dimension.endDict(d.start),
      end: dimension.endDict(d.end),
      offset: d.offset,
      text: d.text,
      units: d.units,
      precision: d.precision,
      style: d.style,
      color: d.color,
      width: d.width,
      text_size: d.text_size,
      scale_id: d.scale_id,
      locked: !!d.locked,
    };
  }
  return { texts, governing, points, scales, dims, z: page.z_order.slice() };
}

const out = {};
for (const [name, steps] of Object.entries(cases)) {
  const b = harness.board();
  const sent = [];
  const states = [];
  for (const step of steps) {
    if (step.undo || step.redo) {
      const mark = b.sent.length;
      if (step.undo) b.history.undo();
      else b.history.redo();
      sent.push(clone(b.sent.slice(mark)));
    } else {
      sent.push(clone(step.send));
      await b.send(clone(step.send));
    }
    states.push(state(b.page));
  }
  out[name] = { sent, states };
}
// ---- the tools' pure helpers: snapping, the offset, which scale a calibration line sets
{
  const b = harness.board();
  await b.send([
    { op: "add_image", image_id: "plan", asset_id: "a-0123456789abcdef", x: 100, y: 100, width: 600, height: 400, page_id: "p0" },
    { op: "add_image", image_id: "detail", asset_id: "a-0123456789abcdef", x: 800, y: 100, width: 200, height: 200, page_id: "p0" },
    { op: "add_scale", scale_id: "sc", image_id: "plan", px_per_m: 100, page_id: "p0" },
    { op: "add_scale", scale_id: "pg", px_per_m: 10, x: 0, y: 0, page_id: "p0" },
  ]);
  const page = b.page;
  out._tool = {
    snap: [tool.snapFraction(0.02, 0.05), tool.snapFraction(0.47, 0.05), tool.snapFraction(0.3, 0.05), tool.snapFraction(1.2, 0.05)],
    offset: [tool.offsetFrom([0, 0], [100, 0], [50, -20]), tool.offsetFrom([0, 0], [100, 0], [50, 20])],
    on_plan: tool.calibrationOp(page, [100, 500], [700, 500], 6, "m", "new", "p0"),
    on_detail: tool.calibrationOp(page, [800, 150], [1000, 150], 2, "mm", "new", "p0"),
    off_images: tool.calibrationOp(page, [0, 900], [100, 900], 1, "m", "new", "p0"),
    parse: ["6", "600 cm", "6000mm", "19'-8.5\"", "20'", "236 in", "abc", "6,5"].map((t) => measure.parseLength(t, "m")),
    parse_ft: measure.parseLength("20", "ft-in"),
  };
  delete page.scales.pg;
  page.z_order = page.z_order.filter((id) => id !== "pg");
  out._tool.no_page_scale = tool.calibrationOp(page, [0, 900], [100, 900], 1, "m", "new", "p0");
}
// ---- calibration the host would refuse is said on the board, never sent (finding 8)
{
  out._calibration = {
    ok: tool.calibrationProblem([0, 0], [100, 0], 1),
    too_small: tool.calibrationProblem([0, 0], [100, 0], 1e6),
    too_large: tool.calibrationProblem([0, 0], [1e6, 0], 1e-3),
    too_long: tool.calibrationProblem([0, 0], [100, 0], 1e16),
    not_a_length: tool.calibrationProblem([0, 0], [100, 0], Infinity),
  };
  // A board's copy never takes a scale the host refuses.
  const b = harness.board();
  await b.send([
    { op: "add_scale", scale_id: "tiny", px_per_m: 0.001, page_id: "p0" },
    { op: "add_scale", scale_id: "huge", ref_points: [[0, 0], [1e6, 0]], ref_length: 1e-3, page_id: "p0" },
    { op: "add_scale", scale_id: "fine", px_per_m: 10, page_id: "p0" },
  ]);
  b.apply({ op: "set_scale", scale_id: "fine", px_per_m: 2e6, page_id: "p0" });
  b.apply({ op: "set_scale", scale_id: "fine", px_per_m: 20, ref_width: 5, ref_height: 5, page_id: "p0" });
  out._calibration.scales = Object.keys(b.page.scales).sort();
  out._calibration.fine = b.page.scales.fine.px_per_m;
}
// ---- a dimension's scale is found without reading every object (finding 4)
{
  let reads = 0;
  const order = [];
  const page = { page_id: "p0", strokes: {}, images: {}, scales: {}, dimensions: {} };
  // Count the z_order entries read (a whole index is ~1000 of them).
  const counted = new Proxy(order, {
    get(target, prop, receiver) {
      if (typeof prop === "string" && /^\d+$/.test(prop)) reads += 1;
      return Reflect.get(target, prop, receiver);
    },
  });
  page.z_order = counted;
  for (let i = 0; i < 1000; i++) { page.strokes["s" + i] = { stroke_id: "s" + i, points: [] }; order.push("s" + i); }
  page.scales.sc = { scale_id: "sc", px_per_m: 100, image_id: null, x: 0, y: 0, units: "m", precision: 2 };
  order.push("sc");
  for (let i = 0; i < 50; i++) {
    page.dimensions["d" + i] = { dimension_id: "d" + i, start: { x: 0, y: i }, end: { x: 100, y: i }, offset: 10 };
    order.push("d" + i);
  }
  const texts = new Set();
  for (const d of Object.values(page.dimensions)) {
    dimension.dimensionBounds(d, page);
    texts.add(dimension.measured(d, page).text);
  }
  const oneScale = reads;
  // Two page scales: a tie, broken by the z_order, whose index is kept per version.
  page.scales.sc2 = { scale_id: "sc2", px_per_m: 50, image_id: null, x: 0, y: 0, units: "m", precision: 2 };
  order.unshift("sc2");
  reads = 0;
  dimension.useZVersion(() => 7);
  for (const d of Object.values(page.dimensions)) texts.add(dimension.measured(d, page).text);
  const cached = reads;
  dimension.useZVersion(null);
  out._lookup = { oneScale, cached, texts: [...texts] };
}
console.log(JSON.stringify(out));
