// The checks of the Lawyer (planning: comment on issue 481, A1 to A5, B, V) as tests
// that grep the text of the script, and the size budget of the script.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const zlib = require("zlib");
const { minify } = require("terser");
const { SCRIPT, EXPORT } = require("./harness");

const core = fs.readFileSync(SCRIPT, "utf8");
const exp = fs.readFileSync(EXPORT, "utf8");
const FILES = { "beanie-charts.js": core, "beanie-charts-export.js": exp };
const src = [core, exp].join("\n");

const A = {
  // A1 storage and identifiers
  A1: ["localStorage", "sessionStorage", "indexedDB", "document\\.cookie", "\\bcookie", "\\bcaches\\b", "serviceWorker", "navigator\\.storage"],
  // A2 network
  A2: ["\\bfetch\\b", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "new Image", "\\bimport\\s*\\(", "importScripts", "preload", "https?:", "\\/\\/[a-z]"],
  // A3 device reading and identification
  A3: ["userAgent", "navigator\\.", "\\blanguages?\\b", "platform", "\\bscreen\\b", "devicePixelRatio", "window\\.name", "geolocation", "mediaDevices", "clipboard", "toDataURL", "getImageData", "WebGL", "getContext\\(['\"](webgl|experimental)"],
  // A4 dangerous calls
  A4: ["\\beval\\b", "new Function", "\\bFunction\\(", "innerHTML", "outerHTML", "insertAdjacentHTML", "document\\.write", "window\\.open", "location\\.(assign|replace|href)", "setTimeout\\s*\\(\\s*['\"]", "setInterval\\s*\\(\\s*['\"]", "\\.setAttribute\\(\\s*['\"](style|on)", "javascript:"],
};

const OFL_NOTICE =
  "/* Inter, Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter), SIL Open Font License 1.1 (http://scripts.sil.org/OFL) */";

for (const [id, words] of Object.entries(A)) {
  test(`${id}: the script text has none of the forbidden words`, () => {
    for (const w of words) {
      const hits = src
        .split("\n")
        .map((l, i) => [i + 1, l])
        .filter(([, l]) => new RegExp(w, "i").test(l.replace(OFL_NOTICE, "")));
      assert.deepEqual(hits, [], `${id} ${w}: ${JSON.stringify(hits)}`);
    }
  });
}

test("A5: the file has no third party code marker, it is ours", () => {
  for (const text of Object.values(FILES)) assert.ok(/Written from scratch for Beanie/.test(text));
  for (const lib of ["d3", "Chart\\.js", "Plotly", "jQuery", "lodash", "umd", "webpack", "sourceMappingURL"]) {
    assert.ok(!new RegExp(lib, "i").test(src), lib);
  }
});

test("B and V: no device pixel read, only blob download from our own canvas, revoke after the download", () => {
  assert.ok(/URL\.revokeObjectURL/.test(src));
  assert.ok(/URL\.createObjectURL/.test(src));
  assert.ok(/\.toBlob\(/.test(src));
  assert.ok(/\.download\s*=/.test(src));
  assert.ok(!/\btitle\b\s*=|setAttribute\(\s*['"]title/.test(src), "no title attribute written");
});

test("V: text only through textContent, attributes only from the contract list", () => {
  const set = [...src.matchAll(/setAttribute\(\s*['"]([\w-]+)['"]/g)].map((m) => m[1]);
  const allowed = new Set(["d", "x", "y", "width", "height", "cx", "cy", "r", "x1", "x2", "y1", "y2", "aria-pressed", "aria-live", "hidden", "opacity"]);
  for (const a of set) assert.ok(allowed.has(a), "attribute " + a);
});

async function sizes(text) {
  const out = await minify(text, { compress: { passes: 2 }, mangle: true, format: { comments: false } });
  const min = Buffer.from(out.code, "utf8");
  return { min: min.length, gz: zlib.gzipSync(min, { level: 9 }).length };
}

test("the size budget of the always loaded script: at most 18 KB minified and 7 KB gzipped (12 and 4.5 KB of decision 126, raised by Roman for the zoom, #503)", async () => {
  const z = await sizes(core);
  console.log(`# beanie-charts.js minified ${z.min} bytes, gzip ${z.gz} bytes`);
  assert.ok(z.min <= 18 * 1024, `minified ${z.min} > 18432`);
  assert.ok(z.gz <= 7 * 1024, `gzip ${z.gz} > 7168`);
});

test("the export script stays small too (loaded only on a page with export)", async () => {
  const z = await sizes(exp);
  console.log(`# beanie-charts-export.js minified ${z.min} bytes, gzip ${z.gz} bytes`);
  assert.ok(z.min <= 3 * 1024, `minified ${z.min} > 3072`);
  assert.ok(z.gz <= 1.5 * 1024, `gzip ${z.gz} > 1536`);
});

test("each script is one closed function, it adds no global name", () => {
  for (const text of Object.values(FILES)) {
    assert.ok(/^\/\*[\s\S]*?\*\/\s*\(function\s*\(\)\s*\{/.test(text.trim()));
    assert.ok(/\}\)\(\);?\s*$/.test(text.trim()));
  }
});
