// Runs the board's table layout (static/kinds/table.js) over tests/fixtures/table_cases.json
// and prints {"checked": n, "mismatches": [...]} as JSON. Used by tests/test_tables.py.
//   node table_check.mjs <path to static/> <path to table_cases.json>
//
// node has no canvas: text is "measured" by looking each part up in the widths
// the fixture carries (textlayout.py's measurements; the browser's are held to
// those by the wrap fixture). The check is of the table rule on top of them:
// column offsets, row heights, and where every line of every cell is painted.
import { readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [, , staticDir, fixturePath] = process.argv;
const load = (...parts) => import(pathToFileURL(path.join(staticDir, ...parts)).href);
const textwrap = await load("textwrap.js");
const table = await load("kinds", "table.js");
const fixture = JSON.parse(readFileSync(fixturePath, "utf-8"));
const bad = [];
let checked = 0;
const close = (a, b) => Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(a), Math.abs(b));

function fakeContext(widths) {
  return {
    font: "",
    fontKerning: "auto",
    measureText(text) {
      const m = /^(normal|italic) (400|700) ([0-9.]+)px /.exec(this.font);
      if (!m) throw new Error(`unexpected font ${this.font}`);
      const key = `${m[1] === "italic" ? 1 : 0}|${m[2] === "700" ? 1 : 0}|${Number(m[3])}|${text}`;
      if (!(key in widths)) throw new Error(`the fixture has no width for ${JSON.stringify(key)}`);
      return { width: widths[key] };
    },
  };
}

function check(what, name, got, want) {
  checked++;
  const same = typeof want === "number" ? close(got, want) : got === want;
  if (!same) bad.push({ what, case: name, got, want });
}

function checkList(what, name, got, want) {
  checked++;
  if (got.length !== want.length || !got.every((v, i) => close(v, want[i]))) {
    bad.push({ what, case: name, got, want });
  }
}

for (const [key, info] of Object.entries(fixture.math)) textwrap.setMathInfo(key, info);

for (const c of fixture.cases) {
  try {
    const t = c.table;
    const layout = table.layoutTable(t, fakeContext(fixture.widths));
    checkList("col_x", c.name, layout.colX, c.col_x);
    checkList("row_y", c.name, layout.rowY, c.row_y);
    t.rows.forEach((row, r) => {
      t.columns.forEach((column, col) => {
        const where = `${c.name} ${row.id}/${column.id}`;
        const want = c.cells[`${row.id}/${column.id}`];
        const got = table.placeCellLines(t, layout, r, col);
        check("line count", where, got.length, want.length);
        got.slice(0, want.length).forEach((line, i) => {
          const w = want[i];
          check("top", `${where} line ${i}`, line.top, w.top);
          check("height", `${where} line ${i}`, line.height, w.height);
          check("rise", `${where} line ${i}`, line.rise || 0, w.rise);
          check("marker", `${where} line ${i}`, line.marker ? line.marker.text : null, w.marker ? w.marker.text : null);
          if (line.marker && w.marker) {
            check("marker x", `${where} line ${i}`, line.marker.x, w.marker.x);
            check("marker size", `${where} line ${i}`, line.marker.size, w.marker.size);
          }
          // The board keeps an empty run on an empty line; Python keeps none.
          const runs = line.runs.filter((run) => run.text !== "");
          check("run count", `${where} line ${i}`, runs.length, w.runs.length);
          let x = line.x;
          for (const run of line.runs) {
            const at = runs.indexOf(run);
            if (at >= 0 && at < w.runs.length) {
              check("run text", `${where} line ${i}`, run.text, w.runs[at].text);
              check("run x", `${where} line ${i} ${run.text}`, x, w.runs[at].x);
              check("run math", `${where} line ${i} ${run.text}`, !!run.math, w.runs[at].math);
            }
            x += run.width;
          }
        });
      });
    });
  } catch (err) {
    bad.push({ what: "error", case: c.name, got: String(err && err.message ? err.message : err) });
  }
}
console.log(JSON.stringify({ checked, mismatches: bad }));
