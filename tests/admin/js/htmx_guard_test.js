// Drives the htmx:beforeSwap content-type gate and htmx:configRequest CSRF
// same-origin guard in static/admin.js inside jsdom, including real htmx 2.0.4
// integration under base.html's htmx-config.
// usage: node htmx_guard_test.js [htmx.min.js] admin.js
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

const INITIAL_TOKEN = "initial-csrf-token-123";
const HTMX_CONFIG =
  '{"allowEval": false, "allowScriptTags": false, "selfRequestsOnly": true, "historyCacheSize": 0, "refreshOnHistoryMiss": true, "responseHandling": [{"code": "204", "swap": false}, {"code": "[23]..", "swap": true}, {"code": "[45]..", "swap": true, "error": false}]}';

const html = `<!doctype html>
<html>
<head>
  <meta name="csrf-token" content="${INITIAL_TOKEN}">
  <meta name="htmx-config" content='${HTMX_CONFIG}'>
</head>
<body>
  <main id="main"><p id="original">ready</p></main>
  <dialog id="admin-dialog"><div id="admin-dialog-body"></div></dialog>
  <div id="toast-stack" aria-live="polite"></div>
</body>
</html>`;

const dom = new JSDOM(html, {
  runScripts: "outside-only",
  url: "http://127.0.0.1:8095/c/items",
});
const w = dom.window;
const d = w.document;

// Unit-level event tests on admin.js
w.eval(script);

function makeXhr(status, contentType, body) {
  return {
    status: status,
    responseText: body,
    getResponseHeader: function (name) {
      if (String(name).toLowerCase() === "content-type") {
        return contentType;
      }
      return null;
    },
  };
}

function fireBeforeSwap(status, contentType, body) {
  const detail = {
    xhr: makeXhr(status, contentType, body),
    shouldSwap: true,
    isError: false,
  };
  d.dispatchEvent(new w.CustomEvent("htmx:beforeSwap", { bubbles: true, detail }));
  return detail;
}

function fireConfigRequest(reqPath) {
  const detail = {
    path: reqPath,
    headers: {},
    parameters: {},
  };
  d.dispatchEvent(new w.CustomEvent("htmx:configRequest", { bubbles: true, detail }));
  return detail;
}

function currentToken() {
  const meta = d.querySelector('meta[name="csrf-token"]');
  return meta ? meta.content : null;
}

// 1. Non-HTML responses must NEVER swap and must NEVER overwrite the CSRF token.
const poisonedBody =
  '{"detail":[{"input":"<meta name=\\"csrf-token\\" content=\\"attacker-tok\\"><div hx-post=\\"/admin/users\\" hx-trigger=\\"load\\"></div>"}]}';
const rawPoisoned =
  '<meta name="csrf-token" content="attacker-tok"><div hx-post="/admin/users" hx-trigger="load"></div>';

const blockedCases = [
  ["application/json 200", 200, "application/json", poisonedBody],
  ["application/json; charset=utf-8 422", 422, "application/json; charset=utf-8", poisonedBody],
  ["application/json 500", 500, "application/json", poisonedBody],
  ["text/csv; charset=utf-8 200", 200, "text/csv; charset=utf-8", rawPoisoned],
  ["application/octet-stream 200", 200, "application/octet-stream", rawPoisoned],
  ["text/plain 400", 400, "text/plain", rawPoisoned],
  ["missing Content-Type 200", 200, null, rawPoisoned],
  ["empty Content-Type 200", 200, "", rawPoisoned],
  ["application/xhtml+xml 200", 200, "application/xhtml+xml", rawPoisoned],
  ["text/html-fake 200", 200, "text/html-fake", rawPoisoned],
];

for (const [label, status, contentType, body] of blockedCases) {
  const detail = fireBeforeSwap(status, contentType, body);
  check(
    "beforeSwap blocks " + label,
    detail.shouldSwap === false,
    "shouldSwap=" + detail.shouldSwap
  );
  check(
    "beforeSwap does not copy CSRF token on " + label,
    currentToken() === INITIAL_TOKEN,
    "token=" + currentToken()
  );
}

// 2. Missing xhr on beforeSwap fails closed.
const noXhrDetail = { xhr: null, shouldSwap: true };
d.dispatchEvent(new w.CustomEvent("htmx:beforeSwap", { bubbles: true, detail: noXhrDetail }));
check("beforeSwap blocks missing xhr", noXhrDetail.shouldSwap === false);

// 3. Valid text/html responses (200, 4xx, 5xx, with or without spaces) allow swap
// and update CSRF token when present.
const htmlDetail = fireBeforeSwap(
  200,
  "text/html; charset=utf-8",
  '<html><head><meta name="csrf-token" content="rotated-token-456"></head><body>ok</body></html>'
);
check("beforeSwap allows text/html; charset=utf-8", htmlDetail.shouldSwap === true);
check(
  "beforeSwap copies CSRF token from text/html response",
  currentToken() === "rotated-token-456",
  "token=" + currentToken()
);

const noSpaceDetail = fireBeforeSwap(200, "text/html;charset=utf-8", "<p>ok</p>");
check("beforeSwap allows text/html;charset=utf-8 (no space)", noSpaceDetail.shouldSwap === true);

const upperDetail = fireBeforeSwap(
  200,
  "  TEXT/HTML ; charset=UTF-8 ",
  '<html><head><meta name="csrf-token" content="upper-token-789"></head><body>ok</body></html>'
);
check("beforeSwap allows padded uppercase TEXT/HTML", upperDetail.shouldSwap === true);
check(
  "beforeSwap copies CSRF token from uppercase TEXT/HTML",
  currentToken() === "upper-token-789",
  "token=" + currentToken()
);

const err422Html = fireBeforeSwap(422, "text/html; charset=utf-8", "<h1>Invalid</h1>");
check("beforeSwap allows 422 text/html error page", err422Html.shouldSwap === true);

const err500Html = fireBeforeSwap(500, "text/html; charset=utf-8", "<h1>Error</h1>");
check("beforeSwap allows 500 text/html error page", err500Html.shouldSwap === true);

const emptyHtmlDetail = fireBeforeSwap(200, "text/html; charset=utf-8", "");
check("beforeSwap allows empty text/html 200 (HX-Trigger)", emptyHtmlDetail.shouldSwap === true);
check(
  "beforeSwap preserves existing CSRF token on empty text/html 200",
  currentToken() === "upper-token-789",
  "token=" + currentToken()
);

const bareHtmlDetail = fireBeforeSwap(200, "text/html", "<p>fragment</p>");
check("beforeSwap allows bare text/html", bareHtmlDetail.shouldSwap === true);

// 4. htmx:configRequest attaches X-CSRF-Token ONLY for same-origin HTTP(S) requests.
const sameRel = fireConfigRequest("/c/items/delete");
check(
  "configRequest attaches CSRF token for relative path",
  sameRel.headers["X-CSRF-Token"] === "upper-token-789",
  JSON.stringify(sameRel.headers)
);

const sameAbs = fireConfigRequest("http://127.0.0.1:8095/admin/users");
check(
  "configRequest attaches CSRF token for same-origin absolute URL",
  sameAbs.headers["X-CSRF-Token"] === "upper-token-789",
  JSON.stringify(sameAbs.headers)
);

const blockedRequestUrls = [
  "https://evil.example/steal",
  "https://127.0.0.1:8095/steal",
  "http://127.0.0.1:9999/steal",
  "http://localhost:8095/steal",
  "//evil.example/steal",
  "data:text/html,hi",
  "javascript:alert(1)",
  "",
];
for (const url of blockedRequestUrls) {
  const cross = fireConfigRequest(url);
  check(
    "configRequest refuses CSRF token for " + (url || "<empty>"),
    cross.headers["X-CSRF-Token"] === undefined,
    JSON.stringify(cross.headers)
  );
}

// 5. Real htmx.min.js + admin.js integration under base.html htmx-config.
async function runHtmxIntegration() {
  const dom2 = new JSDOM(html, {
    runScripts: "outside-only",
    url: "http://127.0.0.1:8095/c/items",
  });
  const w2 = dom2.window;
  const d2 = w2.document;

  const responses = {
    "/c/items/export?format=json": {
      status: 200,
      contentType: "application/json",
      body: '[{"title":"<div id=\'injected-json\' hx-post=\'/admin/users\' hx-trigger=\'load\'>pwn</div>"}]',
    },
    "/c/items/save": {
      status: 204,
      contentType: "",
      body: "",
    },
    "/c/items/auth-expired": {
      status: 401,
      contentType: "application/json",
      body: '{"error":"log in first","xss":"<div id=\'injected-401\'>pwn</div>"}',
    },
    "/c/items/csrf-stale": {
      status: 403,
      contentType: "text/plain; charset=utf-8",
      body: "the CSRF token is missing or wrong <div id='injected-403'>pwn</div>",
    },
    "/c/items/too-big": {
      status: 413,
      contentType: "text/plain",
      body: "body too large <div id='injected-413'>pwn</div>",
    },
    "/c/items?page=bad": {
      status: 422,
      contentType: "application/json",
      body: '{"detail":[{"input":"<div id=\'injected-422\'>pwn</div>"}]}',
    },
    "/c/items/boom": {
      status: 500,
      contentType: "application/json",
      body: '{"error":"Traceback secret <div id=\'injected-500\'>pwn</div>"}',
    },
    "/c/items/html-400": {
      status: 400,
      contentType: "text/html; charset=utf-8",
      body: '<div id="html-400" role="alert">Type the number 2 to confirm</div>',
    },
    "/c/items/html-500": {
      status: 500,
      contentType: "text/html; charset=utf-8",
      body: '<div id="html-500" role="alert">Server error page</div>',
    },
    "/c/items/ok": {
      status: 200,
      contentType: "text/html; charset=utf-8",
      body: '<p id="ok-swap">swapped</p>',
    },
  };

  installFakeXhr(w2, (req) => responses[req.url]);

  w2.eval(htmxScript);
  w2.eval(script);

  const stack = d2.getElementById("toast-stack");
  function clearToasts() {
    stack.innerHTML = "";
  }
  function dangerToasts() {
    return Array.from(stack.querySelectorAll('.toast.toast-danger[role="alert"]'));
  }

  clearToasts();
  await w2.htmx.ajax("GET", "/c/items/export?format=json", {
    target: "#main",
    swap: "innerHTML",
  });
  check(
    "htmx 2.0.4 + admin.js refuses to swap 200 application/json into DOM",
    !d2.getElementById("injected-json") && !!d2.getElementById("original"),
    d2.getElementById("main").innerHTML
  );
  check(
    "200 application/json does not raise a danger toast",
    dangerToasts().length === 0,
    stack.innerHTML
  );

  clearToasts();
  await w2.htmx.ajax("POST", "/c/items/save", {
    target: "#main",
    swap: "innerHTML",
  });
  check(
    "204 empty response does not raise a danger toast",
    dangerToasts().length === 0,
    stack.innerHTML
  );

  const nonHtmlErrorCases = [
    ["401 application/json", "/c/items/auth-expired", "injected-401", "log in first", /session|log in/i],
    ["403 text/plain", "/c/items/csrf-stale", "injected-403", "the CSRF token is missing or wrong", /403|refused|reload/i],
    ["413 text/plain", "/c/items/too-big", "injected-413", "body too large", /413|large/i],
    ["422 application/json", "/c/items?page=bad", "injected-422", "detail", /422|request|error/i],
    ["500 application/json", "/c/items/boom", "injected-500", "Traceback secret", /server|error/i],
  ];

  for (const [label, url, injectedId, rawSecret, messagePattern] of nonHtmlErrorCases) {
    clearToasts();
    await w2.htmx.ajax("POST", url, {
      target: "#main",
      swap: "innerHTML",
    });
    check(
      "htmx 2.0.4 + admin.js refuses to swap " + label + " into DOM",
      !d2.getElementById(injectedId) && !!d2.getElementById("original"),
      d2.getElementById("main").innerHTML
    );
    const toasts = dangerToasts();
    check(
      label + " surfaces a visible danger alert toast",
      toasts.length === 1,
      "toasts=" + toasts.length + " html=" + stack.innerHTML
    );
    const msg = toasts[0] ? toasts[0].textContent : "";
    check(
      label + " toast explains the failure",
      messagePattern.test(msg),
      "msg=" + JSON.stringify(msg)
    );
    check(
      label + " toast never echoes raw response body",
      !msg.includes(rawSecret) && !stack.innerHTML.includes(injectedId),
      "html=" + stack.innerHTML
    );
  }

  clearToasts();
  await w2.htmx.ajax("POST", "/c/items/html-400", {
    target: "#main",
    swap: "innerHTML",
  });
  check(
    "htmx 2.0.4 + admin.js swaps 400 text/html refusal into DOM",
    !!d2.getElementById("html-400"),
    d2.getElementById("main").innerHTML
  );
  check(
    "400 text/html refusal does not raise a duplicate danger toast",
    dangerToasts().length === 0,
    stack.innerHTML
  );

  clearToasts();
  await w2.htmx.ajax("GET", "/c/items/html-500", {
    target: "#main",
    swap: "innerHTML",
  });
  check(
    "htmx 2.0.4 + admin.js swaps 500 text/html error page into DOM",
    !!d2.getElementById("html-500"),
    d2.getElementById("main").innerHTML
  );
  check(
    "500 text/html error page does not raise a duplicate danger toast",
    dangerToasts().length === 0,
    stack.innerHTML
  );

  clearToasts();
  await w2.htmx.ajax("GET", "/c/items/ok", {
    target: "#main",
    swap: "innerHTML",
  });
  check(
    "htmx 2.0.4 + admin.js still swaps 200 text/html into DOM",
    !!d2.getElementById("ok-swap"),
    d2.getElementById("main").innerHTML
  );
  check(
    "200 text/html does not raise a danger toast",
    dangerToasts().length === 0,
    stack.innerHTML
  );

  console.log(failures ? failures + " FAILED" : "ALL OK");
  process.exit(failures ? 1 : 0);
}

runHtmxIntegration();
