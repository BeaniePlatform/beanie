// Real vendored htmx.min.js + static/admin.js in jsdom against the rendered
// /admin/roles/new page, with preview requests held in flight:
// 1. Typing a name then ticking a right at once: the first preview is still in
//    flight when the checkbox changes; a preview carrying the ticked right must
//    still be sent (queued behind the first) (BT-279, the "closest form:abort" defect seen in Firefox).
// 2. Clicking Save while a preview is in flight aborts the preview and sends the
//    save request (BT-264 protection).
// 3. A preview fired while Save is in flight neither aborts Save nor is sent
//    over it (htmx queue last on the card: it waits for the slot).
// usage: node role_form_sync_test.js page.html htmx.min.js admin.js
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
const waitMs = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const PREVIEW = "/admin/roles/preview";
const PREVIEW_BODY =
  '<div id="role-live" class="rf-live"><div class="rf-line">Preview</div>' +
  '<div id="role-problems" hx-swap-oob="true"></div></div>';

async function run() {
  const dom = new JSDOM(html, {
    runScripts: "outside-only",
    url: "http://127.0.0.1:8095/admin/roles/new",
  });
  const w = dom.window;
  const d = w.document;
  const form = d.getElementById("role-form");
  const saveUrl = form.getAttribute("action");
  let holdSave = false;
  const requests = installFakeXhr(w, (req) => {
    if (req.url === PREVIEW || (holdSave && req.url === saveUrl)) {
      return { hold: true };
    }
    return {
      status: 200,
      contentType: "text/html; charset=utf-8",
      body: '<!doctype html><html><body><main id="main"><p id="saved">ok</p></main></body></html>',
    };
  });
  w.eval(htmxScript);
  w.eval(adminScript);
  await waitMs(30);

  const nameInput = form.querySelector('input[name="name"]');
  const tick = form.querySelector('[data-one] input[type="checkbox"][name="all"]:not(:checked)');
  check("page has an unticked rights checkbox named all", tick !== null);

  // 1. name change (blur) leaves a preview in flight, then a tick.
  nameInput.value = "readers";
  nameInput.dispatchEvent(new w.Event("change", { bubbles: true }));
  await waitMs(20);
  const first = requests.filter((r) => r.url === PREVIEW);
  check("the name change sends a preview that stays in flight", first.length === 1, JSON.stringify(requests));
  tick.checked = true;
  tick.dispatchEvent(new w.Event("change", { bubbles: true }));
  await waitMs(20);
  // htmx queues the newer preview behind the one in flight (queue last) and
  // sends it when that one is done, so the last state always wins.
  first[0].finish({ status: 200, contentType: "text/html; charset=utf-8", body: PREVIEW_BODY });
  await waitMs(20);
  const previews = requests.filter((r) => r.url === PREVIEW);
  const ticked = previews.filter(
    (r) => typeof r.body === "string" && r.body.includes("all=" + tick.value)
  );
  check(
    "ticking a right while a preview is in flight still sends a preview with that right",
    ticked.length === 1,
    "previews=" + previews.length + " bodies=" + JSON.stringify(previews.map((r) => r.body))
  );
  for (const r of previews) {
    if (!r.aborted && r.finish) {
      r.finish({ status: 200, contentType: "text/html; charset=utf-8", body: PREVIEW_BODY });
    }
  }
  await waitMs(20);

  // 3. A preview fires while Save is in flight: Save is never aborted and the
  //    preview is not sent over it (htmx drops or queues it behind the save).
  requests.length = 0;
  holdSave = true;
  nameInput.value = "readers3";
  nameInput.dispatchEvent(new w.Event("input", { bubbles: true }));
  await waitMs(10);
  d.querySelector('#role-save button[type="submit"][form="role-form"]').click();
  await waitMs(40);
  const heldSave = requests.filter((r) => r.url === saveUrl);
  check("Save is in flight", heldSave.length === 1 && !heldSave[0].aborted, JSON.stringify(requests.map((r) => r.url)));
  await waitMs(400); // the 300 ms debounce of the typed name fires now
  check("a preview that fires during Save does not abort Save", heldSave.length === 1 && heldSave[0].aborted === false);
  const during = requests.filter((r) => r.url === PREVIEW);
  check("no preview is sent while Save is in flight", during.length === 0, JSON.stringify(requests.map((r) => [r.url, r.aborted])));
  heldSave[0].finish({ status: 500, contentType: "text/plain", body: "stop" });
  holdSave = false;
  await waitMs(20);
  for (const r of requests.filter((q) => q.url === PREVIEW && !q.aborted)) {
    r.finish({ status: 200, contentType: "text/html; charset=utf-8", body: PREVIEW_BODY });
  }
  await waitMs(20);

  // 2. Save while a preview is in flight: the preview is aborted, save is sent.
  requests.length = 0;
  nameInput.value = "readers2";
  nameInput.dispatchEvent(new w.Event("change", { bubbles: true }));
  await waitMs(20);
  const pending = requests.filter((r) => r.url === PREVIEW);
  check("a preview is in flight before Save", pending.length === 1 && !pending[0].aborted);
  form.addEventListener("submit", (ev) => {
    if (!ev.defaultPrevented) ev.preventDefault();
  });
  const save = d.querySelector('#role-save button[type="submit"][form="role-form"]');
  save.click();
  await waitMs(40);
  const saves = requests.filter((r) => r.url === saveUrl);
  check("Save sends the save request while a preview is in flight", saves.length === 1, JSON.stringify(requests.map((r) => r.url)));
  check("Save aborts the in-flight preview", pending[0].aborted === true);

  console.log(failures === 0 ? "ALL OK" : "FAILURES: " + failures);
  process.exit(failures === 0 ? 0 : 1);
}
run();
