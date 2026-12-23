// More figures the way beanie.charts will write them: stacked bars and areas,
// horizontal bars, scatter and bubble, heatmap, funnel, small multiples.
"use strict";
const { niceAxis, esc, jsonSafe } = require("./fixture");

const W = 1000, H = 540;

function cumulative(values, i, k, off) {
  let c = 0, a = 0;
  values.forEach((v, j) => {
    if (off && off.includes(j)) return;
    if (v[i] === null) return;
    if (j < k) c += v[i];
    a += v[i];
  });
  return [c, c + values[k][i], a];
}

// a stacked bar or area chart: stack "stack" or "percent"
function stacked(o) {
  o = Object.assign({ type: "bar", stack: "stack", names: ["A", "B", "C"], values: [[10, 20], [30, 40], [5, 15]], labels: ["x1", "x2"], title: "Stacked", fmt: { d: 1, p: "", s: "" } }, o);
  const n = o.values[0].length, X0 = 64, X1 = 850, Y0 = 120, Y1 = 486;
  const totals = o.values[0].map((_, i) => cumulative(o.values, i, 0)[2]);
  const ax = o.stack === "percent" ? niceAxis(0, 100, true) : niceAxis(0, Math.max(...totals), true);
  const Y = (v) => Y1 - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0);
  const px = o.values[0].map((_, i) => (o.type === "area" ? X0 + ((X1 - X0) * i) / (n - 1) : X0 + ((X1 - X0) * (i + 0.5)) / n));
  const f = (i) => (o.stack === "percent" ? 100 / totals[i] : 1);
  const p = [`<figure class="bc" data-beanie-chart="${o.type}" id="bc-st">`, `<svg class="bc-svg" viewBox="0 0 ${W} ${H}"><title>${esc(o.title)}</title>`];
  o.names.forEach((nm, k) => p.push(`<g class="bc-lg" data-s="${k}" transform="translate(${64 + k * 100} 90)" role="button" tabindex="0" aria-pressed="true"><text>${esc(nm)}</text></g>`));
  p.push('<g class="bc-grid"><path class="bc-gl" d="M0 0"/></g><g class="bc-yaxis"><text class="bc-yt" x="56" y="0">0</text></g><g class="bc-plot">');
  o.names.forEach((nm, k) => {
    p.push(`<g class="bc-s" data-s="${k}">`);
    if (o.type === "area") {
      const top = px.map((x, i) => `${i ? "L" : "M"}${x.toFixed(1)} ${Y(cumulative(o.values, i, k)[1] * f(i)).toFixed(1)}`).join("");
      const bottom = px.map((x, i) => `L${x.toFixed(1)} ${Y(cumulative(o.values, i, k)[0] * f(i)).toFixed(1)}`).reverse().join("");
      p.push(`<path class="bc-line" data-s="${k}" d="${top}${bottom}Z" fill="var(--bc-s${k + 1},#000)"/>`);
    } else {
      o.values[k].forEach((v, i) => {
        const [c, h] = cumulative(o.values, i, k);
        p.push(`<rect class="bc-bar" data-s="${k}" data-i="${i}" x="${(px[i] - 20).toFixed(1)}" y="${Y(h * f(i)).toFixed(1)}" width="40" height="${(Y(c * f(i)) - Y(h * f(i))).toFixed(1)}"/>`);
      });
    }
    p.push("</g>");
  });
  p.push("</g>");
  p.push('<text class="bc-note" hidden x="1" y="1">Scale follows the visible bars</text>');
  p.push(`<line class="bc-cross" hidden x1="0" x2="0" y1="${Y0}" y2="${Y1}"/><rect class="bc-hit" tabindex="0" x="${X0}" y="${Y0}" width="${X1 - X0}" height="${Y1 - Y0}"/></svg>`);
  p.push('<div class="bc-tip" role="status" hidden></div>');
  const spec = {
    v: 1, type: o.type, w: W, h: H, plot: { x0: X0, y0: Y0, x1: X1, y1: Y1 },
    x: { kind: "category", px, labels: o.labels }, y: { min: ax.min, max: ax.max, floor: "zero", fmt: o.fmt }, stack: o.stack,
    series: o.names.map((nm, k) => ({ name: nm, role: "plain", color: "s" + (k + 1), values: o.values[k] })),
  };
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe(spec)}</script></figure>`);
  return { html: p.join(""), spec, ax, px, Y: (v) => Y(v), cumulative, Y0, Y1, X0, X1 };
}

// horizontal bars: the value axis is horizontal, the categories run down
function barh(o) {
  o = Object.assign({ names: ["A", "B"], values: [[10, 20, 30], [5, 15, 25]], labels: ["r1", "r2", "r3"], fmt: { d: 0, p: "", s: "" } }, o);
  const n = o.values[0].length, X0 = 120, X1 = 850, Y0 = 120, Y1 = 486;
  const ax = niceAxis(0, Math.max(...o.values.flat()), true);
  const X = (v) => X0 + ((v - ax.min) / (ax.max - ax.min)) * (X1 - X0);
  const px = o.values[0].map((_, i) => Y0 + ((Y1 - Y0) * (i + 0.5)) / n);
  const p = ['<figure class="bc" data-beanie-chart="barh" id="bc-bh">', `<svg class="bc-svg" viewBox="0 0 ${W} ${H}"><title>Horizontal</title>`];
  o.names.forEach((nm, k) => p.push(`<g class="bc-lg" data-s="${k}" transform="translate(${64 + k * 100} 90)" role="button" tabindex="0" aria-pressed="true"><text>${esc(nm)}</text></g>`));
  p.push(`<g class="bc-grid"><path class="bc-gl" d="M0 0"/></g><g class="bc-yaxis"><text class="bc-yt" x="0" y="${Y1 + 18}" text-anchor="middle">0</text></g><g class="bc-plot">`);
  o.names.forEach((nm, k) => {
    p.push(`<g class="bc-s" data-s="${k}">`);
    o.values[k].forEach((v, i) => p.push(`<rect class="bc-bar" data-s="${k}" data-i="${i}" x="${X0}" y="${(px[i] - 20 + k * 20).toFixed(1)}" width="${(X(v) - X0).toFixed(1)}" height="20"/>`));
    p.push("</g>");
  });
  p.push("</g>");
  p.push(`<line class="bc-cross" hidden x1="${X0}" x2="${X1}" y1="0" y2="0"/><rect class="bc-hit" tabindex="0" x="${X0}" y="${Y0}" width="${X1 - X0}" height="${Y1 - Y0}"/></svg><div class="bc-tip" role="status" hidden></div>`);
  const spec = {
    v: 1, type: "barh", w: W, h: H, plot: { x0: X0, y0: Y0, x1: X1, y1: Y1 },
    x: { kind: "category", px, labels: o.labels }, y: { min: ax.min, max: ax.max, floor: "zero", fmt: o.fmt }, stack: "none",
    bars: { w: 20, gap: 0, mode: "group", base: X0, horizontal: true },
    series: o.names.map((nm, k) => ({ name: nm, role: "plain", color: "s" + (k + 1), values: o.values[k] })),
  };
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe(spec)}</script></figure>`);
  return { html: p.join(""), spec, ax, px, X, X0, X1, Y0, Y1 };
}

// scatter and bubble: a dot has its own tip text; the script only moves cy
function scatter(o) {
  o = Object.assign({ type: "scatter", names: ["G1", "G2"], ys: [[10, 20, 30], [5, 15, 40]], tips: null }, o);
  const X0 = 64, X1 = 850, Y0 = 120, Y1 = 486;
  const ax = niceAxis(0, Math.max(...o.ys.flat()), true);
  const pad = o.pad || 0;
  const Y = (v) => Y1 - pad - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0 - 2 * pad);
  const p = [`<figure class="bc" data-beanie-chart="${o.type}" id="bc-sc">`, `<svg class="bc-svg" viewBox="0 0 ${W} ${H}"><title>Scatter</title>`];
  o.names.forEach((nm, k) => p.push(`<g class="bc-lg" data-s="${k}" transform="translate(${64 + k * 100} 90)" role="button" tabindex="0" aria-pressed="true"><text>${esc(nm)}</text></g>`));
  p.push('<g class="bc-grid"><path class="bc-gl" d="M0 0"/></g><g class="bc-yaxis"><text class="bc-yt" x="56" y="0">0</text></g><g class="bc-plot">');
  o.names.forEach((nm, k) => {
    p.push(`<g class="bc-s" data-s="${k}">`);
    o.ys[k].forEach((v, i) => {
      const tip = o.tips ? o.tips[k][i] : `${nm} point ${i}: y ${v}`;
      p.push(`<circle class="bc-dot" data-s="${k}" data-i="${i}" cx="${X0 + 100 * (i + 1) + k * 10}" cy="${Y(v).toFixed(1)}" r="5" data-tip="${esc(tip)}"/>`);
    });
    p.push("</g>");
  });
  p.push('</g><text class="bc-note" hidden x="1" y="1">Scale follows the visible points</text>');
  p.push(`<rect class="bc-hit" tabindex="0" x="${X0}" y="${Y0}" width="${X1 - X0}" height="${Y1 - Y0}"/></svg><div class="bc-tip" role="status" hidden></div>`);
  const spec = {
    v: 1, type: o.type, w: W, h: H, plot: { x0: X0, y0: Y0, x1: X1, y1: Y1 }, x: { kind: "number" },
    y: { min: ax.min, max: ax.max, floor: "zero", fmt: { d: 0, p: "", s: "" } }, stack: "none",
    series: o.names.map((nm, k) => ({ name: nm, role: "plain", color: "s" + (k + 1), y: o.ys[k] })),
  };
  if (pad) spec.pad = pad;
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe(o.spec || spec)}</script></figure>`);
  return { html: p.join(""), spec, ax, Y, pad };
}

// heatmap and funnel: marks with a tip text, no axis
function cells(o) {
  o = Object.assign({ type: "heatmap", tips: ["a 1", "a 2", "b 1", "b 2"], count: null }, o);
  const p = [`<figure class="bc" data-beanie-chart="${o.type}" id="bc-ce">`, `<svg class="bc-svg" viewBox="0 0 ${W} ${H}"><title>Cells</title><g class="bc-plot">`];
  const n = o.count || o.tips.length;
  for (let i = 0; i < n; i++) p.push(`<rect class="bc-cell" data-i="${i}" x="${(i % 50) * 10}" y="${Math.floor(i / 50) * 10}" width="9" height="9" data-tip="${esc(o.tips[i] === undefined ? "t" + i : o.tips[i])}"/>`);
  p.push('</g><rect class="bc-hit" tabindex="0" x="0" y="0" width="100" height="100"/></svg><div class="bc-tip" role="status" hidden></div>');
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe({ v: 1, type: o.type, w: W, h: H, plot: { x0: 0, y0: 0, x1: 100, y1: 100 } })}</script></figure>`);
  return { html: p.join("") };
}

// small multiples: two panels, one shared value scale
function multiples(o) {
  o = Object.assign({ kind: "line", names: ["Rev", "Avg"], panels: [{ title: "Acme", values: [[10, 20, 30], [12, 18, 25]] }, { title: "Beta", values: [[1, 2, 3], [2, 2, 2]] }], labels: ["w1", "w2", "w3"], fmt: { d: 0, p: "", s: "" } }, o);
  const all = o.panels.flatMap((q) => q.values.flat());
  const ax = niceAxis(Math.min(...all), Math.max(...all), true);
  const boxes = [{ x0: 64, x1: 480, y0: 120, y1: 486 }, { x0: 540, x1: 950, y0: 120, y1: 486 }];
  const Y = (v) => 486 - ((v - ax.min) / (ax.max - ax.min)) * 366;
  const p = ['<figure class="bc" data-beanie-chart="multiples" id="bc-mu">', `<svg class="bc-svg" viewBox="0 0 ${W} ${H}"><title>Multiples</title>`];
  o.names.forEach((nm, k) => p.push(`<g class="bc-lg" data-s="${k}" transform="translate(${64 + k * 100} 90)" role="button" tabindex="0" aria-pressed="true"><text>${esc(nm)}</text></g>`));
  const panels = o.panels.map((q, pi) => {
    const b = boxes[pi];
    const px = q.values[0].map((_, i) => b.x0 + ((b.x1 - b.x0) * i) / (q.values[0].length - 1));
    p.push(`<g class="bc-grid" data-p="${pi}"><path class="bc-gl" d="M0 0"/></g><g class="bc-yaxis" data-p="${pi}"><text class="bc-yt" x="${b.x0 - 8}" y="0">0</text></g>`);
    o.names.forEach((nm, k) => {
      if (o.kind === "bar") {
        const y0 = Math.min(Math.max(Y(0), b.y0), b.y1);
        p.push(`<g class="bc-s" data-s="${k}" data-p="${pi}">`);
        q.values[k].forEach((v, i) => {
          const yv = Y(v), top = Math.min(y0, yv), h = Math.abs(yv - y0);
          p.push(`<rect class="bc-bar" data-s="${k}" data-p="${pi}" data-i="${i}" x="${(px[i] + k * 14).toFixed(1)}" y="${top.toFixed(1)}" width="12" height="${h.toFixed(1)}"/>`);
        });
        p.push("</g>");
      } else {
        p.push(`<g class="bc-s" data-s="${k}" data-p="${pi}"><path class="bc-line" data-s="${k}" data-p="${pi}" d="${q.values[k].map((v, i) => `${i ? "L" : "M"}${px[i].toFixed(1)} ${Y(v).toFixed(1)}`).join("")}"/>`);
        q.values[k].forEach((v, i) => p.push(`<circle class="bc-dot" data-s="${k}" data-p="${pi}" data-i="${i}" cx="${px[i].toFixed(1)}" cy="${Y(v).toFixed(1)}" r="3"/>`));
        p.push("</g>");
      }
    });
    p.push(`<line class="bc-cross" data-p="${pi}" hidden x1="0" x2="0" y1="120" y2="486"/><rect class="bc-hit" data-p="${pi}" tabindex="0" x="${b.x0}" y="120" width="${b.x1 - b.x0}" height="366"/>`);
    return { title: q.title, plot: b, x: { kind: "category", px, labels: o.labels }, series: o.names.map((nm, k) => ({ name: nm, role: "plain", color: "s" + (k + 1), values: q.values[k] })) };
  });
  const note = o.kind === "bar" ? "Scale follows the visible bars" : "Scale follows the visible lines";
  p.push(`<text class="bc-note" hidden x="1" y="1">${note}</text></svg><div class="bc-tip" role="status" hidden></div>`);
  const spec = { v: 1, type: "multiples", w: W, h: H, y: { min: ax.min, max: ax.max, floor: "zero", fmt: o.fmt }, stack: "none", panels };
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe(spec)}</script></figure>`);
  return { html: p.join(""), spec, ax, Y, boxes };
}

module.exports = { stacked, barh, scatter, cells, multiples, cumulative };
