// Drives static/inline.js in jsdom to verify typed inline widgets:
// numeric/decimal inputmode, datetime-local with UTC/tz offset fidelity,
// and searchable Link[T] combobox via GET /c/{target}/lookup?q=...
//
// Usage:
//   Standalone: node inline_widgets_test.js beanie/platform/admin/static/inline.js
//   With real rendered pages: node inline_widgets_test.js doc.html table.html list.html json.html inline.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const args = process.argv.slice(2);
const scriptFile = args[args.length - 1];
const pageFiles = args.slice(0, -1);
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

// Realistic server-emitted data-old formats matching beanie/platform/admin/_editing.py:field_text
// (space-separated YYYY-MM-DD HH:MM:SS, optional .mmm, optional ±HH:MM) plus ISO T/Z.
const STANDALONE_HTML = `<!doctype html>
<html>
<head><meta name="csrf-token" content="test-csrf-token"></head>
<body>
<div id="inline-bar" class="inline-bar" hidden>
  <span data-inline-count></span>
  <span data-inline-names></span>
  <span data-inline-say></span>
  <button type="button" data-inline-cancel-all><span>Cancel</span></button>
  <button type="button" data-inline-save-all><span>Save</span></button>
</div>
<div class="doc-split" data-inline="/c/items/inline">
  <div class="doc" data-doc data-id="doc1">
    <div class="doc-row" data-field="stock" data-old="42" data-widget="text" data-inputmode="numeric" data-editable>
      <span class="doc-value" data-value>42</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="price" data-old="19.99" data-widget="text" data-inputmode="decimal" data-editable>
      <span class="doc-value" data-value>19.99</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="title" data-old="Widget" data-widget="text" data-editable>
      <span class="doc-value" data-value>Widget</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="naive_at" data-old="2026-01-15 10:30:00" data-widget="datetime" data-editable>
      <span class="doc-value" data-value>2026-01-15 10:30:00</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="utc_at" data-old="2026-01-15 10:30:00+00:00" data-widget="datetime" data-nullable data-editable>
      <span class="doc-value" data-value>2026-01-15 10:30:00 UTC</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="millis_utc_at" data-old="2026-01-15 10:30:00.250+00:00" data-widget="datetime" data-editable>
      <span class="doc-value" data-value>2026-01-15 10:30:00.250 UTC</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="offset_at" data-old="2026-01-15 10:30:00+02:00" data-widget="datetime" data-editable>
      <span class="doc-value" data-value>2026-01-15 10:30:00+02:00</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="iso_z_at" data-old="2026-01-15T10:30:00Z" data-widget="datetime" data-editable>
      <span class="doc-value" data-value>2026-01-15 10:30:00 UTC</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="null_at" data-old="" data-widget="datetime" data-nullable data-null data-editable>
      <span class="doc-value" data-value>null</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
    <div class="doc-row" data-field="author" data-old="auth-1" data-widget="text" data-lookup="/c/authors/lookup" data-nullable data-editable>
      <span class="doc-value" data-value>auth-1</span>
      <button class="inline-pencil" type="button" data-inline-pencil>Edit</button>
    </div>
  </div>
</div>
</body>
</html>`;

function freshHtml(html, fetchHandler, url = "http://127.0.0.1:8095/c/items/d/doc1") {
  const cleaned = html.replace(/<script[^>]*src=[^>]*><\/script>/g, "");
  const dom = new JSDOM(cleaned, { runScripts: "outside-only", url });
  const w = dom.window;
  const calls = [];
  w.fetch = (reqUrl, init) => {
    const method = (init && init.method) || "GET";
    const body = init && init.body ? JSON.parse(init.body) : null;
    calls.push({ url: reqUrl, method, body });
    return fetchHandler(reqUrl, method, body);
  };
  w.eval(script);
  return { w, d: w.document, calls };
}

function fresh(fetchHandler) {
  return freshHtml(STANDALONE_HTML, fetchHandler);
}

const click = (w, el) =>
  el.dispatchEvent(new w.MouseEvent("click", { bubbles: true, cancelable: true }));
const focus = (w, el) =>
  el.dispatchEvent(new w.FocusEvent("focus", { bubbles: true }));
const inputEv = (w, el) =>
  el.dispatchEvent(new w.Event("input", { bubbles: true }));
const changeEv = (w, el) =>
  el.dispatchEvent(new w.Event("change", { bubbles: true }));
const key = (w, el, k) =>
  el.dispatchEvent(new w.KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const defaultFetch = (url, method, body) => {
  if (method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () =>
        Promise.resolve({
          results: body.documents.map((doc) => ({ id: doc.id, status: "saved" }))
        })
    });
  }
  const parsed = new URL(url, "http://127.0.0.1:8095");
  const q = (parsed.searchParams.get("q") || "").toLowerCase();
  const all = [
    { id: "auth-1", label: "Alice Lovelace" },
    { id: "auth-2", label: "Bob & Co+1" },
    { id: "auth-3", label: "Carol Turing" }
  ];
  const items = q
    ? all.filter((x) => x.label.toLowerCase().includes(q) || x.id.includes(q))
    : all;
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve({ items })
  });
};

(async () => {
  // ------------------------------------------------ 0. Real server-rendered pages (if provided)
  if (pageFiles.length >= 4) {
    const [docFile, tableFile, listFile, jsonFile] = pageFiles;
    const views = [
      ["document", docFile, "http://127.0.0.1:8095/c/widget_items/d/1"],
      ["table", tableFile, "http://127.0.0.1:8095/c/widget_items?view=table"],
      ["list", listFile, "http://127.0.0.1:8095/c/widget_items?view=list"],
      ["json", jsonFile, "http://127.0.0.1:8095/c/widget_items?view=json"]
    ];
    for (const [label, filePath, url] of views) {
      const html = fs.readFileSync(filePath, "utf8");
      const { w, d } = freshHtml(html, defaultFetch, url);

      const stock = d.querySelector('[data-field="stock"]');
      click(w, stock.querySelector("[data-inline-pencil]"));
      const stockIn = stock.querySelector("input.inline-input");
      check(
        `[${label}] real page numeric field sets inputmode=numeric`,
        !!stockIn && stockIn.getAttribute("inputmode") === "numeric",
        stockIn ? stockIn.outerHTML : stock.outerHTML
      );
      if (stockIn) key(w, stockIn, "Escape");

      const price = d.querySelector('[data-field="price"]');
      click(w, price.querySelector("[data-inline-pencil]"));
      const priceIn = price.querySelector("input.inline-input");
      check(
        `[${label}] real page decimal field sets inputmode=decimal`,
        !!priceIn && priceIn.getAttribute("inputmode") === "decimal",
        priceIn ? priceIn.outerHTML : price.outerHTML
      );
      if (priceIn) key(w, priceIn, "Escape");

      const pub = d.querySelector('[data-field="published_at"]');
      click(w, pub.querySelector("[data-inline-pencil]"));
      const pubIn = pub.querySelector('input[type="datetime-local"]');
      check(
        `[${label}] real page datetime field opens datetime-local with converted value`,
        !!pubIn &&
          (pubIn.value === "2026-01-15T10:30:00" ||
            pubIn.value === "2026-01-15T10:30"),
        pubIn ? `value=${pubIn.value} old=${pub.getAttribute("data-old")}` : pub.outerHTML
      );
      if (pubIn) key(w, pubIn, "Escape");

      const auth = d.querySelector('[data-field="author"]');
      click(w, auth.querySelector("[data-inline-pencil]"));
      const combo = auth.querySelector('input[type="search"][role="combobox"]');
      const list = auth.querySelector('ul[role="listbox"].inline-lookup-list');
      check(
        `[${label}] real page Link[T] field opens combobox and listbox`,
        !!combo && !!list && auth.getAttribute("data-lookup") === "/c/widget_authors/lookup",
        auth.outerHTML
      );
      if (combo) key(w, combo, "Escape");
    }
  }

  // ------------------------------------------------ 1. inputmode
  {
    const { w, d } = fresh(defaultFetch);
    const stock = d.querySelector('[data-field="stock"]');
    click(w, stock.querySelector("[data-inline-pencil]"));
    const stockInput = stock.querySelector("input.inline-input");
    check(
      "numeric field sets inputmode=numeric",
      !!stockInput && stockInput.getAttribute("inputmode") === "numeric",
      stockInput ? stockInput.outerHTML : "no input"
    );
    key(w, stockInput, "Escape");

    const price = d.querySelector('[data-field="price"]');
    click(w, price.querySelector("[data-inline-pencil]"));
    const priceInput = price.querySelector("input.inline-input");
    check(
      "decimal field sets inputmode=decimal",
      !!priceInput && priceInput.getAttribute("inputmode") === "decimal",
      priceInput ? priceInput.outerHTML : "no input"
    );
    key(w, priceInput, "Escape");

    const title = d.querySelector('[data-field="title"]');
    click(w, title.querySelector("[data-inline-pencil]"));
    const titleInput = title.querySelector("input.inline-input");
    check(
      "plain text field has no inputmode attribute",
      !!titleInput && !titleInput.hasAttribute("inputmode"),
      titleInput ? titleInput.outerHTML : "no input"
    );
  }

  // ------------------------------------------------ 2. datetime-local & tz fidelity (space-separated, millis, +HH:MM, Z)
  {
    const t = fresh(defaultFetch);
    const { w, d } = t;

    // Naive space-separated datetime
    const naive = d.querySelector('[data-field="naive_at"]');
    click(w, naive.querySelector("[data-inline-pencil]"));
    const naiveInput = naive.querySelector('input[type="datetime-local"]');
    check(
      "datetime widget renders input[type=datetime-local][step=1]",
      !!naiveInput && naiveInput.getAttribute("step") === "1",
      naive.innerHTML
    );
    check(
      "naive datetime converts space-separated old value to YYYY-MM-DDTHH:MM:SS",
      !!naiveInput &&
        (naiveInput.value === "2026-01-15T10:30:00" ||
          naiveInput.value === "2026-01-15T10:30"),
      naiveInput ? naiveInput.value : "no input"
    );
    if (naiveInput) {
      naiveInput.value = "2026-02-20T14:45:30";
      key(w, naiveInput, "Enter");
    }

    // Space-separated +02:00 offset (real field_text format)
    const offset = d.querySelector('[data-field="offset_at"]');
    click(w, offset.querySelector("[data-inline-pencil]"));
    const offsetInput = offset.querySelector('input[type="datetime-local"]');
    const offsetBadge = offset.querySelector(".inline-tz-badge");
    check(
      "space-separated +02:00 datetime shows +02:00 timezone badge",
      !!offsetBadge && offsetBadge.textContent.trim() === "+02:00",
      offsetBadge ? offsetBadge.outerHTML : "no badge"
    );
    check(
      "space-separated +02:00 datetime converts to YYYY-MM-DDTHH:MM:SS",
      !!offsetInput &&
        (offsetInput.value === "2026-01-15T10:30:00" ||
          offsetInput.value === "2026-01-15T10:30"),
      offsetInput ? offsetInput.value : "no input"
    );
    if (offsetInput) {
      offsetInput.value = "2026-02-20T18:00:05";
      key(w, offsetInput, "Enter");
    }

    // Space-separated +00:00 UTC (real field_text format)
    const utc = d.querySelector('[data-field="utc_at"]');
    click(w, utc.querySelector("[data-inline-pencil]"));
    const utcInput = utc.querySelector('input[type="datetime-local"]');
    const utcBadge = utc.querySelector(".inline-tz-badge");
    check(
      "space-separated +00:00 datetime shows UTC timezone badge",
      !!utcBadge && utcBadge.textContent.trim() === "UTC",
      utcBadge ? utcBadge.outerHTML : "no badge"
    );
    if (utcInput) {
      utcInput.value = "2026-02-21T09:15:00";
      key(w, utcInput, "Enter");
    }

    // Milliseconds +00:00 (real field_text format)
    const millis = d.querySelector('[data-field="millis_utc_at"]');
    click(w, millis.querySelector("[data-inline-pencil]"));
    const millisInput = millis.querySelector('input[type="datetime-local"]');
    const millisBadge = millis.querySelector(".inline-tz-badge");
    check(
      "milliseconds +00:00 datetime parses cleanly into datetime-local with UTC badge",
      !!millisInput &&
        (millisInput.value === "2026-01-15T10:30:00" ||
          millisInput.value === "2026-01-15T10:30") &&
        !!millisBadge &&
        millisBadge.textContent.trim() === "UTC",
      millisInput ? `${millisInput.value} / ${millisBadge && millisBadge.textContent}` : "no input"
    );
    if (millisInput) key(w, millisInput, "Escape");

    // ISO T + Z format
    const isoZ = d.querySelector('[data-field="iso_z_at"]');
    click(w, isoZ.querySelector("[data-inline-pencil]"));
    const isoZInput = isoZ.querySelector('input[type="datetime-local"]');
    const isoZBadge = isoZ.querySelector(".inline-tz-badge");
    check(
      "ISO Z datetime shows UTC badge and parses value",
      !!isoZInput &&
        (isoZInput.value === "2026-01-15T10:30:00" ||
          isoZInput.value === "2026-01-15T10:30") &&
        !!isoZBadge &&
        isoZBadge.textContent.trim() === "UTC",
      isoZInput ? isoZInput.value : "no input"
    );
    if (isoZInput) {
      isoZInput.value = "2026-02-22T11:22:33";
      key(w, isoZInput, "Enter");
    }

    click(w, d.querySelector("[data-inline-save-all]"));
    await wait(30);

    const postCall = t.calls.find((c) => c.method === "POST");
    const sent = {};
    if (postCall) {
      postCall.body.documents[0].fields.forEach((f) => {
        sent[f.name] = f;
      });
    }
    check(
      "naive datetime serializes back as naive YYYY-MM-DD HH:MM:SS",
      !!sent.naive_at && sent.naive_at.new === "2026-02-20 14:45:30",
      JSON.stringify(sent.naive_at)
    );
    check(
      "offset datetime preserves +02:00 offset on save",
      !!sent.offset_at &&
        (sent.offset_at.new === "2026-02-20T18:00:05+02:00" ||
          sent.offset_at.new === "2026-02-20 18:00:05+02:00"),
      JSON.stringify(sent.offset_at)
    );
    check(
      "UTC +00:00 datetime preserves UTC (+00:00 or Z) on save",
      !!sent.utc_at &&
        (sent.utc_at.new === "2026-02-21 09:15:00+00:00" ||
          sent.utc_at.new === "2026-02-21T09:15:00+00:00" ||
          sent.utc_at.new === "2026-02-21T09:15:00Z"),
      JSON.stringify(sent.utc_at)
    );
    check(
      "ISO Z datetime preserves UTC (Z or +00:00) on save",
      !!sent.iso_z_at &&
        (sent.iso_z_at.new === "2026-02-22T11:22:33Z" ||
          sent.iso_z_at.new === "2026-02-22T11:22:33+00:00" ||
          sent.iso_z_at.new === "2026-02-22 11:22:33+00:00"),
      JSON.stringify(sent.iso_z_at)
    );
  }

  // ------------------------------------------------ 3. datetime Set to null AND null -> value transition
  {
    const t = fresh(defaultFetch);
    const { w, d } = t;

    // Value -> null
    const utc = d.querySelector('[data-field="utc_at"]');
    click(w, utc.querySelector("[data-inline-pencil]"));
    const box = utc.querySelector(".inline-null input[type=checkbox]");
    const input = utc.querySelector('input[type="datetime-local"]');
    check("nullable datetime offers Set to null checkbox", !!box && !!input);
    if (box && input) {
      box.checked = true;
      changeEv(w, box);
      check("ticking Set to null disables datetime input", input.disabled === true);
      key(w, box, "Enter");
    }

    // Null -> value (uncheck Set to null, enter datetime, commit)
    const nullAt = d.querySelector('[data-field="null_at"]');
    click(w, nullAt.querySelector("[data-inline-pencil]"));
    const nullBox = nullAt.querySelector(".inline-null input[type=checkbox]");
    const nullInput = nullAt.querySelector('input[type="datetime-local"]');
    check(
      "null datetime opens with Set to null checked and input disabled",
      !!nullBox && nullBox.checked === true && !!nullInput && nullInput.disabled === true
    );
    if (nullBox && nullInput) {
      nullBox.checked = false;
      changeEv(w, nullBox);
      check("unchecking Set to null enables datetime input", nullInput.disabled === false);
      nullInput.value = "2026-04-01T08:00:00";
      key(w, nullInput, "Enter");
    }

    click(w, d.querySelector("[data-inline-save-all]"));
    await wait(30);
    const postCall = t.calls.find((c) => c.method === "POST");
    const sent = {};
    if (postCall) {
      postCall.body.documents[0].fields.forEach((f) => {
        sent[f.name] = f;
      });
    }
    check("datetime Set to null sends null: true", !!sent.utc_at && sent.utc_at.null === true, JSON.stringify(sent.utc_at));
    check(
      "null datetime unchecked sends non-null serialized value with old_null: true",
      !!sent.null_at &&
        sent.null_at.null === false &&
        sent.null_at.old_null === true &&
        /^2026-04-01[ T]08:00:00/.test(sent.null_at.new),
      JSON.stringify(sent.null_at)
    );
  }

  // ------------------------------------------------ 4. Link[T] combobox URL encoding, keyboard, click, Set to null, manual Enter
  {
    const t = fresh(defaultFetch);
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));

    const combo = author.querySelector('input[type="search"][role="combobox"]');
    const listbox = author.querySelector('ul[role="listbox"].inline-lookup-list');
    check(
      "lookup field renders combobox input pre-filled with current id",
      !!combo &&
        combo.value === "auth-1" &&
        combo.getAttribute("aria-autocomplete") === "list" &&
        combo.getAttribute("aria-expanded") === "false",
      author.innerHTML
    );
    check("lookup field renders hidden listbox", !!listbox && listbox.hidden === true);

    if (combo && listbox) {
      // Trigger lookup with special characters requiring URL encoding
      combo.value = "Bob & Co+1";
      inputEv(w, combo);
      await wait(220);

      const lookupCall = t.calls.find((c) => c.method === "GET" && c.url.includes("/c/authors/lookup"));
      check(
        "combobox URL-encodes special characters in q param",
        !!lookupCall && lookupCall.url.includes("q=Bob%20%26%20Co%2B1"),
        JSON.stringify(t.calls)
      );
      const options = listbox.querySelectorAll('li[role="option"]');
      check(
        "listbox populates options with data-id, label, and unhides",
        options.length === 1 &&
          options[0].getAttribute("data-id") === "auth-2" &&
          /Bob & Co\+1/.test(options[0].textContent) &&
          /auth-2/.test(options[0].textContent) &&
          listbox.hidden === false &&
          combo.getAttribute("aria-expanded") === "true",
        listbox.outerHTML
      );

      // Keyboard ArrowDown + Enter selects option and stages dirty value
      key(w, combo, "ArrowDown");
      check(
        "ArrowDown activates first option",
        options[0].getAttribute("aria-selected") === "true" ||
          options[0].classList.contains("is-active"),
        options[0] ? options[0].outerHTML : "none"
      );
      key(w, combo, "Enter");
      check(
        "Enter on active option stages dirty value in inline.js state machine",
        author.classList.contains("is-changed") &&
          !d.getElementById("inline-bar").hidden,
        author.className
      );

      click(w, d.querySelector("[data-inline-save-all]"));
      await wait(30);
      const postCall = t.calls.find((c) => c.method === "POST");
      const sent = postCall && postCall.body.documents[0].fields[0];
      check(
        "saving combobox selection posts selected id and settles cleanly",
        !!sent &&
          sent.name === "author" &&
          sent.new === "auth-2" &&
          !author.classList.contains("is-changed") &&
          author.getAttribute("data-old") === "auth-2",
        JSON.stringify(sent)
      );
    }
  }

  // ------------------------------------------------ 5. Combobox Escape, ArrowUp, click, manual Enter without active option, Set to null
  {
    const t = fresh(defaultFetch);
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));
    const combo = author.querySelector('input[type="search"][role="combobox"]');
    const listbox = author.querySelector('ul[role="listbox"].inline-lookup-list');

    if (combo && listbox) {
      combo.value = "";
      focus(w, combo);
      await wait(220);

      const options = listbox.querySelectorAll('li[role="option"]');
      check("focus with empty query loads all options", options.length === 3, String(options.length));

      // ArrowDown twice then ArrowUp once moves highlight back to index 0
      key(w, combo, "ArrowDown");
      key(w, combo, "ArrowDown");
      key(w, combo, "ArrowUp");
      check(
        "ArrowUp moves active highlight back to previous option",
        options[0] &&
          (options[0].getAttribute("aria-selected") === "true" ||
            options[0].classList.contains("is-active")),
        listbox.innerHTML
      );

      // Escape closes dropdown first without closing the editor
      key(w, combo, "Escape");
      check(
        "Escape closes open dropdown while keeping editor open",
        listbox.hidden === true && author.classList.contains("is-editing"),
        `hidden=${listbox.hidden} editing=${author.classList.contains("is-editing")}`
      );

      // Click selection on Carol (auth-3)
      combo.value = "Carol";
      inputEv(w, combo);
      await wait(220);
      const carolOpt = listbox.querySelector('li[role="option"][data-id="auth-3"]');
      check("Carol option rendered", !!carolOpt);
      if (carolOpt) {
        click(w, carolOpt);
        check(
          "clicking an option fills and stages the selected id",
          author.classList.contains("is-changed") &&
            /auth-3/.test(author.querySelector(".inline-new").textContent),
          author.innerHTML
        );
      }

      // Pressing Enter with NO active option commits typed manual ID
      click(w, author.querySelector("[data-inline-pencil]"));
      const combo2 = author.querySelector('input[type="search"][role="combobox"]');
      combo2.value = "typed-id-77";
      key(w, combo2, "Enter");
      check(
        "Enter with no active option commits manually typed id",
        author.classList.contains("is-changed") &&
          /typed-id-77/.test(author.querySelector(".inline-new").textContent),
        author.innerHTML
      );

      // Ticking Set to null on nullable Link[T] combobox disables input, hides listbox, sends null: true
      click(w, author.querySelector("[data-inline-pencil]"));
      const combo3 = author.querySelector('input[type="search"][role="combobox"]');
      const list3 = author.querySelector('ul[role="listbox"].inline-lookup-list');
      const box3 = author.querySelector(".inline-null input[type=checkbox]");
      focus(w, combo3);
      await wait(220);
      box3.checked = true;
      changeEv(w, box3);
      check(
        "ticking Set to null on nullable combobox disables input and hides listbox",
        combo3.disabled === true && list3.hidden === true,
        `disabled=${combo3.disabled} hidden=${list3.hidden}`
      );
      key(w, box3, "Enter");
      click(w, d.querySelector("[data-inline-save-all]"));
      await wait(30);
      const postCall = t.calls.find((c) => c.method === "POST");
      const sent = postCall && postCall.body.documents[0].fields[0];
      check("combobox Set to null sends null: true", !!sent && sent.null === true, JSON.stringify(sent));
    }
  }

  // ------------------------------------------------ 6. Empty, HTTP non-OK (403/500), network error, and stale out-of-order responses
  {
    const t = fresh((url, method) => {
      if (method === "GET") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ items: [] })
        });
      }
      return defaultFetch(url, method, { documents: [] });
    });
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));
    const combo = author.querySelector('input[type="search"][role="combobox"]');
    const listbox = author.querySelector('ul[role="listbox"].inline-lookup-list');
    if (combo && listbox) {
      combo.value = "nobody";
      inputEv(w, combo);
      await wait(220);
      check(
        "empty lookup response shows No matching documents state",
        listbox.hidden === false && /No matching documents/i.test(listbox.textContent),
        listbox.outerHTML
      );
    }
  }

  // HTTP 403 / 500 non-OK response (not a rejected promise)
  for (const status of [403, 500]) {
    const t = fresh((url, method, body) => {
      if (method === "GET") {
        return Promise.resolve({
          ok: false,
          status,
          json: () => Promise.resolve({ error: "denied" })
        });
      }
      return defaultFetch(url, method, body);
    });
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));
    const combo = author.querySelector('input[type="search"][role="combobox"]');
    if (combo) {
      combo.value = `manual-http-${status}`;
      inputEv(w, combo);
      await wait(220);
      key(w, combo, "Enter");
      check(
        `HTTP ${status} non-OK lookup falls back gracefully to manual ID entry`,
        author.classList.contains("is-changed") &&
          author.querySelector(".inline-new").textContent.includes(`manual-http-${status}`),
        author.innerHTML
      );
    }
  }

  // Network rejection fallback
  {
    const t = fresh((url, method, body) => {
      if (method === "GET") {
        return Promise.reject(new Error("network down"));
      }
      return defaultFetch(url, method, body);
    });
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));
    const combo = author.querySelector('input[type="search"][role="combobox"]');
    if (combo) {
      combo.value = "manual-id-99";
      inputEv(w, combo);
      await wait(220);
      key(w, combo, "Enter");
      check(
        "fetch rejection falls back gracefully to manual ID entry",
        author.classList.contains("is-changed") &&
          /manual-id-99/.test(author.querySelector(".inline-new").textContent),
        author.innerHTML
      );
    }
  }

  // Stale out-of-order lookup response: slow first response resolves AFTER fast second response
  {
    let resolveSlow;
    const t = fresh((url, method, body) => {
      if (method !== "GET") {
        return defaultFetch(url, method, body);
      }
      if (url.includes("q=slow")) {
        return new Promise((resolve) => {
          resolveSlow = () =>
            resolve({
              ok: true,
              status: 200,
              json: () => Promise.resolve({ items: [{ id: "stale-id", label: "Stale Slow" }] })
            });
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ items: [{ id: "fresh-id", label: "Fresh Fast" }] })
      });
    });
    const { w, d } = t;
    const author = d.querySelector('[data-field="author"]');
    click(w, author.querySelector("[data-inline-pencil]"));
    const combo = author.querySelector('input[type="search"][role="combobox"]');
    const listbox = author.querySelector('ul[role="listbox"].inline-lookup-list');
    if (combo && listbox) {
      combo.value = "slow";
      inputEv(w, combo);
      await wait(200);
      combo.value = "fast";
      inputEv(w, combo);
      await wait(200);
      if (resolveSlow) {
        resolveSlow();
        await wait(30);
      }
      const ids = [...listbox.querySelectorAll('li[role="option"]')].map((li) =>
        li.getAttribute("data-id")
      );
      check(
        "stale out-of-order lookup response is ignored in favor of latest query",
        ids.length === 1 && ids[0] === "fresh-id",
        JSON.stringify(ids)
      );
    }
  }

  console.log(failures === 0 ? "ALL OK" : failures + " FAILED");
  process.exit(failures === 0 ? 0 : 1);
})();
