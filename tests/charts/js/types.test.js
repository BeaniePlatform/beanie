"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness");
const { page, niceAxis } = require("./fixture");
const { stacked, barh, scatter, cells, multiples, cumulative } = require("./fixture2");

const near = (a, b, eps) => assert.ok(Math.abs(a - b) <= (eps || 0.06), `${a} is not near ${b}`);
const click = (p, f, k) => p.fire(f.querySelector(`.bc-lg[data-s="${k}"]`), "click");
const raw = (f, sel) => Array.from(f.querySelectorAll(sel || ".bc-yaxis .bc-yt")).map((t) => t.textContent);
const attr = (el, a) => +el.getAttribute(a);
const rows = (f) => Array.from(f.querySelector(".bc-tip").children).slice(1).map((r) => r.textContent);

// ---------- stack and percent ----------

test("stacked bars: the visible series stack from the bottom and the axis follows the totals", () => {
  const c = stacked({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 0); // hide A: B and C re-stack
  const vals = c.spec.series.map((s) => s.values);
  const ax = niceAxis(0, Math.max(...vals[1].map((v, i) => v + vals[2][i])), true);
  const Y = (v) => 486 - ((v - ax.min) / (ax.max - ax.min)) * (486 - 120);
  [0, 1].forEach((i) => {
    const [lo, hi] = cumulative(vals, i, 1, [0]);
    const b = f.querySelector(`.bc-bar[data-s="1"][data-i="${i}"]`);
    near(attr(b, "y"), Y(hi));
    near(attr(b, "height"), Y(lo) - Y(hi));
    const [lo2, hi2] = cumulative(vals, i, 2, [0]);
    const t = f.querySelector(`.bc-bar[data-s="2"][data-i="${i}"]`);
    near(attr(t, "y"), Y(hi2));
    near(attr(t, "height"), Y(lo2) - Y(hi2));
  });
  assert.equal(attr(f.querySelector('.bc-bar[data-s="0"][data-i="0"]'), "height"), 0);
  click(p, f, 0);
  const full = niceAxis(0, 75, true);
  const want = [];
  for (let i = 0; i <= Math.round(full.max / full.step); i++) want.push(i * full.step);
  assert.deepEqual(raw(f).map(Number), want);
});

test("percent stack: the axis is 0 to 100, the stack fills it and the tooltip shows shares", () => {
  const c = stacked({ stack: "percent", values: [[50, 10], [30, 30], [20, 60]], fmt: { d: 1, p: "", s: "%" } });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 2); // hide C: A and B now share the whole 100 percent
  assert.deepEqual(raw(f), ["0%", "20%", "40%", "60%", "80%", "100%"]);
  const top = f.querySelector('.bc-bar[data-s="1"][data-i="0"]');
  near(attr(top, "y"), 120);
  near(attr(top, "y") + attr(top, "height"), 486 - 366 * 0.625);
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  assert.deepEqual(rows(f), ["62.5% A", "37.5% B"]);
});

test("stacked area: the band of a series follows the series below it", () => {
  const c = stacked({ type: "area" });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1); // hide B
  const vals = c.spec.series.map((s) => s.values);
  const ax = niceAxis(0, Math.max(...[0, 1].map((i) => vals[0][i] + vals[2][i])), true);
  const Y = (v) => 486 - ((v - ax.min) / (ax.max - ax.min)) * (486 - 120);
  const cum = (i, k) => cumulative(vals, i, k, [1]);
  const top = c.px.map((x, i) => `${i ? "L" : "M"}${x.toFixed(1)} ${Y(cum(i, 2)[1]).toFixed(1)}`).join("");
  const bottom = c.px.map((x, i) => `L${x.toFixed(1)} ${Y(cum(i, 2)[0]).toFixed(1)}`).reverse().join("");
  assert.equal(f.querySelector('.bc-line[data-s="2"]').getAttribute("d"), top + bottom + "Z");
});

test("a stack mode the script does not know is not started", () => {
  const c = stacked({});
  const bad = c.html.replace('"stack":"stack"', '"stack":"wide"');
  const p = load(page(bad));
  click(p, p.fig(), 0);
  assert.equal(p.fig().querySelector(".bc-lg").classList.contains("bc-off"), false);
});

// ---------- horizontal bars ----------

test("barh: the value axis is horizontal, bars grow to the right and the cursor is a horizontal line", () => {
  const c = barh({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 0);
  const ax = niceAxis(0, 25, true);
  const X = (v) => 120 + ((v - ax.min) / (ax.max - ax.min)) * 730;
  near(attr(f.querySelector('.bc-bar[data-s="1"][data-i="2"]'), "width"), X(25) - 120);
  assert.equal(attr(f.querySelector('.bc-bar[data-s="0"][data-i="2"]'), "width"), 0);
  const gl = Array.from(f.querySelectorAll(".bc-gl")).map((g) => g.getAttribute("d"));
  assert.equal(gl.length, Math.round(ax.max / ax.step) + 1);
  assert.equal(gl[1], `M${X(ax.step).toFixed(1)} 120V486`);
  assert.equal(f.querySelectorAll(".bc-yt")[1].getAttribute("x"), X(ax.step).toFixed(1));
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientY: c.px[1] + 2 });
  const cross = f.querySelector(".bc-cross");
  near(attr(cross, "y1"), c.px[1]);
  near(attr(cross, "y2"), c.px[1]);
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "r2");
  assert.deepEqual(rows(f), ["15 B"]);
});

test("barh: Up and Down move along the categories", () => {
  const c = barh({});
  const p = load(page(c.html));
  const f = p.fig(), hit = f.querySelector(".bc-hit");
  p.fire(hit, "focus");
  p.fire(hit, "keydown", { key: "ArrowDown" });
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "r2");
  p.fire(hit, "keydown", { key: "ArrowUp" });
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "r1");
});

// ---------- scatter and bubble ----------

test("scatter: a dot shows its own text, the scale follows the visible groups, hidden groups cannot be reached", () => {
  const c = scatter({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig(), tip = f.querySelector(".bc-tip");
  const dot = f.querySelector('.bc-dot[data-s="1"][data-i="2"]');
  p.fire(dot, "pointermove", { clientX: 300, clientY: 200 });
  assert.equal(tip.textContent, "G2 point 2: y 40");
  assert.equal(tip.hidden, false);
  assert.ok(dot.classList.contains("bc-hot"));
  assert.equal(tip.style.left, "314px");
  p.fire(p.fig().querySelector(".bc-svg"), "pointerleave");
  assert.equal(tip.hidden, true);
  click(p, f, 1);
  const ax = niceAxis(0, 30, true);
  near(attr(f.querySelector('.bc-dot[data-s="0"][data-i="2"]'), "cy"), 486 - (30 / ax.max) * 366);
  assert.equal(f.querySelector(".bc-note").hasAttribute("hidden"), false);
});

test("scatter: the keyboard walks over the visible dots only", () => {
  const c = scatter({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig(), hit = f.querySelector(".bc-hit"), tip = f.querySelector(".bc-tip");
  assert.equal(hit.style.pointerEvents, "none");
  click(p, f, 0);
  p.fire(hit, "focus");
  assert.equal(tip.textContent, "G2 point 0: y 5");
  assert.equal(tip.getAttribute("aria-live"), "polite");
  assert.equal(p.fire(hit, "keydown", { key: "ArrowRight" }).defaultPrevented, true);
  assert.equal(tip.textContent, "G2 point 1: y 15");
  p.fire(hit, "keydown", { key: "End" });
  assert.equal(tip.textContent, "G2 point 2: y 40");
  p.fire(hit, "keydown", { key: "ArrowRight" });
  assert.equal(tip.textContent, "G2 point 2: y 40");
  p.fire(hit, "keydown", { key: "ArrowLeft" });
  p.fire(hit, "keydown", { key: "Home" });
  assert.equal(tip.textContent, "G2 point 0: y 5");
  assert.equal(p.fire(hit, "keydown", { key: "q" }).defaultPrevented, false);
  p.fire(hit, "keydown", { key: "Escape" });
  assert.equal(tip.hidden, true);
  p.fire(hit, "focus");
  p.fire(hit, "blur");
  assert.equal(tip.hidden, true);
});

test("scatter: with every group hidden the keyboard has nothing to show", () => {
  const c = scatter({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 0);
  click(p, f, 1);
  p.fire(f.querySelector(".bc-hit"), "focus");
  assert.equal(f.querySelector(".bc-tip").hidden, true);
});

test("bubble starts like scatter and keeps the size of its dots", () => {
  const c = scatter({ type: "bubble" });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1);
  assert.equal(f.querySelector('.bc-dot[data-s="0"]').getAttribute("r"), "5");
});

test("a dot tip with markup stays text, a pointer move off the dots closes the tip", () => {
  const bad = '<img src=x onerror="window.pwned=1">';
  const c = scatter({ tips: [[bad, "b", "c"], ["d", "e", "f"]] });
  const p = load(page(c.html));
  const f = p.fig(), tip = f.querySelector(".bc-tip");
  p.fire(f.querySelector('.bc-dot[data-s="0"][data-i="0"]'), "pointermove", { clientX: 5, clientY: 5 });
  assert.equal(tip.textContent, bad);
  assert.equal(tip.children.length, 0);
  assert.equal(p.w.pwned, undefined);
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: 5, clientY: 5 });
  assert.equal(tip.hidden, true);
});

// ---------- heatmap and funnel ----------

test("heatmap and funnel: a cell shows its text, the tip flips at the right edge", () => {
  for (const type of ["heatmap", "funnel"]) {
    const c = cells({ type });
    const p = load(page(c.html));
    const f = p.fig(), tip = f.querySelector(".bc-tip");
    Object.defineProperty(tip, "offsetWidth", { value: 300 });
    p.fire(f.querySelectorAll(".bc-cell")[1], "pointermove", { clientX: 900, clientY: 100 });
    assert.equal(tip.textContent, "a 2");
    assert.equal(tip.style.left, "586px");
    assert.equal(tip.style.top, "114px");
    p.fire(f.querySelectorAll(".bc-cell")[2], "pointermove", { clientX: 10, clientY: 10 });
    assert.equal(tip.textContent, "b 1");
    assert.equal(f.querySelectorAll(".bc-hot").length, 1);
    p.fire(f.querySelector(".bc-svg"), "pointerleave");
    assert.equal(tip.hidden, true);
  }
});

test("heatmap: the keyboard walks over the cells", () => {
  const c = cells({});
  const p = load(page(c.html));
  const f = p.fig(), hit = f.querySelector(".bc-hit"), tip = f.querySelector(".bc-tip");
  p.fire(hit, "focus");
  assert.equal(tip.textContent, "a 1");
  p.fire(hit, "keydown", { key: "ArrowDown" });
  p.fire(hit, "keydown", { key: "ArrowDown" });
  assert.equal(tip.textContent, "b 1");
  p.fire(hit, "keydown", { key: "ArrowUp" });
  assert.equal(tip.textContent, "a 2");
});

test("a heatmap over 5000 cells is not started and has no tooltip", () => {
  for (const [n, started] of [[5001, false], [5000, true]]) {
    const c = cells({ count: n });
    const p = load(page(c.html));
    const f = p.fig();
    p.fire(f.querySelector(".bc-cell"), "pointermove", { clientX: 1, clientY: 1 });
    assert.equal(f.querySelector(".bc-tip").hidden, !started, String(n));
  }
});

// ---------- small multiples ----------

test("multiples: one shared scale for all panels, a tooltip with the panel title", () => {
  const c = multiples({});
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelectorAll(".bc-hit")[1], "pointermove", { clientX: c.spec.panels[1].x.px[1] });
  const tip = f.querySelector(".bc-tip");
  assert.equal(tip.firstChild.textContent, "Beta: w2");
  assert.deepEqual(rows(f), ["2 Rev", "2 Avg"]);
  assert.equal(f.querySelectorAll(".bc-cross")[0].hasAttribute("hidden"), true);
  assert.equal(f.querySelectorAll(".bc-cross")[1].hasAttribute("hidden"), false);
  assert.equal(f.querySelectorAll(".bc-hot").length, 2);
  assert.ok(Array.from(f.querySelectorAll(".bc-hot")).every((e) => e.getAttribute("data-p") === "1"));
  // hide both series of the first panel's high values: Rev hides everywhere, scale follows the rest
  click(p, f, 0);
  const ax = niceAxis(0, 25, true);
  const Y = (v) => 486 - (v / ax.max) * 366;
  near(attr(f.querySelector('.bc-dot[data-s="1"][data-p="0"][data-i="2"]'), "cy"), Y(25));
  near(attr(f.querySelector('.bc-dot[data-s="1"][data-p="1"][data-i="2"]'), "cy"), Y(2));
  const grids = Array.from(f.querySelectorAll(".bc-grid")).map((g) => g.children.length);
  assert.deepEqual(grids, [Math.round(ax.max / ax.step) + 1, Math.round(ax.max / ax.step) + 1]);
  assert.deepEqual(raw(f, '.bc-yaxis[data-p="1"] .bc-yt').map(Number).slice(0, 2), [0, ax.step]);
  assert.equal(f.querySelector(".bc-note").hasAttribute("hidden"), false);
});

test("multiples: the keyboard works in the panel that has the focus", () => {
  const c = multiples({});
  const p = load(page(c.html));
  const f = p.fig(), hit = f.querySelectorAll(".bc-hit")[0], tip = f.querySelector(".bc-tip");
  p.fire(hit, "focus");
  p.fire(hit, "keydown", { key: "End" });
  assert.equal(tip.firstChild.textContent, "Acme: w3");
});

test("more than 36 panels are not started", () => {
  const c = multiples({});
  const spec = JSON.parse(JSON.stringify(c.spec));
  spec.panels = Array.from({ length: 37 }, () => spec.panels[0]);
  const html = c.html.replace(/(<script type="application\/json" class="bc-spec">)[\s\S]*?(<\/script>)/, `$1${JSON.stringify(spec)}$2`);
  const p = load(page(html));
  click(p, p.fig(), 0);
  assert.equal(p.fig().querySelector(".bc-lg").classList.contains("bc-off"), false);
});

test("panels with a different number of series are not started", () => {
  const c = multiples({});
  const spec = JSON.parse(JSON.stringify(c.spec));
  spec.panels[1].series.pop();
  const html = c.html.replace(/(<script type="application\/json" class="bc-spec">)[\s\S]*?(<\/script>)/, `$1${JSON.stringify(spec)}$2`);
  const p = load(page(html));
  click(p, p.fig(), 0);
  assert.equal(p.fig().querySelector(".bc-lg").classList.contains("bc-off"), false);
});

// ---------- edges ----------

function respec(html, patch) {
  return html.replace(/(<script type="application\/json" class="bc-spec">)([\s\S]*?)(<\/script>)/, (m, a, json, z) => {
    const spec = JSON.parse(json);
    patch(spec);
    return a + JSON.stringify(spec) + z;
  });
}

test("a spec without the stack field is a plain chart", () => {
  const c = stacked({ stack: "stack" });
  const p = load(page(respec(c.html, (s) => { delete s.stack; })), { reduce: true });
  const f = p.fig();
  click(p, f, 0);
  assert.equal(f.querySelector(".bc-lg").classList.contains("bc-off"), true);
  // plain bars start at zero, not on top of the series below
  const bar = f.querySelector('.bc-bar[data-s="1"][data-i="0"]');
  near(attr(bar, "y") + attr(bar, "height"), 486);
});

test("percent stack: a category whose visible total is zero draws nothing and no NaN", () => {
  const c = stacked({ stack: "percent", values: [[0, 10], [0, 10]], names: ["A", "B"] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1);
  const bar = f.querySelector('.bc-bar[data-s="0"][data-i="0"]');
  assert.equal(attr(bar, "height"), 0);
  assert.ok(!/NaN/.test(f.innerHTML));
});

test("an end label that belongs to no series is left alone", () => {
  const c = require("./fixture").chart({});
  const html = c.html.replace('<g class="bc-endlabels">', '<g class="bc-endlabels"><text class="bc-end" data-s="9" x="1" y="1">x</text><text class="bc-end" data-s="0" data-p="4" x="1" y="1">x</text>');
  const p = load(page(html), { reduce: true });
  click(p, p.fig(), 0);
  assert.equal(p.errors.length, 0);
});

test("a panel without its own value labels keeps working", () => {
  const c = multiples({});
  const html = c.html.replace(/<g class="bc-yaxis" data-p="1">[\s\S]*?<\/g>/, "");
  const p = load(page(html), { reduce: true });
  click(p, p.fig(), 0);
  assert.equal(p.errors.length, 0);
  assert.equal(p.fig().querySelectorAll(".bc-grid")[0].children.length > 1, true);
  assert.equal(p.fig().querySelectorAll(".bc-grid")[1].children.length, 1);
});

test("barh: the tooltip flips to the left when it would leave the figure", () => {
  const c = barh({});
  const p = load(page(c.html));
  const f = p.fig(), tip = f.querySelector(".bc-tip");
  Object.defineProperty(tip, "offsetWidth", { value: 900 });
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientY: c.px[0] });
  assert.equal(tip.style.left, "0px");
});

// ---------- scatter padding and gaps in a stack ----------

test("scatter with a pad draws the points inside the padded plot, also after the scale follows", () => {
  const c = scatter({ pad: 12 });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  const dot = f.querySelector('.bc-dot[data-s="0"][data-i="2"]');
  click(p, f, 1);
  const ax = niceAxis(0, 30, true);
  const want = 486 - 12 - (30 / ax.max) * (486 - 120 - 24);
  near(attr(dot, "cy"), want);
  const lines = Array.from(f.querySelectorAll(".bc-gl")).map((g) => g.getAttribute("d"));
  assert.ok(lines.length >= 2);
});

test("a gap inside a stack counts as zero: the area stays one shape and the bar has no height", () => {
  const c = stacked({ type: "area", values: [[10, null, 20], [30, 40, 5], [5, 15, 2]], labels: ["a", "b", "c"] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 2);
  const d = f.querySelector('.bc-line[data-s="0"]').getAttribute("d");
  assert.equal((d.match(/M/g) || []).length, 1);
  const b = stacked({ values: [[10, null], [30, 40], [5, 15]] });
  const q = load(page(b.html), { reduce: true });
  const g = q.fig();
  click(q, g, 2);
  assert.equal(attr(g.querySelector('.bc-bar[data-s="0"][data-i="1"]'), "height"), 0);
});

// ---------- all numbers below zero (review of Agent 2, A1) ----------

function insidePlot(f, y0, y1) {
  const out = [];
  f.querySelectorAll(".bc-bar").forEach((b) => {
    const y = attr(b, "y"), h = attr(b, "height");
    if (h > 0) assert.ok(y >= y0 - 0.06 && y + h <= y1 + 0.06, `bar y ${y} height ${h} is outside ${y0}..${y1}`);
    out.push(b);
  });
  return out;
}

test("bars of numbers that are all below zero hang from the zero line and the axis reaches zero", () => {
  const { chart, page: pg } = require("./fixture");
  const c = chart({ type: "bar", names: ["A", "B"], values: [[-9, -7, -3, -8], [-4, -6, -5, -2]], labels: ["a", "b", "c", "d"], fmt: { d: 0, p: "", s: "" } });
  const p = load(pg(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1);
  const ax = niceAxis(-9, -3, true);
  assert.equal(ax.max, 0, "the oracle keeps zero on the axis");
  assert.deepEqual(raw(f).map(Number), (() => { const o = []; for (let i = 0; i <= Math.round((ax.max - ax.min) / ax.step); i++) o.push(ax.min + i * ax.step); return o; })());
  assert.ok(raw(f).map(Number).includes(0));
  insidePlot(f, 120, 486);
  const Y = (v) => 486 - ((v - ax.min) / (ax.max - ax.min)) * (486 - 120);
  const bar = f.querySelector('.bc-bar[data-s="0"][data-i="2"]');
  near(attr(bar, "y"), Y(0));
  near(attr(bar, "y") + attr(bar, "height"), Y(-3));
});

test("hiding the positive series leaves a negative one on an axis that reaches zero", () => {
  const { chart, page: pg } = require("./fixture");
  const c = chart({ type: "bar", names: ["P", "N"], values: [[5, 8, 3], [-9, -4, -6]], labels: ["a", "b", "c"], fmt: { d: 0, p: "", s: "" } });
  const p = load(pg(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 0);
  const labelsNow = raw(f).map(Number);
  assert.ok(labelsNow.includes(0), labelsNow.join());
  assert.ok(Math.max(...labelsNow) === 0);
  insidePlot(f, 120, 486);
});

test("barh of numbers below zero stays inside the plot", () => {
  const c = barh({ values: [[-9, -7, -3], [-4, -6, -5]], labels: ["r1", "r2", "r3"] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1);
  const ax = niceAxis(-9, -3, true);
  const X = (v) => 120 + ((v - ax.min) / (ax.max - ax.min)) * 730;
  f.querySelectorAll(".bc-bar").forEach((b) => {
    const x = attr(b, "x"), w = attr(b, "width");
    if (w > 0) assert.ok(x >= 120 - 0.06 && x + w <= 850 + 0.06, `x ${x} width ${w}`);
  });
  const bar = f.querySelector('.bc-bar[data-s="0"][data-i="0"]');
  near(attr(bar, "x"), X(-9));
  near(attr(bar, "x") + attr(bar, "width"), X(0));
});

test("multiples of bars below zero stay inside every panel", () => {
  const c = multiples({ kind: "bar", panels: [{ title: "A", values: [[-9, -7, -3], [-4, -6, -5]] }, { title: "B", values: [[-1, -2, -3], [-2, -2, -2]] }], labels: ["a", "b", "c"] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  click(p, f, 1);
  c.boxes.forEach((box, pi) => {
    const labelsNow = raw(f, `.bc-yaxis[data-p="${pi}"] .bc-yt`).map(Number);
    assert.ok(labelsNow.includes(0), labelsNow.join());
    assert.equal(Math.max(...labelsNow), 0);
    const bars = f.querySelectorAll(`.bc-bar[data-p="${pi}"]`);
    assert.equal(bars.length, 6);
    bars.forEach((b) => {
      const y = attr(b, "y"), h = attr(b, "height");
      if (h > 0) assert.ok(y >= box.y0 - 0.06 && y + h <= box.y1 + 0.06, `panel ${pi} y ${y} height ${h}`);
    });
    const visible = f.querySelectorAll(`.bc-bar[data-p="${pi}"][data-s="0"]`);
    assert.equal(visible.length, 3);
    visible.forEach((b) => {
      const y = attr(b, "y"), h = attr(b, "height");
      assert.ok(h > 0, `panel ${pi} visible bar height ${h}`);
      near(y, box.y0);
      assert.ok(y + h <= box.y1 + 0.06, `panel ${pi} bottom ${y + h} > ${box.y1}`);
    });
  });
});
