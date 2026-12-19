// Check the board's connector label layout against connector_label_cases.json
// (written by make_connector_label_cases.py from kinds/connector.py):
//   node connector_label_check.mjs <static dir> <cases.json>
// Prints {checked, mismatches, missing}. Each case's math renders go into
// textwrap.js's math table, and a stand-in canvas answers measureText from the
// widths Python measured, so what is compared is the label layout itself:
// wrapping, math sizing and rise, centring, list markers and the label box.
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const staticDir = path.resolve(process.argv[2]);
const cases = JSON.parse(fs.readFileSync(process.argv[3], "utf8")).cases;
const load = (rel) => import(pathToFileURL(path.join(staticDir, rel)).href);
const tw = await load("textwrap.js");
const ck = await load("kinds/connector.js");

const TOL = 1e-6;
const near = (a, b) => Math.abs(a - b) <= TOL * Math.max(1, Math.abs(a), Math.abs(b));
const mismatches = [];
const missing = [];
let checked = 0;

function check(id, what, got, want) {
  checked += 1;
  const ok = typeof want === "number" ? near(got, want) : got === want;
  if (!ok) mismatches.push({ id, what, got, want });
}

for (const c of cases) {
  for (const m of c.math) {
    tw.setMathInfo(tw.mathKey(m.source, m.font_size, m.color), {
      asset_id: "a-fixture",
      width: m.width,
      height: m.height,
      baseline: m.baseline,
    });
  }
  const widths = new Map(
    c.widths.map((w) => [`${tw.textFontCss(w.font_size, w.bold, w.italic)}|${w.text}`, w.width])
  );
  const ctx = {
    font: "",
    fontKerning: "",
    measureText(text) {
      const key = `${this.font}|${text}`;
      if (!widths.has(key)) missing.push({ id: c.id, key });
      return { width: widths.get(key) || 0 };
    },
  };
  const conn = { connector_id: "c", label: "", ...c.connector };
  const layout = ck.layoutLabel(conn, ctx);
  const box = ck.labelBox(c.points, layout);
  const want = c.expected;
  ["minX", "minY", "maxX", "maxY"].forEach((k, i) => check(c.id, `box.${k}`, box[k], want.box[i]));
  const lines = ck.placeLabelLines(conn, layout, box);
  check(c.id, "lines", lines.length, want.lines.length);
  lines.forEach((line, i) => {
    const exp = want.lines[i];
    if (!exp) return;
    check(c.id, `line${i}.top`, line.top, exp.top);
    check(c.id, `line${i}.rise`, line.rise, exp.rise);
    check(c.id, `line${i}.runs`, line.runs.length, exp.runs.length);
    let x = line.x;
    line.runs.forEach((run, j) => {
      const r = exp.runs[j];
      if (!r) return;
      check(c.id, `line${i}.run${j}.text`, run.text, r.text);
      check(c.id, `line${i}.run${j}.x`, x, r.x);
      check(c.id, `line${i}.run${j}.width`, run.width, r.width);
      check(c.id, `line${i}.run${j}.math`, !!run.math, r.math);
      x += run.width;
    });
    check(c.id, `line${i}.marker`, line.marker ? line.marker.text : null, exp.marker ? exp.marker.text : null);
    if (line.marker && exp.marker) check(c.id, `line${i}.marker.x`, line.marker.x, exp.marker.x);
  });
}

console.log(JSON.stringify({ checked, mismatches, missing }));
