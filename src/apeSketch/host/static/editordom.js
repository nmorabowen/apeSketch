/**
 * Rich text blocks -> the text editor's DOM (texts and shapes).
 *
 * Built as DOM nodes, never as an HTML string: a run's text is a text node and
 * its size and colour are set through the element's style object, so nothing
 * an agent puts in a run (a colour like `red"><img onerror=...>`) can become
 * markup. A colour the browser does not parse is simply not applied.
 *
 * The reverse (editor DOM -> blocks): `splitBlocks` here finds the paragraphs
 * and list items, and board.js (parseInlineRuns) reads the runs of each.
 */

import { resolveRunStyle } from "./textwrap.js";

/** One run: its text (a <br> per newline) in a <span> for size / colour, then <b>, <i>. */
export function runToNode(doc, run, text) {
  const style = resolveRunStyle(run, text);
  const frag = doc.createDocumentFragment();
  const lines = String(style.text).split("\n");
  for (let i = 0; i < lines.length; i++) {
    if (i > 0) frag.appendChild(doc.createElement("br"));
    if (lines[i]) frag.appendChild(doc.createTextNode(lines[i]));
  }
  let node = frag;
  const needsSpan =
    run.font_size != null ||
    run.color != null ||
    (run.bold != null && run.bold !== !!text.bold) ||
    (run.italic != null && run.italic !== !!text.italic);
  if (needsSpan) {
    const span = doc.createElement("span");
    const size = Number(run.font_size);
    if (run.font_size != null && Number.isFinite(size) && size > 0) {
      span.setAttribute("data-fs", String(size));
      span.style.fontSize = `${size}px`;
    }
    if (typeof run.color === "string") span.style.color = run.color;
    span.appendChild(node);
    node = span;
  }
  if (style.bold) node = wrap(doc, "b", node);
  if (style.italic) node = wrap(doc, "i", node);
  return node;
}

function wrap(doc, tag, child) {
  const el = doc.createElement(tag);
  el.appendChild(child);
  return el;
}

function indentPx(indent) {
  const n = Number(indent) || 0;
  return `${Math.max(0, Math.min(6, n)) * 18}px`;
}

function fillRuns(doc, el, runs, text) {
  let any = false;
  for (const run of runs || []) {
    el.appendChild(runToNode(doc, run, text));
    any = true;
  }
  if (!any || !el.firstChild) el.appendChild(doc.createElement("br"));
}

/** The editor's content for `blocks`: <p> paragraphs and <ul>/<ol> lists. */
export function blocksToFragment(doc, blocks, text) {
  const frag = doc.createDocumentFragment();
  const list = blocks || [];
  let i = 0;
  while (i < list.length) {
    const block = list[i];
    if (block.kind === "ul" || block.kind === "ol") {
      const kind = block.kind;
      const indent = block.indent || 0;
      const listEl = doc.createElement(kind);
      while (i < list.length && list[i].kind === kind && (list[i].indent || 0) === indent) {
        const li = doc.createElement("li");
        li.style.marginLeft = indentPx(indent);
        fillRuns(doc, li, list[i].runs, text);
        listEl.appendChild(li);
        i++;
      }
      frag.appendChild(listEl);
      continue;
    }
    const p = doc.createElement("p");
    if (block.indent) p.style.marginLeft = indentPx(block.indent);
    fillRuns(doc, p, block.runs, text);
    frag.appendChild(p);
    i++;
  }
  if (!frag.firstChild) {
    const p = doc.createElement("p");
    p.appendChild(doc.createElement("br"));
    frag.appendChild(p);
  }
  return frag;
}

const tagOf = (node) => (node.tagName ? node.tagName.toLowerCase() : "");
const isList = (tag) => tag === "ul" || tag === "ol";

function holdsList(el) {
  for (const child of el.childNodes || []) {
    if (isList(tagOf(child)) || holdsList(child)) return true;
  }
  return false;
}

function hasContent(nodes) {
  return nodes.some((node) => (node.textContent || "").trim() !== "");
}

/**
 * The editor's paragraphs and list items, in order: `[{kind, el, from, depth}]`.
 *
 * `el` holds one block's inline content, `from` is the element its indent is
 * read from and `depth` counts the lists around it. Browsers do not keep lists
 * at the top level: Chromium's insertUnorderedList leaves `<p><ul><li>..`, and
 * pressing Tab or pasting nests lists in items. A list is found wherever it
 * sits; the text around it stays a paragraph. The editor's DOM is not changed.
 */
export function splitBlocks(root) {
  const out = [];

  // `nodes` inside shallow copies of `chain`, so inherited styles still apply.
  function wrapped(chain, nodes) {
    let inner = null;
    let outer = null;
    for (const el of chain) {
      const copy = el.cloneNode(false);
      if (inner) inner.appendChild(copy);
      else outer = copy;
      inner = copy;
    }
    for (const node of nodes) inner.appendChild(node.cloneNode(true));
    return outer;
  }

  function container(el, chain, depth) {
    let inline = [];
    const flush = () => {
      if (hasContent(inline)) out.push({ kind: "p", el: wrapped(chain, inline), from: el, depth });
      inline = [];
    };
    for (const child of el.childNodes) {
      const tag = tagOf(child);
      if (isList(tag)) {
        flush();
        list(child, tag, chain, depth);
      } else if (tag && holdsList(child)) {
        flush();
        container(child, [...chain, child], depth);
      } else if (tag === "p" || tag === "div") {
        flush();
        out.push({ kind: "p", el: child, from: child, depth });
      } else {
        inline.push(child);
      }
    }
    flush();
  }

  function list(el, kind, chain, depth) {
    for (const item of el.childNodes) {
      const tag = tagOf(item);
      if (isList(tag)) {
        list(item, tag, chain, depth + 1);
      } else if (tag === "li") {
        if (!holdsList(item)) {
          out.push({ kind, el: wrapped([...chain, item], [...item.childNodes]), from: item, depth });
          continue;
        }
        const own = [];
        const nested = [];
        for (const child of item.childNodes) {
          (isList(tagOf(child)) || holdsList(child) ? nested : own).push(child);
        }
        if (hasContent(own)) out.push({ kind, el: wrapped([...chain, item], own), from: item, depth });
        for (const child of nested) {
          if (isList(tagOf(child))) list(child, tagOf(child), chain, depth + 1);
          else container(child, [...chain, child], depth + 1);
        }
      }
    }
  }

  container(root, [root], 0);
  return out;
}
