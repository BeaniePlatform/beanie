// What the "With the selected" form of the documents page sends.
// usage: node bulk_form_test.js table.html list.html admin.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [tableFile, listFile, scriptFile] = process.argv.slice(2);
const strip = (file) => fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

for (const [view, file] of [["table", tableFile], ["list", listFile]]) {
  const dom = new JSDOM(strip(file), { runScripts: "outside-only", url: "http://127.0.0.1:8095/c/items" });
  const w = dom.window;
  const d = w.document;
  w.eval(script);

  const form = d.getElementById("bulk");
  check(view + ": the page has the action form", !!form);
  const boxes = [...d.querySelectorAll("input.pick")];
  check(view + ": the page has documents to tick", boxes.length === 3, String(boxes.length));
  for (const box of [boxes[0], boxes[2]]) {
    box.checked = true;
    box.dispatchEvent(new w.Event("change", { bubbles: true }));
  }
  const sent = new w.FormData(form);
  check(view + ": the form sends the action", sent.getAll("action").length === 1);
  check(
    view + ": the form sends exactly the ticked documents",
    JSON.stringify(sent.getAll("id")) === JSON.stringify([boxes[0].value, boxes[2].value]),
    JSON.stringify(sent.getAll("id"))
  );
}

console.log(failures ? failures + " FAILED" : "ALL OK");
process.exit(failures ? 1 : 0);
