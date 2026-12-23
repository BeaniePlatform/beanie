// Drives the native <dialog>, #toast-stack (with Undo), and admin:refresh-list
// handlers in static/admin.js inside jsdom, including real htmx 2.0.4
// integration for dialog open/settle and HX-Trigger multi-event dispatch.
// usage: node dialog_toast_test.js [htmx.min.js] admin.js
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");
const { installFakeXhr } = require("./htmx_xhr_helper");

const args = process.argv.slice(2);
const htmxFile =
  args.length >= 2
    ? args[0]
    : path.resolve(__dirname, "../../../beanie/platform/admin/static/htmx.min.js");
const scriptFile =
  args.length >= 2
    ? args[1]
    : args[0] ||
      path.resolve(__dirname, "../../../beanie/platform/admin/static/admin.js");
const htmxScript = fs.readFileSync(htmxFile, "utf8");
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

const html = `<!doctype html>
<html>
<head><meta name="csrf-token" content="tok"></head>
<body>
  <main id="main">
    <div id="sel-bar">
      <span id="sel-count">1</span>
      <span id="sel-limit" hidden></span>
      <a id="sel-delete" href="/c/items/delete" data-pick="/c/items/delete" hx-get="/c/items/delete">Delete selected</a>
    </div>
    <table>
      <tbody>
        <tr data-doc data-id="id-1"><td><input type="checkbox" class="pick" value="id-1" checked></td></tr>
        <tr class="peek-row"><td>peek</td></tr>
        <tr data-doc data-id="id-2"><td><input type="checkbox" class="pick" value="id-2"></td></tr>
      </tbody>
    </table>
  </main>
  <dialog id="admin-dialog"><div id="admin-dialog-body"></div></dialog>
  <div id="toast-stack" aria-live="polite"></div>
</body>
</html>`;

const dom = new JSDOM(html, {
  runScripts: "outside-only",
  url: "http://127.0.0.1:8095/c/items?f=status%7Cis%7Copen",
});
const w = dom.window;
const d = w.document;

// Polyfill HTMLDialogElement.showModal/close for jsdom (mirrors real browser
// InvalidStateError when showModal is called on an already-open dialog).
const dialog = d.getElementById("admin-dialog");
dialog.open = false;
dialog.showModal = function () {
  if (dialog.open) {
    throw new Error("InvalidStateError: dialog is already open");
  }
  dialog.open = true;
};
dialog.close = function () {
  dialog.open = false;
};

const ajaxCalls = [];
let resolveUndo = null;
let resolveRedirect = null;
w.htmx = {
  process: function () {},
  ajax: function (method, url, opts) {
    ajaxCalls.push({ method, url, opts });
    return new Promise(function (resolve) {
      if (method === "POST") {
        resolveUndo = resolve;
      } else if (url === "/c/items") {
        resolveRedirect = resolve;
      } else {
        resolve();
      }
    });
  },
};

w.eval(script);

async function run() {
  const flushTick = () => new Promise((resolve) => setTimeout(resolve, 0));
  const fireDialogSwapped = (el) => {
    el.dispatchEvent(new w.CustomEvent("htmx:afterSwap", { bubbles: true }));
    el.dispatchEvent(new w.CustomEvent("htmx:afterSettle", { bubbles: true }));
  };

  // 1. Dialog opens on swap/settle into #admin-dialog-body and closes on [data-dialog-close]
  const body = d.getElementById("admin-dialog-body");
  body.innerHTML = '<div class="dialog-panel"><button type="button" data-dialog-close>Cancel</button></div>';
  fireDialogSwapped(body);
  check("dialog opens after swap into #admin-dialog-body", dialog.open === true);

  body.querySelector("[data-dialog-close]").click();
  check("dialog closes on [data-dialog-close] click", dialog.open === false);
  await flushTick();
  check("dialog body cleared on close", body.innerHTML === "");

  // Reopen and close via admin:close-dialog
  body.innerHTML = "<p>confirm</p>";
  fireDialogSwapped(body);
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  check("dialog closes on admin:close-dialog event", dialog.open === false);
  await flushTick();
  check("dialog body cleared after admin:close-dialog settles", body.innerHTML === "");

  // 2. Undo toast: button stays in DOM during POST, disables on click, removes after settle
  d.dispatchEvent(
    new w.CustomEvent("admin:toast", {
      bubbles: true,
      detail: {
        message: "Document deleted.",
        tone: "ok",
        undo_url: "/c/items/d/id-1/restore",
        undo_label: "Undo",
      },
    })
  );
  const stack = d.getElementById("toast-stack");
  const toast = stack.querySelector(".toast-ok");
  check("ok toast appended to #toast-stack", !!toast);
  const undoBtn = toast && toast.querySelector(".toast-undo");
  check("undo button rendered", !!undoBtn && undoBtn.textContent === "Undo");

  undoBtn.click();
  check("undo button disabled immediately on click", undoBtn.disabled === true);
  check("toast remains attached while POST is in flight", stack.contains(toast));
  check(
    "undo invokes htmx.ajax POST with source=document.body and swap=none",
    ajaxCalls.length === 1 &&
      ajaxCalls[0].method === "POST" &&
      ajaxCalls[0].url === "/c/items/d/id-1/restore" &&
      ajaxCalls[0].opts.source === d.body &&
      ajaxCalls[0].opts.swap === "none",
    JSON.stringify(ajaxCalls[0])
  );
  resolveUndo();
  await Promise.resolve();
  check("toast removed after undo POST settles", !stack.contains(toast));

  // Danger toast uses role=alert and dismiss button removes it
  d.dispatchEvent(
    new w.CustomEvent("admin:toast", {
      bubbles: true,
      detail: { message: "Restore refused.", tone: "danger" },
    })
  );
  const danger = stack.querySelector(".toast-danger");
  check("danger toast has role=alert", !!danger && danger.getAttribute("role") === "alert");
  danger.querySelector(".toast-close").click();
  check("dismiss button removes toast", !stack.contains(danger));

  // 3. admin:refresh-list removes matching rows + peek-row and clears selection
  d.dispatchEvent(
    new w.CustomEvent("admin:refresh-list", {
      bubbles: true,
      detail: { removed_ids: ["id-1"], clear_selection: true },
    })
  );
  check("removed_ids removes matching row", !d.querySelector('[data-id="id-1"]'));
  check("removed_ids removes following peek-row", !d.querySelector(".peek-row"));
  check("other rows stay intact", !!d.querySelector('[data-id="id-2"]'));
  check("clear_selection hides #sel-bar", d.getElementById("sel-bar").hidden === true);

  // 4. redirect_url swaps #main (preserving #toast-stack) and updates history
  d.dispatchEvent(
    new w.CustomEvent("admin:refresh-list", {
      bubbles: true,
      detail: { redirect_url: "/c/items" },
    })
  );
  const redir = ajaxCalls[ajaxCalls.length - 1];
  check(
    "redirect_url swaps #main with select=#main (keeps #toast-stack)",
    redir.method === "GET" &&
      redir.url === "/c/items" &&
      redir.opts.target === "#main" &&
      redir.opts.select === "#main" &&
      redir.opts.swap === "outerHTML",
    JSON.stringify(redir)
  );
  resolveRedirect();
  await Promise.resolve();
  check(
    "redirect_url updates window.location.pathname via pushState",
    w.location.pathname === "/c/items",
    w.location.pathname
  );

  // 5. Drawer mode class toggle on #admin-dialog open/close
  body.innerHTML =
    '<div class="dialog-panel" data-dialog-mode="drawer" data-create-drawer>' +
    '<div class="tabs" role="tablist">' +
    '<button type="button" class="tab active" role="tab" aria-selected="true" data-create-tab="form">Form</button>' +
    '<button type="button" class="tab" role="tab" aria-selected="false" data-create-tab="json">JSON</button>' +
    "</div>" +
    '<form id="create-form">' +
    '<input type="hidden" name="mode" value="form" data-create-mode>' +
    '<div data-create-panel="form"><input name="f_title" value="hello"></div>' +
    '<div data-create-panel="json" hidden><textarea name="document">{}</textarea></div>' +
    '<button type="button" data-dialog-close>Cancel</button>' +
    "</form></div>";
  fireDialogSwapped(body);
  check("drawer opens dialog", dialog.open === true);
  check(
    "drawer adds .admin-dialog-drawer class on #admin-dialog",
    dialog.classList.contains("admin-dialog-drawer")
  );

  // 6. Form / JSON tab switching inside create drawer
  const formTab = body.querySelector('[data-create-tab="form"]');
  const jsonTab = body.querySelector('[data-create-tab="json"]');
  const formPanel = body.querySelector('[data-create-panel="form"]');
  const jsonPanel = body.querySelector('[data-create-panel="json"]');
  const modeInput = body.querySelector("[data-create-mode]");

  jsonTab.click();
  check("switching to JSON updates mode input to json", modeInput.value === "json", modeInput.value);
  check("switching to JSON hides form panel", formPanel.hidden === true);
  check("switching to JSON shows json panel", jsonPanel.hidden === false);
  check(
    "switching to JSON updates active class and aria-selected",
    jsonTab.classList.contains("active") &&
      jsonTab.getAttribute("aria-selected") === "true" &&
      !formTab.classList.contains("active") &&
      formTab.getAttribute("aria-selected") === "false"
  );

  formTab.click();
  check("switching back to Form updates mode input to form", modeInput.value === "form", modeInput.value);
  check("switching back to Form shows form panel", formPanel.hidden === false);
  check("switching back to Form hides json panel", jsonPanel.hidden === true);
  check(
    "switching back to Form updates active class and aria-selected",
    formTab.classList.contains("active") &&
      formTab.getAttribute("aria-selected") === "true" &&
      !jsonTab.classList.contains("active") &&
      jsonTab.getAttribute("aria-selected") === "false"
  );

  // Closing drawer clears .admin-dialog-drawer class
  body.querySelector("[data-dialog-close]").click();
  check("drawer close removes .admin-dialog-drawer class", !dialog.classList.contains("admin-dialog-drawer"));

  // Reopen drawer, then close via native dialog 'close' event (Esc key)
  body.innerHTML = '<div class="dialog-panel" data-dialog-mode="drawer"><p>drawer</p></div>';
  fireDialogSwapped(body);
  check("drawer re-adds .admin-dialog-drawer class", dialog.classList.contains("admin-dialog-drawer"));
  dialog.open = false;
  dialog.dispatchEvent(new w.Event("close"));
  await flushTick();
  check("native close event removes .admin-dialog-drawer class", !dialog.classList.contains("admin-dialog-drawer"));
  check("native close event clears dialog body", body.innerHTML === "");

  // Swapping non-drawer content does not keep drawer class
  body.innerHTML = '<div class="dialog-panel"><p>modal</p></div>';
  fireDialogSwapped(body);
  check("non-drawer swap does not add .admin-dialog-drawer", !dialog.classList.contains("admin-dialog-drawer"));
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  await flushTick();

  // Fast reopen before deferred clear tick must not wipe the new dialog body
  body.innerHTML = '<div class="dialog-panel"><p>first</p></div>';
  fireDialogSwapped(body);
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  body.innerHTML = '<div class="dialog-panel"><p id="reopened-content">second</p></div>';
  fireDialogSwapped(body);
  await flushTick();
  check(
    "reopening dialog before deferred clear preserves new content",
    dialog.open === true && !!body.querySelector("#reopened-content"),
    "open=" + dialog.open + " html=" + body.innerHTML
  );
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  await flushTick();

  // Fast reopen where htmx:afterSwap fires before the deferred clear tick
  // while dialog.open is still false, and htmx:afterSettle fires after the
  // tick (models HTMX's 20ms defaultSettleDelay window).
  body.innerHTML = '<div class="dialog-panel"><p>before-close</p></div>';
  fireDialogSwapped(body);
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  body.innerHTML = '<div class="dialog-panel"><p id="reopened-between-swap-settle">between</p></div>';
  body.dispatchEvent(new w.CustomEvent("htmx:afterSwap", { bubbles: true }));
  await flushTick();
  body.dispatchEvent(new w.CustomEvent("htmx:afterSettle", { bubbles: true }));
  check(
    "reopening between htmx:afterSwap and htmx:afterSettle survives deferred clear",
    dialog.open === true && !!body.querySelector("#reopened-between-swap-settle"),
    "open=" + dialog.open + " html=" + body.innerHTML
  );
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  await flushTick();

  // Re-swapping validation HTML into an already-open dialog must not call
  // showModal() again (which throws InvalidStateError on real HTMLDialogElement).
  body.innerHTML = '<div class="dialog-panel"><p>initial</p></div>';
  fireDialogSwapped(body);
  let reswapThrew = false;
  try {
    body.innerHTML = '<div class="dialog-panel"><p id="reswapped-err">invalid</p></div>';
    fireDialogSwapped(body);
  } catch (err) {
    reswapThrew = err;
  }
  check(
    "re-swapping into an already-open dialog does not throw InvalidStateError",
    reswapThrew === false && dialog.open === true && !!body.querySelector("#reswapped-err"),
    String(reswapThrew)
  );
  d.dispatchEvent(new w.CustomEvent("admin:close-dialog", { bubbles: true }));
  await flushTick();

  // 7. Real vendored htmx 2.0.4 + admin.js integration:
  //    (a) dialog opens only once HTMX has wired the swapped form (no ~20ms
  //        native-POST race without CSRF token),
  //    (b) HX-Trigger with admin:close-dialog FIRST still delivers sibling
  //        admin:toast and admin:refresh-list events (delete + Undo and
  //        create/duplicate drawer redirect_url), and clears dialog body once
  //        the tick settles.
  await runRealHtmxDialogTests();

  console.log(failures ? failures + " FAILED" : "ALL OK");
  process.exit(failures ? 1 : 0);
}

async function runRealHtmxDialogTests() {
  const HTMX_CONFIG =
    '{"allowEval": false, "allowScriptTags": false, "selfRequestsOnly": true, "historyCacheSize": 0, "refreshOnHistoryMiss": true, "responseHandling": [{"code": "204", "swap": false}, {"code": "[23]..", "swap": true}, {"code": "[45]..", "swap": true, "error": false}]}';
  const CSRF = "real-htmx-csrf-tok";
  const pageHtml = `<!doctype html>
<html>
<head>
  <meta name="csrf-token" content="${CSRF}">
  <meta name="htmx-config" content='${HTMX_CONFIG}'>
</head>
<body>
  <main id="main">
    <div id="sel-bar">
      <span id="sel-count">1</span>
      <span id="sel-limit" hidden></span>
      <a id="sel-delete" href="/c/items/delete" data-pick="/c/items/delete" hx-get="/c/items/delete">Delete selected</a>
    </div>
    <button id="open-delete" type="button" hx-get="/c/items/d/1/delete" hx-target="#admin-dialog-body" hx-swap="innerHTML">Delete 1</button>
    <button id="open-delete-2" type="button" hx-get="/c/items/d/2/delete" hx-target="#admin-dialog-body" hx-swap="innerHTML">Delete 2</button>
    <button id="open-action" type="button" hx-get="/c/items/action/mark" hx-target="#admin-dialog-body" hx-swap="innerHTML">Mark</button>
    <button id="open-create" type="button" hx-get="/c/items/new" hx-target="#admin-dialog-body" hx-swap="innerHTML">New</button>
    <table>
      <tbody>
        <tr data-doc data-id="1"><td><input type="checkbox" class="pick" value="1" checked></td></tr>
        <tr class="peek-row"><td>peek-1</td></tr>
        <tr data-doc data-id="2"><td><input type="checkbox" class="pick" value="2"></td></tr>
        <tr data-doc data-id="3"><td><input type="checkbox" class="pick" value="3"></td></tr>
      </tbody>
    </table>
  </main>
  <dialog id="admin-dialog"><div id="admin-dialog-body"></div></dialog>
  <div id="toast-stack" aria-live="polite"></div>
</body>
</html>`;

  const dom2 = new JSDOM(pageHtml, {
    runScripts: "outside-only",
    url: "http://127.0.0.1:8095/c/items?view=table",
  });
  const w2 = dom2.window;
  const d2 = w2.document;
  w2.scrollTo = function () {};

  const dialog2 = d2.getElementById("admin-dialog");
  const body2 = d2.getElementById("admin-dialog-body");
  const stack2 = d2.getElementById("toast-stack");
  let onShowModal = null;
  let showModalError = null;
  dialog2.open = false;
  dialog2.showModal = function () {
    if (dialog2.open) {
      showModalError = new Error("InvalidStateError: dialog is already open");
      throw showModalError;
    }
    dialog2.open = true;
    if (typeof onShowModal === "function") {
      const cb = onShowModal;
      onShowModal = null;
      cb();
    }
  };
  dialog2.close = function () {
    if (dialog2.open) {
      dialog2.open = false;
      dialog2.dispatchEvent(new w2.Event("close"));
    }
  };

  const routes = {
    "GET /c/items/d/1/delete": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<div class="dialog-panel">' +
        '<form id="delete-form" method="post" action="/c/items/d/1/delete" hx-post="/c/items/d/1/delete" hx-target="#admin-dialog-body" hx-swap="innerHTML">' +
        '<button id="confirm-delete" type="submit">Delete</button>' +
        "</form></div>",
    },
    "POST /c/items/d/1/delete": {
      status: 200,
      headers: {
        "content-type": "text/html; charset=utf-8",
        "hx-reswap": "none",
        "hx-trigger": JSON.stringify({
          "admin:close-dialog": true,
          "admin:toast": {
            message: "Deleted",
            tone: "ok",
            undo_url: "/c/items/d/1/restore",
            undo_label: "Undo",
          },
          "admin:refresh-list": {
            removed_ids: ["1"],
            clear_selection: true,
          },
        }),
      },
      body: "",
    },
    "GET /c/items/d/2/delete": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<div class="dialog-panel">' +
        '<form id="delete-form-2" method="post" action="/c/items/d/2/delete" hx-post="/c/items/d/2/delete" hx-target="#admin-dialog-body" hx-swap="innerHTML">' +
        '<button id="confirm-delete-2" type="submit">Delete</button>' +
        "</form></div>",
    },
    "POST /c/items/d/2/delete": {
      status: 200,
      headers: {
        "content-type": "text/html; charset=utf-8",
        "hx-reswap": "none",
        "hx-trigger": JSON.stringify({
          "admin:close-dialog": true,
          "admin:toast": {
            message: "Deleted 2",
            tone: "ok",
            undo_url: "/c/items/d/2/restore",
            undo_label: "Undo",
          },
          "admin:refresh-list": {
            removed_ids: ["2"],
            clear_selection: true,
          },
        }),
      },
      body: "",
    },
    "GET /c/items/action/mark": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<div class="dialog-panel">' +
        '<form id="action-form" method="post" action="/c/items/action/mark" hx-post="/c/items/action/mark" hx-target="#admin-dialog-body" hx-swap="innerHTML">' +
        '<button id="confirm-action" type="submit">Run</button>' +
        "</form></div>",
    },
    "POST /c/items/action/mark": {
      status: 200,
      headers: {
        "content-type": "text/html; charset=utf-8",
        "hx-reswap": "none",
        "hx-trigger": JSON.stringify({
          "admin:close-dialog": true,
          "admin:toast": {
            message: "Marked 1.",
            tone: "ok",
          },
          "admin:refresh-list": {
            clear_selection: true,
            reload_page: true,
          },
        }),
      },
      body: "",
    },
    "GET /c/items?view=table": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<html><body><main id="main">' +
        '<p id="reloaded-list">reloaded</p>' +
        '<button id="open-create" type="button" hx-get="/c/items/new" hx-target="#admin-dialog-body" hx-swap="innerHTML">New</button>' +
        "</main></body></html>",
    },
    "POST /c/items/new-invalid": {
      status: 422,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<div class="dialog-panel" data-dialog-mode="drawer" data-create-drawer>' +
        '<p id="validation-error">Title is required.</p>' +
        '<form id="create-form" method="post" action="/c/items/new" hx-post="/c/items/new" hx-target="#admin-dialog-body" hx-swap="innerHTML">' +
        '<button id="confirm-create" type="submit">Create</button>' +
        "</form></div>",
    },
    "GET /c/items/new": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body:
        '<div class="dialog-panel" data-dialog-mode="drawer" data-create-drawer>' +
        '<form id="create-form" method="post" action="/c/items/new" hx-post="/c/items/new" hx-target="#admin-dialog-body" hx-swap="innerHTML">' +
        '<button id="confirm-create" type="submit">Create</button>' +
        "</form></div>",
    },
    "POST /c/items/new": {
      status: 200,
      headers: {
        "content-type": "text/html; charset=utf-8",
        "hx-reswap": "none",
        "hx-trigger": JSON.stringify({
          "admin:close-dialog": true,
          "admin:toast": {
            message: "Document created.",
            tone: "ok",
          },
          "admin:refresh-list": {
            redirect_url: "/c/items/d/new-1",
          },
        }),
      },
      body: "",
    },
    "GET /c/items/d/new-1": {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
      body: '<html><body><main id="main"><h1 id="created-doc">New doc</h1></main></body></html>',
    },
  };

  const requests = installFakeXhr(w2, (req) => routes[req.method + " " + req.url]);

  w2.eval(htmxScript);
  w2.eval(script);
  w2.htmx.process(d2.body);

  const waitMs = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // Flow A: Delete dialog — immediate submit on showModal + admin:close-dialog FIRST
  let deleteOpened = false;
  let deleteSubmitIntercepted = false;
  onShowModal = function () {
    deleteOpened = true;
    const form = body2.querySelector("#delete-form");
    const submitEvent = new w2.Event("submit", { bubbles: true, cancelable: true });
    form.addEventListener("submit", function (ev) {
      deleteSubmitIntercepted = ev.defaultPrevented;
      if (!ev.defaultPrevented) {
        ev.preventDefault();
      }
    });
    form.dispatchEvent(submitEvent);
  };

  d2.getElementById("open-delete").click();
  await waitMs(80);

  check("htmx dialog opens for delete flow", deleteOpened === true);
  check(
    "htmx is already wired when delete dialog opens (no native submit race)",
    deleteSubmitIntercepted === true,
    "defaultPrevented=" + deleteSubmitIntercepted
  );
  const deletePost = requests.find(
    (r) => r.method === "POST" && r.url === "/c/items/d/1/delete"
  );
  check(
    "delete dialog submit sends HTMX POST with X-CSRF-Token",
    !!deletePost && deletePost.headers["x-csrf-token"] === CSRF,
    JSON.stringify(deletePost)
  );
  check("delete dialog closes on admin:close-dialog", dialog2.open === false);
  const delToast = stack2.querySelector(".toast-ok");
  check(
    "delete flow shows Deleted toast even when admin:close-dialog is first",
    !!delToast && delToast.querySelector(".toast-message").textContent === "Deleted",
    stack2.innerHTML
  );
  const delUndo = delToast && delToast.querySelector(".toast-undo");
  check(
    "delete flow toast includes Undo button with restore URL",
    !!delUndo && delUndo.getAttribute("data-undo-url") === "/c/items/d/1/restore",
    stack2.innerHTML
  );
  check(
    "delete flow removes matching row data-id=1 and its peek-row",
    !d2.querySelector('[data-id="1"]') &&
      !d2.querySelector(".peek-row") &&
      !!d2.querySelector('[data-id="2"]'),
    d2.querySelector("tbody").innerHTML
  );
  check(
    "delete flow clears selection bar",
    d2.getElementById("sel-bar").hidden === true
  );
  check(
    "delete dialog body is cleared after tick settles",
    body2.innerHTML === "",
    body2.innerHTML
  );

  // Flow B: Settled delete dialog submit with admin:close-dialog FIRST
  // (exercises HX-Trigger sibling dispatch independently of Flow A's race)
  d2.getElementById("open-delete-2").click();
  await waitMs(60);
  const form2 = body2.querySelector("#delete-form-2");
  check("settled delete dialog renders #delete-form-2", !!form2);
  if (form2) {
    form2.dispatchEvent(new w2.Event("submit", { bubbles: true, cancelable: true }));
  }
  await waitMs(60);
  const deletePost2 = requests.find(
    (r) => r.method === "POST" && r.url === "/c/items/d/2/delete"
  );
  check(
    "settled delete dialog submit sends HTMX POST with X-CSRF-Token",
    !!deletePost2 && deletePost2.headers["x-csrf-token"] === CSRF,
    JSON.stringify(deletePost2)
  );
  check("settled delete dialog closes on admin:close-dialog", dialog2.open === false);
  const toastsAfterDel2 = Array.from(stack2.querySelectorAll(".toast-message")).map(
    (el) => el.textContent
  );
  check(
    "settled delete flow shows Deleted 2 toast when admin:close-dialog is first",
    toastsAfterDel2.includes("Deleted 2"),
    JSON.stringify(toastsAfterDel2)
  );
  check(
    "settled delete flow includes Undo button for row 2",
    !!stack2.querySelector('[data-undo-url="/c/items/d/2/restore"]'),
    stack2.innerHTML
  );
  check(
    "settled delete flow removes row data-id=2 while keeping row data-id=3",
    !d2.querySelector('[data-id="2"]') && !!d2.querySelector('[data-id="3"]'),
    d2.querySelector("tbody").innerHTML
  );
  check(
    "settled delete dialog body is cleared after tick settles",
    body2.innerHTML === "",
    body2.innerHTML
  );

  // Flow C: ModelAdmin bulk action — admin:close-dialog FIRST + reload_page + clear_selection
  const box3 = d2.querySelector('input.pick[value="3"]');
  if (box3) {
    box3.checked = true;
    box3.dispatchEvent(new w2.Event("change", { bubbles: true }));
  }
  d2.getElementById("open-action").click();
  await waitMs(60);
  const actionForm = body2.querySelector("#action-form");
  check("bulk action dialog renders #action-form", !!actionForm);
  if (actionForm) {
    actionForm.dispatchEvent(new w2.Event("submit", { bubbles: true, cancelable: true }));
  }
  await waitMs(80);
  const actionPost = requests.find(
    (r) => r.method === "POST" && r.url === "/c/items/action/mark"
  );
  check(
    "bulk action dialog submit sends HTMX POST with X-CSRF-Token",
    !!actionPost && actionPost.headers["x-csrf-token"] === CSRF,
    JSON.stringify(actionPost)
  );
  check("bulk action dialog closes on admin:close-dialog", dialog2.open === false);
  const toastsAfterAction = Array.from(stack2.querySelectorAll(".toast-message")).map(
    (el) => el.textContent
  );
  check(
    "bulk action flow shows Marked 1. toast when admin:close-dialog is first",
    toastsAfterAction.includes("Marked 1."),
    JSON.stringify(toastsAfterAction)
  );
  check(
    "bulk action flow clears selection before reload",
    box3.checked === false,
    "checked=" + box3.checked
  );
  const reloadGet = requests.find(
    (r) => r.method === "GET" && r.url === "/c/items?view=table"
  );
  check(
    "bulk action reload_page fetches location.pathname + location.search",
    !!reloadGet,
    JSON.stringify(requests.map((r) => r.method + " " + r.url))
  );
  check(
    "bulk action reload_page swaps #main with refreshed content",
    !!d2.getElementById("reloaded-list"),
    d2.getElementById("main").innerHTML
  );
  check(
    "bulk action dialog body is cleared after tick settles",
    body2.innerHTML === "",
    body2.innerHTML
  );

  // Flow D: 422 validation HTML re-swap into an already-open dialog must keep
  // the dialog open and must not call showModal() again (InvalidStateError).
  d2.getElementById("open-create").click();
  await waitMs(60);
  showModalError = null;
  await w2.htmx.ajax("POST", "/c/items/new-invalid", {
    target: "#admin-dialog-body",
    swap: "innerHTML",
  });
  await waitMs(60);
  check(
    "422 validation re-swap keeps open dialog open without InvalidStateError",
    showModalError === null &&
      dialog2.open === true &&
      !!body2.querySelector("#validation-error"),
    "err=" + showModalError + " open=" + dialog2.open + " html=" + body2.innerHTML
  );
  d2.dispatchEvent(new w2.CustomEvent("admin:close-dialog", { bubbles: true }));
  await waitMs(20);

  // Flow E: Create/Duplicate drawer — immediate submit on showModal + redirect_url
  let createOpened = false;
  let createHadDrawerClass = false;
  let createSubmitIntercepted = false;
  onShowModal = function () {
    createOpened = true;
    createHadDrawerClass = dialog2.classList.contains("admin-dialog-drawer");
    const form = body2.querySelector("#create-form");
    const submitEvent = new w2.Event("submit", { bubbles: true, cancelable: true });
    form.addEventListener("submit", function (ev) {
      createSubmitIntercepted = ev.defaultPrevented;
      if (!ev.defaultPrevented) {
        ev.preventDefault();
      }
    });
    form.dispatchEvent(submitEvent);
  };

  d2.getElementById("open-create").click();
  await waitMs(80);

  check("htmx drawer opens for create flow", createOpened === true && createHadDrawerClass === true);
  check(
    "htmx is already wired when create drawer opens (no native submit race)",
    createSubmitIntercepted === true,
    "defaultPrevented=" + createSubmitIntercepted
  );
  const createPost = requests.find(
    (r) => r.method === "POST" && r.url === "/c/items/new"
  );
  check(
    "create drawer submit sends HTMX POST with X-CSRF-Token",
    !!createPost && createPost.headers["x-csrf-token"] === CSRF,
    JSON.stringify(createPost)
  );
  check(
    "create drawer closes and removes drawer class",
    dialog2.open === false && !dialog2.classList.contains("admin-dialog-drawer")
  );
  const toasts = Array.from(stack2.querySelectorAll(".toast-message")).map(
    (el) => el.textContent
  );
  check(
    "create flow shows Document created. toast even when admin:close-dialog is first",
    toasts.includes("Document created."),
    JSON.stringify(toasts)
  );
  check(
    "create flow swaps #main to redirect_url target",
    !!d2.getElementById("created-doc"),
    d2.getElementById("main").innerHTML
  );
  check(
    "create flow updates location.pathname via pushState",
    w2.location.pathname === "/c/items/d/new-1",
    w2.location.pathname
  );
  check(
    "create drawer body is cleared after tick settles",
    body2.innerHTML === "",
    body2.innerHTML
  );
}

run();
