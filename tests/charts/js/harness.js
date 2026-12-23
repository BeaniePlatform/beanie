// A jsdom page with the script loaded and the browser parts jsdom lacks
// replaced by recording stubs (layout box, animation frames, media query,
// object URLs, canvas). Nothing here reaches a network.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { pathToFileURL } = require("url");
const { JSDOM, VirtualConsole } = require("jsdom");

const DIR = path.resolve(__dirname, "../../../beanie/charts/static");
const SCRIPT = path.join(DIR, "beanie-charts.js");
const EXPORT = path.join(DIR, "beanie-charts-export.js");

function load(html, opts) {
  const o = Object.assign({ reduce: false, font: null, scripts: [SCRIPT, EXPORT], errors: [] }, opts || {});
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (e) => o.errors.push(e));
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "https://example.test/page", virtualConsole });
  const w = dom.window;
  const d = w.document;
  const env = { noContext: false, frames: [], blobs: [], revoked: [], clicks: [], created: [], canvas: null, fetched: [] };
  // the layout box: one client pixel is one viewBox unit
  w.Element.prototype.getBoundingClientRect = function () {
    return { left: 0, top: 0, width: 1000, height: 540, right: 1000, bottom: 540 };
  };
  w.matchMedia = (q) => ({ matches: o.reduce && /reduced-motion/.test(q), media: q });
  w.requestAnimationFrame = (fn) => env.frames.push(fn);
  w.fetch = () => { env.fetched.push("fetch"); throw new Error("no network"); };
  w.XMLHttpRequest = function () { env.fetched.push("xhr"); throw new Error("no network"); };
  w.URL.createObjectURL = (b) => { env.blobs.push(b); return "blob:https://example.test/" + env.blobs.length; };
  w.URL.revokeObjectURL = (u) => env.revoked.push(u);
  if (o.font) w.BeanieChartsFont = o.font;
  const RealBlob = w.Blob;
  w.Blob = function (parts, init) {
    const b = new RealBlob(parts, init);
    b.text = () => Promise.resolve(parts.join(""));
    return b;
  };
  const make = d.createElement.bind(d);
  d.createElement = (tag, ...rest) => {
    const el = make(tag, ...rest);
    env.created.push(el);
    if (String(tag).toLowerCase() === "canvas") {
      const calls = [];
      const ctx = { drawImage: (...a) => calls.push(a), fillRect() {} };
      env.canvas = { el, calls };
      el.getContext = () => (env.noContext ? null : ctx);
      el.toBlob = (cb, type) => cb(new w.Blob(["png"], { type }));
    }
    if (String(tag).toLowerCase() === "a") el.click = () => env.clicks.push({ href: el.href, download: el.download });
    return el;
  };
  for (const file of o.scripts) {
    new vm.Script(fs.readFileSync(file, "utf8"), { filename: pathToFileURL(file).href }).runInContext(dom.getInternalVMContext());
  }
  const api = {
    dom, w, d, env, errors: o.errors,
    fig: (i) => d.querySelectorAll("figure.bc")[i || 0],
    fire(el, type, init) {
      const E = /^key/.test(type) ? w.KeyboardEvent : w.MouseEvent;
      const ev = new E(type, Object.assign({ bubbles: true, cancelable: true }, init));
      el.dispatchEvent(ev);
      return ev;
    },
    // run the queued animation frames until the animation ends (200 ms)
    settle() {
      let t = 0;
      for (let guard = 0; env.frames.length && guard < 100; guard++) {
        const fns = env.frames.splice(0);
        t += 50;
        fns.forEach((f) => f(t));
      }
    },
  };
  return api;
}

module.exports = { load, SCRIPT, EXPORT, DIR };
