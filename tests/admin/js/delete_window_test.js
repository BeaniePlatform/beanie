// Drives the delete window part of static/admin.js in jsdom.
// usage: node delete_window_test.js page.html admin.js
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

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/sd_notes/delete" });
const w = dom.window;
const d = w.document;
w.eval(script);

const form = d.getElementById("delete-form");
const word = d.getElementById("delete-word-box");
const count = d.getElementById("delete-count-box");
const button = d.getElementById("delete-submit");
const soft = d.querySelector('input[name="hard"][value="0"]');
const hard = d.querySelector('input[name="hard"][value="1"]');

check("the window has both choices", !!(form && soft && hard && button));
check("marking is the default: the word is hidden", word.hidden === true);
check("marking is the default: the number is shown", !count || count.hidden === false);
check("marking is the default: the button says Delete", button.textContent.trim() === "Delete");

hard.checked = true;
hard.dispatchEvent(new w.Event("change", { bubbles: true }));
check("permanent: the word is shown", word.hidden === false);
check("permanent: the number is hidden", !count || count.hidden === true);
check("permanent: the button says Delete permanently", button.textContent.trim() === "Delete permanently");
check("permanent: the button is the red one", button.classList.contains("btn-danger-solid"));

soft.checked = true;
soft.dispatchEvent(new w.Event("change", { bubbles: true }));
check("back to marking: the word is hidden again", word.hidden === true);
check("back to marking: the button is the usual one", button.classList.contains("btn-primary") && !button.classList.contains("btn-danger-solid"));

if (!failures) console.log("ALL OK");
process.exit(failures ? 1 : 0);
