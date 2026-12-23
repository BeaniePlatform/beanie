// The real output of beanie.charts (written to a folder by tests/charts/test_script_real_output.py)
// against the script: it starts, the first drawing and the script's redraw agree, hover works.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { load, DIR: STATIC } = require("./harness");
const { page } = require("./fixture");

const DIR = process.env.BEANIE_REAL_PAGES;
const skip = DIR && fs.existsSync(DIR) ? false : "BEANIE_REAL_PAGES is not set";
const files = skip ? [] : fs.readdirSync(DIR).filter((n) => n.endsWith(".html")).sort();

const CSS = fs.readFileSync(path.join(STATIC, "beanie-charts.css"), "utf8");

// the marks a chart is made of: one of these selectors must find elements, and every one of them
// must be drawn once the stylesheet is on the page (not hidden by opacity or display)
const MARKS = {
  line: [".bc-line"],
  area: [".bc-line"],
  bar: [".bc-bar"],
  barh: [".bc-bar"],
  histogram: [".bc-bar"],
  scatter: [".bc-dot"],
  bubble: [".bc-dot"],
  heatmap: [".bc-cell"],
  funnel: [".bc-step"],
  multiples: [".bc-line", ".bc-bar"],
};

function drawn(w, el, fig) {
  for (let e = el; e && e !== fig.parentNode; e = e.parentNode) {
    const s = w.getComputedStyle(e);
    if (s.display === "none" || s.visibility === "hidden") return false;
    if (s.opacity !== "" && parseFloat(s.opacity) === 0) return false;
  }
  return true;
}

const nums = (s) => (String(s).match(/-?\d+(\.\d+)?/g) || []).map(Number);

// every number the script may rewrite, in document order
function snapshot(f) {
  const out = [];
  const grab = (sel, attrs) => f.querySelectorAll(sel).forEach((el) => attrs.forEach((a) => out.push([sel + "@" + a, nums(el.getAttribute(a))])));
  grab(".bc-line", ["d"]);
  grab(".bc-dot", ["cy"]);
  grab(".bc-bar", ["x", "y", "width", "height"]);
  grab(".bc-gl", ["d"]);
  grab(".bc-yt", ["x", "y"]);
  f.querySelectorAll(".bc-yt").forEach((t) => out.push([".bc-yt text", [t.textContent]]));
  grab(".bc-end", ["y"]);
  return out;
}

function same(a, b, name) {
  assert.equal(a.length, b.length, name + ": same number of marks");
  a.forEach(([key, x], i) => {
    const y = b[i][1];
    assert.equal(x.length, y.length, `${name} ${key} #${i}: ${JSON.stringify(x)} vs ${JSON.stringify(y)}`);
    x.forEach((v, j) => {
      if (typeof v === "string") assert.equal(v, y[j], `${name} ${key} #${i}`);
      else assert.ok(Math.abs(v - y[j]) <= 0.6, `${name} ${key} #${i}: ${v} vs ${y[j]}`);
    });
  });
}

for (const file of files) {
  const html = fs.readFileSync(path.join(DIR, file), "utf8");
  const name = file.replace(/\.html$/, "");
  test(`${name}: the script starts and shows the export tools`, { skip }, () => {
    const p = load(page(html), { reduce: true });
    assert.equal(p.errors.length, 0);
    assert.equal(p.fig().querySelector(".bc-tools").hasAttribute("hidden"), false);
  });
  test(`${name}: hiding and showing a series gives back the first drawing`, { skip }, () => {
    const p = load(page(html), { reduce: true });
    const f = p.fig();
    const legend = f.querySelectorAll(".bc-lg");
    if (!legend.length) return;
    const before = snapshot(f);
    legend.forEach((lg) => {
      p.fire(lg, "click");
      assert.ok(lg.classList.contains("bc-off"), "a click hides the series");
      p.fire(lg, "click");
      same(before, snapshot(f), `${name} after series ${lg.getAttribute("data-s")}`);
    });
  });
  test(`${name}: the marks are drawn once the stylesheet is on the page`, { skip }, () => {
    const withCss = page(html).replace("</head>", "<style>" + CSS + "</style></head>");
    const p = load(withCss, { reduce: true });
    const f = p.fig();
    const kind = f.getAttribute("data-beanie-chart");
    const selectors = MARKS[kind];
    assert.ok(selectors, "a known kind: " + kind);
    const found = selectors.map((sel) => Array.from(f.querySelectorAll(sel)));
    assert.ok(found.some((list) => list.length > 0), `${name}: the chart has marks of ${selectors}`);
    found.forEach((list, i) => {
      const hidden = list.filter((el) => !drawn(p.w, el, f));
      assert.equal(hidden.length, 0, `${name}: ${hidden.length} of ${list.length} ${selectors[i]} are hidden by the stylesheet`);
    });
  });
  test(`${name}: the point under the pointer is marked as hot`, { skip }, () => {
    const p = load(page(html), { reduce: true });
    const f = p.fig();
    if (!f.querySelector(".bc-dot")) return;
    p.fire(f.querySelector(".bc-hit"), "focus");
    assert.ok(f.querySelectorAll(".bc-dot.bc-hot").length >= 1, `${name}: a dot is hot after the first focus`);
  });
  test(`${name}: hover or keyboard gives a tooltip with text from the page`, { skip }, () => {
    const p = load(page(html), { reduce: true });
    const f = p.fig(), tip = f.querySelector(".bc-tip");
    const hit = f.querySelector(".bc-hit");
    p.fire(hit, "focus");
    assert.equal(tip.hidden, false, "focus shows the first tip");
    assert.ok(tip.textContent.length > 0);
    assert.ok(!/NaN|undefined|null/.test(tip.textContent), tip.textContent);
  });
}
