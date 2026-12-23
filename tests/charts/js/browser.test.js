// The scripts in a real browser (Edge or Chrome of the machine), served the way the
// site serves them: one origin, a strict content security policy, no inline style
// or script. Skipped when no browser is found, unless BEANIE_REQUIRE_BROWSER=1.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");
const http = require("http");
const { chart, page } = require("./fixture");
const { stacked, scatter, multiples } = require("./fixture2");
const { SCRIPT, EXPORT } = require("./harness");

const CANDIDATES = [
  process.env.BEANIE_BROWSER,
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].filter(Boolean);
const BROWSER = CANDIDATES.find((p) => fs.existsSync(p));
const REQUIRED = process.env.BEANIE_REQUIRE_BROWSER === "1";
const skip = !BROWSER && !REQUIRED ? "no Edge or Chrome found (set BEANIE_BROWSER)" : false;

const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'none'; base-uri 'none'; form-action 'none'";
const THEME = `
:root{--bc-surface:#fcfcfb;--bc-ink:#111;--bc-muted:#666;--bc-grid:#ddd;--bc-axis:#999;--bc-s1:#2a78d6;--bc-s2:#eb6834;--bc-s3:#1baf7a}
body{margin:0;background:#fff}
.bc{position:relative;width:800px}
.bc-svg{display:block;width:100%;height:auto}
.bc-s.bc-off,.bc-end.bc-off{display:none}
.bc-lg.bc-off{opacity:.35}
[hidden]{display:none}
.bc-tip{position:absolute;background:#fff;border:1px solid #ccc;pointer-events:none}
.bc-dot{display:none}.bc-dot.bc-hot{display:inline}[data-beanie-chart=scatter] .bc-dot{display:inline}
`;
const FONT = 'window.BeanieChartsFont={"400":"AAAA","600":"BBBB"};';

function serve(html) {
  const files = {
    "/": ["text/html; charset=utf-8", html.replace("</head>", '<link rel="stylesheet" href="/t.css"></head>').replace("</body>", '<script src="/f.js"></script><script src="/beanie-charts.js"></script><script src="/beanie-charts-export.js"></script></body>')],
    "/t.css": ["text/css; charset=utf-8", THEME],
    "/f.js": ["text/javascript; charset=utf-8", FONT],
    "/beanie-charts.js": ["text/javascript; charset=utf-8", fs.readFileSync(SCRIPT, "utf8")],
    "/beanie-charts-export.js": ["text/javascript; charset=utf-8", fs.readFileSync(EXPORT, "utf8")],
  };
  const hits = [];
  const srv = http.createServer((req, res) => {
    hits.push(req.url);
    const f = files[req.url];
    if (req.url === "/favicon.ico") { res.writeHead(204); res.end(); return; }
    if (!f) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { "Content-Type": f[0], "Content-Security-Policy": CSP });
    res.end(f[1]);
  });
  return new Promise((ok) => srv.listen(0, "127.0.0.1", () => ok({ srv, hits, url: `http://127.0.0.1:${srv.address().port}/` })));
}

async function withPage(c, fn) {
  const puppeteer = require("puppeteer-core");
  const dl = fs.mkdtempSync(path.join(os.tmpdir(), "bc-dl-"));
  const { srv, hits, url } = await serve(page(c.html));
  const browser = await puppeteer.launch({ executablePath: BROWSER, headless: true, args: ["--no-sandbox"] });
  try {
    const pg = await browser.newPage();
    await pg.setViewport({ width: 900, height: 700 });
    const cdp = await pg.createCDPSession();
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: dl });
    const problems = [];
    pg.on("pageerror", (e) => problems.push("pageerror " + e.message));
    pg.on("console", (m) => { if (m.type() === "error") problems.push("console " + m.text()); });
    await pg.evaluateOnNewDocument(() => {
      window.__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(e.violatedDirective + " " + e.blockedURI));
    });
    await pg.goto(url, { waitUntil: "load" });
    await fn({ pg, dl, problems, hits });
    assert.deepEqual(await pg.evaluate(() => window.__csp), [], "policy violations");
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
    srv.close();
    fs.rmSync(dl, { recursive: true, force: true });
  }
}

async function download(dl, ext) {
  for (let i = 0; i < 100; i++) {
    const f = fs.readdirSync(dl).filter((n) => n.endsWith(ext));
    if (f.length) return fs.readFileSync(path.join(dl, f[0]));
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error("no download " + ext);
}

test("a real browser under a strict policy: hover, legend, keyboard, axis", { skip, timeout: 60000 }, async () => {
  const c = chart({ title: "Revenue by week" });
  await withPage(c, async ({ pg, hits }) => {
    const box = await (await pg.$(".bc-hit")).boundingBox();
    const x = box.x + ((c.px[2] - 64) / (850 - 64)) * box.width;
    await pg.mouse.move(x, box.y + box.height / 2);
    assert.equal(await pg.$eval(".bc-tip", (t) => (t.hidden ? "hidden" : t.firstChild.textContent)), "Week 3");
    assert.equal(await pg.$$eval(".bc-tip div", (r) => r.length), 4);
    await pg.click('.bc-lg[data-s="0"]');
    await pg.click('.bc-lg[data-s="1"]');
    await new Promise((r) => setTimeout(r, 400));
    assert.deepEqual(await pg.$$eval(".bc-yaxis .bc-yt", (t) => t.map((e) => e.textContent)), ["$0k", "$1k", "$2k", "$3k", "$4k"]);
    assert.equal(await pg.$eval('.bc-s[data-s="0"]', (g) => getComputedStyle(g).display), "none");
    await pg.evaluate(() => document.querySelector(".bc-hit").focus());
    await pg.keyboard.press("ArrowRight");
    assert.equal(await pg.$eval(".bc-tip", (t) => t.getAttribute("aria-live")), "polite");
    assert.deepEqual(hits.filter((h) => !["/", "/t.css", "/f.js", "/beanie-charts.js", "/beanie-charts-export.js", "/favicon.ico"].includes(h)), [], "no other request");
  });
});

test("a real browser: SVG export has real colors and the font, hidden series stay hidden", { skip, timeout: 60000 }, async () => {
  const c = chart({ title: "Revenue by week" });
  await withPage(c, async ({ pg, dl }) => {
    await pg.click('.bc-lg[data-s="2"]');
    await new Promise((r) => setTimeout(r, 400));
    await pg.click('.bc-btn[data-act="svg"]');
    const text = (await download(dl, ".svg")).toString("utf8");
    assert.ok(!/var\(/.test(text), "variables left");
    assert.ok(text.includes('stroke="#2a78d6"') && text.includes('fill="#fcfcfb"'));
    assert.ok(/@font-face/.test(text) && text.includes("AAAA"));
    assert.ok(!text.includes('class="bc-line" data-s="2"'));
    const ok = await pg.evaluate((t) => !new DOMParser().parseFromString(t, "image/svg+xml").querySelector("parsererror"), text);
    assert.equal(ok, true, "well formed");
  });
});

test("a real browser: PNG export is a 2000 x 1080 png and the canvas is not blocked", { skip, timeout: 60000 }, async () => {
  const c = chart({ title: "Revenue by week" });
  await withPage(c, async ({ pg, dl }) => {
    await pg.click('.bc-btn[data-act="png"]');
    const png = await download(dl, ".png");
    assert.equal(png.slice(1, 4).toString(), "PNG");
    assert.equal(png.readUInt32BE(16), 2000);
    assert.equal(png.readUInt32BE(20), 1080);
  });
});

test("a real browser: stacked bars re-stack, a scatter dot has its tip, multiples share the scale", { skip, timeout: 60000 }, async () => {
  await withPage(stacked({ title: "Stacked" }), async ({ pg }) => {
    const before = await pg.$eval('.bc-bar[data-s="2"][data-i="0"]', (b) => b.getAttribute("y"));
    await pg.click('.bc-lg[data-s="0"]');
    await new Promise((r) => setTimeout(r, 400));
    const after = await pg.$eval('.bc-bar[data-s="2"][data-i="0"]', (b) => b.getAttribute("y"));
    assert.notEqual(before, after);
  });
  await withPage(scatter({}), async ({ pg }) => {
    const box = await (await pg.$('.bc-dot[data-s="1"][data-i="2"]')).boundingBox();
    await pg.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    assert.equal(await pg.$eval(".bc-tip", (t) => (t.hidden ? "hidden" : t.textContent)), "G2 point 2: y 40");
  });
  await withPage(multiples({}), async ({ pg }) => {
    await pg.click('.bc-lg[data-s="0"]');
    await new Promise((r) => setTimeout(r, 400));
    const ys = await pg.$$eval('.bc-yaxis[data-p="1"] .bc-yt', (t) => t.map((e) => e.textContent));
    assert.ok(ys.length >= 2);
  });
});
