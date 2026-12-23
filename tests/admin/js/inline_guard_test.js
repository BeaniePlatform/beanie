// Unsaved inline changes: what saves settle, and what must not lose them.
// usage: node inline_guard_test.js table.html inline.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [tableFile, scriptFile] = process.argv.slice(2);
const html = fs.readFileSync(tableFile, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const script = fs.readFileSync(scriptFile, "utf8");
let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}
function fresh(responder) {
  const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/orders" });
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
function change(w, field, value) {
  click(w, field.querySelector("[data-inline-pencil]"));
  const input = field.querySelector(".inline-input");
  input.value = value;
  key(w, input, "Enter");
}
const text = (field) => field.querySelector("[data-value]").textContent.trim();

(async () => {
  // one document saved, the other one in conflict
  let t = fresh((body) => ({
    results: body.documents.map((x, i) =>
      i === 0
        ? { id: x.id, status: "saved" }
        : { id: x.id, status: "conflict", conflicts: [{ name: "status", current: "lost" }] }
    ),
  }));
  let { w, d } = t;
  let rows = d.querySelectorAll("tr[data-doc]");
  const saved = rows[0].querySelector('td[data-field="status"]');
  const clash = rows[1].querySelector('td[data-field="status"]');
  const before = clash.getAttribute("data-old");
  change(w, saved, "refunded");
  change(w, clash, "other");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("the saved field is not marked changed", !saved.classList.contains("is-changed") && !saved.querySelector(".inline-changed"));
  check("the saved field shows the new value", text(saved) === "refunded" && !saved.querySelector("[data-value]").hidden, text(saved));
  check("the saved field now compares with the new value", saved.getAttribute("data-old") === "refunded");
  check("the conflicting field stays marked", clash.classList.contains("is-changed"));
  click(w, d.querySelector("[data-inline-cancel-all]"));
  check("Cancel all leaves the saved value", text(saved) === "refunded", text(saved));
  check("Cancel all restores the unsaved one", text(clash) !== "other" && clash.getAttribute("data-old") === before);
  // the saved field is edited again: the old value is the saved one
  t.calls.length = 0;
  change(w, saved, "paid");
  click(w, saved.closest("tr").querySelector("[data-inline-save]"));
  await tick();
  const sent = t.calls[0].body.documents[0].fields[0];
  check("the next edit is sent against the saved value", sent.old === "refunded" && sent.new === "paid", JSON.stringify(sent));

  // a fragment loaded by htmx does not lose the changes
  t = fresh(() => ({ results: [] }));
  ({ w, d } = t);
  rows = d.querySelectorAll("tr[data-doc]");
  const field = rows[0].querySelector('td[data-field="status"]');
  change(w, field, "refunded");
  const fragment = d.createElement("div");
  d.body.appendChild(fragment);
  fragment.dispatchEvent(new w.CustomEvent("htmx:afterSettle", { bubbles: true, detail: { target: fragment } }));
  check("a fragment swap keeps the changes", field.classList.contains("is-changed"));
  check("a fragment swap keeps the bar", d.getElementById("inline-bar").hidden === false);
  // a page swap starts clean
  d.body.dispatchEvent(new w.CustomEvent("htmx:afterSettle", { bubbles: true, detail: { target: d.body } }));
  check("a page swap drops the memory of changes", /^0 /.test(d.getElementById("inline-bar").querySelector("[data-inline-count]").textContent) || d.getElementById("inline-bar").hidden === true);

  // a boosted request is cancelled while changes wait; a fragment request is not
  t = fresh(() => ({ results: [] }));
  ({ w, d } = t);
  rows = d.querySelectorAll("tr[data-doc]");
  change(w, rows[0].querySelector('td[data-field="status"]'), "refunded");
  const outside = d.querySelector("body > header, body > nav, body > main, body > div") || d.body;
  const boosted = new w.CustomEvent("htmx:beforeRequest", { bubbles: true, cancelable: true, detail: { boosted: true, elt: outside } });
  outside.dispatchEvent(boosted);
  check("a boosted request is cancelled while changes wait", boosted.defaultPrevented === true);
  const part = new w.CustomEvent("htmx:beforeRequest", { bubbles: true, cancelable: true, detail: { boosted: false, elt: outside } });
  outside.dispatchEvent(part);
  check("a request that only fills a part of the page goes on", part.defaultPrevented === false);
  const ask = d.createElement("form");
  d.getElementById("chat").appendChild(ask);
  const elsewhere = d.createElement("form");
  d.body.appendChild(elsewhere);
  const asked = new w.Event("submit", { bubbles: true, cancelable: true });
  const left = new w.Event("submit", { bubbles: true, cancelable: true });
  ask.dispatchEvent(asked);
  elsewhere.dispatchEvent(left);
  check("a question to the assistant is not refused", asked.defaultPrevented === false);
  check("a form that leaves the page is refused", left.defaultPrevented === true);
  check("nothing is cancelled when no change waits", (() => {
    click(w, d.querySelector("[data-inline-cancel-all]"));
    const e = new w.CustomEvent("htmx:beforeRequest", { bubbles: true, cancelable: true, detail: { boosted: true, elt: outside } });
    outside.dispatchEvent(e);
    return e.defaultPrevented === false;
  })());

  console.log(failures ? failures + " FAILED" : "ALL OK");
  process.exit(failures ? 1 : 0);
})();
