// Drives static/inline.js in jsdom against a page of the panel.
// usage: node inline_test.js page.html inline.js
const fs = require("fs");
const { JSDOM, VirtualConsole } = require("jsdom");

const [pageFile, scriptFile] = process.argv.slice(2);
const html = fs.readFileSync(pageFile, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

function fresh(responder, status = 200, jsonBody = true) {
  const virtualConsole = new VirtualConsole();
  const navigations = [];
  virtualConsole.on("jsdomError", (e) => {
    if (/navigation/i.test(String(e.message))) navigations.push(e.message);
  });
  const dom = new JSDOM(html, {
    runScripts: "outside-only",
    url: "http://127.0.0.1:8095/c/orders/d/1",
    virtualConsole,
  });
  const w = dom.window;
  const calls = [];
  w.fetch = (url, init) => {
    calls.push({ url, init, body: JSON.parse(init.body) });
    return Promise.resolve({
      ok: status < 400,
      status,
      json: () => (jsonBody ? Promise.resolve(responder(calls[calls.length - 1].body)) : Promise.reject(new Error("not json"))),
    });
  };
  w.eval(script);
  return { w, d: w.document, calls, navigations };
}

function click(w, el) {
  el.dispatchEvent(new w.MouseEvent("click", { bubbles: true, cancelable: true }));
}
function key(w, el, k, extra) {
  const e = new w.KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true, cancelable: true }, extra || {}));
  el.dispatchEvent(e);
  return e;
}
const tick = () => new Promise((r) => setTimeout(r, 20));

(async () => {
  // a. pencil opens the editor with the current value
  let t = fresh(() => ({ results: [] }));
  let { w, d } = t;
  const status = d.querySelector('[data-field="status"]');
  check("the page has an editable status field", !!status);
  click(w, status.querySelector("[data-inline-pencil]"));
  let input = status.querySelector(".inline-input");
  check("pencil opens an input", !!input);
  check("the input holds the old value", input && input.value === status.getAttribute("data-old"));
  check("the value text is hidden while editing", status.querySelector("[data-value]").hidden === true);
  check("a hint tells Enter and Esc", /Esc cancels/.test(status.textContent));

  // f. Esc cancels the field
  key(w, input, "Escape");
  check("Esc closes the editor", !status.querySelector(".inline-editor"));
  check("Esc leaves no change", !status.classList.contains("is-changed") && d.getElementById("inline-bar").hidden);

  // b. Enter keeps a changed value
  click(w, status.querySelector("[data-inline-pencil]"));
  input = status.querySelector(".inline-input");
  input.value = "refunded";
  key(w, input, "Enter");
  check("Enter closes the editor", !status.querySelector(".inline-editor"));
  check("the field is marked changed", status.classList.contains("is-changed"));
  check("old and new are shown", /paid/.test(status.querySelector(".inline-changed").textContent) && /refunded/.test(status.querySelector(".inline-changed").textContent));
  const bar = d.getElementById("inline-bar");
  check("the bar is visible", bar.hidden === false);
  check("the bar counts the change", /1 change not saved/.test(bar.querySelector("[data-inline-count]").textContent), bar.textContent);
  check("the bar names the field", /status/.test(bar.querySelector("[data-inline-names]").textContent));

  // double click opens too
  const total = d.querySelector('[data-field="total"]');
  total.querySelector("[data-value]").dispatchEvent(new w.MouseEvent("dblclick", { bubbles: true, cancelable: true }));
  check("a double click opens the editor", !!total.querySelector(".inline-input"));
  key(w, total.querySelector(".inline-input"), "Escape");

  // an object opens as a textarea, Ctrl+Enter keeps
  const address = d.querySelector('[data-field="address"]');
  click(w, address.querySelector("[data-inline-pencil]"));
  const area = address.querySelector("textarea.inline-input");
  check("an object opens in a textarea with formatted text", !!area && /\n/.test(area.value), area && area.value);
  key(w, area, "Escape");

  // g. a link is refused while changes wait
  const anchor = d.querySelector("a[href]");
  const ev = new w.MouseEvent("click", { bubbles: true, cancelable: true });
  anchor.dispatchEvent(ev);
  check("a link is refused while changes wait", ev.defaultPrevented === true);
  check("the bar says why", /Save or cancel/.test(bar.querySelector("[data-inline-say]").textContent));

  // c. undo
  click(w, status.querySelector("[data-inline-undo]"));
  check("undo removes the mark", !status.classList.contains("is-changed") && bar.hidden === true);
  const ev2 = new w.MouseEvent("click", { bubbles: true, cancelable: true });
  anchor.dispatchEvent(ev2);
  check("links work again", ev2.defaultPrevented === false);

  // d. save sends the changes and settles in place without reloading
  t = fresh((body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "saved" })) }));
  ({ w, d } = t);
  let f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("save posts to the inline address", t.calls.length === 1 && /inline$/.test(t.calls[0].url));
  check("save does not reload the page", t.navigations.length === 0, JSON.stringify(t.navigations));
  const sent = t.calls[0].body.documents[0];
  check("the body names the document and the field", sent.id === d.querySelector("[data-doc]").getAttribute("data-id") && sent.fields[0].name === "status" && sent.fields[0].old === "paid" && sent.fields[0].new === "refunded" && sent.fields[0].force === false, JSON.stringify(sent));
  check("the token header is sent", "X-CSRF-Token" in t.calls[0].init.headers);

  // d2. a refusal shows the reason the server gave, or the status for a page
  t = fresh(() => ({ error: "Your mode does not allow you to change documents." }), 403);
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("a refusal shows the reason of the server", /Nothing was saved\. Your mode does not allow you to change documents\./.test(d.querySelector("[data-inline-say]").textContent), d.querySelector("[data-inline-say]").textContent);
  t = fresh(() => ({}), 500, false);
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("a reply that is not JSON shows the status", /The server answered 500\./.test(d.querySelector("[data-inline-say]").textContent), d.querySelector("[data-inline-say]").textContent);

  t = fresh(() => ({}), 500);
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("a JSON refusal without a reason shows the status", /The server answered 500\./.test(d.querySelector("[data-inline-say]").textContent), d.querySelector("[data-inline-say]").textContent);

  // e. a conflict: a card with two choices; discard takes the current value
  t = fresh((body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "conflict", conflicts: [{ name: "status", current: "lost" }] })) }));
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const card = f.querySelector(".inline-conflict");
  check("a conflict card appears", !!card);
  check("the card says both values", card && /lost/.test(card.textContent) && /refunded/.test(card.textContent));
  check("the card has the two choices", card && /Overwrite with my value/.test(card.textContent) && /Discard my change/.test(card.textContent));
  click(w, f.querySelector("[data-inline-theirs]"));
  check("discard takes the current value as the new baseline", f.getAttribute("data-old") === "lost" && !f.classList.contains("is-changed") && !f.querySelector(".inline-conflict"));
  check("the bar is hidden again", d.getElementById("inline-bar").hidden === true);

  // overwrite sends force
  let step = 0;
  t = fresh((body) => {
    step += 1;
    return { results: body.documents.map((x) => (step === 1 ? { id: x.id, status: "conflict", conflicts: [{ name: "status", current: "lost" }] } : { id: x.id, status: "saved" })) };
  });
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "refunded";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  click(w, f.querySelector("[data-inline-mine]"));
  await tick();
  check("overwrite sends the field again with force", t.calls.length === 2 && t.calls[1].body.documents[0].fields[0].force === true, JSON.stringify(t.calls[1] && t.calls[1].body));

  // an error shows its text
  t = fresh((body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "error", errors: ["total: not a number"] })) }));
  ({ w, d } = t);
  f = d.querySelector('[data-field="total"]');
  click(w, f.querySelector("[data-inline-pencil]"));
  f.querySelector(".inline-input").value = "lots";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  check("an error text is shown", /not a number/.test(d.querySelector(".inline-problem").textContent));
  check("the change stays for correction", f.classList.contains("is-changed"));

  // an optional field has a "Set to null" control; ticking it sends null
  t = fresh((body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "saved" })) }));
  ({ w, d } = t);
  f = d.querySelector('[data-field="status"]');
  check("an optional field is marked nullable", f.hasAttribute("data-nullable"));
  click(w, f.querySelector("[data-inline-pencil]"));
  let box = f.querySelector(".inline-editor input[type=checkbox]");
  check("the editor has the null control, not ticked for a value", !!box && box.checked === false && /Set to null/.test(f.querySelector(".inline-editor").textContent));
  box.checked = true;
  box.dispatchEvent(new w.Event("change", { bubbles: true }));
  check("a ticked control turns the input off", f.querySelector(".inline-input").disabled === true);
  key(w, f.querySelector(".inline-input"), "Enter");
  check("a null is a change", f.classList.contains("is-changed") && /null/.test(f.querySelector(".inline-changed").textContent));
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const nullSent = t.calls[0].body.documents[0].fields[0];
  check("the null is sent as null, with the text it replaces", nullSent.name === "status" && nullSent.null === true && nullSent.old === "paid", JSON.stringify(nullSent));
  check("a saved null is the new baseline", f.hasAttribute("data-null"));

  // a field that is null starts with the control ticked; unticking keeps the typed text
  t = fresh((body) => ({ results: body.documents.map((x) => ({ id: x.id, status: "saved" })) }));
  ({ w, d } = t);
  f = d.querySelector('[data-field="note"]');
  check("a null field is marked", f.hasAttribute("data-null"));
  click(w, f.querySelector("[data-inline-pencil]"));
  box = f.querySelector(".inline-editor input[type=checkbox]");
  check("the control is ticked for a null", box.checked === true && f.querySelector(".inline-input").disabled === true);
  key(w, f.querySelector(".inline-input"), "Enter");
  check("keeping a null is no change", !f.classList.contains("is-changed"));
  click(w, f.querySelector("[data-inline-pencil]"));
  box = f.querySelector(".inline-editor input[type=checkbox]");
  box.checked = false;
  box.dispatchEvent(new w.Event("change", { bubbles: true }));
  f.querySelector(".inline-input").value = "hello";
  key(w, f.querySelector(".inline-input"), "Enter");
  click(w, d.querySelector("[data-inline-save-all]"));
  await tick();
  const textSent = t.calls[0].body.documents[0].fields[0];
  check("a typed text over a null is sent as text", textSent.new === "hello" && textSent.null === false, JSON.stringify(textSent));

  // cancel all
  click(w, d.querySelector("[data-inline-cancel-all]"));
  check("cancel drops every change", !f.classList.contains("is-changed") && d.getElementById("inline-bar").hidden === true);

  console.log(failures === 0 ? "ALL OK" : failures + " FAILED");
  process.exit(failures === 0 ? 0 : 1);
})();
