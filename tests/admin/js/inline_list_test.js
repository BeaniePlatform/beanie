// Drives static/inline.js in jsdom against the table and the list of the panel.
// usage: node inline_list_test.js table.html list.html inline.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [tableFile, listFile, scriptFile] = process.argv.slice(2);
const script = fs.readFileSync(scriptFile, "utf8");
let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}
function fresh(file, responder) {
  const html = fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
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

(async () => {
  // ------------------------------------------------------------ table
  let t = fresh(tableFile, () => ({ results: [] }));
  let { w, d } = t;
  const rows = d.querySelectorAll("tr[data-doc]");
  check("the table has document rows", rows.length >= 2, String(rows.length));
  const cell = rows[0].querySelector('td[data-field="status"]');
  check("a plain cell is editable", !!cell);
  check("the id cell is not editable", !rows[0].querySelector('td[data-field="_id"]'));
  change(w, cell, "refunded");
  check("the cell is marked changed", cell.classList.contains("is-changed"));
  const actions = rows[0].querySelector("[data-doc-actions]");
  check("the row shows Cancel and Save", actions.hidden === false);
  check("the other rows do not", rows[1].querySelector("[data-doc-actions]").hidden === true);
  check("the usual actions of the row are hidden", [...rows[0].querySelectorAll("[data-doc-normal]")].every((e) => e.hidden));
  const bar = d.getElementById("inline-bar");
  check("the bar counts documents", /1 document changed, 1 field/.test(bar.querySelector("[data-inline-count]").textContent), bar.textContent);
  check("the bar says Save all", /Save all/.test(bar.textContent) && /Cancel all/.test(bar.textContent));

  // a second row, then Save all sends both
  const cell2 = rows[1].querySelector('td[data-field="status"]');
  change(w, cell2, "lost");
  check("two documents are counted", /2 documents changed, 2 fields/.test(bar.querySelector("[data-inline-count]").textContent));
  t.calls.length = 0;
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("Save all sends both documents", t.calls.length === 1 && t.calls[0].body.documents.length === 2);

  // a row's own Save sends only that row
  t = fresh(tableFile, () => ({ results: [] }));
  ({ w, d } = t);
  const r2 = d.querySelectorAll("tr[data-doc]");
  change(w, r2[0].querySelector('td[data-field="status"]'), "a");
  change(w, r2[1].querySelector('td[data-field="status"]'), "b");
  click(w, r2[1].querySelector("[data-inline-save]"));
  await tick();
  check("a row's Save sends only that document", t.calls.length === 1 && t.calls[0].body.documents.length === 1 && t.calls[0].body.documents[0].id === r2[1].getAttribute("data-id"));

  // a conflict in a table gets a row of its own
  t = fresh(tableFile, (body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "conflict", conflicts: [{ name: "status", current: "lost" }] })) }));
  ({ w, d } = t);
  const r3 = d.querySelectorAll("tr[data-doc]");
  const c3 = r3[0].querySelector('td[data-field="status"]');
  change(w, c3, "refunded");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const extra = r3[0].nextElementSibling;
  check("a conflict row follows the document", extra && extra.classList.contains("inline-conflict-row"));
  check("the row Save is off while the conflict stands", r3[0].querySelector("[data-inline-save]").disabled === true);
  click(w, extra.querySelector("[data-inline-theirs]"));
  check("discarding removes the conflict row", !d.querySelector(".inline-conflict-row"));
  check("the cell takes the current value", c3.getAttribute("data-old") === "lost" && !c3.classList.contains("is-changed"));

  // ------------------------------------------------------------ list
  t = fresh(listFile, () => ({ results: [] }));
  ({ w, d } = t);
  const card = d.querySelector("article[data-doc]");
  check("the list has cards with the id", !!card && !!card.getAttribute("data-id"));
  const kv = card.querySelector('.kv[data-field="status"]');
  check("a scalar line of a card is editable", !!kv);
  change(w, kv, "refunded");
  check("the line is marked changed", kv.classList.contains("is-changed"));
  check("the card shows Cancel and Save", card.querySelector("[data-doc-actions]").hidden === false);
  click(w, card.querySelector("[data-inline-cancel]"));
  check("the card Cancel drops the change", !kv.classList.contains("is-changed") && card.querySelector("[data-doc-actions]").hidden === true);
  const nest = card.querySelector('details[data-field="address"]');
  check("an object of a card is editable", !!nest);
  click(w, nest.querySelector("[data-inline-pencil]"));
  check("editing an object opens it", nest.open === true && !!nest.querySelector("textarea.inline-input"));

  console.log(failures === 0 ? "ALL OK" : failures + " FAILED");
  process.exit(failures === 0 ? 0 : 1);
})();
