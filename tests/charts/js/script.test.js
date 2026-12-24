"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness");
const { chart, page, niceAxis, X0, X1, Y0, Y1 } = require("./fixture");

const near = (a, b, eps) => assert.ok(Math.abs(a - b) <= (eps || 0.06), `${a} is not near ${b}`);
const tipText = (t) => Array.from(t.children).map((c) => c.textContent);

// the script has started on a figure when a click on the legend hides the series
function started(p, i) {
  const lg = p.fig(i).querySelector(".bc-lg");
  p.fire(lg, "click");
  return lg.classList.contains("bc-off");
}

function lineChart(over) {
  const c = chart(over);
  return { c, p: load(page(c.html)) };
}

// ---------- start ----------

test("the script starts on every figure and shows the tools", () => {
  const a = chart({ title: "A" }), b = chart({ title: "B", type: "bar" });
  const p = load(page(a.html.replace("bc-0a1b2c3d", "bc-aaaaaaaa") + b.html.replace("bc-0a1b2c3d", "bc-bbbbbbbb")));
  for (let i = 0; i < 2; i++) {
    assert.equal(p.fig(i).querySelector(".bc-tools").hasAttribute("hidden"), false);
    assert.equal(started(p, i), true);
  }
});

test("a page without figures and a figure without a spec are left alone", () => {
  const p = load(page("<p>none</p>"));
  assert.equal(p.errors.length, 0);
  const q = load(page('<figure class="bc" data-beanie-chart="line"><div class="bc-tools" hidden></div></figure>'));
  assert.equal(q.fig().querySelector(".bc-tools").hasAttribute("hidden"), true, "no svg, no tools");
  assert.equal(q.errors.length, 0);
});

test("a broken spec, a wrong version and a hostile shape start nothing and throw nothing", () => {
  const good = chart({ title: "good" });
  for (const spec of ["{not json", '{"v":2}', "[]", "null", '{"v":1}', '{"v":1,"series":5,"x":{"px":[1]}}']) {
    const bad = good.html.replace(/(<script type="application\/json" class="bc-spec">)[\s\S]*?(<\/script>)/, `$1${spec}$2`);
    const p = load(page(bad + good.html.replace("bc-0a1b2c3d", "bc-bbbbbbbb")));
    assert.equal(p.errors.length, 0, spec);
    assert.equal(started(p, 0), false, spec);
    assert.equal(started(p, 1), true, spec);
  }
});

test("a spec over a limit draws nothing and starts nothing", () => {
  const base = chart({ title: "x" });
  const mk = (patch) => {
    const spec = JSON.parse(JSON.stringify(base.spec));
    patch(spec);
    return chart({ title: "x", spec }).html;
  };
  const cases = [
    (s) => { s.series = Array.from({ length: 9 }, (_, k) => ({ name: "n" + k, color: "s1", values: [1, 2, 3, 4] })); },
    (s) => { s.series[0].values = new Array(2001).fill(1); s.x.px = new Array(2001).fill(1); },
  ];
  cases.forEach((patch, i) => {
    const p = load(page(mk(patch)));
    assert.equal(p.errors.length, 0, "case " + i);
    assert.equal(started(p), false, "case " + i);
  });
});

test("a bar chart over 200 categories draws nothing, 200 still start", () => {
  for (const [n, started] of [[201, false], [200, true]]) {
    const startedOk = (q) => (function () { const lg = q.fig().querySelector('.bc-lg'); q.fire(lg, 'click'); return lg.classList.contains('bc-off'); })();
    const base = chart({ type: "bar", title: "x" });
    const spec = JSON.parse(JSON.stringify(base.spec));
    spec.x.px = new Array(n).fill(5);
    spec.series.forEach((s) => { s.values = new Array(n).fill(1); });
    const p = load(page(chart({ type: "bar", title: "x", spec }).html));
    assert.equal(startedOk(p), started, String(n));
  }
});

test("the limits are exact: eight series and 2000 points still start", () => {
  const base = chart({ title: "x" });
  const spec = JSON.parse(JSON.stringify(base.spec));
  spec.series = Array.from({ length: 8 }, (_, k) => ({ name: "n" + k, color: "s1", values: new Array(2000).fill(1) }));
  spec.x.px = new Array(2000).fill(5);
  const p = load(page(chart({ title: "x", spec }).html));
  assert.equal(started(p), true);
});

test("legend entries become buttons that can be reached and pressed", () => {
  const { p } = lineChart();
  const lg = p.fig().querySelectorAll(".bc-lg");
  assert.equal(lg.length, 3);
  lg.forEach((e) => {
    assert.equal(e.getAttribute("role"), "button");
    assert.equal(e.getAttribute("tabindex"), "0");
    assert.equal(e.getAttribute("aria-pressed"), "true");
  });
});

// ---------- tooltip, crosshair ----------

test("hover shows the crosshair, the hot points and one tooltip with all series", () => {
  const { c, p } = lineChart();
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[2] + 3 });
  const tip = f.querySelector(".bc-tip");
  assert.equal(tip.hidden, false);
  assert.equal(tip.firstChild.textContent, "Week 3");
  const rows = Array.from(tip.children).slice(1);
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map((r) => r.textContent), ["$30.0k Alpha", "$25.0k Beta", "$3.0k Gamma"]);
  const cross = f.querySelector(".bc-cross");
  assert.equal(cross.hasAttribute("hidden"), false);
  near(+cross.getAttribute("x1"), c.px[2]);
  near(+cross.getAttribute("x2"), c.px[2]);
  const hot = Array.from(f.querySelectorAll(".bc-hot"));
  assert.equal(hot.length, 3);
  assert.ok(hot.every((e) => e.getAttribute("data-i") === "2"));
});

test("the pointer snaps to the nearest point and leaving hides everything", () => {
  const { c, p } = lineChart();
  const f = p.fig(), hit = f.querySelector(".bc-hit");
  p.fire(hit, "pointermove", { clientX: (c.px[0] + c.px[1]) / 2 - 1 });
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "Week 1");
  p.fire(hit, "pointermove", { clientX: (c.px[0] + c.px[1]) / 2 + 1 });
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "Week 2");
  p.fire(hit, "pointerleave");
  assert.equal(f.querySelector(".bc-tip").hidden, true);
  assert.equal(f.querySelector(".bc-cross").hasAttribute("hidden"), true);
  assert.equal(f.querySelectorAll(".bc-hot").length, 0);
});

test("the tooltip uses x.tips when the spec has them and keeps the right edge inside", () => {
  const c = chart({ title: "t" });
  const spec = JSON.parse(JSON.stringify(c.spec));
  spec.x.tips = ["Mon 1", "Tue 2", "Wed 3", "Thu 4"];
  const p = load(page(chart({ title: "t", spec }).html));
  const f = p.fig(), tip = f.querySelector(".bc-tip");
  Object.defineProperty(tip, "offsetWidth", { value: 200 });
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[3] });
  assert.equal(tip.firstChild.textContent, "Thu 4");
  assert.ok(parseFloat(tip.style.left) + 200 <= 1000, tip.style.left);
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  assert.equal(tip.style.left, "78px");
});

test("a gap (null) is skipped in the tooltip and has no hot point", () => {
  const { c, p } = lineChart({ values: [[10, null, 30, 40], [5, 15, 25, 35], [1, 2, 3, 4]] });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  assert.deepEqual(Array.from(f.querySelector(".bc-tip").children).slice(1).map((r) => r.textContent), ["$15.0k Beta", "$2.0k Gamma"]);
  assert.equal(f.querySelectorAll(".bc-hot").length, 2);
});

test("the value format has prefix, suffix and decimals", () => {
  const { c, p } = lineChart({ fmt: { d: 2, p: "EUR ", s: " m" }, values: [[1.234, 2], [3, 4]], names: ["A", "B"], labels: ["a", "b"] });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  assert.equal(Array.from(f.querySelector(".bc-tip").children)[1].textContent, "EUR 1.23 m A");
});

test("the tooltip key of a series is its palette token, a bad token falls back to the gray", () => {
  const c = chart({ title: "t" });
  const spec = JSON.parse(JSON.stringify(c.spec));
  spec.series[0].color = "accent";
  spec.series[1].color = "red;background:url(x)";
  spec.series[2].color = "s8";
  const p = load(page(chart({ title: "t", spec }).html));
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  const keys = Array.from(f.querySelectorAll(".bc-tip i")).map((i) => i.style.background);
  assert.deepEqual(keys, ["var(--bc-accent)", "var(--bc-ctx)", "var(--bc-s8)"]);
});

// ---------- keyboard and live region ----------

test("the keyboard moves the crosshair and the live region says it", () => {
  const { c, p } = lineChart();
  const f = p.fig(), hit = f.querySelector(".bc-hit"), tip = f.querySelector(".bc-tip");
  p.fire(hit, "focus");
  assert.equal(tip.firstChild.textContent, "Week 1");
  assert.equal(tip.getAttribute("aria-live"), "polite");
  const key = (k) => p.fire(hit, "keydown", { key: k });
  assert.equal(key("ArrowRight").defaultPrevented, true);
  assert.equal(tip.firstChild.textContent, "Week 2");
  key("ArrowRight"); key("ArrowRight"); key("ArrowRight");
  assert.equal(tip.firstChild.textContent, "Week 4");
  key("ArrowLeft");
  assert.equal(tip.firstChild.textContent, "Week 3");
  key("Home");
  assert.equal(tip.firstChild.textContent, "Week 1");
  key("ArrowLeft");
  assert.equal(tip.firstChild.textContent, "Week 1");
  key("End");
  assert.equal(tip.firstChild.textContent, "Week 4");
  assert.equal(p.fire(hit, "keydown", { key: "a" }).defaultPrevented, false);
  key("Escape");
  assert.equal(tip.hidden, true);
  p.fire(hit, "focus");
  p.fire(hit, "blur");
  assert.equal(tip.hidden, true);
});

test("the pointer does not make the live region talk", () => {
  const { c, p } = lineChart();
  const f = p.fig(), tip = f.querySelector(".bc-tip");
  p.fire(f.querySelector(".bc-hit"), "focus");
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[2] });
  assert.equal(tip.getAttribute("aria-live"), "off");
});

// ---------- legend ----------

test("a click on a legend entry hides the series and takes it out of the tooltip", () => {
  const { c, p } = lineChart();
  const f = p.fig();
  const lg = f.querySelector('.bc-lg[data-s="1"]');
  p.fire(lg, "click");
  assert.equal(lg.getAttribute("aria-pressed"), "false");
  assert.ok(lg.classList.contains("bc-off"));
  assert.ok(f.querySelector('.bc-s[data-s="1"]').classList.contains("bc-off"));
  assert.ok(f.querySelector('.bc-end[data-s="1"]').classList.contains("bc-off"));
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  assert.deepEqual(Array.from(f.querySelector(".bc-tip").children).slice(1).map((r) => r.textContent), ["$20.0k Alpha", "$2.0k Gamma"]);
  p.fire(lg, "click");
  assert.equal(lg.getAttribute("aria-pressed"), "true");
  assert.equal(f.querySelectorAll(".bc-off").length, 0);
});

test("hiding a series while the tooltip is open closes it", () => {
  const { c, p } = lineChart();
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  p.fire(f.querySelector(".bc-lg"), "click");
  assert.equal(f.querySelector(".bc-tip").hidden, true);
});

test("Enter and Space toggle a legend entry, other keys do not", () => {
  const { p } = lineChart();
  const f = p.fig(), lg = f.querySelector(".bc-lg");
  assert.equal(p.fire(lg, "keydown", { key: "Enter" }).defaultPrevented, true);
  assert.equal(lg.getAttribute("aria-pressed"), "false");
  assert.equal(p.fire(lg, "keydown", { key: " " }).defaultPrevented, true);
  assert.equal(lg.getAttribute("aria-pressed"), "true");
  assert.equal(p.fire(lg, "keydown", { key: "a" }).defaultPrevented, false);
  assert.equal(lg.getAttribute("aria-pressed"), "true");
});

// ---------- the axis ----------

const raw = (f) => Array.from(f.querySelectorAll(".bc-yaxis .bc-yt")).map((t) => t.textContent);
const labels = (f) => raw(f).map((t) => t.replace(/[^\d.]/g, ""));

test("the axis follows the visible series: scale, ticks, lines, points and end labels", () => {
  const { c, p } = lineChart();
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  p.settle();
  const ax = niceAxis(0, 4, true);
  assert.deepEqual(labels(f), ["0", "1", "2", "3", "4"].map((t) => t));
  const Y = (v) => Y1 - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0);
  const d = f.querySelector('.bc-line[data-s="2"]').getAttribute("d");
  assert.equal(d, c.spec.x.px.map((x, i) => `${i ? "L" : "M"}${x.toFixed(1)} ${Y([1, 2, 3, 4][i]).toFixed(1)}`).join(""));
  const dot = f.querySelector('.bc-dot[data-s="2"][data-i="3"]');
  near(+dot.getAttribute("cy"), Y(4));
  const end = f.querySelector('.bc-end[data-s="2"]');
  near(+end.getAttribute("y"), Y(4) + 4);
  assert.equal(f.querySelectorAll(".bc-grid .bc-gl").length, 5);
  near(+f.querySelectorAll(".bc-grid .bc-gl")[4].getAttribute("d").match(/ ([\d.]+)H/)[1], Y0);
  assert.equal(f.querySelector(".bc-note").hasAttribute("hidden"), false);
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  p.settle();
  assert.equal(f.querySelector(".bc-note").hasAttribute("hidden"), true);
  assert.deepEqual(labels(f), ["0", "10", "20", "30", "40"]);
});

test("tick labels get as many decimals as the step needs", () => {
  const { p } = lineChart({ values: [[0.5, 1.2], [0.1, 0.3]], names: ["a", "b"], labels: ["x", "y"], fmt: { d: 0, p: "", s: "" } });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.settle();
  assert.deepEqual(labels(f), ["0.00", "0.05", "0.10", "0.15", "0.20", "0.25", "0.30"]);
});

test("the tick labels use the prefix and suffix of the format", () => {
  const { p } = lineChart({ fmt: { d: 0, p: "$", s: "k" } });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.settle();
  assert.ok(raw(f).every((t) => /^\$\d+k$/.test(t)), raw(f).join());
});

test("a series with only zero values and all series hidden do not break the axis", () => {
  const { p } = lineChart({ values: [[0, 0], [0, 0]], names: ["a", "b"], labels: ["x", "y"] });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  p.settle();
  assert.equal(p.errors.length, 0);
  assert.ok(labels(f).length >= 2);
  assert.ok(labels(f).every((t) => t.indexOf("NaN") < 0 && t.indexOf("Infinity") < 0));
});

test("the axis moves in about 200 ms and a new click takes over", () => {
  const { p } = lineChart();
  const f = p.fig();
  const dot = () => +f.querySelector('.bc-dot[data-s="2"][data-i="3"]').getAttribute("cy");
  const before = dot();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  assert.equal(p.env.frames.length > 0, true);
  const first = p.env.frames.splice(0);
  first.forEach((fn) => fn(1000));
  const second = p.env.frames.splice(0);
  second.forEach((fn) => fn(1100));
  const mid = dot();
  assert.ok(mid < before && mid > Y0, `${mid}`);
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.settle();
  assert.deepEqual(labels(f), ["0", "10", "20", "30", "40"]);
});

test("reduced motion: the axis jumps, no animation frame is asked", () => {
  const c = chart();
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  assert.equal(p.env.frames.length, 0);
  assert.deepEqual(labels(f), ["0", "1", "2", "3", "4"]);
});

test("hiding a series that does not change the scale redraws without a jump", () => {
  const { p } = lineChart();
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="2"]'), "click");
  p.settle();
  assert.deepEqual(labels(f), ["0", "10", "20", "30", "40"]);
});

// ---------- bars and histogram ----------

test("bars: hover lists the series, the legend click re-scales and the groups keep their place", () => {
  const c = chart({ type: "bar", labels: ["A", "B", "C", "D"] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  const bar = (s, i) => f.querySelector(`.bc-bar[data-s="${s}"][data-i="${i}"]`);
  const x0 = bar(2, 3).getAttribute("x");
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  const ax = niceAxis(0, 4, true);
  const Y = (v) => Y1 - (v / ax.max) * (Y1 - Y0);
  near(+bar(2, 3).getAttribute("y"), Y(4));
  near(+bar(2, 3).getAttribute("height"), Y1 - Y(4));
  assert.equal(bar(2, 3).getAttribute("x"), x0);
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[3] });
  assert.equal(f.querySelector(".bc-tip").firstChild.textContent, "D");
  assert.ok(bar(2, 3).classList.contains("bc-hot"));
  assert.equal(f.querySelectorAll(".bc-hot").length, 1);
});

test("histogram behaves as a bar chart", () => {
  const c = chart({ type: "histogram", names: ["Count"], values: [[3, 9, 6]], labels: ["0-1", "1-2", "2-3"], fmt: { d: 0, p: "", s: "" } });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  assert.deepEqual(tipText(f.querySelector(".bc-tip")), ["1-2", "9 Count"]);
});

// ---------- area ----------

test("area: after a re-scale the path is closed along the zero line", () => {
  const c = chart({ type: "area" });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  const d = f.querySelector('.bc-line[data-s="2"]').getAttribute("d");
  const back = c.px.map((x) => `L${x.toFixed(1)} ${Y1.toFixed(1)}`).reverse().join("");
  assert.ok(d.endsWith(back + "Z"), d);
  assert.ok(d.startsWith(`M${c.px[0].toFixed(1)} `), d);
});

test("a gap starts a new sub path", () => {
  const c = chart({ values: [[10, null, 30, 40], [5, 15, 25, 35], [1, 2, 3, 4]] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="2"]'), "click");
  const d = f.querySelector('.bc-line[data-s="0"]').getAttribute("d");
  assert.equal((d.match(/M/g) || []).length, 2);
  assert.equal((d.match(/L/g) || []).length, 1);
});

// ---------- end labels ----------

test("end labels that would touch are pushed apart", () => {
  const c = chart({ values: [[10, 40], [10, 40.5], [10, 41]] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  const ys = Array.from(f.querySelectorAll(".bc-end")).map((e) => +e.getAttribute("y")).sort((a, b) => a - b);
  assert.ok(ys[1] - ys[0] >= 16 - 1e-6 && ys[2] - ys[1] >= 16 - 1e-6, ys.join());
});

// ---------- hostile text ----------

const HOSTILE = [
  "<script>window.pwned=1</script>",
  '"><img src=x onerror="window.pwned=2">',
  "' onload='window.pwned=3",
  "</script><script>window.pwned=4</script>",
  "javascript:window.pwned=5",
  "‮evil​",
  "<svg onload=window.pwned=6>",
  "x".repeat(100000),
];

test("hostile series names and labels only ever become text", () => {
  for (const bad of HOSTILE) {
    const c = chart({ names: [bad, "B"], values: [[1, 2], [3, 4]], labels: [bad, "two"], title: bad });
    const p = load(page(c.html), { reduce: true });
    const f = p.fig();
    const before = f.querySelectorAll("*").length;
    p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
    const tip = f.querySelector(".bc-tip");
    assert.equal(tip.firstChild.textContent, bad);
    assert.equal(tip.children[1].lastChild.textContent, bad);
    p.fire(f.querySelector(".bc-lg"), "click");
    p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
    assert.equal(p.w.pwned, undefined);
    assert.equal(f.querySelectorAll("img, script:not(.bc-spec), iframe, object, embed, a").length, 0);
    assert.equal(f.querySelectorAll("script").length, 1);
    const handlers = Array.from(f.querySelectorAll("*")).filter((e) => Array.from(e.attributes).some((a) => /^on/i.test(a.name)));
    assert.equal(handlers.length, 0);
    assert.ok(f.querySelectorAll("*").length >= before - 1);
  }
});

test("a hostile spec value cannot reach an attribute or an element", () => {
  const c = chart({ title: "t" });
  const spec = JSON.parse(JSON.stringify(c.spec));
  spec.y.fmt = { d: "9;x", p: '"><img src=x onerror=window.pwned=7>', s: "<b>" };
  spec.series[0].values = [{ toString: 1 }, "1e999", "<img>", 4];
  const p = load(page(chart({ title: "t", spec }).html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  p.fire(f.querySelector(".bc-lg"), "click");
  assert.equal(p.w.pwned, undefined);
  assert.equal(f.querySelectorAll("img").length, 0);
  assert.equal(p.errors.length, 0);
});

// ---------- export ----------

const FONT = { 400: "AAAA", 600: "BBBB" };

async function exportFile(p, act) {
  const f = p.fig();
  p.fire(f.querySelector(`.bc-btn[data-act="${act}"]`), "click");
  // the png path loads an image first
  const img = p.env.created.filter((e) => e.tagName === "IMG").pop();
  if (img && typeof img.onload === "function") img.onload();
  await new Promise((r) => setTimeout(r, 0));
}

test("export SVG: a download of the live svg with colors, no script, no hover layer, font embedded", async () => {
  const c = chart({ title: "Revenue by week / 2026!" });
  const p = load(page(c.html), { font: FONT });
  const f = p.fig();
  // jsdom does not pass custom properties down from the page, a browser does (the browser test covers that)
  const root = f.querySelector(".bc-svg");
  root.style.setProperty("--bc-s1", "#2a78d6");
  root.style.setProperty("--bc-s2", "#eb6834");
  p.fire(f.querySelector('.bc-lg[data-s="2"]'), "click");
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  await exportFile(p, "svg");
  assert.equal(p.env.clicks.length, 1);
  assert.match(p.env.clicks[0].download, /^[A-Za-z0-9-]+\.svg$/);
  assert.equal(p.env.clicks[0].download, "revenue-by-week-2026.svg");
  assert.equal(p.env.blobs.length, 1);
  const text = await p.env.blobs[0].text();
  assert.equal(p.env.blobs[0].type, "image/svg+xml");
  assert.ok(!/var\(/.test(text), "variables left");
  assert.ok(text.includes('stroke="#2a78d6"'), "color replaced");
  assert.ok(text.includes('fill="#fcfcfb"'), "fallback used when the page sets no value");
  assert.ok(!/<script/.test(text));
  assert.ok(!text.includes("bc-hit") && !text.includes("bc-cross"));
  assert.ok(!text.includes("bc-off") || text.includes('opacity="0.35"'));
  assert.ok(!/data-s="2"[^>]*class="bc-line"|class="bc-line" data-s="2"/.test(text), "hidden series is still in the file");
  assert.ok(/@font-face/.test(text) && text.includes("AAAA") && text.includes("BBBB"));
  assert.ok(text.includes("Gamma"), "the entry of a hidden series stays in the legend");
  assert.deepEqual(p.env.fetched, []);
  assert.equal(p.env.revoked.length, 0, "revoked after the download has started");
  await new Promise((r) => setTimeout(r, 1100));
  assert.equal(p.env.revoked.length, 1);
});

test("export SVG without the font file still works and adds no font face", async () => {
  const p = load(page(chart().html));
  await exportFile(p, "svg");
  const text = await p.env.blobs[0].text();
  assert.ok(!/@font-face/.test(text));
});

test("export keeps nothing of the page: no time, address or user data", async () => {
  const p = load(page(chart().html), { font: FONT });
  await exportFile(p, "svg");
  const text = await p.env.blobs[0].text();
  const stripped = text
    .replace('xmlns="http://www.w3.org/2000/svg"', "")
    .replace(
      "/* Inter, Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter), SIL Open Font License 1.1 (http://scripts.sil.org/OFL) */",
      "",
    );
  assert.ok(!/example\.test|https?:|data-beanie|bc-spec|<metadata|<desc/.test(stripped));
});

test("export PNG: the svg goes through a data URL into a 2x canvas and out as a download", async () => {
  const p = load(page(chart().html), { font: FONT });
  await exportFile(p, "png");
  const img = p.env.created.filter((e) => e.tagName === "IMG").pop();
  assert.ok(img.src.startsWith("data:image/svg+xml;"), img.src.slice(0, 30));
  assert.equal(p.env.canvas.el.width, 2000);
  assert.equal(p.env.canvas.el.height, 1080);
  assert.equal(p.env.canvas.calls.length, 1);
  assert.equal(p.env.canvas.calls[0][0], img);
  assert.equal(p.env.clicks.length, 1);
  assert.match(p.env.clicks[0].download, /\.png$/);
  assert.equal(p.env.blobs[0].type, "image/png");
  assert.ok(p.env.clicks[0].href.startsWith("blob:"));
  assert.deepEqual(p.env.fetched, []);
});

test("export PNG: an image that does not load, or a missing canvas, does nothing and throws nothing", async () => {
  const p = load(page(chart().html));
  p.fire(p.fig().querySelector('.bc-btn[data-act="png"]'), "click");
  const img = p.env.created.filter((e) => e.tagName === "IMG").pop();
  img.onerror();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(p.env.clicks.length, 0);
  assert.equal(p.errors.length, 0);
  const q = load(page(chart().html));
  q.env.noContext = true;
  q.fire(q.fig().querySelector('.bc-btn[data-act="png"]'), "click");
  const im2 = q.env.created.filter((e) => e.tagName === "IMG").pop();
  im2.onload();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(q.env.clicks.length, 0);
});

test("export file name: from the title, the id when the title has no letters", async () => {
  const p = load(page(chart({ title: "../../etc/passwd" }).html));
  await exportFile(p, "svg");
  assert.equal(p.env.clicks[0].download, "etc-passwd.svg");
  const q = load(page(chart({ title: "!!!" }).html));
  await exportFile(q, "svg");
  assert.equal(q.env.clicks[0].download, "bc-0a1b2c3d.svg");
});

test("two clicks on export make two files and revoke both", async () => {
  const p = load(page(chart().html));
  await exportFile(p, "svg");
  await exportFile(p, "svg");
  await new Promise((r) => setTimeout(r, 1100));
  assert.equal(p.env.blobs.length, 2);
  assert.equal(p.env.revoked.length, 2);
});

test("the script touches no storage, cookie or network while it works", async () => {
  const c = chart();
  const p = load(page(c.html));
  const w = p.w;
  const writes = [];
  for (const name of ["localStorage", "sessionStorage"]) {
    Object.defineProperty(w, name, { get() { writes.push(name); throw new Error(name); } });
  }
  Object.defineProperty(w.document, "cookie", { get() { writes.push("cookie"); return ""; }, set() { writes.push("cookie"); } });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  p.fire(f.querySelector(".bc-lg"), "click");
  p.settle();
  await exportFile(p, "svg");
  await exportFile(p, "png");
  assert.deepEqual(writes, []);
  assert.deepEqual(p.env.fetched, []);
});

// ---------- data floor, odd specs, odd pages ----------

function withSpec(patch, over) {
  const base = chart(over || { title: "x" });
  const spec = JSON.parse(JSON.stringify(base.spec));
  patch(spec);
  return { base, html: chart(Object.assign({ title: "x", spec }, over || {})).html };
}

test("floor data: the axis does not start at zero and follows the visible range", () => {
  const { base, html } = withSpec((s) => {
    s.y.floor = "data";
    s.series[0].values = [100, 120, 110, 130];
    s.series[1].values = [900, 950, 980, 1000];
    s.y.min = 100; s.y.max = 1000;
  });
  const p = load(page(html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="2"]'), "click");
  const ax = niceAxis(100, 130, false);
  assert.equal(ax.min, 100);
  assert.deepEqual(labels(f).map(Number), [100, 105, 110, 115, 120, 125, 130].filter((v) => v >= ax.min && v <= ax.max));
  const Yd = (v) => Y1 - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0);
  near(+f.querySelector('.bc-dot[data-s="0"][data-i="3"]').getAttribute("cy"), Yd(130));
  // all hidden in data mode: no crash, no NaN
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  assert.equal(p.errors.length, 0);
  assert.ok(raw(f).every((t) => t.indexOf("NaN") < 0));
});

test("a spec with series of the wrong length, bad numbers or an empty scale is not started", () => {
  const cases = [
    (s) => { s.series[1].values = [1, 2]; },
    (s) => { s.x.px[1] = "left"; },
    (s) => { s.plot.y0 = "top"; },
    (s) => { s.y.max = s.y.min; },
    (s) => { s.w = 0; },
    (s) => { s.series = []; },
    (s) => { s.x.px = []; s.series.forEach((q) => { q.values = []; }); },
  ];
  cases.forEach((patch, i) => {
    const { html } = withSpec(patch);
    const p = load(page(html));
    assert.equal(started(p), false, "case " + i);
    assert.equal(p.errors.length, 0, "case " + i);
  });
});

test("a series that is all gaps has no end label move and no tooltip row", () => {
  const { base, html } = withSpec((s) => { s.series[2].values = [null, null, null, null]; });
  const p = load(page(html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: base.px[0] });
  assert.equal(Array.from(f.querySelector(".bc-tip").children).length, 3);
  p.fire(f.querySelector('.bc-lg[data-s="0"]'), "click");
  assert.equal(p.errors.length, 0);
});

test("a bar with a gap has no height", () => {
  const c = chart({ type: "bar", values: [[10, null, 30, 40], [5, 15, 25, 35], [1, 2, 3, 4]] });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  const gap = f.querySelector('.bc-bar[data-s="0"][data-i="1"]');
  assert.equal(+gap.getAttribute("height"), 0);
});

test("without labels the tooltip header is empty and the values still show", () => {
  const { base, html } = withSpec((s) => { delete s.x.labels; });
  const p = load(page(html));
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: base.px[0] });
  const tip = f.querySelector(".bc-tip");
  assert.equal(tip.firstChild.textContent, "");
  assert.equal(tip.children.length, 4);
});

test("with every series hidden the tooltip stays closed", () => {
  const { c, p } = lineChart();
  const f = p.fig();
  f.querySelectorAll(".bc-lg").forEach((lg) => p.fire(lg, "click"));
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[1] });
  assert.equal(f.querySelector(".bc-tip").hidden, true);
  assert.equal(f.querySelector(".bc-cross").hasAttribute("hidden"), true);
});

test("a figure without optional parts still works (no note, no grid templates, no cross)", () => {
  const c = chart();
  const stripped = c.html
    .replace(/<text class="bc-note"[^>]*>[^<]*<\/text>/, "")
    .replace(/<path class="bc-gl"[^>]*\/>/g, "")
    .replace(/<line class="bc-cross"[^>]*\/>/, "");
  const p = load(page(stripped), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector(".bc-hit"), "pointermove", { clientX: c.px[0] });
  p.fire(f.querySelector(".bc-lg"), "click");
  assert.equal(p.errors.length, 0);
  assert.equal(f.querySelector(".bc-tip").hidden, true);
});

test("the export of a figure without title and id falls back to chart, without a viewBox it stays off", async () => {
  const c = chart({ title: "" });
  const p = load(page(c.html.replace(' id="bc-0a1b2c3d"', "").replace(/<title[^>]*>.*?<\/title>/, "")));
  await exportFile(p, "svg");
  assert.equal(p.env.clicks[0].download, "chart.svg");
  const q = load(page(c.html.replace(/viewBox="[^"]*"/, "")));
  assert.equal(q.fig().querySelector(".bc-tools").hasAttribute("hidden"), true);
  const r = load(page(c.html.replace(/viewBox="[^"]*"/, 'viewBox="0 0 0 0"')));
  assert.equal(r.fig().querySelector(".bc-tools").hasAttribute("hidden"), true);
});

test("a color variable with no value and no fallback becomes empty, a figure without export tools is left alone", async () => {
  const c = chart();
  const p = load(page(c.html.replace('fill="var(--bc-surface,#fcfcfb)"', 'fill="var(--bc-nothing)"')));
  await exportFile(p, "svg");
  const text = await p.env.blobs[0].text();
  assert.ok(text.includes('fill=""'));
  const q = load(page(chart({ tools: false }).html));
  assert.equal(q.errors.length, 0);
});

// ---------- negative values with a zero floor ----------

test("negative values keep their room below zero and bars start at the zero line", () => {
  const c = chart({ type: "bar", names: ["A", "B"], values: [[-8, 4, 12], [3, -2, 6]], labels: ["a", "b", "c"], fmt: { d: 0, p: "", s: "" } });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  const ax = niceAxis(-8, 12, true);
  assert.ok(ax.min < 0);
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  const Y = (v) => Y1 - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0);
  const neg = f.querySelector('.bc-bar[data-s="0"][data-i="0"]');
  near(+neg.getAttribute("y"), Y(0));
  near(+neg.getAttribute("height"), Y(-8) - Y(0));
  const pos = f.querySelector('.bc-bar[data-s="0"][data-i="2"]');
  near(+pos.getAttribute("y"), Y(12));
  near(+pos.getAttribute("height"), Y(0) - Y(12));
  assert.deepEqual(raw(f).map(Number), (() => { const o = []; for (let i = 0; i <= Math.round((ax.max - ax.min) / ax.step); i++) o.push(ax.min + i * ax.step); return o; })());
});

test("a line that dips below zero is drawn on the extended axis", () => {
  const c = chart({ names: ["A"], values: [[-5, 5, 10, -10]], labels: ["a", "b", "c", "d"], fmt: { d: 0, p: "", s: "" } });
  const p = load(page(c.html), { reduce: true });
  const f = p.fig();
  const before = f.querySelector(".bc-line").getAttribute("d");
  p.fire(f.querySelector(".bc-lg"), "click");
  p.fire(f.querySelector(".bc-lg"), "click");
  assert.equal(f.querySelector(".bc-line").getAttribute("d"), before);
});

test("an enormous value cannot hang the axis", () => {
  const { html } = withSpec((s) => { s.series[0].values[1] = 1e308; });
  const p = load(page(html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  assert.equal(p.errors.length, 0);
  assert.ok(raw(f).length >= 2);
});

test("the largest number does not hang the axis either and the fallback scale is finite", () => {
  const { html } = withSpec((s) => { s.series[0].values[1] = 1.7976931348623157e308; });
  const p = load(page(html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  assert.equal(p.errors.length, 0);
  assert.ok(raw(f).every((t) => t.indexOf("NaN") < 0));
});

test("tiny values keep a real step: a few ticks, no endless grid", () => {
  for (const [scale, floor] of [[1e-11, "zero"], [1e-13, "zero"], [1e-13, "data"]]) {
    const { html } = withSpec((s) => {
      s.y.floor = floor;
      s.series.forEach((q) => { q.values = q.values.map((v) => v * scale); });
    });
    const p = load(page(html), { reduce: true });
    const f = p.fig();
    p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
    const n = f.querySelectorAll(".bc-grid .bc-gl").length;
    assert.ok(n >= 2 && n <= 7, `${scale} ${floor}: ${n} lines`);
    assert.ok(raw(f).every((t) => !/NaN|Infinity/.test(t)));
    assert.equal(p.errors.length, 0);
  }
});

test("a range too wide to measure draws a grid of the first tick only, no crash", () => {
  const { html } = withSpec((s) => { s.series[0].values[0] = -1.7976931348623157e308; s.series[0].values[1] = 1.7976931348623157e308; });
  const p = load(page(html), { reduce: true });
  const f = p.fig();
  p.fire(f.querySelector('.bc-lg[data-s="1"]'), "click");
  assert.equal(p.errors.length, 0);
  assert.ok(f.querySelectorAll(".bc-grid .bc-gl").length <= 13);
});
