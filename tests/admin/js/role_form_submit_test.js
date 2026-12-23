// Drives the real rendered /admin/roles/new page with real vendored htmx.min.js
// and static/admin.js in jsdom:
// 1. Changing a top-section select, typing (input event with delay), toggling a
//    lower-section checkbox (.rf-tools), and clicking a preset all trigger
//    POST /admin/roles/preview with X-CSRF-Token, include form fields, and
//    outerHTML-swap #role-live without nesting duplicate #role-live elements.
// 2. Clicking the external (OOB-swapped) "Save role" button
//    (#role-save button[type="submit"][form="role-form"]) is intercepted by
//    HTMX boost (defaultPrevented === true, NOT a native browser POST), sends
//    POST /admin/roles/add with X-CSRF-Token and form fields, does NOT post to
//    the preview URL, swaps #role-saved-ok into the DOM, and rotates
//    meta[name="csrf-token"].
// usage: node role_form_submit_test.js page.html htmx.min.js admin.js
const fs = require("fs");
const { JSDOM } = require("jsdom");
const { installFakeXhr } = require("./htmx_xhr_helper");

const [pageFile, htmxFile, scriptFile] = process.argv.slice(2);
const html = fs
  .readFileSync(pageFile, "utf8")
  .replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const htmxScript = fs.readFileSync(htmxFile, "utf8");
const adminScript = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

function waitMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function run() {
  const dom = new JSDOM(html, {
    runScripts: "outside-only",
    url: "http://127.0.0.1:8095/admin/roles/new",
  });
  const w = dom.window;
  const d = w.document;

  const csrfMeta = d.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : "";
  check("rendered page has non-empty csrf-token meta", csrfToken.length > 0, csrfToken);

  const form = d.getElementById("role-form");
  const initialSaveBtn = d.querySelector('#role-save button[type="submit"][form="role-form"]');
  check("rendered page has #role-form", form !== null);
  check("rendered page has Save role submit button linked to #role-form", initialSaveBtn !== null);

  const saveUrl = form.getAttribute("action");
  check("form action points to /admin/roles/add", saveUrl === "/admin/roles/add", saveUrl);

  const requests = installFakeXhr(w, (req) => {
    if (req.method === "POST" && req.url === "/admin/roles/preview") {
      return {
        status: 200,
        contentType: "text/html; charset=utf-8",
        body:
          '<div id="role-live" class="rf-live">' +
          '<div class="rf-summary"><div class="rf-title">What this role can do</div>' +
          '<div class="rf-line"><span>Preview updated for test</span></div></div>' +
          '<div id="role-problems" hx-swap-oob="true"></div>' +
          '<span id="role-save" class="rf-save" hx-swap-oob="true">' +
          '<button class="btn btn-primary" type="submit" form="role-form"><span>Save role</span></button>' +
          "</span></div>",
      };
    }
    if (req.method === "POST" && req.url === saveUrl) {
      return {
        status: 200,
        contentType: "text/html; charset=utf-8",
        body:
          '<!doctype html><html><head><meta name="csrf-token" content="rotated-csrf"></head>' +
          '<body><main id="main"><p id="role-saved-ok">Role saved</p></main></body></html>',
      };
    }
    return { status: 404, contentType: "text/plain", body: "unexpected " + req.url };
  });

  w.eval(htmxScript);
  w.eval(adminScript);
  // Let htmx complete its ready() initialization pass on document.body.
  await waitMs(30);

  // 1a. Changing mode select triggers live preview with X-CSRF-Token and
  //     outerHTML-swaps #role-live without nesting a duplicate #role-live.
  const nameInput = form.querySelector('input[name="name"]');
  const modeSelect = form.querySelector('select[name="mode"]');
  nameInput.value = "readers";
  modeSelect.dispatchEvent(new w.Event("change", { bubbles: true }));
  await waitMs(40);

  const previewReqs = requests.filter((r) => r.url === "/admin/roles/preview");
  check(
    "changing mode triggers POST /admin/roles/preview",
    previewReqs.length === 1 && previewReqs[0].method === "POST",
    JSON.stringify(requests)
  );
  if (previewReqs.length >= 1) {
    check(
      "preview request carries X-CSRF-Token header",
      previewReqs[0].headers["x-csrf-token"] === csrfToken,
      JSON.stringify(previewReqs[0].headers)
    );
    check(
      "preview request includes form fields",
      typeof previewReqs[0].body === "string" && previewReqs[0].body.includes("name=readers"),
      String(previewReqs[0].body)
    );
  }
  const liveNodes = d.querySelectorAll("#role-live");
  check(
    "preview response outerHTML-swaps #role-live without nesting duplicates",
    liveNodes.length === 1 && liveNodes[0].textContent.includes("Preview updated for test"),
    "count=" + liveNodes.length + " text=" + (liveNodes[0] ? liveNodes[0].textContent : "missing")
  );

  // 1b. Typing in role name (input event with delay:300ms) triggers live preview.
  requests.length = 0;
  nameInput.value = "typed_readers";
  nameInput.dispatchEvent(new w.Event("input", { bubbles: true }));
  await waitMs(380);
  const inputPreviewReqs = requests.filter((r) => r.url === "/admin/roles/preview");
  check(
    "typing in role name (input event) triggers POST /admin/roles/preview with X-CSRF-Token",
    inputPreviewReqs.length === 1 &&
      inputPreviewReqs[0].method === "POST" &&
      inputPreviewReqs[0].headers["x-csrf-token"] === csrfToken &&
      typeof inputPreviewReqs[0].body === "string" &&
      inputPreviewReqs[0].body.includes("name=typed_readers"),
    JSON.stringify(requests)
  );

  // 1c. Toggling a lower-section (.rf-tools) checkbox triggers live preview
  //     and includes the lower-section field in the preview payload.
  requests.length = 0;
  const assistantBox = form.querySelector('.rf-tools input[name="assistant"]');
  check("rendered page has .rf-tools input[name=assistant]", assistantBox !== null);
  if (assistantBox) {
    assistantBox.checked = true;
    assistantBox.dispatchEvent(new w.Event("change", { bubbles: true }));
    await waitMs(40);
    const toolsPreviewReqs = requests.filter((r) => r.url === "/admin/roles/preview");
    check(
      "toggling .rf-tools assistant checkbox triggers POST /admin/roles/preview with assistant=on",
      toolsPreviewReqs.length === 1 &&
        toolsPreviewReqs[0].method === "POST" &&
        toolsPreviewReqs[0].headers["x-csrf-token"] === csrfToken &&
        typeof toolsPreviewReqs[0].body === "string" &&
        toolsPreviewReqs[0].body.includes("assistant=on"),
      JSON.stringify(requests)
    );
  }

  // 2. Clicking a preset button also triggers live preview with X-CSRF-Token.
  requests.length = 0;
  const presetBtn = form.querySelector("[data-preset]");
  check("rendered page has a preset button", presetBtn !== null);
  if (presetBtn) {
    presetBtn.click();
    await waitMs(40);
    const presetPreviewReqs = requests.filter((r) => r.url === "/admin/roles/preview");
    check(
      "clicking a preset triggers POST /admin/roles/preview with X-CSRF-Token",
      presetPreviewReqs.length === 1 &&
        presetPreviewReqs[0].method === "POST" &&
        presetPreviewReqs[0].headers["x-csrf-token"] === csrfToken,
      JSON.stringify(requests)
    );
  }

  // 3. Clicking the external (OOB-swapped) "Save role" button is intercepted by
  //    HTMX boost with X-CSRF-Token, posts to /admin/roles/add (NOT preview),
  //    swaps the response into the DOM, and rotates meta[name="csrf-token"].
  requests.length = 0;
  nameInput.value = "readers";
  const activeSaveBtn = d.querySelector('#role-save button[type="submit"][form="role-form"]');
  check(
    "OOB-swapped Save role button exists and is enabled",
    activeSaveBtn !== null && activeSaveBtn.disabled === false,
    activeSaveBtn ? "disabled=" + activeSaveBtn.disabled : "missing"
  );

  let submitFired = false;
  let submitIntercepted = false;
  form.addEventListener("submit", (ev) => {
    submitFired = true;
    submitIntercepted = ev.defaultPrevented;
    if (!ev.defaultPrevented) {
      ev.preventDefault();
    }
  });
  if (activeSaveBtn) {
    activeSaveBtn.click();
  }
  await waitMs(60);

  check("clicking external Save role button dispatches submit on #role-form", submitFired === true);
  check(
    "form submit is intercepted by HTMX (defaultPrevented === true)",
    submitIntercepted === true,
    "defaultPrevented=" + submitIntercepted
  );
  check(
    "form submit sends POST to save URL (/admin/roles/add)",
    requests.length === 1 && requests[0].method === "POST" && requests[0].url === saveUrl,
    JSON.stringify(requests)
  );
  if (requests.length >= 1) {
    check(
      "save request does NOT go to /admin/roles/preview",
      requests[0].url !== "/admin/roles/preview",
      requests[0].url
    );
    check(
      "save request carries X-CSRF-Token header",
      requests[0].headers["x-csrf-token"] === csrfToken,
      JSON.stringify(requests[0].headers)
    );
    check(
      "save request is an HTMX boosted request",
      requests[0].headers["hx-request"] === "true" &&
        requests[0].headers["hx-boosted"] === "true",
      JSON.stringify(requests[0].headers)
    );
    check(
      "save request body includes form fields",
      typeof requests[0].body === "string" &&
        requests[0].body.includes("name=readers") &&
        requests[0].body.includes("mode="),
      String(requests[0].body)
    );
  }
  const savedOk = d.getElementById("role-saved-ok");
  check(
    "save response swaps #role-saved-ok into the DOM",
    savedOk !== null && savedOk.textContent === "Role saved",
    savedOk ? savedOk.textContent : "missing #role-saved-ok"
  );
  const rotatedMeta = d.querySelector('meta[name="csrf-token"]');
  check(
    "save response rotates meta[name=csrf-token] to rotated-csrf",
    rotatedMeta !== null && rotatedMeta.content === "rotated-csrf",
    rotatedMeta ? rotatedMeta.content : "missing meta"
  );

  console.log(failures === 0 ? "ALL OK" : "FAILURES: " + failures);
  process.exit(failures === 0 ? 0 : 1);
}

run();
