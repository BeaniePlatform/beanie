// Drives the dropdown "Collections" and preset buttons of the role form
// (static/admin.js) in jsdom: the rights checkboxes ([data-one]) stay shown
// and enabled in every mode, while the selected-collections textareas
// ([data-select]) are shown and enabled only when mode is "selected" and
// hidden and disabled in "all" and "non_sensitive" so they are not posted.
// usage: node role_form_modes_test.js page.html admin.js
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

const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/admin/roles/new" });
const w = dom.window;
const d = w.document;
w.eval(script);

const form = d.querySelector("[data-role-form]");
const select = form.querySelector("[data-collections]");
const oneBlock = form.querySelector("[data-one]");
const selectBlock = form.querySelector("[data-select]");
const ones = () => Array.from(form.querySelectorAll("[data-one] input"));
const areas = () => Array.from(form.querySelectorAll("[data-select] textarea"));

check("the page has the one-line ticks", ones().length > 0);
check("the page has the selected-collections textareas", areas().length === 2);
check("initial selected role shows the select block", selectBlock.hidden === false);
check("initial selected role enables the select textareas", areas().every((box) => box.disabled === false));

function choose(mode) {
  select.value = mode;
  select.dispatchEvent(new w.Event("change", { bubbles: true }));
}

for (const mode of ["selected", "all", "non_sensitive", "selected"]) {
  choose(mode);
  const per = mode === "selected";
  check(mode + ": every one-line tick stays enabled", ones().every((box) => box.disabled === false));
  check(mode + ": the one line stays shown", oneBlock.hidden === false);
  check(mode + ": every select textarea is " + (per ? "enabled" : "disabled"), areas().every((box) => box.disabled === !per));
  check(mode + ": the select block is " + (per ? "shown" : "hidden"), selectBlock.hidden === !per);
}

const anyPreset = form.querySelector('[data-preset][data-needs="0"]');
const selectedPreset = form.querySelector('[data-preset][data-needs="1"]');
check("the page has a non-selected preset", anyPreset !== null);
check("the page has a selected preset", selectedPreset !== null);
if (anyPreset && selectedPreset) {
  anyPreset.click();
  check("non-selected preset switches collections to all", select.value === "all");
  check("non-selected preset hides select block", selectBlock.hidden === true);
  check("non-selected preset disables select textareas", areas().every((box) => box.disabled === true));

  selectedPreset.click();
  check("selected preset switches collections to selected", select.value === "selected");
  check("selected preset shows select block", selectBlock.hidden === false);
  check("selected preset enables select textareas", areas().every((box) => box.disabled === false));
}

console.log(failures === 0 ? "ALL OK" : "FAILURES: " + failures);
process.exit(failures === 0 ? 0 : 1);
