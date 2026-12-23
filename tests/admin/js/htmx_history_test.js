// Loads the real htmx.min.js into jsdom with the config of a page of the panel.
// usage: node htmx_history_test.js page.html htmx.min.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [pageFile, scriptFile] = process.argv.slice(2);
const html = fs.readFileSync(pageFile, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/orders" });
const w = dom.window;
w.eval(script);

(async () => {
  // htmx reads the config of the page once the document is ready
  if (w.document.readyState !== "complete") {
    await new Promise((r) => w.addEventListener("load", r));
  }

  check("htmx loaded", !!w.htmx);
  check("htmx keeps no page snapshots", w.htmx.config.historyCacheSize === 0, String(w.htmx.config.historyCacheSize));
  check("a missing snapshot reloads the page from the server", w.htmx.config.refreshOnHistoryMiss === true);

  console.log(failures ? failures + " FAILED" : "ALL OK");
  process.exit(failures ? 1 : 0);
})();
