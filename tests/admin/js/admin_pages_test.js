// Drives static/admin.js in jsdom across a page swap done by htmx.
// usage: node admin_pages_test.js plain.html documents.html admin.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [plainFile, docsFile, scriptFile] = process.argv.slice(2);
const strip = (file) => fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const plain = strip(plainFile);
const docs = strip(docsFile);
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}
function open(html) {
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/orders" });
  dom.window.eval(script);
  return dom.window;
}
function bodyOf(html) {
  return new JSDOM(html).window.document.body.innerHTML;
}
// what htmx does with a boosted link: the body is replaced by the new one
function swap(w, html) {
  w.document.body.innerHTML = bodyOf(html);
}
function tick(w, box, on) {
  box.checked = on;
  box.dispatchEvent(new w.Event("change", { bubbles: true }));
}
const click = (w, el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true, cancelable: true }));

// a page without documents first, then the list of documents
let w = open(plain);
let d = w.document;
swap(w, docs);
let boxes = d.querySelectorAll("input.pick");
check("the swapped page has documents to tick", boxes.length >= 2, String(boxes.length));
check("without actions the ticks belong to no form", !d.querySelector("input.pick[form]"));
check("the bar is hidden before ticking", d.getElementById("sel-bar").hidden === true);
tick(w, boxes[0], true);
check("ticking shows the bar of the new page", d.getElementById("sel-bar").hidden === false);
check("the bar counts the tick", d.getElementById("sel-count").textContent === "1");
const first = d.querySelector("#sel-bar [data-pick]");
check("the links carry the ticked id", !first || first.getAttribute("href").includes("ids=" + encodeURIComponent(boxes[0].value)));
click(w, d.getElementById("sel-clear"));
check("Clear unticks the boxes", !d.querySelector("input.pick:checked"));
check("Clear hides the bar", d.getElementById("sel-bar").hidden === true);

// documents first, then another swap of the list
w = open(docs);
d = w.document;
swap(w, docs);
boxes = d.querySelectorAll("input.pick");
tick(w, boxes[1], true);
check("after a second swap the new bar shows", d.getElementById("sel-bar").hidden === false);
click(w, d.getElementById("sel-clear"));
check("after a second swap Clear works", d.getElementById("sel-bar").hidden === true && !d.querySelector("input.pick:checked"));

// the theme switch of a swapped page
w = open(plain);
d = w.document;
swap(w, docs);
d.documentElement.setAttribute("data-theme", "light");
click(w, d.getElementById("theme-toggle"));
check("the theme button of the swapped page switches the theme", d.documentElement.getAttribute("data-theme") === "dark");
click(w, d.getElementById("theme-toggle"));
check("and back", d.documentElement.getAttribute("data-theme") === "light");

console.log(failures ? failures + " FAILED" : "ALL OK");
process.exit(failures ? 1 : 0);
