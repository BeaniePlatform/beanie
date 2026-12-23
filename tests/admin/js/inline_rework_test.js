// Comprehensive jsdom tests for the reworked static/inline.js state machine & UX (BT-188).
// usage: node inline_rework_test.js doc.html table.html list.html json.html inline.js
const fs = require("fs");
const { JSDOM, VirtualConsole } = require("jsdom");

const [docFile, tableFile, listFile, jsonFile, scriptFile] = process.argv.slice(2);
const script = fs.readFileSync(scriptFile, "utf8");

let failures = 0;
function check(name, ok, extra) {
  console.log((ok ? "ok   " : "FAIL ") + name + (ok ? "" : "  " + (extra || "")));
  if (!ok) failures += 1;
}

function fresh(file, responder, opts = {}) {
  const html = fs.readFileSync(file, "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
  const virtualConsole = new VirtualConsole();
  const navigations = [];
  virtualConsole.on("jsdomError", (e) => {
    if (/navigation/i.test(String(e.message))) navigations.push(e.message);
  });
  const dom = new JSDOM(html, {
    runScripts: "outside-only",
    url: opts.url || "http://127.0.0.1:8095/c/rework_orders?view=table&sort=n",
    virtualConsole,
  });
  const w = dom.window;
  const calls = [];
  w.fetch = (url, init) => {
    const body = JSON.parse(init.body);
    calls.push({ url, init, body });
    if (opts.customFetch) {
      return opts.customFetch(url, init, body, calls.length);
    }
    const status = opts.status || 200;
    return Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(responder(body, calls.length)),
    });
  };
  w.eval(script);
  return { w, d: w.document, calls, navigations };
}

function click(w, el) {
  el.dispatchEvent(new w.MouseEvent("click", { bubbles: true, cancelable: true }));
}
function dblclick(w, el) {
  el.dispatchEvent(new w.MouseEvent("dblclick", { bubbles: true, cancelable: true }));
}
function key(w, el, k, extra) {
  const e = new w.KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true, cancelable: true }, extra || {}));
  el.dispatchEvent(e);
  return e;
}
const tick = () => new Promise((r) => setTimeout(r, 25));

function stageText(w, field, value) {
  click(w, field.querySelector("[data-inline-pencil]"));
  const input = field.querySelector(".inline-input");
  input.value = value;
  key(w, input, "Enter");
}

(async () => {
  // ------------------------------------------------------------------
  // 1. ZERO hard page reload + rich result.values settle + body.view + .saved-flash + toast
  // ------------------------------------------------------------------
  {
    const t = fresh(
      listFile,
      (body) => ({
        results: body.documents.map((doc) => ({
          id: doc.id,
          status: "saved",
          flash: "saved_hooks",
          values: {
            status: {
              old: "REFUNDED",
              null: false,
              text: "REFUNDED (normalized)",
              kind: "string",
              full: "REFUNDED — full server tooltip",
              rev: "rev-2",
              html: '<span class="v cell-string" data-value>REFUNDED (normalized)</span>',
            },
            address: {
              old: '{\n  "city": "Oslo"\n}',
              null: false,
              text: '{"city": "Oslo"}',
              kind: "object",
              full: "",
              rev: "rev-2",
              html: '<span class="v cell-object" data-value>{"city": "Oslo"}</span>',
            },
          },
        })),
      }),
      { url: "http://127.0.0.1:8095/c/rework_orders?view=list&sort=n" }
    );
    const { w, d, calls, navigations } = t;
    const urlSetCalls = [];
    const realSet = w.URLSearchParams.prototype.set;
    w.URLSearchParams.prototype.set = function (k, v) {
      urlSetCalls.push([k, v]);
      return realSet.call(this, k, v);
    };

    const card = d.querySelector("article[data-doc]");
    const details = card.querySelector('details[data-field="address"]');
    check("1e-pre. list card has a <details> address field", !!details);
    if (details) {
      details.open = true;
      click(w, details.querySelector("[data-inline-pencil]"));
      const area = details.querySelector("textarea.inline-input");
      area.value = '{"city": "Oslo"}';
      key(w, area, "Enter", { ctrlKey: true });
    }
    const statusField = card.querySelector('[data-field="status"]');
    stageText(w, statusField, "refunded");
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();

    check("1a. zero hard page navigations on save", navigations.length === 0, JSON.stringify(navigations));
    check("1b. URLSearchParams.set('flash', ...) is never called", !urlSetCalls.some(([k]) => k === "flash"), JSON.stringify(urlSetCalls));
    check("1b2. POST body includes active view ('list')", calls.length === 1 && calls[0].body.view === "list", JSON.stringify(calls[0] && calls[0].body));
    const valEl = statusField.querySelector("[data-value]");
    check(
      "1c. field settles in place with server-normalized old, formatted text, kind class, and full title",
      statusField.getAttribute("data-old") === "REFUNDED" &&
        !statusField.classList.contains("is-changed") &&
        valEl.textContent.trim() === "REFUNDED (normalized)" &&
        valEl.classList.contains("cell-string") &&
        (valEl.getAttribute("title") === "REFUNDED — full server tooltip" ||
          statusField.getAttribute("title") === "REFUNDED — full server tooltip"),
      JSON.stringify({
        old: statusField.getAttribute("data-old"),
        text: valEl && valEl.textContent,
        cls: valEl && valEl.className,
        title: valEl && valEl.getAttribute("title"),
      })
    );
    check("1d. settled field flashes .saved-flash", statusField.classList.contains("saved-flash"));
    check("1e. open <details> field stays open after itself being saved & settled", !!details && details.open === true && details.getAttribute("data-old") === '{\n  "city": "Oslo"\n}');
    const toastStack = d.getElementById("toast-stack");
    const toast = toastStack && toastStack.querySelector(".toast, [role='status'], [data-toast]");
    check(
      "1f. dismissible toast inside #toast-stack reflects result.flash ('saved_hooks')",
      !!toast && toast.getAttribute("data-flash") === "saved_hooks" && /hook/i.test(toast.textContent),
      toast ? toast.outerHTML : "missing toast"
    );
    const dismissBtn = toast && toast.querySelector("button");
    check("1g. toast has a dismiss button", !!dismissBtn);
    if (dismissBtn) {
      click(w, dismissBtn);
      check("1h. clicking dismiss removes the toast", !toastStack.contains(toast));
    }
  }

  // ------------------------------------------------------------------
  // 2. old_null sent on every field payload + null-toggle dirty reset bug
  // ------------------------------------------------------------------
  {
    const t = fresh(docFile, (body) => ({
      results: body.documents.map((doc) => ({ id: doc.id, status: "saved", values: {} })),
    }));
    const { w, d, calls } = t;

    // 2a. non-null field sends old_null: false
    const status = d.querySelector('[data-field="status"]');
    stageText(w, status, "archived");
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();
    const sentNonNull = calls[0].body.documents[0].fields[0];
    check("2a. non-null field sends old_null === false", sentNonNull.old_null === false, JSON.stringify(sentNonNull));

    // 2b. null field edited to text marks field dirty
    const note = d.querySelector('[data-field="note"]');
    click(w, note.querySelector("[data-inline-pencil]"));
    let box = note.querySelector(".inline-null input[type=checkbox]");
    box.checked = false;
    box.dispatchEvent(new w.Event("change", { bubbles: true }));
    note.querySelector(".inline-input").value = "abc";
    key(w, note.querySelector(".inline-input"), "Enter");
    check("2b. null -> 'abc' marks field dirty", note.classList.contains("is-changed"));

    // 2c. toggling dirty null-origin field back to Set to null resets to clean!
    click(w, note.querySelector("[data-inline-pencil]"));
    box = note.querySelector(".inline-null input[type=checkbox]");
    box.checked = true;
    box.dispatchEvent(new w.Event("change", { bubbles: true }));
    key(w, box, "Enter");
    check("2c. toggling originally-null field back to null returns to clean", !note.classList.contains("is-changed") && !note.querySelector(".inline-changed") && d.getElementById("inline-bar").hidden === true);

    // 2d. now actually edit null -> 'hello' and save to verify old_null: true in payload
    calls.length = 0;
    click(w, note.querySelector("[data-inline-pencil]"));
    box = note.querySelector(".inline-null input[type=checkbox]");
    box.checked = false;
    box.dispatchEvent(new w.Event("change", { bubbles: true }));
    note.querySelector(".inline-input").value = "hello";
    key(w, note.querySelector(".inline-input"), "Enter");
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();
    const sentFromNull = calls[0].body.documents[0].fields[0];
    check("2d. null field sends old_null === true and null === false", sentFromNull.old_null === true && sentFromNull.null === false && sentFromNull.new === "hello", JSON.stringify(sentFromNull));
  }

  // ------------------------------------------------------------------
  // 3. Dirty re-editing (dblclick .inline-changed or pencil never shows both)
  // ------------------------------------------------------------------
  {
    const t = fresh(docFile, () => ({ results: [] }));
    const { w, d } = t;
    const status = d.querySelector('[data-field="status"]');
    stageText(w, status, "staged-1");
    check("3a. dirty field has .inline-changed", !!status.querySelector(".inline-changed"));

    // Double-click .inline-changed
    dblclick(w, status.querySelector(".inline-changed"));
    const editor = status.querySelector(".inline-editor");
    const changedDuringEdit = status.querySelector(".inline-changed");
    check("3b. dblclick on .inline-changed opens .inline-editor", !!editor);
    check("3c. .inline-changed is removed or hidden while re-editing (never side-by-side)", !changedDuringEdit || changedDuringEdit.hidden === true);
    check("3d. re-edit input is pre-filled with staged value", editor && editor.querySelector(".inline-input").value === "staged-1", editor && editor.querySelector(".inline-input").value);

    // Escape restores dirty .inline-changed cleanly
    if (editor) {
      key(w, editor.querySelector(".inline-input"), "Escape");
      check("3e. Esc during dirty re-edit restores .inline-changed", !status.querySelector(".inline-editor") && !!status.querySelector(".inline-changed") && !status.querySelector(".inline-changed").hidden && status.classList.contains("is-changed"));
    } else {
      check("3e. Esc during dirty re-edit restores .inline-changed", false, "editor never opened");
    }

    // Pencil on dirty field also replaces .inline-changed with .inline-editor
    click(w, status.querySelector("[data-inline-pencil]"));
    const editor2 = status.querySelector(".inline-editor");
    const changedDuringEdit2 = status.querySelector(".inline-changed");
    check("3f. pencil on dirty field opens .inline-editor without side-by-side .inline-changed", !!editor2 && (!changedDuringEdit2 || changedDuringEdit2.hidden === true) && editor2.querySelector(".inline-input").value === "staged-1");
  }

  // ------------------------------------------------------------------
  // 4. In-flight lock + spinner + "Saving…" + blocking mutations + 4xx/5xx recovery
  // ------------------------------------------------------------------
  {
    let rejectFetch;
    const t = fresh(tableFile, null, {
      customFetch: () => new Promise((_, rej) => { rejectFetch = rej; }),
    });
    const { w, d, calls } = t;
    const row = d.querySelector("tr[data-doc]");
    const cell = row.querySelector('td[data-field="status"]');
    stageText(w, cell, "pending-save");

    const saveAllBtn = d.querySelector("[data-inline-save-all]");
    const rowSaveBtn = row.querySelector("[data-inline-save]");
    click(w, saveAllBtn);

    check("4a. fetch called once on Save", calls.length === 1);
    check("4b. Save All disabled with Saving… and spinner/aria-busy while in flight", saveAllBtn.disabled === true && /Saving/.test(saveAllBtn.textContent) && (saveAllBtn.getAttribute("aria-busy") === "true" || !!saveAllBtn.querySelector(".inline-spinner")), saveAllBtn.outerHTML);
    check("4c. Row Save disabled while in flight", rowSaveBtn.disabled === true);

    // Attempt duplicate clicks, Ctrl+S, undo, cancel, and pencil while in flight
    click(w, saveAllBtn);
    click(w, rowSaveBtn);
    key(w, d.body, "s", { ctrlKey: true });
    const undoBtn = cell.querySelector("[data-inline-undo]");
    if (undoBtn) click(w, undoBtn);
    click(w, row.querySelector("[data-inline-cancel]"));
    click(w, cell.querySelector("[data-inline-pencil]"));
    check("4d. duplicate clicks and Ctrl+S ignored while in flight", calls.length === 1, String(calls.length));
    check("4d2. undo, cancel, and pencil blocked on saving document", cell.classList.contains("is-changed") && !cell.querySelector(".inline-editor"));

    // Reject with network error -> buttons re-enable, staged edits preserved
    rejectFetch(new Error("network down"));
    await tick();
    check("4e. buttons re-enable after network error", saveAllBtn.disabled === false && rowSaveBtn.disabled === false && saveAllBtn.getAttribute("aria-busy") !== "true");
    check("4f. Save All label restored after error", /Save/.test(saveAllBtn.textContent) && !/Saving/.test(saveAllBtn.textContent), saveAllBtn.textContent);
    check("4g. staged edit preserved after network error", cell.classList.contains("is-changed"));
    check("4h. error message shown in inline-say", /network down/.test(d.querySelector("[data-inline-say]").textContent));
  }

  {
    // HTTP 403 / 500 response also unlocks saving state cleanly
    const t = fresh(tableFile, () => ({ error: "forbidden by mode" }), { status: 403 });
    const { w, d } = t;
    const row = d.querySelector("tr[data-doc]");
    const cell = row.querySelector('td[data-field="status"]');
    stageText(w, cell, "denied");
    const saveAllBtn = d.querySelector("[data-inline-save-all]");
    click(w, saveAllBtn);
    await tick();
    check("4i. HTTP 4xx re-enables Save All, preserves edits, and shows server error", saveAllBtn.disabled === false && cell.classList.contains("is-changed") && /forbidden by mode/.test(d.querySelector("[data-inline-say]").textContent));
  }

  // ------------------------------------------------------------------
  // 5. Multi-field conflict resolution (do NOT auto-submit while sibling conflicts remain)
  //    + mixed Overwrite / Discard + null: true server conflict
  // ------------------------------------------------------------------
  {
    let step = 0;
    const t = fresh(docFile, (body) => {
      step += 1;
      if (step === 1) {
        return {
          results: body.documents.map((doc) => ({
            id: doc.id,
            status: "conflict",
            conflicts: [
              { name: "status", current: "server_status", null: false },
              { name: "total", current: "99.0", null: false },
            ],
          })),
        };
      }
      return {
        results: body.documents.map((doc) => ({
          id: doc.id,
          status: "saved",
          values: {
            status: { old: "mine_status", null: false, text: "mine_status", kind: "string", full: "" },
            total: { old: "55.0", null: false, text: "55.0", kind: "number", full: "" },
          },
        })),
      };
    });
    const { w, d, calls } = t;
    const status = d.querySelector('[data-field="status"]');
    const total = d.querySelector('[data-field="total"]');
    stageText(w, status, "mine_status");
    stageText(w, total, "55.0");
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();

    check("5a. both conflict cards rendered", !!status.querySelector(".inline-conflict") && !!total.querySelector(".inline-conflict"));
    // Ctrl+S while conflicts exist must NOT submit
    key(w, d.body, "s", { ctrlKey: true });
    await tick();
    check("5a2. Ctrl+S does not submit while conflicts remain", calls.length === 1, String(calls.length));

    // Resolve FIRST conflict with Overwrite mine -> MUST NOT auto-submit because total still conflicts!
    click(w, status.querySelector("[data-inline-mine]"));
    await tick();
    check("5b. first Overwrite removes its conflict card and updates baseline", !status.querySelector(".inline-conflict") && !status.classList.contains("has-conflict") && status.getAttribute("data-old") === "server_status");
    check("5c. does NOT auto-submit while sibling conflict remains", calls.length === 1, String(calls.length));

    // Resolve SECOND (last) conflict with Overwrite mine -> NOW submits with force=true and updated baselines
    const totalMine = total.querySelector("[data-inline-mine]");
    if (totalMine) {
      click(w, totalMine);
      await tick();
      check("5d. submits once all sibling conflicts on doc are resolved", calls.length === 2, String(calls.length));
      if (calls.length === 2) {
        const byName = Object.fromEntries(calls[1].body.documents[0].fields.map((f) => [f.name, f]));
        check("5e. both fields sent with force=true and updated server baselines", byName.status.force === true && byName.status.old === "server_status" && byName.total.force === true && byName.total.old === "99.0", JSON.stringify(byName));
      }
    } else {
      check("5d. submits once all sibling conflicts on doc are resolved", false, "second conflict card vanished early due to premature auto-submit");
      check("5e. both fields sent with force=true and updated server baselines", false, "skipped because premature auto-submit cleared second conflict");
    }
  }

  {
    // Mixed Overwrite + Use server (Discard) with server null: true
    let step = 0;
    const t = fresh(docFile, (body) => {
      step += 1;
      if (step === 1) {
        return {
          results: body.documents.map((doc) => ({
            id: doc.id,
            status: "conflict",
            conflicts: [
              { name: "status", current: "server_v", null: false },
              { name: "note", current: "", null: true },
            ],
          })),
        };
      }
      return { results: body.documents.map((doc) => ({ id: doc.id, status: "saved", values: {} })) };
    });
    const { w, d, calls } = t;
    const status = d.querySelector('[data-field="status"]');
    const note = d.querySelector('[data-field="note"]');
    stageText(w, status, "my_status");
    click(w, note.querySelector("[data-inline-pencil]"));
    const box = note.querySelector(".inline-null input[type=checkbox]");
    box.checked = false;
    box.dispatchEvent(new w.Event("change", { bubbles: true }));
    note.querySelector(".inline-input").value = "my_note";
    key(w, note.querySelector(".inline-input"), "Enter");
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();

    const noteCard = note.querySelector(".inline-conflict");
    check("5f. null server conflict card displays 'null'", !!noteCard && /\bnull\b/.test(noteCard.textContent), noteCard && noteCard.textContent);
    click(w, status.querySelector("[data-inline-mine]"));
    await tick();
    check("5g. Overwrite on first field does not auto-submit while null sibling conflicts", calls.length === 1, String(calls.length));
    const theirsBtn = note.querySelector("[data-inline-theirs]");
    if (theirsBtn) {
      click(w, theirsBtn);
      await tick();
      check("5h. Use server on null conflict settles field to data-null without premature submit", note.hasAttribute("data-null") && !note.classList.contains("is-changed") && calls.length === 1);
      click(w, d.querySelector("[data-inline-save-all]"));
      await tick();
      check("5i. subsequent Save sends only the remaining forced field", calls.length === 2 && calls[1].body.documents[0].fields.length === 1 && calls[1].body.documents[0].fields[0].force === true);
    } else {
      check("5h. Use server on null conflict settles field to data-null without premature submit", false, "theirs button missing");
      check("5i. subsequent Save sends only the remaining forced field", false, "skipped");
    }
  }

  // ------------------------------------------------------------------
  // 6. Structured field_errors pinning (nested paths + model-level + hints + clear on re-save)
  // ------------------------------------------------------------------
  {
    let step = 0;
    const t = fresh(docFile, (body) => {
      step += 1;
      if (step === 1) {
        return {
          results: body.documents.map((doc) => ({
            id: doc.id,
            status: "error",
            errors: ["fallback text only"],
            field_errors: [
              {
                field: "address",
                path: "address.city",
                message: "String should have at least 2 characters",
                hint: "Enter a valid value for address.city.",
              },
              {
                field: "",
                path: "",
                message: "title cannot be forbidden",
                hint: "Check the document values against the model rules.",
              },
            ],
          })),
        };
      }
      return {
        results: body.documents.map((doc) => ({
          id: doc.id,
          status: "saved",
          values: {
            address: { old: '{"city": "Rome"}', null: false, text: '{"city": "Rome"}', kind: "object", full: "" },
          },
        })),
      };
    });
    const { w, d } = t;
    const address = d.querySelector('[data-field="address"]');
    click(w, address.querySelector("[data-inline-pencil]"));
    const area = address.querySelector("textarea.inline-input");
    area.value = '{"city": "A"}';
    key(w, area, "Enter", { ctrlKey: true });
    click(w, d.querySelector("[data-inline-save-all]"));
    await tick();

    const addrErr = address.querySelector(".inline-problem");
    check("6a. nested path error pinned under top-level [data-field='address'] with hint", !!addrErr && /address\.city/.test(addrErr.textContent) && /at least 2 characters/.test(addrErr.textContent) && /Enter a valid value for address\.city\./.test(addrErr.textContent), addrErr ? addrErr.textContent : "no error on address");
    const docErrs = [...d.querySelectorAll("[data-doc] > .inline-problem, #inline-bar [data-inline-say]")];
    check(
      "6b. model-level field_error (field === '') shows message AND hint on document/bar, not inside address",
      docErrs.some((el) => /title cannot be forbidden/.test(el.textContent) && /Check the document values against the model rules\./.test(el.textContent)) &&
        !/title cannot be forbidden/.test(addrErr ? addrErr.textContent : ""),
      docErrs.map((e) => e.textContent).join(" | ")
    );

    // Fix error field and re-save -> clears .inline-problem and settles cleanly
    click(w, address.querySelector("[data-inline-pencil]"));
    const area2 = address.querySelector("textarea.inline-input");
    if (area2) {
      area2.value = '{"city": "Rome"}';
      key(w, area2, "Enter", { ctrlKey: true });
      click(w, d.querySelector("[data-inline-save-all]"));
      await tick();
      check("6b2. fixing and re-saving an error field clears .inline-problem", !address.querySelector(".inline-problem") && !address.classList.contains("is-changed"));
    } else {
      check("6b2. fixing and re-saving an error field clears .inline-problem", false, "could not re-open error field");
    }
  }

  {
    // Table view model-level error must NEVER mangle td.open-col and MUST show hint
    const t = fresh(tableFile, (body) => ({
      results: body.documents.map((doc) => ({
        id: doc.id,
        status: "error",
        errors: ["fallback"],
        field_errors: [
          { field: "", path: "", message: "hook refused this parcel", hint: "Check the hook." },
        ],
      })),
    }));
    const { w, d } = t;
    const row = d.querySelector("tr[data-doc]");
    stageText(w, row.querySelector('td[data-field="status"]'), "blocked");
    click(w, row.querySelector("[data-inline-save]"));
    await tick();

    const openCol = row.querySelector("td.open-col");
    check("6c. table model-level error does NOT mangle td.open-col", !openCol.querySelector(".inline-problem"));
    const under = row.nextElementSibling;
    const barSay = d.querySelector("[data-inline-say]");
    const shownUnder = under && under.classList.contains("inline-conflict-row") && /hook refused this parcel/.test(under.textContent) && /Check the hook\./.test(under.textContent);
    const shownBar = barSay && /hook refused this parcel/.test(barSay.textContent) && /Check the hook\./.test(barSay.textContent);
    check("6d. table model-level error is shown cleanly with hint in conflict row or bar", !!(shownUnder || shownBar));
  }

  // ------------------------------------------------------------------
  // 7. Keyboard ergonomics: Tab / Shift+Tab (boundaries + doc view), Ctrl+S / Cmd+S, <dialog>, [data-unset]
  // ------------------------------------------------------------------
  {
    const t = fresh(tableFile, (body) => ({
      results: body.documents.map((doc) => ({ id: doc.id, status: "saved", values: {} })),
    }));
    const { w, d, calls } = t;
    const row = d.querySelector("tr[data-doc]");
    const editables = [...row.querySelectorAll("td[data-field][data-editable]")];
    check("7a. table row has >= 2 editable cells for Tab test", editables.length >= 2, String(editables.length));
    const first = editables[0];
    const second = editables[1];
    const last = editables[editables.length - 1];

    // Ctrl+S when clean is a no-op
    key(w, d.body, "s", { ctrlKey: true });
    await tick();
    check("7a2. Ctrl+S when clean does not call fetch", calls.length === 0, String(calls.length));

    // Shift+Tab at first cell boundary commits cleanly without crashing
    click(w, first.querySelector("[data-inline-pencil]"));
    const boundaryInput1 = first.querySelector(".inline-input");
    const boundaryEv1 = key(w, boundaryInput1, "Tab", { shiftKey: true });
    check("7a3. Shift+Tab on first cell commits/closes cleanly at boundary", boundaryEv1.defaultPrevented === true && !first.classList.contains("is-editing"));

    // Tab from first to second, Shift+Tab back to first
    click(w, first.querySelector("[data-inline-pencil]"));
    const input1 = first.querySelector(".inline-input");
    input1.value = "tab-val";
    const tabEv = key(w, input1, "Tab");
    check("7b. Tab prevents default, commits first cell, and opens second cell", tabEv.defaultPrevented === true && first.classList.contains("is-changed") && second.classList.contains("is-editing"));

    const input2 = second.querySelector(".inline-input");
    if (input2) {
      const shiftTabEv = key(w, input2, "Tab", { shiftKey: true });
      check("7c. Shift+Tab commits second cell and re-opens first cell", shiftTabEv.defaultPrevented === true && first.classList.contains("is-editing"));
      const firstInput = first.querySelector(".inline-input");
      if (firstInput) key(w, firstInput, "Escape");
    } else {
      check("7c. Shift+Tab commits second cell and re-opens first cell", false, "second cell did not open on Tab");
      const firstInput = first.querySelector(".inline-input");
      if (firstInput) key(w, firstInput, "Enter");
    }

    // Tab at last cell boundary (use a scalar last cell if dialog opens on last)
    const lastScalar = [...editables].reverse().find((c) => c.getAttribute("data-widget") === "text");
    if (lastScalar && lastScalar === last) {
      click(w, last.querySelector("[data-inline-pencil]"));
      const lastInput = last.querySelector(".inline-input");
      if (lastInput) {
        const boundaryEv2 = key(w, lastInput, "Tab");
        check("7c2. Tab on last cell commits/closes cleanly at boundary", boundaryEv2.defaultPrevented === true && !last.classList.contains("is-editing"));
      }
    }

    // Ctrl+S triggers save when dirty and 0 conflicts (and sends view='table')
    const ctrlS = key(w, d.body, "s", { ctrlKey: true });
    await tick();
    check("7d. Ctrl+S triggers save when dirty with 0 conflicts and sends view='table'", ctrlS.defaultPrevented === true && calls.length === 1 && calls[0].body.view === "table", JSON.stringify(calls[0] && calls[0].body));

    // Cmd+S (metaKey) also triggers save
    stageText(w, first, "cmd-val");
    const cmdS = key(w, d.body, "s", { metaKey: true });
    await tick();
    check("7d2. Cmd+S (metaKey) triggers save when dirty", cmdS.defaultPrevented === true && calls.length === 2, String(calls.length));
  }

  {
    // Tab / Shift+Tab on single-document view
    const t = fresh(docFile, () => ({ results: [] }));
    const { w, d } = t;
    const fields = [...d.querySelectorAll("[data-doc] [data-field][data-editable]")];
    const f0 = fields[0];
    const f1 = fields[1];
    click(w, f0.querySelector("[data-inline-pencil]"));
    const inp0 = f0.querySelector(".inline-input");
    const ev = key(w, inp0, "Tab");
    check("7d3. Tab navigates between editable fields on document view", ev.defaultPrevented === true && !f0.classList.contains("is-editing") && f1.classList.contains("is-editing"));
  }

  {
    // Narrow table cell with widget="json" or "textarea" opens native <dialog>
    const t = fresh(tableFile, (body) => ({
      results: body.documents.map((doc) => ({ id: doc.id, status: "saved", values: {} })),
    }));
    const { w, d, calls } = t;
    const row = d.querySelector("tr[data-doc]");
    const dialogCell = row.querySelector('td[data-widget="json"][data-editable], td[data-widget="textarea"][data-editable]');
    check("7e. table has a json or textarea editable cell", !!dialogCell);
    if (dialogCell) {
      click(w, dialogCell.querySelector("[data-inline-pencil]"));
      const dialog = d.querySelector("dialog.inline-dialog");
      check("7f. clicking pencil on json/textarea table cell opens <dialog.inline-dialog>", !!dialog && dialog.open === true);
      check("7g. cell does NOT render cramped inline textarea inside <td>", !dialogCell.querySelector("textarea.inline-input"));
      if (dialog) {
        const area = dialog.querySelector("textarea");
        check("7h. dialog has a textarea pre-filled with cell value", !!area && area.value === dialogCell.getAttribute("data-old"));
        // Cancel on clean cell does not stage changes
        const cancelBtn = dialog.querySelector("[data-dialog-cancel]");
        if (area && cancelBtn) {
          area.value = "should not stick";
          click(w, cancelBtn);
          check("7h2. Cancel inside dialog closes without staging changes", dialog.open === false && !dialogCell.classList.contains("is-changed"));
        } else {
          check("7h2. Cancel inside dialog closes without staging changes", false, "dialog textarea or cancel button missing");
        }

        // Re-open, edit, and Apply
        click(w, dialogCell.querySelector("[data-inline-pencil]"));
        const areaApply = dialog.querySelector("textarea");
        const applyBtn = dialog.querySelector("[data-dialog-apply]");
        check("7i. dialog has Apply button", !!applyBtn);
        if (areaApply && applyBtn) {
          areaApply.value = "updated via dialog\nline 2";
          click(w, applyBtn);
          const inlineNew = dialogCell.querySelector(".inline-new");
          check(
            "7j. Apply closes dialog and stages exact value on cell",
            dialog.open === false && dialogCell.classList.contains("is-changed") && !!inlineNew && /updated via dialog/.test(inlineNew.textContent),
            inlineNew ? inlineNew.textContent : "no .inline-new"
          );

          // Re-opening dialog on dirty cell pre-fills the staged value (not data-old), and Esc cancels without losing it
          click(w, dialogCell.querySelector("[data-inline-pencil]"));
          const areaReopen = dialog.querySelector("textarea");
          check("7j2. re-opening dialog on dirty cell pre-fills staged value", !!areaReopen && areaReopen.value === "updated via dialog\nline 2", areaReopen && areaReopen.value);
          if (areaReopen) {
            areaReopen.value = "aborted edit";
            key(w, areaReopen, "Escape");
            check("7j3. Escape inside dialog closes without overwriting staged value", dialog.open === false && dialogCell.classList.contains("is-changed"));
          }

          // Save verifies exact multiline staged value reaches POST payload
          click(w, row.querySelector("[data-inline-save]"));
          await tick();
          check(
            "7j4. Save sends exact dialog multiline value in POST payload",
            calls.length === 1 && calls[0].body.documents[0].fields[0].new === "updated via dialog\nline 2",
            JSON.stringify(calls[0] && calls[0].body)
          );
        }
      }
    }
  }

  {
    // Optional unset field ([data-unset="true"]) in JSON view: undo preserves data-unset, save removes it + sends view='json'
    const t = fresh(
      jsonFile,
      (body) => ({
        results: body.documents.map((doc) => ({
          id: doc.id,
          status: "saved",
          values: {
            optional_tag: {
              old: "vip",
              null: false,
              text: '"vip"',
              kind: "string",
              full: "",
              html: '<span class="v cell-string" data-value>"vip"</span>',
            },
          },
        })),
      }),
      { url: "http://127.0.0.1:8095/c/rework_orders?view=json" }
    );
    const { w, d, calls } = t;
    const unsetField = d.querySelector('[data-field="optional_tag"][data-unset="true"]');
    check("7k. JSON view renders optional omitted field with data-unset='true'", !!unsetField);
    if (unsetField) {
      click(w, unsetField.querySelector("[data-inline-pencil]"));
      let box = unsetField.querySelector(".inline-null input[type=checkbox]");
      if (box && box.checked) {
        box.checked = false;
        box.dispatchEvent(new w.Event("change", { bubbles: true }));
      }
      let input = unsetField.querySelector(".inline-input");
      input.value = "temp";
      key(w, input, "Enter");
      check("7l. editing unset optional field marks it dirty", unsetField.classList.contains("is-changed"));

      // Undo preserves data-unset="true"
      click(w, unsetField.querySelector("[data-inline-undo]"));
      check("7l2. Undo on unset optional field preserves data-unset='true'", !unsetField.classList.contains("is-changed") && unsetField.getAttribute("data-unset") === "true");

      // Re-edit and save removes data-unset and sends view='json'
      click(w, unsetField.querySelector("[data-inline-pencil]"));
      box = unsetField.querySelector(".inline-null input[type=checkbox]");
      if (box && box.checked) {
        box.checked = false;
        box.dispatchEvent(new w.Event("change", { bubbles: true }));
      }
      input = unsetField.querySelector(".inline-input");
      input.value = "vip";
      key(w, input, "Enter");
      click(w, d.querySelector("[data-inline-save-all]"));
      await tick();
      check(
        "7m. saving unset optional field removes data-unset, sends view='json', and settles formatted value",
        calls.length === 1 &&
          calls[0].body.view === "json" &&
          !unsetField.hasAttribute("data-unset") &&
          !unsetField.classList.contains("is-changed") &&
          unsetField.getAttribute("data-old") === "vip" &&
          unsetField.querySelector("[data-value]").textContent.trim() === '"vip"',
        JSON.stringify({
          view: calls[0] && calls[0].body.view,
          unset: unsetField.getAttribute("data-unset"),
          old: unsetField.getAttribute("data-old"),
          text: unsetField.querySelector("[data-value]").textContent,
        })
      );
    }
  }

  console.log(failures === 0 ? "ALL OK" : failures + " FAILED");
  process.exit(failures === 0 ? 0 : 1);
})();
