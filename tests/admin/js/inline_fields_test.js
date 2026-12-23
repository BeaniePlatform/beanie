// Drives static/inline.js in jsdom against a document, a model with named values and a table:
// a select for named values, errors beside the field.
// usage: node inline_fields_test.js doc.html named.html table.html inline.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [plainFile, namedFile, tableFile, scriptFile] = process.argv.slice(2);
const script = fs.readFileSync(scriptFile, "utf8");
let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}
function fresh(file, responder) {
  const html = fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/things/d/1" });
  const w = dom.window;
  const calls = [];
  w.fetch = (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) });
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(responder(calls[calls.length - 1].body)) });
  };
  w.eval(script);
  return { w, d: w.document, calls };
}
const click = (w, el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true, cancelable: true }));
const key = (w, el, k) => el.dispatchEvent(new w.KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
const tick = () => new Promise((r) => setTimeout(r, 20));
const saved = (body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "saved" })) });

(async () => {
  let t, w, d, n;
  // ------------------------------------------------ named values
  t = fresh(namedFile, saved);
  ({ w, d } = t);
  const phase = d.querySelector('[data-field="phase"]');
  click(w, phase.querySelector("[data-inline-pencil]"));
  const select = phase.querySelector("select.inline-input");
  check("named values are a select", !!select);
  check("the select offers the values and holds the current one", select && [...select.options].map((o) => o.value).join(",") === "done,draft,live" && select.value === phase.getAttribute("data-old"), select && select.value);
  select.value = "live";
  key(w, select, "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const sentNamed = t.calls[0].body.documents[0].fields[0];
  check("the chosen value is sent as text", sentNamed.name === "phase" && sentNamed.new === "live", JSON.stringify(sentNamed));

  // ------------------------------------------------ errors beside the field
  t = fresh(plainFile, (body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "error", errors: ["n: not a valid number", "the document is refused"] })) }));
  ({ w, d } = t);
  n = d.querySelector('[data-field="n"]');
  click(w, n.querySelector("[data-inline-pencil]"));
  n.querySelector(".inline-input").value = "lots";
  key(w, n.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const beside = n.querySelector(".inline-problem");
  check("an error that names a field is shown inside the field", !!beside && /not a valid number/.test(beside.textContent) && !/refused/.test(beside.textContent));
  check("an error that names none is shown on the document", [...d.querySelectorAll("[data-doc] > .inline-problem")].some((e) => /document is refused/.test(e.textContent)));
  check("the change stays for correction", n.classList.contains("is-changed"));
  click(w, n.querySelector("[data-inline-undo]"));
  check("undo of the field clears its error", !n.querySelector(".inline-problem"));

  // ------------------------------------------------ a table cell
  t = fresh(tableFile, (body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "error", errors: ["status: not allowed"] })) }));
  ({ w, d } = t);
  const cell = d.querySelector('tr[data-doc] td[data-field="status"]');
  click(w, cell.querySelector("[data-inline-pencil]"));
  cell.querySelector(".inline-input").value = "nope";
  key(w, cell.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const row = cell.closest("tr");
  const under = row.nextElementSibling;
  check("a table error gets a row of its own under the document", !!under && under.classList.contains("inline-conflict-row") && /not allowed/.test(under.textContent) && !row.querySelector(".inline-problem"));
  click(w, cell.querySelector("[data-inline-undo]"));
  check("undo takes the error row away", !row.nextElementSibling || !row.nextElementSibling.classList.contains("inline-conflict-row"));

  // ------------------------------------------------ the null control in a table cell
  t = fresh(tableFile, saved);
  ({ w, d } = t);
  const nullable = d.querySelector('tr[data-doc] td[data-field="status"]');
  check("a nullable table cell is marked nullable", nullable.hasAttribute("data-nullable"));
  click(w, nullable.querySelector("[data-inline-pencil]"));
  check("a nullable table cell offers Set to null", /Set to null/.test(nullable.textContent) && !!nullable.querySelector(".inline-null input[type=checkbox]"));

  // ------------------------------------------------ the confirmation the server named (toast, no reload)
  t = fresh(plainFile, (body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "saved", flash: "saved_hooks" })) }));
  ({ w, d } = t);
  const asked = [];
  const realSet = w.URLSearchParams.prototype.set;
  w.URLSearchParams.prototype.set = function (name, value) {
    asked.push([name, value]);
    return realSet.call(this, name, value);
  };
  n = d.querySelector('[data-field="n"]');
  click(w, n.querySelector("[data-inline-pencil]"));
  n.querySelector(".inline-input").value = "7";
  key(w, n.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("the page does not reload with a flash query param", !asked.some((a) => a[0] === "flash"), JSON.stringify(asked));
  const toastStack = d.getElementById("toast-stack");
  const toast = toastStack && toastStack.querySelector(".toast, [role='status'], [data-toast]");
  check("a confirmation toast reflects the server flash code (saved_hooks)", !!toast && toast.getAttribute("data-flash") === "saved_hooks" && /hook/i.test(toast.textContent), toast ? toast.outerHTML : "no toast");

  console.log(failures === 0 ? "ALL OK" : failures + " FAILED");
  process.exit(failures === 0 ? 0 : 1);
})();
