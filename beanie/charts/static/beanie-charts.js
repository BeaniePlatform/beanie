/* Written from scratch for Beanie. It adds behavior to the static chart markup
 * (spec version 1): crosshair and tooltip, a clickable legend, an axis that
 * follows the visible series, keyboard use. It keeps nothing in the browser,
 * asks for nothing from a network, and writes text only with textContent. All
 * text comes from the page itself. The picture export is another file. */
(function () {
  "use strict";
  var TYPES = { line: 1, area: 1, bar: 1, histogram: 1, barh: 1, scatter: 1, bubble: 1, heatmap: 1, funnel: 1, multiples: 1 };
  var POINTS = { scatter: 1, bubble: 1 };
  var CELLS = { heatmap: 1, funnel: 1 };
  var BARS = { bar: 1, barh: 1, histogram: 1 };
  var STACKS = { none: 1, stack: 1, percent: 1 };
  var TOKEN = /^(accent|ctx|other|s[1-8])$/;
  var doc = document;

  // ===== helpers =====

  function all(root, sel, fn) {
    Array.prototype.forEach.call(root.querySelectorAll(sel), fn);
  }

  function num(v) {
    return typeof v === "number" && isFinite(v) ? v : null;
  }

  function fx(v) {
    return v.toFixed(1);
  }

  function rd(v) {
    return Math.round(v * 1e6) / 1e6;
  }

  function cut(v, n) {
    v = String(v);
    return v.length > n ? v.slice(0, n - 3) + "..." : v;
  }

  function pOf(el) {
    return +el.getAttribute("data-p") || 0;
  }

  function sOf(el) {
    return +el.getAttribute("data-s");
  }

  // The axis rule of the contract (8.4), the same as in the Python side: the step
  // is the first of 1, 2, 2.5, 5 times a power of ten that gives at most six
  // intervals, the end is rounded up; a zero floor keeps zero (or a negative
  // value with its room).
  function axis(lo, hi, zero) {
    var low = zero ? Math.min(lo, 0) : lo, span, e, i, n, step, max, min;
    if (zero) hi = Math.max(hi, 0);
    span = hi - low;
    if (!(span > 0)) {
      span = Math.abs(hi) || 1;
      hi = low + span;
    }
    function r(v) {
      return v === 0 ? 0 : Number(v.toPrecision(12));
    }
    for (e = Math.floor(Math.log10(span / 6)) - 1, n = 0; n < 700; e++, n++) {
      for (i = 0; i < 4; i++) {
        step = [1, 2, 2.5, 5][i] * Math.pow(10, e);
        max = Math.ceil(r(hi / step)) * step;
        min = zero && low >= 0 ? low : Math.floor(r(low / step)) * step;
        if (Math.round(((max - min) / step) * 1e6) / 1e6 <= 6) return { min: r(min), max: r(max), step: r(step) };
      }
    }
    return { min: low, max: hi, step: span / 5 };
  }

  function decimals(step) {
    var k = 0;
    while (k < 6 && Math.abs(step * Math.pow(10, k) - Math.round(step * Math.pow(10, k))) > 1e-9) k++;
    return k;
  }

  // ===== the spec: read and check, null means the chart stays static =====

  function panel(sp, q, t) {
    var n = POINTS[t] ? 0 : q.x.px.length;
    if (q.series.length !== sp.S || (!POINTS[t] && (n < 1 || n > (BARS[t] ? 200 : 2000)))) return false;
    q.px = POINTS[t] ? null : q.x.px.map(num);
    if ((q.px && q.px.indexOf(null) >= 0) || [q.plot.x0, q.plot.y0, q.plot.x1, q.plot.y1].some(function (v) { return num(v) === null; })) return false;
    return q.series.every(function (s) {
      s.v = (POINTS[t] ? s.y : s.values).map(num);
      return POINTS[t] ? s.v.length <= 2000 : s.v.length === n;
    });
  }

  function read(fig) {
    var sp, t;
    try {
      sp = JSON.parse(fig.querySelector("script.bc-spec").textContent);
      t = sp.type;
      if (sp.v !== 1 || !TYPES[t]) return null;
      if (CELLS[t]) return fig.querySelectorAll("[data-tip]").length > 5000 ? null : sp;
      sp.stack = sp.stack || "none";
      sp.P = t === "multiples" ? sp.panels : [{ plot: sp.plot, x: sp.x, series: sp.series }];
      sp.S = sp.P[0].series.length;
      if (!STACKS[sp.stack] || sp.P.length < 1 || sp.P.length > 36 || sp.S < 1 || sp.S > 8) return null;
      if (!sp.P.every(function (q) { return panel(sp, q, t); })) return null;
      if ([sp.w, sp.h, sp.y.min, sp.y.max].some(function (v) { return num(v) === null; }) || !(sp.y.max > sp.y.min) || !(sp.w > 0)) return null;
      sp.f = { d: Math.min(6, Math.max(0, Math.floor(+sp.y.fmt.d) || 0)), p: String(sp.y.fmt.p), s: String(sp.y.fmt.s) };
      sp.zero = sp.y.floor !== "data";
      return sp;
    } catch (e) {
      return null;
    }
  }

  // ===== a tooltip from the data-tip text of a mark (points, cells, funnel steps) =====

  function marks(fig, svg, tip, hit) {
    var cur = 0;
    function list() {
      return Array.prototype.filter.call(fig.querySelectorAll("[data-tip]"), function (m) { return !m.closest(".bc-off,.bc-out"); });
    }
    function hide() {
      tip.hidden = true;
      all(fig, ".bc-hot", function (el) { el.classList.remove("bc-hot"); });
    }
    function on(m, x, y, kb) {
      var fb = fig.getBoundingClientRect(), left = x - fb.left + 14;
      hide();
      m.classList.add("bc-hot");
      tip.textContent = m.getAttribute("data-tip");
      tip.setAttribute("aria-live", kb ? "polite" : "off");
      tip.hidden = false;
      if (left + tip.offsetWidth > fb.width) left = x - fb.left - tip.offsetWidth - 14;
      tip.style.left = Math.max(0, left) + "px";
      tip.style.top = y - fb.top + 14 + "px";
    }
    function go(i) {
      var l = list(), m, r;
      cur = Math.max(0, Math.min(l.length - 1, i));
      m = l[cur];
      if (!m) { hide(); return; }
      r = m.getBoundingClientRect();
      on(m, r.left + r.width / 2, r.top + r.height / 2, 1);
    }
    svg.addEventListener("pointermove", function (e) {
      var m = e.target.closest("[data-tip]");
      if (m) on(m, e.clientX, e.clientY, 0); else hide();
    });
    svg.addEventListener("pointerleave", hide);
    if (hit) {
      hit.style.pointerEvents = "none";
      hit.addEventListener("focus", function () { go(cur); });
      hit.addEventListener("blur", hide);
      hit.addEventListener("keydown", function (e) {
        if (e.shiftKey) return;
        var to = { ArrowRight: cur + 1, ArrowDown: cur + 1, ArrowLeft: cur - 1, ArrowUp: cur - 1, Home: 0, End: 1e9 }[e.key];
        if (to !== undefined) { go(to); e.preventDefault(); }
        if (e.key === "Escape") hide();
      });
    }
  }

  // ===== one chart =====

  var started = new WeakSet();

  function start(fig) {
    if (started.has(fig)) return;
    started.add(fig);
    var sp = read(fig);
    if (!sp) return;
    var t = sp.type, svg = fig.querySelector(".bc-svg"), tip = fig.querySelector(".bc-tip"), note = fig.querySelector(".bc-note");
    var hit0 = fig.querySelector(".bc-hit");
    if (svg && tip && (CELLS[t] || POINTS[t])) marks(fig, svg, tip, hit0);
    if (CELLS[t]) return;

    var P = sp.P, S = sp.S, stk = sp.stack, pad = +sp.pad || 0, horiz = t === "barh", area = t === "area";
    var off = [], ends = [], ticks = {}, crosses = {}, cur = 0, run = 0;
    var ax = { min: sp.y.min, max: sp.y.max, step: 1, dec: 0 };
    var zoomOn = fig.getAttribute("data-zoom") !== "off" && t !== "multiples" && !!svg;
    var zm = null, keep = [], F0 = 0, F1 = 0, xaxis = fig.querySelector(".bc-xaxis"), xorig = [], xtpl = null, rbtn = null;
    var ptrs = {}, sel = null, drag = null, pin = null, base = [], kids = [], clipr = null, clip0 = [];
    var pl = P[0].plot;
    if (zoomOn) {
      F0 = POINTS[t] ? pl.x0 + pad : horiz ? pl.y0 : pl.x0;
      F1 = POINTS[t] ? pl.x1 - pad : horiz ? pl.y1 : pl.x1;
    }
    function mp(v) {
      return zm ? F0 + ((v - zm.a) / (zm.b - zm.a)) * (F1 - F0) : v;
    }
    function inWin(i) {
      return !zm || !!POINTS[t] || (P[0].px[i] >= zm.a - 1e-6 && P[0].px[i] <= zm.b + 1e-6);
    }

    function each(sel, fn) {
      all(fig, sel, fn);
    }
    function label(v, dec) {
      return sp.f.p + v.toFixed(dec) + sp.f.s;
    }

    // ----- the model: the span [low, high] of a value, stacked over the visible series -----
    function seg(p, k, i) {
      var q = P[p].series, v = q[k].v[i], c = 0, a = 0, j, u, f;
      if (off[k] || (v === null && stk === "none")) return null;
      if (stk === "none") return [0, v];
      v = v || 0;
      for (j = 0; j < S; j++) {
        u = q[j].v[i];
        if (u !== null && !off[j]) {
          if (j < k) c += u;
          a += u;
        }
      }
      f = stk === "percent" ? (a ? 100 / a : 0) : 1;
      return [c * f, (c + v) * f];
    }
    // the pixel of a value along the value axis of a panel
    function pos(p, v) {
      var q = P[p].plot, r = (v - ax.min) / (ax.max - ax.min), d = pad;
      return horiz ? q.x0 + r * (q.x1 - q.x0) : q.y1 - d - r * (q.y1 - q.y0 - 2 * d);
    }
    function clamp(v) {
      return Math.min(Math.max(v, ax.min), ax.max);
    }
    function lastIndex(p, k) {
      var v = P[p].series[k].v, i = v.length;
      while (i-- > 0) if (v[i] !== null) return i;
      return -1;
    }

    // the end labels remember how far they sit from the end of their line
    each(".bc-end", function (el) {
      var p = pOf(el), k = sOf(el), i = P[p] && P[p].series[k] ? lastIndex(p, k) : -1;
      if (i >= 0) ends.push({ p: p, k: k, i: i, el: el, off: +el.getAttribute("y") - pos(p, seg(p, k, i)[1]) });
    });

    // ----- drawing -----
    function path(p, k) {
      var px = P[p].px, segs = [], cut = null, d = "", i, g;
      for (i = 0; i < px.length; i++) {
        g = seg(p, k, i);
        if (!g) cut = null; else {
          if (!cut) segs.push((cut = []));
          cut.push([mp(px[i]), g]);
        }
      }
      segs.forEach(function (s) {
        s.forEach(function (c, j) {
          d += (j ? "L" : "M") + fx(c[0]) + " " + fx(pos(p, c[1][1]));
        });
        if (area) {
          s.reverse().forEach(function (c) {
            d += "L" + fx(c[0]) + " " + fx(pos(p, clamp(c[1][0])));
          });
          d += "Z";
        }
      });
      return d;
    }

    function draw() {
      var zy = zm && POINTS[t], lo = zy ? Math.ceil(Math.round((ax.min / ax.step) * 1e6) / 1e6) * ax.step : ax.min;
      var n = Math.min(12, zy ? Math.floor((ax.max - lo) / ax.step + 1e-6) : Math.round((ax.max - ax.min) / ax.step)) || 0, i, a, b, v, q;
      for (q in ticks) {
        q = ticks[q];
        q.g.textContent = "";
        q.a.textContent = "";
        for (i = 0; i <= n; i++) {
          v = pos(q.p, lo + i * ax.step);
          a = q.gl.cloneNode(false);
          b = q.yt.cloneNode(false);
          if (horiz) {
            a.setAttribute("d", "M" + fx(v) + " " + P[q.p].plot.y0 + "V" + P[q.p].plot.y1);
            b.setAttribute("x", fx(v));
          } else {
            a.setAttribute("d", "M" + P[q.p].plot.x0 + " " + fx(v) + "H" + P[q.p].plot.x1);
            b.setAttribute("y", fx(v + 4));
          }
          b.textContent = label(Math.round((lo + i * ax.step) * 1e6) / 1e6, ax.dec);
          q.g.appendChild(a);
          q.a.appendChild(b);
        }
      }
      each(".bc-line", function (el) {
        el.setAttribute("d", path(pOf(el), sOf(el)));
      });
      each(".bc-dot", function (el) {
        var g = seg(pOf(el), sOf(el), +el.getAttribute("data-i"));
        if (g) el.setAttribute("cy", fx(pos(pOf(el), g[1])));
      });
      each(".bc-bar", function (el) {
        var p = pOf(el), g = seg(p, sOf(el), +el.getAttribute("data-i")) || [0, 0], a = pos(p, clamp(g[0])), b = pos(p, clamp(g[1]));
        el.setAttribute(horiz ? "x" : "y", fx(Math.min(a, b)));
        el.setAttribute(horiz ? "width" : "height", fx(Math.abs(a - b)));
      });
      var vis = ends.filter(function (e) { return !off[e.k]; }).map(function (e) {
        return { e: e, y: pos(e.p, seg(e.p, e.k, e.i)[1]) + e.off };
      }).sort(function (u, w) { return u.y - w.y; }), prev = -1e9;
      vis.forEach(function (o) {
        o.y = Math.max(o.y, prev + 16);
        prev = o.y;
        o.e.el.setAttribute("y", fx(o.y));
      });
      if (zm) place();
    }

    // the grid and the value labels of every panel are rebuilt from the first line and label
    each(".bc-grid", function (g) {
      var p = pOf(g), a = fig.querySelector('.bc-yaxis[data-p="' + p + '"]') || (p ? null : fig.querySelector(".bc-yaxis"));
      var gl = g.querySelector(".bc-gl"), yt = a && a.querySelector(".bc-yt");
      if (gl && yt) ticks[p] = { p: p, g: g, a: a, gl: gl.cloneNode(false), yt: yt.cloneNode(false) };
    });

    // ----- the axis follows the visible series -----
    function fit() {
      var lo = Infinity, hi = -Infinity;
      if (stk === "percent") {
        lo = 0;
        hi = 100;
      } else {
        P.forEach(function (q, p) {
          q.series.forEach(function (s, k) {
            s.v.forEach(function (v, i) {
              var g = inWin(i) && seg(p, k, i);
              if (g) {
                hi = Math.max(hi, g[1]);
                lo = Math.min(lo, stk === "none" ? g[1] : g[0]);
              }
            });
          });
        });
      }
      if (lo > hi) { lo = 0; hi = 0; }
      return axis(lo, Math.max(hi, lo), sp.zero);
    }
    function rescale() {
      var id = ++run, from = { min: ax.min, max: ax.max }, t0 = null, to;
      if (zm && POINTS[t]) {
        to = axis(zm.c, zm.d, false);
        ax.min = zm.c;
        ax.max = zm.d;
        ax.step = to.step;
        ax.dec = decimals(to.step);
        draw();
        return;
      }
      to = fit();
      ax.step = to.step;
      ax.dec = decimals(to.step);
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        ax.min = to.min; ax.max = to.max; draw();
        return;
      }
      function frame(ts) {
        if (id !== run) return;
        if (t0 === null) t0 = ts;
        var p = Math.min(1, (ts - t0) / 200), e = 1 - Math.pow(1 - p, 3);
        ax.min = from.min + (to.min - from.min) * e;
        ax.max = from.max + (to.max - from.max) * e;
        draw();
        if (p < 1) window.requestAnimationFrame(frame);
      }
      window.requestAnimationFrame(frame);
    }

    function toggle(k) {
      off[k] = !off[k];
      each(".bc-lg,.bc-s,.bc-end", function (el) {
        if (sOf(el) === k) el.classList.toggle("bc-off", off[k]);
      });
      each(".bc-lg", function (el) {
        if (sOf(el) === k) el.setAttribute("aria-pressed", off[k] ? "false" : "true");
      });
      if (note) {
        if (off.some(Boolean)) note.removeAttribute("hidden"); else note.setAttribute("hidden", "");
      }
      hide();
      rescale();
    }

    // ----- crosshair and tooltip on the categories -----
    function hide() {
      if (tip) tip.hidden = true;
      each(".bc-cross", function (c) { c.setAttribute("hidden", ""); });
      each(".bc-hot", function (el) { el.classList.remove("bc-hot"); });
    }

    function show(p, i, kb) {
      var q = P[p], head = (q.x.tips || q.x.labels || [])[i], box = svg.getBoundingClientRect(), scale = box.width / sp.w;
      var rows = [], at = mp(q.px[i]), c = crosses[p], row, left;
      q.series.forEach(function (s, k) {
        if (!off[k] && s.v[i] !== null) rows.push(k);
      });
      if (!rows.length) { hide(); return; }
      hide();
      cur = i;
      each("[data-i]", function (el) {
        if (pOf(el) === p && +el.getAttribute("data-i") === i && !off[sOf(el)]) el.classList.add("bc-hot");
      });
      if (c) {
        c.setAttribute(horiz ? "y1" : "x1", fx(at));
        c.setAttribute(horiz ? "y2" : "x2", fx(at));
        c.removeAttribute("hidden");
      }
      tip.textContent = "";
      row = doc.createElement("div");
      row.textContent = (q.title ? q.title + ": " : "") + (head === undefined ? "" : String(head));
      tip.appendChild(row);
      tip.appendChild(doc.createTextNode(" "));
      rows.forEach(function (k) {
        var r = doc.createElement("div"), key = doc.createElement("i"), b = doc.createElement("b"), n = doc.createElement("span"), g;
        key.style.background = "var(--bc-" + (TOKEN.test(String(q.series[k].color)) ? q.series[k].color : "ctx") + ")";
        g = seg(p, k, i);
        b.textContent = label(stk === "percent" ? g[1] - g[0] : q.series[k].v[i], sp.f.d);
        n.textContent = String(q.series[k].name);
        r.appendChild(key);
        r.appendChild(b);
        r.appendChild(doc.createTextNode(" "));
        r.appendChild(n);
        tip.appendChild(r);
        tip.appendChild(doc.createTextNode(" "));
      });
      tip.setAttribute("aria-live", kb ? "polite" : "off");
      tip.hidden = false;
      left = (horiz ? q.plot.x0 : at) * scale + 14;
      if (left + tip.offsetWidth > box.width) left = (horiz ? q.plot.x1 : at) * scale - tip.offsetWidth - 14;
      tip.style.left = Math.max(0, left) + "px";
      tip.style.top = (horiz ? at : q.plot.y0) * scale + "px";
    }

    // the first and the last index inside the zoom window
    function span(p) {
      var px = P[p].px, lo = 0, hi = px.length - 1;
      if (zm) {
        while (lo < hi && px[lo] < zm.a - 1e-6) lo++;
        while (hi > lo && px[hi] > zm.b + 1e-6) hi--;
      }
      return [lo, hi];
    }

    function nearest(p, e) {
      var box = svg.getBoundingClientRect(), x = horiz ? ((e.clientY - box.top) * sp.h) / box.height : ((e.clientX - box.left) * sp.w) / box.width;
      var px = P[p].px, w = span(p), best = w[0], i;
      for (i = w[0] + 1; i <= w[1]; i++) if (Math.abs(mp(px[i]) - x) < Math.abs(mp(px[best]) - x)) best = i;
      return best;
    }

    each(".bc-cross", function (c) { crosses[pOf(c)] = c; });
    if (tip && svg && !POINTS[t]) {
      each(".bc-hit", function (h) {
        var p = pOf(h);
        h.addEventListener("pointermove", function (e) { show(p, nearest(p, e), 0); });
        h.addEventListener("pointerleave", hide);
        h.addEventListener("focus", function () { show(p, cur, 1); });
        h.addEventListener("blur", hide);
        h.addEventListener("keydown", function (e) {
          var w = span(p), to = { ArrowRight: cur + 1, ArrowDown: cur + 1, ArrowLeft: cur - 1, ArrowUp: cur - 1, Home: 0, End: 1e9 }[e.key];
          if (e.shiftKey) return;
          if (to !== undefined) { show(p, Math.max(w[0], Math.min(w[1], to)), 1); e.preventDefault(); }
          if (e.key === "Escape") hide();
        });
      });
    }

    // ----- zoom: a window [a, b] of the original positions on the category axis (on the x
    // positions of a point chart), and [c, d] of the values on the y axis of a point chart -----
    function cl(v, lo, hi) {
      return Math.min(hi, Math.max(lo, v));
    }
    function units(e) {
      var b = svg.getBoundingClientRect();
      return { x: ((e.clientX - b.left) * sp.w) / b.width, y: ((e.clientY - b.top) * sp.h) / b.height };
    }
    function inPlot(u) {
      return u.x >= pl.x0 && u.x <= pl.x1 && u.y >= pl.y0 && u.y <= pl.y1;
    }
    function coord(u) {
      return horiz ? u.y : u.x;
    }
    function orig(v) {
      return zm ? zm.a + ((cl(v, F0, F1) - F0) / (F1 - F0)) * (zm.b - zm.a) : cl(v, F0, F1);
    }
    function val(py) {
      var y0 = pl.y0 + pad, y1 = pl.y1 - pad;
      return ax.min + ((y1 - cl(py, y0, y1)) / (y1 - y0)) * (ax.max - ax.min);
    }
    function whole() {
      var f = POINTS[t] ? fit() : {};
      return { a: F0, b: F1, c: f.min, d: f.max };
    }
    function now() {
      return zm || whole();
    }
    function count(w) {
      var n = 0;
      if (POINTS[t]) {
        keep.forEach(function (e) {
          var y;
          if (e.dot && !off[e.sk]) {
            y = P[0].series[e.sk].v[e.si];
            if (e.n >= w.a - 1e-6 && e.n <= w.b + 1e-6 && y >= w.c - 1e-9 && y <= w.d + 1e-9) n++;
          }
        });
      } else {
        P[0].px.forEach(function (v) {
          if (v >= w.a - 1e-6 && v <= w.b + 1e-6) n++;
        });
      }
      return n;
    }
    function pair(lo, hi, m, M) {
      var d = hi - lo;
      if (d >= M - m - 1e-9) return [m, M];
      if (lo < m) return [m, m + d];
      if (hi > M) return [M - d, M];
      return [lo, hi];
    }

    // the labels of the category axis (the ticks of the x axis of a point chart) of the window
    function xticks() {
      var px = P[0].px, list = [], step, last = -1e9, gap = horiz ? 16 : 64, i, c, v, a, b, g, d;
      if (!xaxis || !xtpl || t === "histogram") return;
      xaxis.textContent = "";
      if (POINTS[t]) {
        a = sp.x.min + ((zm.a - F0) / (F1 - F0)) * (sp.x.max - sp.x.min);
        b = sp.x.min + ((zm.b - F0) / (F1 - F0)) * (sp.x.max - sp.x.min);
        g = axis(a, b, false);
        d = decimals(g.step);
        for (v = Math.ceil(rd(a / g.step)) * g.step, i = 0; v <= b + 1e-9 && i < 12; v += g.step, i++) {
          c = xtpl.cloneNode(false);
          c.setAttribute("x", fx(F0 + ((v - a) / (b - a)) * (F1 - F0)));
          c.textContent = rd(v).toFixed(d);
          xaxis.appendChild(c);
        }
        return;
      }
      for (i = 0; i < px.length; i++) if (inWin(i)) list.push(i);
      step = horiz ? 1 : Math.max(1, Math.ceil(list.length / 7));
      for (i = 0; i < list.length; i += step) {
        v = mp(px[list[i]]);
        if (v - last >= gap) {
          c = xtpl.cloneNode(false);
          c.setAttribute(horiz ? "y" : "x", fx(horiz ? v + 4 : v));
          c.textContent = cut(P[0].x.labels[list[i]], horiz ? 22 : 14);
          xaxis.appendChild(c);
          last = v;
        }
      }
    }

    // the marks that sit on the category axis (or the x axis of a point chart) follow the window
    function place() {
      var s = (F1 - F0) / (zm.b - zm.a), v;
      keep.forEach(function (e) {
        v = e.len ? e.n * s : F0 + (e.n - zm.a) * s;
        e.el.setAttribute(e.k, fx(v));
        if (e.lab) {
          if (v < pl.x0 - 0.5 || v > pl.x1 + 0.5) e.el.setAttribute("hidden", ""); else e.el.removeAttribute("hidden");
        }
        if (e.dot && POINTS[t]) {
          v = P[0].series[e.sk].v[e.si];
          e.el.classList.toggle("bc-out", !(e.n >= zm.a - 1e-6 && e.n <= zm.b + 1e-6 && v >= zm.c - 1e-9 && v <= zm.d + 1e-9));
        }
      });
      xticks();
    }

    // a zoomed line or bar is cut at the edge of the plot (the room around it is for the dots at rest)
    function tight(on) {
      var v = [pl.x0, pl.y0, pl.x1 - pl.x0, pl.y1 - pl.y0];
      if (clipr && !POINTS[t]) ["x", "y", "width", "height"].forEach(function (k, i) { clipr.setAttribute(k, on ? fx(v[i]) : clip0[i]); });
    }

    function reset() {
      if (!zm) return;
      tight(false);
      keep.forEach(function (e) {
        e.el.setAttribute(e.k, e.s);
        if (e.lab) e.el.removeAttribute("hidden");
        if (e.dot) e.el.classList.remove("bc-out");
      });
      if (xaxis) {
        xaxis.textContent = "";
        xorig.forEach(function (n) { xaxis.appendChild(n); });
      }
      ends.forEach(function (e) { e.el.removeAttribute("hidden"); });
      rbtn.hidden = true;
      zm = null;
      if (off.some(Boolean)) {
        rescale();
        return;
      }
      // nothing is hidden: the first drawing of the Python side comes back as it was written
      run++;
      base.forEach(function (e) { e.el.setAttribute(e.k, e.s); });
      kids.forEach(function (e) {
        e.g.textContent = "";
        e.a.textContent = "";
        e.gk.forEach(function (n) { e.g.appendChild(n); });
        e.ak.forEach(function (n) { e.a.appendChild(n); });
      });
      var f = fit();
      ax.min = f.min;
      ax.max = f.max;
      ax.step = f.step;
      ax.dec = decimals(f.step);
    }

    function commit(w, shrink) {
      var f = whole(), x = pair(w.a, w.b, F0, F1), y;
      w.a = x[0];
      w.b = x[1];
      if (POINTS[t]) {
        y = pair(w.c, w.d, f.c, f.d);
        w.c = y[0];
        w.d = y[1];
      }
      if (w.a <= F0 && w.b >= F1 && (!POINTS[t] || (w.c <= f.c && w.d >= f.d))) {
        reset();
        return;
      }
      if (!(w.b - w.a > 1e-6) || (shrink && count(w) < 2)) return;
      zm = w;
      tight(true);
      rbtn.hidden = false;
      ends.forEach(function (e) { e.el.setAttribute("hidden", ""); });
      hide();
      rescale();
    }

    function zoomFrom(w0, f, ca, cc) {
      var w = { a: ca - (ca - w0.a) / f, b: ca + (w0.b - ca) / f };
      if (POINTS[t]) {
        w.c = cc - (cc - w0.c) / f;
        w.d = cc + (w0.d - cc) / f;
      }
      commit(w, f > 1);
    }

    function stepBy(f, ca) {
      var w = now();
      zoomFrom(w, f, ca === undefined ? (w.a + w.b) / 2 : ca, (w.c + w.d) / 2);
    }

    function shift(da, dc) {
      var w = now();
      if (zm) commit({ a: w.a + da, b: w.b + da, c: w.c + dc, d: w.d + dc }, false);
    }

    // the rectangle of a drag, kept inside the plot; a category chart takes the whole other side
    function selection(u) {
      var d = drag.u, x = cl(Math.min(d.x, u.x), pl.x0, pl.x1), y = cl(Math.min(d.y, u.y), pl.y0, pl.y1);
      var w = cl(Math.max(d.x, u.x), pl.x0, pl.x1) - x, h = cl(Math.max(d.y, u.y), pl.y0, pl.y1) - y;
      if (!POINTS[t]) {
        if (horiz) { x = pl.x0; w = pl.x1 - pl.x0; } else { y = pl.y0; h = pl.y1 - pl.y0; }
      }
      return { x: x, y: y, w: w, h: h };
    }

    function unsel() {
      if (sel) {
        sel.parentNode.removeChild(sel);
        sel = null;
      }
    }

    function stop(id) {
      delete ptrs[id];
      if (Object.keys(ptrs).length < 2) pin = null;
      if (!drag || drag.id === id) unsel();
      if (drag && drag.id === id) drag = null;
      if (!Object.keys(ptrs).length) {
        doc.removeEventListener("pointermove", move);
        doc.removeEventListener("pointerup", up);
        doc.removeEventListener("pointercancel", cancel);
      }
    }

    function down(e) {
      var u = units(e), id = e.pointerId || 0, k;
      if (e.button) return;
      if (!Object.keys(ptrs).length) {
        doc.addEventListener("pointermove", move);
        doc.addEventListener("pointerup", up);
        doc.addEventListener("pointercancel", cancel);
      }
      ptrs[id] = u;
      k = Object.keys(ptrs);
      if (k.length === 2) {
        pin = { w: now(), d: Math.hypot(ptrs[k[0]].x - ptrs[k[1]].x, ptrs[k[0]].y - ptrs[k[1]].y) || 1 };
        u = { x: (ptrs[k[0]].x + ptrs[k[1]].x) / 2, y: (ptrs[k[0]].y + ptrs[k[1]].y) / 2 };
        pin.ca = orig(coord(u));
        pin.cc = POINTS[t] ? val(u.y) : 0;
        unsel();
        drag = null;
      } else if (k.length === 1 && inPlot(u)) {
        drag = { id: id, u: u, w: now(), pan: e.shiftKey };
      }
    }

    function move(e) {
      var id = e.pointerId || 0, u = units(e), k, r, w;
      if (!ptrs[id]) return;
      ptrs[id] = u;
      if (pin) {
        k = Object.keys(ptrs);
        zoomFrom(pin.w, (Math.hypot(ptrs[k[0]].x - ptrs[k[1]].x, ptrs[k[0]].y - ptrs[k[1]].y) || 1) / pin.d, pin.ca, pin.cc);
        return;
      }
      if (!drag || drag.id !== id) return;
      if (drag.pan) {
        w = drag.w;
        k = -((coord(u) - coord(drag.u)) * (w.b - w.a)) / (F1 - F0);
        r = POINTS[t] ? ((u.y - drag.u.y) * (w.d - w.c)) / (pl.y1 - pl.y0 - 2 * pad) : 0;
        if (zm) commit({ a: w.a + k, b: w.b + k, c: w.c + r, d: w.d + r }, false);
        return;
      }
      r = selection(u);
      if (!sel) {
        sel = doc.createElementNS(svg.namespaceURI, "rect");
        sel.classList.add("bc-sel");
        svg.appendChild(sel);
      }
      sel.setAttribute("x", fx(r.x));
      sel.setAttribute("y", fx(r.y));
      sel.setAttribute("width", fx(r.w));
      sel.setAttribute("height", fx(r.h));
    }

    function up(e) {
      var id = e.pointerId || 0, r, w;
      if (drag && drag.id === id && !drag.pan && !pin) {
        r = selection(units(e));
        if (POINTS[t] ? r.w >= 6 && r.h >= 6 : (horiz ? r.h : r.w) >= 6) {
          w = horiz ? { a: orig(r.y), b: orig(r.y + r.h) } : { a: orig(r.x), b: orig(r.x + r.w) };
          if (POINTS[t]) {
            w.c = val(r.y + r.h);
            w.d = val(r.y);
          }
          commit(w, true);
        }
      }
      stop(id);
    }

    function cancel(e) {
      stop(e.pointerId || 0);
    }

    function wheel(e) {
      var u;
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      u = units(e);
      if (e.deltaY) zoomFrom(now(), e.deltaY < 0 ? 1.25 : 0.8, orig(coord(u)), POINTS[t] ? val(u.y) : 0);
    }

    function zkey(e) {
      var k = e.key, w = now(), d = (w.b - w.a) / 10, c = (w.d - w.c) / 10;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (k === "+" || k === "=" || k === "-" || k === "_") {
        stepBy(k === "+" || k === "=" ? 1.5 : 1 / 1.5, !POINTS[t] && inWin(cur) ? P[0].px[cur] : undefined);
      } else if (k === "0" || k === "Escape") {
        reset();
      } else if (e.shiftKey && /^Arrow(Left|Right|Up|Down)$/.test(k)) {
        shift(/Right|Down/.test(k) ? d : -d, POINTS[t] ? (k === "ArrowUp" ? c : k === "ArrowDown" ? -c : 0) : 0);
      } else return;
      e.preventDefault();
    }

    function tools() {
      var bar = doc.createElement("div");
      bar.className = "bc-ztools";
      [["Zoom in", function () { stepBy(1.5); }], ["Zoom out", function () { stepBy(1 / 1.5); }], ["Reset zoom", reset]].forEach(function (d, i) {
        var b = doc.createElement("button");
        b.type = "button";
        b.className = "bc-btn";
        b.textContent = d[0];
        b.addEventListener("click", d[1]);
        if (i === 2) { b.hidden = true; rbtn = b; }
        bar.appendChild(b);
      });
      fig.insertBefore(bar, fig.querySelector(".bc-tools") || fig.querySelector("script.bc-spec"));
    }

    function grab(el, k, len) {
      keep.push({ el: el, k: k, s: el.getAttribute(k), n: +el.getAttribute(k), len: len, sk: sOf(el), si: +el.getAttribute("data-i"), dot: el.classList.contains("bc-dot") });
    }

    if (zoomOn) {
      each(".bc-dot", function (el) { grab(el, "cx"); });
      each(".bc-bar", function (el) {
        grab(el, horiz ? "y" : "x");
        grab(el, horiz ? "height" : "width", 1);
      });
      each(".bc-hl", function (el) {
        grab(el, "x");
        grab(el, "width", 1);
      });
      if (t === "histogram") {
        each(".bc-xt", function (el) {
          grab(el, "x");
          keep[keep.length - 1].lab = 1;
        });
      }
      if (xaxis) {
        xorig = Array.prototype.slice.call(xaxis.childNodes);
        xtpl = xaxis.querySelector(".bc-xt");
      }
      each(".bc-line,.bc-dot,.bc-bar,.bc-end", function (el) {
        ["d", "cy", "y", "height", "x", "width"].forEach(function (k) {
          if (el.hasAttribute(k)) base.push({ el: el, k: k, s: el.getAttribute(k) });
        });
      });
      for (var q in ticks) {
        kids.push({ g: ticks[q].g, a: ticks[q].a, gk: Array.prototype.slice.call(ticks[q].g.childNodes), ak: Array.prototype.slice.call(ticks[q].a.childNodes) });
      }
      clipr = fig.querySelector("clipPath rect");
      if (clipr) clip0 = ["x", "y", "width", "height"].map(function (k) { return clipr.getAttribute(k); });
      tools();
      svg.style.touchAction = "pan-y";
      svg.style.userSelect = "none";
      svg.addEventListener("pointerdown", down);
      svg.addEventListener("wheel", wheel, { passive: false });
      svg.addEventListener("dblclick", function (e) { if (inPlot(units(e))) reset(); });
      if (hit0) hit0.addEventListener("keydown", zkey);
    }

    each(".bc-lg", function (el) {
      var k = sOf(el);
      el.addEventListener("click", function () { toggle(k); });
      el.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { toggle(k); e.preventDefault(); }
      });
    });
  }

  function init(root) {
    all(root, "figure[data-beanie-chart]", start);
  }

  init(doc);
  // A page that puts figures in after the load (the admin panel swaps them in with htmx) fires
  // this event on the document when it is done; a figure that is started already is skipped.
  doc.addEventListener("htmx:afterSettle", function () { init(doc); });
})();
