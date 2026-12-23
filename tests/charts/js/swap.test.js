// A page that swaps a chart into the DOM after the load (htmx fires
// `htmx:afterSettle` on the document after every swap): the new figure gets
// the script, the old ones are not started twice.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness");
const { chart, page } = require("./fixture");

const html = (title, id) => chart({ title }).html.replace("bc-0a1b2c3d", id);

function swapIn(p, markup) {
  const host = p.d.createElement("div");
  host.innerHTML = markup;
  p.d.body.appendChild(host);
  p.d.dispatchEvent(new p.w.CustomEvent("htmx:afterSettle", { bubbles: true }));
}

function clickLegend(p, i) {
  const lg = p.fig(i).querySelector(".bc-lg");
  p.fire(lg, "click");
  return lg.classList.contains("bc-off");
}

test("a figure swapped in after the load gets its tools and its legend", () => {
  const p = load(page(html("A", "bc-aaaaaaaa")));
  swapIn(p, html("B", "bc-bbbbbbbb"));
  assert.equal(p.d.querySelectorAll("figure.bc").length, 2);
  assert.equal(p.fig(1).querySelector(".bc-tools").hasAttribute("hidden"), false);
  assert.equal(clickLegend(p, 1), true);
  assert.equal(p.errors.length, 0);
});

test("a figure that was started is not started again by a swap", () => {
  const p = load(page(html("A", "bc-aaaaaaaa")));
  swapIn(p, html("B", "bc-bbbbbbbb"));
  swapIn(p, html("C", "bc-cccccccc"));
  // one handler per legend entry: one click hides the series, two would show it again
  assert.equal(clickLegend(p, 0), true);
  assert.equal(clickLegend(p, 1), true);
  assert.equal(clickLegend(p, 2), true);
});

test("a swap without a new figure changes nothing", () => {
  const p = load(page(html("A", "bc-aaaaaaaa")));
  swapIn(p, "<p>text</p>");
  assert.equal(clickLegend(p, 0), true);
  assert.equal(p.errors.length, 0);
});

test("the save buttons of a swapped figure work once, also after more swaps", () => {
  const p = load(page(html("A", "bc-aaaaaaaa")));
  swapIn(p, html("B", "bc-bbbbbbbb"));
  swapIn(p, html("C", "bc-cccccccc"));
  for (let i = 0; i < 3; i++) {
    const before = p.env.blobs.length;
    p.fire(p.fig(i).querySelector('.bc-btn[data-act="svg"]'), "click");
    assert.equal(p.env.blobs.length - before, 1, "figure " + i);
  }
});

test("each figure has one set of zoom buttons after the swaps", () => {
  const p = load(page(html("A", "bc-aaaaaaaa")));
  swapIn(p, html("B", "bc-bbbbbbbb"));
  swapIn(p, html("C", "bc-cccccccc"));
  for (let i = 0; i < 3; i++) {
    assert.equal(p.fig(i).querySelectorAll(".bc-ztools").length, 1, "figure " + i);
  }
});
