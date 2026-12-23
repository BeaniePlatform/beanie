// Zoom (#503): the real output of beanie.charts (written to a folder by tests/charts/test_zoom.py)
// against the script. Positions are checked as numbers: the affine map of the window.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { load } = require("./harness");
const { page, niceAxis } = require("./fixture");

const DIR = process.env.BEANIE_ZOOM_PAGES;
const skip = DIR && fs.existsSync(DIR) ? false : "BEANIE_ZOOM_PAGES is not set";
const read = (n) => fs.readFileSync(path.join(DIR, n + ".html"), "utf8");

const near = (a, b, eps) => assert.ok(Math.abs(a - b) <= (eps || 0.06), `${a} is not near ${b}`);
const nums = (s) => (String(s).match(/-?\d+(\.\d+)?/g) || []).map(Number);

// a started chart with helpers; the layout box of the harness is 1000 x 540 client pixels
function open(name, opts) {
  const html = opts && opts.html ? opts.html : read(name);
  const p = load(page(html), { reduce: true });
  const fig = p.fig();
  const spec = JSON.parse(fig.querySelector("script.bc-spec").textContent);
  const svg = fig.querySelector(".bc-svg");
  const hit = fig.querySelector(".bc-hit");
  const cx = (u) => (u * 1000) / spec.w, cy = (v) => (v * 540) / spec.h;
  const ptr = (el, type, x, y, extra) => {
    const ev = new p.w.MouseEvent(type, Object.assign({ bubbles: true, cancelable: true, clientX: cx(x), clientY: cy(y) }, extra));
    if (extra && extra.pointerId !== undefined) Object.defineProperty(ev, "pointerId", { value: extra.pointerId });
    el.dispatchEvent(ev);
    return ev;
  };
  const z = {
    p, fig, spec, svg, hit,
    plot: spec.plot,
    ptr,
    drag(x0, y0, x1, y1, extra) {
      ptr(svg, "pointerdown", x0, y0, Object.assign({ button: 0, pointerId: 1 }, extra));
      ptr(svg, "pointermove", x1, y1, Object.assign({ pointerId: 1 }, extra));
      ptr(svg.ownerDocument, "pointerup", x1, y1, Object.assign({ pointerId: 1 }, extra));
    },
    wheel(dy, extra, x, y) {
      const ev = new p.w.WheelEvent("wheel", Object.assign({ bubbles: true, cancelable: true, deltaY: dy, clientX: cx(x === undefined ? (spec.plot.x0 + spec.plot.x1) / 2 : x), clientY: cy(y === undefined ? (spec.plot.y0 + spec.plot.y1) / 2 : y) }, extra));
      svg.dispatchEvent(ev);
      return ev;
    },
    key(key, extra) {
      return p.fire(hit, "keydown", Object.assign({ key }, extra));
    },
    btn(label) {
      return Array.from(fig.querySelectorAll(".bc-ztools .bc-btn")).find((b) => b.textContent === label);
    },
    q: (sel) => Array.from(fig.querySelectorAll(sel)),
    attr: (sel, a) => Array.from(fig.querySelectorAll(sel)).map((el) => el.getAttribute(a)),
    ytexts: () => Array.from(fig.querySelectorAll(".bc-yt")).map((t) => t.textContent),
    xtexts: () => Array.from(fig.querySelectorAll(".bc-xt")).map((t) => t.textContent),
    snap() {
      const out = {};
      for (const [sel, as] of [[".bc-line", ["d"]], [".bc-dot", ["cx", "cy"]], [".bc-bar", ["x", "y", "width", "height"]], [".bc-gl", ["d"]], [".bc-xt", ["x", "y"]], [".bc-yt", ["x", "y"]], [".bc-end", ["y"]], [".bc-hl", ["x", "width"]]]) {
        out[sel] = Array.from(fig.querySelectorAll(sel)).map((el) => as.map((a) => el.getAttribute(a)).join("|"));
      }
      out.texts = z.xtexts().concat(z.ytexts());
      return out;
    },
  };
  return z;
}

// the affine map of a window [u, v] onto [f0, f1]
const map = (val, u, v, f0, f1) => f0 + ((val - u) / (v - u)) * (f1 - f0);

const CATEGORY = ["line", "area", "area-stack", "area-percent", "bar", "bar-group", "bar-stack", "barh", "histogram"];
const POINTS = ["scatter", "bubble"];
const NONE = ["heatmap", "funnel", "multiples"];

// ---------- the buttons and the switch ----------

for (const name of CATEGORY.concat(POINTS)) {
  test(`${name}: three buttons under the chart, Reset only while zoomed`, { skip }, () => {
    const z = open(name);
    const labels = z.q(".bc-ztools .bc-btn").map((b) => b.textContent);
    assert.deepEqual(labels, ["Zoom in", "Zoom out", "Reset zoom"]);
    assert.equal(z.q(".bc-ztools")[0].hasAttribute("hidden"), false);
    assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), true);
    z.p.fire(z.btn("Zoom in"), "click");
    assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), false);
    z.p.fire(z.btn("Reset zoom"), "click");
    assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), true);
    assert.equal(z.p.errors.length, 0);
  });
}

for (const name of NONE) {
  test(`${name}: no zoom buttons and no zoom behavior`, { skip }, () => {
    const z = open(name);
    assert.equal(z.q(".bc-ztools").length, 0);
    const before = z.snap();
    const ev = z.wheel(-100, { ctrlKey: true }, 300, 200);
    assert.equal(ev.defaultPrevented, false);
    z.drag(100, 150, 400, 300);
    assert.equal(z.q(".bc-sel").length, 0);
    assert.deepEqual(z.snap(), before);
  });
}

test("zoom=False: no buttons, no brush, the wheel is left to the page", { skip }, () => {
  for (const name of ["line", "scatter"]) {
    const html = read(name + "-nozoom");
    const z = open(name, { html });
    assert.equal(z.fig.getAttribute("data-zoom"), "off");
    assert.equal(z.q(".bc-ztools").length, 0);
    const before = z.snap();
    assert.equal(z.wheel(-100, { ctrlKey: true }).defaultPrevented, false);
    z.drag(z.plot.x0 + 50, z.plot.y0 + 20, z.plot.x0 + 300, z.plot.y0 + 100);
    z.key("+");
    z.key("0");
    assert.deepEqual(z.snap(), before, name);
    assert.equal(z.q(".bc-sel").length, 0);
  }
});

// ---------- categories: line, area, bar ----------

test("line: a drag zooms to the selected width, every x position follows the affine map", { skip }, () => {
  const z = open("line-one");
  const px = z.spec.x.px, { x0, x1, y0, y1 } = z.plot;
  const dots0 = z.attr(".bc-dot", "cx").map(Number);
  const u = px[4] - 3, v = px[11] + 3;
  z.drag(u, y0 + 10, v, y1 - 10);
  z.q(".bc-dot").forEach((d, i) => near(+d.getAttribute("cx"), map(px[i], u, v, x0, x1)));
  const d = z.attr(".bc-line", "d")[0];
  const m = nums(d.split("L")[1]);
  near(m[0], map(px[1], u, v, x0, x1));
  assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), false);
  assert.notDeepEqual(z.attr(".bc-dot", "cx").map(Number), dots0);
});

test("line: the selection is drawn while dragging and gone after", { skip }, () => {
  const z = open("line-one");
  const { x0, y0, y1 } = z.plot;
  z.ptr(z.svg, "pointerdown", x0 + 50, y0 + 10, { button: 0, pointerId: 1 });
  z.ptr(z.svg, "pointermove", x0 + 200, y1 - 10, { pointerId: 1 });
  const sel = z.q(".bc-sel");
  assert.equal(sel.length, 1);
  near(+sel[0].getAttribute("x"), x0 + 50);
  near(+sel[0].getAttribute("width"), 150);
  near(+sel[0].getAttribute("y"), y0, 0.1);
  near(+sel[0].getAttribute("height"), y1 - y0, 0.1);
  z.ptr(z.svg.ownerDocument, "pointerup", x0 + 200, y1 - 10, { pointerId: 1 });
  assert.equal(z.q(".bc-sel").length, 0);
});

test("line: the value axis follows the points inside the window", { skip }, () => {
  const z = open("line-one");
  const s = z.spec, vals = s.series[0].values, px = s.x.px;
  const fullTop = Math.max(...vals);
  const u = px[0] + 1, v = px[7] + 2;
  z.drag(u, s.plot.y0 + 10, v, s.plot.y1 - 10);
  const inside = vals.slice(0, 8);
  const ax = niceAxis(0, Math.max(...inside), true);
  const labels = z.ytexts().map((t) => parseFloat(t.replace(/[^0-9.\-]/g, "")));
  near(Math.max(...labels), ax.max, 1e-6);
  assert.ok(Math.max(...inside) < fullTop);
});

test("line: x labels come from the visible points, at least two, thinned, as text", { skip }, () => {
  const z = open("line-one");
  const s = z.spec, px = s.x.px;
  const before = z.xtexts();
  z.drag(px[3] - 1, s.plot.y0 + 5, px[12] + 1, s.plot.y1 - 5);
  const now = z.xtexts();
  assert.ok(now.length >= 2 && now.length <= 8, String(now.length));
  now.forEach((t) => assert.ok(s.x.labels.slice(3, 13).includes(t), t));
  assert.notDeepEqual(now, before);
  z.q(".bc-xt").forEach((t) => {
    const x = +t.getAttribute("x");
    assert.ok(x >= s.plot.x0 - 0.5 && x <= s.plot.x1 + 0.5, "label inside the plot: " + x);
  });
});

test("line: reset gives back the first drawing exactly (button, Escape, double click, key 0)", { skip }, () => {
  for (const how of ["button", "escape", "dblclick", "zero"]) {
    const z = open("line");
    const first = z.snap();
    z.drag(z.spec.x.px[2], z.plot.y0 + 5, z.spec.x.px[9], z.plot.y1 - 5);
    assert.notDeepEqual(z.snap(), first);
    if (how === "button") z.p.fire(z.btn("Reset zoom"), "click");
    if (how === "escape") z.key("Escape");
    if (how === "dblclick") z.ptr(z.svg, "dblclick", z.plot.x0 + 100, z.plot.y0 + 50);
    if (how === "zero") z.key("0");
    assert.deepEqual(z.snap(), first, how);
    assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), true);
  }
});

test("a short drag does nothing, a click is still a click", { skip }, () => {
  const z = open("line");
  const first = z.snap(), { x0, y0 } = z.plot;
  z.drag(x0 + 100, y0 + 20, x0 + 103, y0 + 60);
  assert.deepEqual(z.snap(), first);
  assert.equal(z.q(".bc-sel").length, 0);
});

test("a drag over fewer than two points does nothing", { skip }, () => {
  const z = open("line");
  const first = z.snap(), px = z.spec.x.px;
  const u = px[5] - 1, v = px[5] + 1;
  assert.ok(v - u >= 2);
  z.drag(u + 0.2, z.plot.y0 + 10, u + 8, z.plot.y1 - 10);
  assert.deepEqual(z.snap(), first);
});

test("a drag from outside the plot, a right button drag and a drag out of the plot", { skip }, () => {
  const z = open("line");
  const first = z.snap(), { x0, x1, y0, y1 } = z.plot;
  z.drag(x0 - 40, y0 + 10, x0 + 200, y1 - 10);
  assert.deepEqual(z.snap(), first, "starts left of the plot");
  z.drag(x0 + 100, y0 + 10, x0 + 300, y1 - 10, { button: 2 });
  assert.deepEqual(z.snap(), first, "right button");
  z.drag(x0 + 100, y0 + 10, x1 + 300, y1 - 10);
  assert.notDeepEqual(z.snap(), first, "the selection stops at the edge of the plot");
  near(+z.attr(".bc-dot", "cx").slice(-1)[0], map(z.spec.x.px.slice(-1)[0], x0 + 100, x1, x0, x1));
});

test("the plain wheel scrolls the page, Ctrl or Command and the wheel zoom around the pointer", { skip }, () => {
  const z = open("line");
  const first = z.snap();
  assert.equal(z.wheel(-100).defaultPrevented, false);
  assert.deepEqual(z.snap(), first);
  const { x0, x1 } = z.plot, at = x0 + (x1 - x0) / 4, px = z.spec.x.px;
  const ev = z.wheel(-100, { ctrlKey: true }, at);
  assert.equal(ev.defaultPrevented, true);
  const win = (x1 - x0) / 1.25, a = at - (at - x0) / 1.25;
  z.q(".bc-dot").forEach((d) => near(+d.getAttribute("cx"), map(px[+d.getAttribute("data-i")], a, a + win, x0, x1)));
  const ev2 = z.wheel(-100, { metaKey: true }, at);
  assert.equal(ev2.defaultPrevented, true);
  z.wheel(100, { ctrlKey: true }, at);
  z.wheel(100, { ctrlKey: true }, at);
  assert.deepEqual(z.snap(), first, "out of the full window is the first drawing");
});

test("buttons: zoom in by 1.5 around the middle, zoom out comes back, never past the full chart", { skip }, () => {
  const z = open("line");
  const first = z.snap(), { x0, x1 } = z.plot, px = z.spec.x.px, mid = (x0 + x1) / 2, half = (x1 - x0) / 1.5 / 2;
  z.p.fire(z.btn("Zoom in"), "click");
  z.q(".bc-dot").forEach((d) => near(+d.getAttribute("cx"), map(px[+d.getAttribute("data-i")], mid - half, mid + half, x0, x1)));
  z.p.fire(z.btn("Zoom out"), "click");
  assert.deepEqual(z.snap(), first);
  z.p.fire(z.btn("Zoom out"), "click");
  assert.deepEqual(z.snap(), first);
  assert.equal(z.btn("Reset zoom").hasAttribute("hidden"), true);
});

test("zoom in stops when fewer than two points would be left", { skip }, () => {
  const z = open("line");
  for (let i = 0; i < 40; i++) z.p.fire(z.btn("Zoom in"), "click");
  const xs = z.attr(".bc-dot", "cx").map(Number), { x0, x1 } = z.plot;
  assert.ok(xs.filter((x) => x >= x0 - 0.1 && x <= x1 + 0.1).length >= 2);
});

test("keys: + zooms in, - zooms out, 0 resets, Shift and the arrows pan, the arrows still move the cursor", { skip }, () => {
  const z = open("line");
  const first = z.snap();
  z.p.fire(z.hit, "focus");
  z.key("+");
  const zoomed = z.snap();
  assert.notDeepEqual(zoomed, first);
  z.key("=");
  assert.notDeepEqual(z.snap(), zoomed, "= is + without Shift");
  z.key("-");
  z.key("-");
  assert.deepEqual(z.snap(), first);
  z.key("+");
  const a = z.attr(".bc-dot", "cx").map(Number);
  z.key("ArrowRight", { shiftKey: true });
  const b = z.attr(".bc-dot", "cx").map(Number);
  assert.ok(b[0] < a[0], "the window moved right, the marks moved left");
  for (let i = 0; i < 12; i++) z.key("ArrowLeft", { shiftKey: true });
  const c = z.attr(".bc-dot", "cx").map(Number);
  assert.ok(c[0] >= z.plot.x0 - 0.1, "the window stays inside the chart");
  const tip = z.fig.querySelector(".bc-tip");
  z.key("ArrowRight");
  assert.equal(tip.hidden, false, "the crosshair still moves");
  z.key("0");
  assert.deepEqual(z.snap(), first);
});

test("the cursor stays inside the window and shows the point under it", { skip }, () => {
  const z = open("line-one");
  const px = z.spec.x.px, { y0, y1 } = z.plot;
  z.drag(px[5] - 1, y0 + 10, px[10] + 1, y1 - 10);
  const hit = z.hit;
  z.ptr(hit, "pointermove", map(px[7], px[5] - 1, px[10] + 1, z.plot.x0, z.plot.x1), y0 + 30);
  const tip = z.fig.querySelector(".bc-tip");
  assert.equal(tip.hidden, false);
  assert.ok(tip.textContent.includes(z.spec.x.tips[7]), tip.textContent);
  const cross = z.fig.querySelector(".bc-cross");
  near(+cross.getAttribute("x1"), map(px[7], px[5] - 1, px[10] + 1, z.plot.x0, z.plot.x1));
  z.p.fire(hit, "focus");
  z.key("Home");
  assert.ok(z.fig.querySelector(".bc-tip").textContent.includes(z.spec.x.tips[5]), "Home is the first point of the window");
  z.key("End");
  assert.ok(z.fig.querySelector(".bc-tip").textContent.includes(z.spec.x.tips[10]), "End is the last point of the window");
});

test("shift and drag pans the window by the distance", { skip }, () => {
  const z = open("line-one");
  const px = z.spec.x.px, { x0, x1, y0, y1 } = z.plot;
  const u = px[4], v = px[12];
  z.drag(u, y0 + 10, v, y1 - 10);
  const before = z.attr(".bc-dot", "cx").map(Number);
  const dx = 40;
  z.drag(300, y0 + 40, 300 + dx, y0 + 40, { shiftKey: true });
  const after = z.attr(".bc-dot", "cx").map(Number);
  after.forEach((x, i) => near(x, before[i] + dx, 0.2));
  assert.equal(z.q(".bc-sel").length, 0);
});

test("legend: hiding a series while zoomed keeps the window and rescales to the inside", { skip }, () => {
  const z = open("line");
  const first = z.snap(), px = z.spec.x.px;
  z.drag(px[2], z.plot.y0 + 10, px[9], z.plot.y1 - 10);
  const zoomed = z.attr(".bc-dot", "cx").map(Number);
  const lg = z.q(".bc-lg")[0];
  z.p.fire(lg, "click");
  assert.deepEqual(z.attr(".bc-dot", "cx").map(Number), zoomed);
  z.p.fire(lg, "click");
  z.key("0");
  assert.deepEqual(z.snap(), first);
});

test("an area chart: the path of the area follows the window and closes", { skip }, () => {
  const z = open("area");
  const px = z.spec.x.px, { x0, x1 } = z.plot;
  z.drag(px[3], z.plot.y0, px[10], z.plot.y1);
  const d = z.attr(".bc-line", "d")[0];
  assert.ok(/Z$/.test(d.trim()) || /Z/.test(d));
  near(nums(d)[0], map(px[0], px[3], px[10], x0, x1), 0.1);
});

test("stacked and percent charts: the axis follows the visible window", { skip }, () => {
  for (const name of ["area-stack", "bar-stack"]) {
    const z = open(name);
    const px = z.spec.x.px;
    const before = z.ytexts();
    // the stacked totals of the area grow, those of the bars fall: take the end where the total is smaller
    const [a, b] = name === "area-stack" ? [0, 2] : [px.length - 3, px.length - 1];
    z.drag(px[a] + (a ? -3 : 1), z.plot.y0 + 5, px[b] + 2, z.plot.y1 - 5);
    assert.notDeepEqual(z.ytexts(), before, name);
  }
  const z = open("area-percent");
  const before = z.ytexts();
  z.drag(z.spec.x.px[0] + 1, z.plot.y0 + 5, z.spec.x.px[8] + 2, z.plot.y1 - 5);
  assert.deepEqual(z.ytexts(), before, "percent keeps 0 to 100");
});

// ---------- bars ----------

test("bar: x and width scale by the window, the value axis follows the visible bars", { skip }, () => {
  const z = open("bar");
  const px = z.spec.x.px, { x0, x1, y0, y1 } = z.plot, bw = z.spec.bars.w;
  const x00 = z.attr(".bc-bar", "x").map(Number), w00 = z.attr(".bc-bar", "width").map(Number);
  const u = px[1] - 5, v = px[5] + 5;
  z.drag(u, y0 + 5, v, y1 - 5);
  const f = (x1 - x0) / (v - u);
  z.q(".bc-bar").forEach((b, i) => {
    near(+b.getAttribute("x"), map(x00[i], u, v, x0, x1), 0.1);
    near(+b.getAttribute("width"), w00[i] * f, 0.1);
  });
  assert.ok(bw > 0);
  const vals = z.spec.series[0].values.slice(1, 6);
  const ax = niceAxis(0, Math.max(...vals), true);
  const top = Math.max(...z.ytexts().map((t) => parseFloat(t)));
  near(top, ax.max, 1e-6);
  z.key("0");
  z.q(".bc-bar").forEach((b, i) => assert.equal(+b.getAttribute("x"), x00[i]));
});

test("barh: the category axis is vertical, y and height scale", { skip }, () => {
  const z = open("barh");
  const px = z.spec.x.px, { x0, x1, y0, y1 } = z.plot;
  const y00 = z.attr(".bc-bar", "y").map(Number), h00 = z.attr(".bc-bar", "height").map(Number);
  const u = px[1] - 4, v = px[4] + 4;
  z.drag(x0 + 5, u, x1 - 5, v);
  const f = (y1 - y0) / (v - u);
  z.q(".bc-bar").forEach((b, i) => {
    near(+b.getAttribute("y"), map(y00[i], u, v, y0, y1), 0.1);
    near(+b.getAttribute("height"), h00[i] * f, 0.1);
  });
  const labels = z.xtexts();
  assert.ok(labels.length >= 2);
  z.p.fire(z.btn("Reset zoom"), "click");
  z.q(".bc-bar").forEach((b, i) => assert.equal(+b.getAttribute("y"), y00[i]));
});

test("histogram: the bins move and the edge labels stay under their edges", { skip }, () => {
  const z = open("histogram");
  const { x0, x1, y0, y1 } = z.plot;
  const xt0 = z.q(".bc-xt").map((t) => ({ x: +t.getAttribute("x"), s: t.textContent }));
  const u = x0 + 100, v = x0 + 400;
  z.drag(u, y0 + 5, v, y1 - 5);
  z.q(".bc-xt").forEach((t, i) => {
    near(+t.getAttribute("x"), map(xt0[i].x, u, v, x0, x1), 0.1);
    assert.equal(t.textContent, xt0[i].s);
  });
  z.key("0");
  z.q(".bc-xt").forEach((t, i) => assert.equal(+t.getAttribute("x"), xt0[i].x));
});

test("bar: the end of a window that cuts a bar clips it (the clip path is on the plot group)", { skip }, () => {
  const z = open("bar");
  const g = z.fig.querySelector(".bc-plot");
  assert.ok(/url\(#.+-c\)/.test(g.getAttribute("clip-path")));
});

// ---------- scatter and bubble ----------

for (const name of POINTS) {
  test(`${name}: a rectangle selects x and y, every dot follows the affine map, outside dots are hidden`, { skip }, () => {
    const z = open(name);
    const s = z.spec, { x0, x1, y0, y1 } = s.plot, pad = s.pad;
    const cx0 = z.attr(".bc-dot", "cx").map(Number), cy0 = z.attr(".bc-dot", "cy").map(Number);
    const u1 = x0 + 150, u2 = x0 + 450, v1 = y0 + 60, v2 = y0 + 260;
    z.drag(u1, v1, u2, v2);
    const X0 = x0 + pad, X1 = x1 - pad, Y0 = y0 + pad, Y1 = y1 - pad;
    let inside = 0;
    z.q(".bc-dot").forEach((d, i) => {
      near(+d.getAttribute("cx"), map(cx0[i], u1, u2, X0, X1), 0.1);
      near(+d.getAttribute("cy"), map(cy0[i], v1, v2, Y0, Y1), 0.1);
      const inWin = cx0[i] >= u1 && cx0[i] <= u2 && cy0[i] >= v1 && cy0[i] <= v2;
      assert.equal(d.classList.contains("bc-out"), !inWin, "dot " + i);
      if (inWin) inside++;
    });
    assert.ok(inside >= 2, "the test selects at least two dots");
    // the sizes are the first sizes
    assert.deepEqual(z.attr(".bc-dot", "r"), open(name).attr(".bc-dot", "r"));
    z.p.fire(z.btn("Reset zoom"), "click");
    assert.deepEqual(z.attr(".bc-dot", "cx").map(Number), cx0);
    assert.deepEqual(z.attr(".bc-dot", "cy").map(Number), cy0);
    assert.equal(z.q(".bc-out").length, 0);
  });

  test(`${name}: the ticks of both axes follow the window and lie inside it`, { skip }, () => {
    const z = open(name);
    const s = z.spec, { x0, x1, y0, y1 } = s.plot, pad = s.pad;
    const u1 = x0 + 100, u2 = x0 + 500, v1 = y0 + 40, v2 = y0 + 280;
    const xt0 = z.xtexts();
    z.drag(u1, v1, u2, v2);
    const fx = (px) => s.x.min + ((px - (x0 + pad)) / (x1 - pad - (x0 + pad))) * (s.x.max - s.x.min);
    const xa = fx(u1), xb = fx(u2);
    const xs = z.xtexts().map(parseFloat);
    assert.ok(xs.length >= 2, "at least two x ticks");
    xs.forEach((v) => assert.ok(v >= xa - 1e-6 && v <= xb + 1e-6, `${v} in [${xa}, ${xb}]`));
    assert.notDeepEqual(z.xtexts(), xt0);
    z.q(".bc-xt").forEach((t) => {
      const v = parseFloat(t.textContent);
      near(+t.getAttribute("x"), map(v, xa, xb, x0 + pad, x1 - pad), 0.6);
    });
    const ys = z.ytexts().map(parseFloat);
    assert.ok(ys.length >= 2, "at least two y ticks");
    const fy = (py) => s.y.min + ((y1 - pad - py) / (y1 - y0 - 2 * pad)) * (s.y.max - s.y.min);
    ys.forEach((v) => assert.ok(v >= fy(v2) - 1e-6 && v <= fy(v1) + 1e-6, `${v} in the y window`));
    z.key("0");
    assert.deepEqual(z.xtexts(), xt0);
  });

  test(`${name}: a drag over fewer than two dots does nothing`, { skip }, () => {
    const z = open(name);
    const first = z.snap(), { x0, y0 } = z.plot;
    z.drag(x0 + 1, y0 + 1, x0 + 9, y0 + 9);
    assert.deepEqual(z.snap(), first);
  });

  test(`${name}: hiding a series while zoomed keeps the window`, { skip }, () => {
    const z = open(name);
    const { x0, y0 } = z.plot;
    z.drag(x0 + 100, y0 + 40, x0 + 500, y0 + 280);
    const ys = z.ytexts();
    const lg = z.q(".bc-lg")[0];
    if (!lg) return;
    z.p.fire(lg, "click");
    assert.deepEqual(z.ytexts(), ys);
    z.p.fire(lg, "click");
    z.key("0");
    assert.equal(z.q(".bc-out").length, 0);
  });

  test(`${name}: the keys and the wheel zoom the window around its middle or the pointer`, { skip }, () => {
    const z = open(name);
    const first = z.snap();
    z.p.fire(z.hit, "focus");
    z.key("+");
    assert.notDeepEqual(z.snap(), first);
    z.key("-");
    assert.deepEqual(z.snap(), first);
    z.wheel(-100, { ctrlKey: true });
    assert.notDeepEqual(z.snap(), first);
    z.key("ArrowRight", { shiftKey: true });
    z.key("Escape");
    assert.deepEqual(z.snap(), first);
  });

  test(`${name}: the tooltip of a visible dot works after a zoom, hidden dots are skipped by the keys`, { skip }, () => {
    const z = open(name);
    const { x0, y0 } = z.plot;
    z.drag(x0 + 100, y0 + 40, x0 + 500, y0 + 280);
    const visible = z.q(".bc-dot").filter((d) => !d.classList.contains("bc-out"));
    const tip = z.fig.querySelector(".bc-tip");
    z.ptr(visible[0], "pointermove", 100, 100);
    assert.equal(tip.hidden, false);
    assert.equal(tip.textContent, visible[0].getAttribute("data-tip"));
    z.p.fire(z.hit, "focus");
    z.key("End");
    assert.equal(tip.textContent, visible[visible.length - 1].getAttribute("data-tip"));
  });
}

// ---------- touch ----------

test("two fingers pinch: moving apart zooms in around the middle, together zooms out", { skip }, () => {
  const z = open("line");
  const first = z.snap(), { x0, x1, y0 } = z.plot, mid = (x0 + x1) / 2;
  z.ptr(z.svg, "pointerdown", mid - 20, y0 + 50, { button: 0, pointerId: 1, pointerType: "touch" });
  z.ptr(z.svg, "pointerdown", mid + 20, y0 + 50, { button: 0, pointerId: 2, pointerType: "touch" });
  z.ptr(z.svg, "pointermove", mid - 60, y0 + 50, { pointerId: 1 });
  z.ptr(z.svg, "pointermove", mid + 60, y0 + 50, { pointerId: 2 });
  assert.notDeepEqual(z.snap(), first, "zoomed in");
  assert.equal(z.q(".bc-sel").length, 0, "a pinch draws no selection");
  z.ptr(z.svg.ownerDocument, "pointerup", mid - 60, y0 + 50, { pointerId: 1 });
  z.ptr(z.svg.ownerDocument, "pointerup", mid + 60, y0 + 50, { pointerId: 2 });
  z.p.fire(z.btn("Reset zoom"), "click");
  assert.deepEqual(z.snap(), first);
});

test("a cancelled pointer ends the drag and draws nothing", { skip }, () => {
  const z = open("line");
  const first = z.snap(), { x0, y0, y1 } = z.plot;
  z.ptr(z.svg, "pointerdown", x0 + 50, y0 + 10, { button: 0, pointerId: 1 });
  z.ptr(z.svg, "pointermove", x0 + 300, y1 - 10, { pointerId: 1 });
  z.ptr(z.svg.ownerDocument, "pointercancel", x0 + 300, y1 - 10, { pointerId: 1 });
  assert.equal(z.q(".bc-sel").length, 0);
  z.ptr(z.svg.ownerDocument, "pointerup", x0 + 300, y1 - 10, { pointerId: 1 });
  assert.deepEqual(z.snap(), first);
});

// ---------- safety ----------

test("hostile labels stay text after a zoom", { skip }, () => {
  const html = read("line-one");
  const bad = "<img src=x onerror=alert(1)>";
  const spec = JSON.parse(html.match(/<script type="application\/json" class="bc-spec">([\s\S]*?)<\/script>/)[1]);
  spec.x.labels = spec.x.labels.map(() => bad);
  const hostile = html.replace(/(<script type="application\/json" class="bc-spec">)[\s\S]*?(<\/script>)/, "$1" + JSON.stringify(spec).replace(/</g, "\\u003c") + "$2");
  const z = open("line-one", { html: hostile });
  z.drag(spec.x.px[2], spec.plot.y0 + 5, spec.x.px[12], spec.plot.y1 - 5);
  assert.equal(z.fig.querySelectorAll("img").length, 0);
  assert.ok(z.q(".bc-xt").every((t) => t.textContent === bad.slice(0, 11) + "..."));
  assert.equal(z.p.errors.length, 0);
});

test("a spec with a window the script cannot use does not break the page", { skip }, () => {
  const html = read("line");
  const z = open("line", { html });
  for (let i = 0; i < 5; i++) {
    z.drag(z.plot.x0 + 10, z.plot.y0 + 10, z.plot.x0 + 12, z.plot.y0 + 12);
    z.wheel(0, { ctrlKey: true });
    z.key("Unidentified");
  }
  assert.equal(z.p.errors.length, 0);
});

test("the export keeps working: the live svg is the view and has no selection in it", { skip }, () => {
  const z = open("line");
  z.drag(z.spec.x.px[2], z.plot.y0 + 5, z.spec.x.px[9], z.plot.y1 - 5);
  assert.equal(z.svg.querySelectorAll(".bc-sel").length, 0);
  assert.equal(z.q(".bc-tools").length, 1);
});

test("without the export tools the zoom buttons still stand on their own", { skip }, () => {
  const html = read("line-noexport");
  const z = open("line", { html });
  assert.equal(z.q(".bc-tools").length, 0);
  assert.equal(z.q(".bc-ztools").length, 1);
  assert.equal(z.q(".bc-ztools")[0].hasAttribute("hidden"), false);
});

test("the end labels of the lines are hidden while zoomed and back after the reset", { skip }, () => {
  const z = open("line");
  const ends = z.q(".bc-end");
  assert.ok(ends.length > 0);
  z.drag(z.spec.x.px[2], z.plot.y0 + 5, z.spec.x.px[9], z.plot.y1 - 5);
  assert.ok(ends.every((e) => e.hasAttribute("hidden")));
  z.key("0");
  assert.ok(ends.every((e) => !e.hasAttribute("hidden")));
});

test("a highlight band follows the window", { skip }, () => {
  const z = open("line-highlight");
  const hl = z.q(".bc-hl")[0], { x0, x1 } = z.plot, px = z.spec.x.px;
  const hx = +hl.getAttribute("x"), hw = +hl.getAttribute("width");
  const u = px[2], v = px[14];
  z.drag(u, z.plot.y0 + 5, v, z.plot.y1 - 5);
  near(+hl.getAttribute("x"), map(hx, u, v, x0, x1), 0.1);
  near(+hl.getAttribute("width"), (hw * (x1 - x0)) / (v - u), 0.1);
  z.key("0");
  assert.equal(+hl.getAttribute("x"), hx);
});

test("a zoomed line or bar is cut at the edge of the plot, the room comes back after the reset", { skip }, () => {
  for (const name of ["line", "bar"]) {
    const z = open(name);
    const rect = z.fig.querySelector("clipPath rect");
    const first = ["x", "y", "width", "height"].map((a) => rect.getAttribute(a));
    z.drag(z.spec.x.px[2], z.plot.y0 + 5, z.spec.x.px[7], z.plot.y1 - 5);
    const { x0, y0, x1, y1 } = z.plot;
    [x0, y0, x1 - x0, y1 - y0].forEach((v, i) => near(+rect.getAttribute(["x", "y", "width", "height"][i]), v, 0.1));
    z.key("0");
    assert.deepEqual(["x", "y", "width", "height"].map((a) => rect.getAttribute(a)), first, name);
  }
});

// ---------- the export of a zoomed view (reader of #503) ----------

async function saved(z, act) {
  z.p.fire(z.fig.querySelector(`.bc-btn[data-act="${act}"]`), "click");
  await new Promise((r) => setTimeout(r, 0));
  return z.p.env.blobs[0].text();
}

test("Save SVG of a zoomed point chart holds only the dots of the window", { skip }, async () => {
  for (const name of ["scatter", "bubble"]) {
    const z = open(name);
    const { x0, y0 } = z.plot;
    z.drag(x0 + 100, y0 + 40, x0 + 500, y0 + 280);
    const shown = z.q(".bc-dot").filter((d) => !d.classList.contains("bc-out")).length;
    assert.ok(shown >= 2 && shown < z.q(".bc-dot").length, name);
    const text = await saved(z, "svg");
    assert.ok(!/bc-out/.test(text), name + ": no hidden dot in the file");
    assert.equal((text.match(/<circle/g) || []).length, shown, name);
    // the page itself still has its hidden dots (they come back after a reset)
    assert.ok(z.q(".bc-dot.bc-out").length > 0);
  }
});

test("Save SVG of a zoomed line has no selection and keeps the view", { skip }, async () => {
  const z = open("line-one");
  z.drag(z.spec.x.px[2], z.plot.y0 + 5, z.spec.x.px[9], z.plot.y1 - 5);
  const text = await saved(z, "svg");
  assert.ok(!/bc-sel/.test(text));
  assert.ok(/<path[^>]*class="bc-line"/.test(text));
});

// ---------- the keys of the browser stay the browser's (reader of #503) ----------

test("keys with Ctrl, Command or Alt are left to the browser, Shift still works", { skip }, () => {
  for (const name of ["line", "scatter"]) {
    const z = open(name);
    const first = z.snap();
    for (const mod of ["ctrlKey", "metaKey", "altKey"]) {
      for (const k of ["+", "=", "-", "_", "0", "ArrowRight"]) {
        const ev = z.key(k, { [mod]: true, shiftKey: k === "ArrowRight" });
        assert.equal(ev.defaultPrevented, false, `${name} ${mod} ${k}`);
      }
    }
    assert.deepEqual(z.snap(), first, name);
    // Shift alone: "+" is Shift and "=" on many keyboards
    assert.equal(z.key("+", { shiftKey: true }).defaultPrevented, true);
    assert.notDeepEqual(z.snap(), first);
    z.key("0");
    assert.deepEqual(z.snap(), first);
  }
});

// ---------- the hover dots are not part of a saved picture (note of the reader of #503) ----------

test("Save SVG leaves out the hover dots of a line, area and multiples, and keeps the dots that are the chart", { skip }, async () => {
  for (const name of ["line", "area", "multiples"]) {
    const z = open(name);
    assert.ok(z.q(".bc-dot").length > 0, name);
    const text = await saved(z, "svg");
    assert.equal((text.match(/<circle/g) || []).length, 0, name);
    assert.ok(/class="bc-line"/.test(text), name + ": the line is still there");
  }
  for (const name of ["scatter", "bubble"]) {
    const z = open(name);
    const text = await saved(z, "svg");
    assert.equal((text.match(/<circle/g) || []).length, z.q(".bc-dot").length, name);
  }
});

test("Save SVG while a dot is hot does not draw that dot either", { skip }, async () => {
  const z = open("line-one");
  z.p.fire(z.hit, "focus");
  assert.ok(z.q(".bc-dot.bc-hot").length > 0);
  const text = await saved(z, "svg");
  assert.equal((text.match(/<circle/g) || []).length, 0);
  assert.ok(z.q(".bc-dot").length > 0, "the page keeps its dots");
});
