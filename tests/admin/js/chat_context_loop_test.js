// Drives static/admin.js in jsdom against a real rendered collection page and
// real rendered /assistant/panel HTML to verify that htmx:afterSettle on
// #chat-context (or a child inside it) never re-triggers chat-refresh.
// usage: node chat_context_loop_test.js page.html panel.html admin.js
const fs = require("fs");
const { JSDOM } = require("jsdom");

const [pageFile, panelFile, scriptFile] = process.argv.slice(2);
const strip = (file) =>
  fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const pageHtml = strip(pageFile);
const panelHtml = strip(panelFile);
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

const dom = new JSDOM(pageHtml, {
  runScripts: "outside-only",
  url: "http://127.0.0.1:8095/c/orders",
});
const w = dom.window;
const d = w.document;

const triggers = [];
w.htmx = {
  trigger(target, name) {
    triggers.push({
      id: target && target.id ? target.id : target === d.body ? "body" : "",
      name,
    });
  },
};

w.eval(script);

const panel = d.getElementById("chat");
const body = d.getElementById("chat-body");
check("page has #chat and #chat-body", Boolean(panel && body));

// Open the assistant panel and populate #chat-body with the real /assistant/panel HTML.
panel.removeAttribute("hidden");
body.innerHTML = panelHtml;

const contextEl = d.getElementById("chat-context");
check("panel HTML has #chat-context", Boolean(contextEl));
check(
  "#chat-context listens for chat-refresh from:body",
  Boolean(
    contextEl &&
      (contextEl.getAttribute("hx-trigger") || "").includes("chat-refresh from:body")
  )
);

const child = d.createElement("span");
child.textContent = "Orders collection";
contextEl.appendChild(child);

triggers.length = 0;
contextEl.dispatchEvent(
  new w.CustomEvent("htmx:afterSettle", {
    bubbles: true,
    detail: { target: contextEl },
  })
);
child.dispatchEvent(
  new w.CustomEvent("htmx:afterSettle", {
    bubbles: true,
    detail: { target: child },
  })
);
check(
  "afterSettle on #chat-context or its child does not trigger chat-refresh",
  triggers.filter((t) => t.name === "chat-refresh").length === 0,
  JSON.stringify(triggers)
);

// Settling main content while the chat panel is open MUST still trigger chat-refresh.
const main = d.querySelector("main") || d.body;
triggers.length = 0;
main.dispatchEvent(
  new w.CustomEvent("htmx:afterSettle", {
    bubbles: true,
    detail: { target: main },
  })
);
const refreshCalls = triggers.filter((t) => t.name === "chat-refresh");
check(
  "afterSettle on main triggers chat-refresh once on body",
  refreshCalls.length === 1 && refreshCalls[0].id === "body",
  JSON.stringify(triggers)
);

console.log(failures ? failures + " FAILED" : "ALL OK");
process.exit(failures ? 1 : 0);
