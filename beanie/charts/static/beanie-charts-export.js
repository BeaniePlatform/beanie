/* Written from scratch for Beanie. The picture export of the charts, in a file
 * of its own so that a page without export does not load it. It saves the chart
 * as SVG or PNG in the browser: the file goes to the disk of the visitor and
 * nothing goes anywhere else. The picture holds the chart only, no time, no
 * address, no user data. */
(function () {
  "use strict";
  var doc = document;

  function all(root, sel, fn) {
    Array.prototype.forEach.call(root.querySelectorAll(sel), fn);
  }

  function slug(s) {
    return String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60);
  }

  var started = new WeakSet();

  function start(fig) {
    if (started.has(fig)) return;
    started.add(fig);
    var svg = fig.querySelector(".bc-svg"), tools = fig.querySelector(".bc-tools"), box = svg && (svg.getAttribute("viewBox") || "").split(/[ ,]+/);
    if (!tools || !box || box.length !== 4 || !(+box[2] > 0) || !(+box[3] > 0)) return;

    function save(blob, name) {
      var u = URL.createObjectURL(blob), a = doc.createElement("a");
      a.href = u;
      a.download = name;
      fig.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(u); }, 1000);
    }

    // a copy of the live picture: hidden series stay hidden, the colors of the
    // page theme replace the variables, the font is embedded when it was loaded
    function picture() {
      var clone = svg.cloneNode(true), cs = window.getComputedStyle(svg), font = window.BeanieChartsFont, css = "", style;
      all(clone, ".bc-s.bc-off,.bc-end.bc-off,.bc-dot.bc-out,.bc-dot:not([data-keep]),.bc-cross,.bc-hit,[hidden]", function (el) { el.remove(); });
      all(clone, ".bc-lg.bc-off", function (el) {
        el.classList.remove("bc-off");
        el.setAttribute("opacity", "0.35");
      });
      [clone].concat(Array.prototype.slice.call(clone.querySelectorAll("*"))).forEach(function (el) {
        Array.prototype.forEach.call(el.attributes, function (a) {
          a.value = a.value.replace(/var\(\s*(--[\w-]+)\s*(?:,\s*([^)]*))?\)/g, function (m, name, fallback) {
            return cs.getPropertyValue(name).trim() || (fallback || "").trim();
          });
        });
      });
      if (font) {
        [400, 600].forEach(function (weight) {
          if (font[weight]) css += "@font-face{font-family:Inter;font-weight:" + weight + ";src:url(data:font/woff2;base64," + String(font[weight]).replace(/[^A-Za-z0-9+\/=]/g, "") + ")}";
        });
        if (css) {
          css = "/* Inter, Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter), SIL Open Font License 1.1 (http://scripts.sil.org/OFL) */" + css;
        }
        style = doc.createElementNS(svg.namespaceURI, "style");
        style.textContent = css;
        clone.insertBefore(style, clone.firstChild);
      }
      return new XMLSerializer().serializeToString(clone);
    }

    function exportAs(kind) {
      var text = picture(), t = svg.querySelector("title"), name = slug(t ? t.textContent : "") || slug(fig.id) || "chart", img;
      if (kind === "svg") {
        save(new Blob([text], { type: "image/svg+xml" }), name + ".svg");
        return;
      }
      img = doc.createElement("img");
      img.onload = function () {
        var cv = doc.createElement("canvas"), cx;
        cv.width = box[2] * 2;
        cv.height = box[3] * 2;
        cx = cv.getContext("2d");
        if (!cx) return;
        cx.drawImage(img, 0, 0, cv.width, cv.height);
        cv.toBlob(function (b) { if (b) save(b, name + ".png"); }, "image/png");
      };
      img.onerror = function () {};
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(text);
    }

    all(tools, ".bc-btn[data-act]", function (b) {
      b.addEventListener("click", function () { exportAs(b.getAttribute("data-act") === "png" ? "png" : "svg"); });
    });
    tools.removeAttribute("hidden");
  }

  function init(root) {
    all(root, "figure[data-beanie-chart]", start);
  }

  init(doc);
  // figures put in after the load (see beanie-charts.js): a started figure is skipped
  doc.addEventListener("htmx:afterSettle", function () { init(doc); });
})();
