// Builds a figure the way beanie.charts will write it (spec version 1), so the script is tested before the
// Python side exists. The Python side feeds real output to the same checks.
"use strict";

const W = 1000, H = 540, X0 = 64, Y0 = 120, X1 = 850, Y1 = 486;

function esc(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// the axis rule of 8.4 (the same as nice_axis in beanie/charts/_scale.py)
function niceAxis(lo, hi, zero) {
  const r = (v) => Math.round(v * 1e9) / 1e9;
  const low = zero ? Math.min(lo, 0) : lo;
  if (zero) hi = Math.max(hi, 0);
  let span = hi - low;
  if (!(span > 0)) { span = Math.abs(hi) || 1; hi = low + span; }
  for (let e = Math.floor(Math.log10(span / 6)) - 1; ; e++) {
    for (const m of [1, 2, 2.5, 5]) {
      const step = m * Math.pow(10, e);
      const max = Math.ceil(r(hi / step)) * step;
      const min = zero && low >= 0 ? low : Math.floor(r(low / step)) * step;
      if (Math.round(((max - min) / step) * 1e6) / 1e6 <= 6) return { min: Math.round(min * 1e9) / 1e9, max: Math.round(max * 1e9) / 1e9, step: Math.round(step * 1e10) / 1e10 };
    }
  }
}

function jsonSafe(o) {
  return JSON.stringify(o)
    .replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
}

function chart(opts) {
  const o = Object.assign(
    {
      type: "line",
      names: ["Alpha", "Beta", "Gamma"],
      values: [[10, 20, 30, 40], [5, 15, 25, 35], [1, 2, 3, 4]],
      labels: ["Week 1", "Week 2", "Week 3", "Week 4"],
      fmt: { d: 1, p: "$", s: "k" },
      title: "Revenue by week",
      tools: true,
    },
    opts || {}
  );
  const n = o.values[0].length;
  const all = o.values.flat().filter((v) => v !== null);
  const ax = niceAxis(Math.min(...all), Math.max(...all), true);
  const isBar = o.type === "bar" || o.type === "histogram";
  const px = o.values[0].map((_, i) => (isBar ? X0 + ((X1 - X0) * (i + 0.5)) / n : X0 + ((X1 - X0) * i) / Math.max(1, n - 1)));
  const Y = (v) => Y1 - ((v - ax.min) / (ax.max - ax.min)) * (Y1 - Y0);
  const S = o.names.length;
  const bw = isBar ? ((X1 - X0) / n) * 0.7 / S : 0;
  const p = [];
  p.push(`<figure class="bc" data-beanie-chart="${o.type}" id="bc-0a1b2c3d">`);
  p.push(`<svg class="bc-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" role="group">`);
  p.push(`<title id="t">${esc(o.title)}</title>`);
  p.push(`<rect class="bc-bg" width="${W}" height="${H}" fill="var(--bc-surface,#fcfcfb)"/>`);
  p.push('<g class="bc-legend">');
  o.names.forEach((nm, k) => {
    p.push(
      `<g class="bc-lg" data-s="${k}" transform="translate(${64 + k * 120} 90)" role="button" tabindex="0" aria-pressed="true"><path class="bc-lg-key" d="M0 0H18" stroke="var(--bc-s${k + 1},#000)"/><text class="bc-lg-name" x="24" y="4" fill="var(--bc-ink,#111)">${esc(nm)}</text></g>`
    );
  });
  p.push("</g>");
  p.push('<g class="bc-grid">');
  const ticks = [];
  for (let i = 0; i <= Math.round((ax.max - ax.min) / ax.step); i++) ticks.push(Math.round((ax.min + i * ax.step) * 1e6) / 1e6);
  ticks.forEach((t) => p.push(`<path class="bc-gl" d="M${X0} ${Y(t).toFixed(1)}H${X1}" stroke="var(--bc-grid,#ddd)"/>`));
  p.push('</g><g class="bc-yaxis">');
  const dec = (() => { let k = 0; while (k < 6 && Math.abs(ax.step * 10 ** k - Math.round(ax.step * 10 ** k)) > 1e-9) k++; return k; })();
  ticks.forEach((t) => p.push(`<text class="bc-yt" x="${X0 - 8}" y="${(Y(t) + 4).toFixed(1)}" text-anchor="end" font-family="Inter" font-size="12" fill="var(--bc-muted,#666)">${o.fmt.p}${t.toFixed(dec)}${o.fmt.s}</text>`));
  p.push("</g>");
  p.push(`<path class="bc-axisline" d="M${X0} ${Y1}H${X1}"/>`);
  p.push('<g class="bc-xaxis">');
  px.forEach((x, i) => p.push(`<text class="bc-xt" x="${x.toFixed(1)}" y="${Y1 + 22}" text-anchor="middle">${esc(o.labels[i])}</text>`));
  p.push("</g>");
  p.push('<g class="bc-plot" clip-path="url(#bc-0a1b2c3d-c)">');
  o.names.forEach((nm, k) => {
    p.push(`<g class="bc-s" data-s="${k}">`);
    if (isBar) {
      o.values[k].forEach((v, i) => {
        const x = px[i] - (bw * S) / 2 + k * bw;
        p.push(`<rect class="bc-bar" data-s="${k}" data-i="${i}" x="${x.toFixed(1)}" y="${Y(v).toFixed(1)}" width="${bw.toFixed(1)}" height="${(Y1 - Y(v)).toFixed(1)}" fill="var(--bc-s${k + 1},#000)"/>`);
      });
    } else {
      const d = o.values[k].map((v, i) => `${i ? "L" : "M"}${px[i].toFixed(1)} ${Y(v).toFixed(1)}`).join("");
      p.push(`<path class="bc-line" data-s="${k}" d="${d}" fill="none" stroke="var(--bc-s${k + 1},#000)"/>`);
      o.values[k].forEach((v, i) => {
        if (v !== null) p.push(`<circle class="bc-dot" data-s="${k}" data-i="${i}" cx="${px[i].toFixed(1)}" cy="${Y(v).toFixed(1)}" r="3"/>`);
      });
    }
    p.push("</g>");
  });
  p.push("</g>");
  p.push('<g class="bc-endlabels">');
  if (!isBar) {
    o.names.forEach((nm, k) => {
      const last = o.values[k][n - 1];
      p.push(`<text class="bc-end" data-s="${k}" x="${X1 + 8}" y="${(Y(last) + 4).toFixed(1)}" fill="var(--bc-ink,#111)">${last}</text>`);
    });
  }
  p.push("</g>");
  p.push('<text class="bc-note" hidden x="850" y="62" fill="var(--bc-muted,#666)">Scale follows the visible lines</text>');
  p.push(`<line class="bc-cross" hidden x1="0" x2="0" y1="${Y0}" y2="${Y1}" stroke="var(--bc-muted,#666)"/>`);
  p.push(`<rect class="bc-hit" tabindex="0" role="application" aria-label="Chart data" x="${X0}" y="${Y0}" width="${X1 - X0}" height="${Y1 - Y0}" fill="transparent"/>`);
  p.push(`<defs><clipPath id="bc-0a1b2c3d-c"><rect x="${X0 - 8}" y="${Y0 - 8}" width="${X1 - X0 + 16}" height="${Y1 - Y0 + 16}"/></clipPath></defs>`);
  p.push("</svg>");
  p.push('<div class="bc-tip" role="status" aria-live="polite" hidden></div>');
  if (o.tools) {
    p.push('<div class="bc-tools" hidden><button type="button" class="bc-btn" data-act="svg">Save SVG</button><button type="button" class="bc-btn" data-act="png">Save PNG</button></div>');
  }
  const spec = o.spec || {
    v: 1, type: o.type, w: W, h: H,
    plot: { x0: X0, y0: Y0, x1: X1, y1: Y1 },
    x: { kind: "category", px, labels: o.labels },
    y: { min: ax.min, max: ax.max, floor: "zero", fmt: o.fmt },
    stack: "none",
    series: o.names.map((nm, k) => ({ name: nm, role: "plain", color: "s" + (k + 1), values: o.values[k], end: !isBar })),
  };
  if (isBar) spec.bars = { w: bw, gap: 0, mode: "group", base: Y1 };
  p.push(`<script type="application/json" class="bc-spec">${jsonSafe(spec)}</script>`);
  p.push('<details class="bc-table"><summary>Table</summary><table><tr><td>1</td></tr></table></details>');
  p.push("</figure>");
  return { html: p.join(""), spec, ax, px, Y, bw };
}

function page(figures) {
  return "<!doctype html><html><head><meta charset=\"utf-8\"></head><body>" + figures + "</body></html>";
}

module.exports = { chart, page, niceAxis, esc, jsonSafe, W, H, X0, Y0, X1, Y1 };
