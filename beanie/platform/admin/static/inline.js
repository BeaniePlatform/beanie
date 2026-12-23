// Editing in place: explicit per-field state machine across document, list,
// table, and JSON views with zero hard page reloads.
// States per field: clean -> editing -> dirty -> saving -> clean | error | conflict.
// Everything listens on document because htmx swaps pages.
(function () {
  "use strict";

  var pending = {};
  var savingDocs = {};
  var dialogField = null;
  var MAX_SHOWN = 60;
  var EDITING = ".inline-input, .inline-null input";
  var FLASH_TEXT = {
    saved_object:
      "Saved by object: the hooks of the model were skipped (run_hooks is off). The change is in the edit log.",
    saved_hooks:
      "Saved by object: the hooks of the model ran. The change is in the edit log."
  };

  function meta() {
    var tag = document.querySelector('meta[name="csrf-token"]');
    return tag ? tag.content : "";
  }

  function root() {
    return document.querySelector("[data-inline]");
  }

  function docOf(el) {
    return el ? el.closest("[data-doc]") : null;
  }

  function fieldsOf(doc) {
    return doc.querySelectorAll("[data-field]");
  }

  function docs() {
    return document.querySelectorAll("[data-doc]");
  }

  function compact(text) {
    var one = String(text).replace(/\s+/g, " ").trim();
    return one.length > MAX_SHOWN ? one.slice(0, MAX_SHOWN) + "…" : one;
  }

  function count(id) {
    return Object.keys(pending[id] || {}).length;
  }

  function total() {
    var n = 0;
    Object.keys(pending).forEach(function (id) {
      n += count(id);
    });
    return n;
  }

  function changedDocs() {
    return Object.keys(pending).filter(function (id) {
      return count(id) > 0;
    });
  }

  function isSavingDoc(id) {
    return Boolean(savingDocs[id]);
  }

  function isAnySaving() {
    return Object.keys(savingDocs).length > 0;
  }

  function isSavingField(field) {
    var doc = docOf(field);
    return doc ? isSavingDoc(doc.getAttribute("data-id")) : false;
  }

  function findDoc(id) {
    var found = null;
    docs().forEach(function (doc) {
      if (doc.getAttribute("data-id") === id) {
        found = doc;
      }
    });
    return found;
  }

  function findField(id, name) {
    var doc = findDoc(id);
    var found = null;
    if (doc) {
      fieldsOf(doc).forEach(function (el) {
        if (el.getAttribute("data-field") === name) {
          found = el;
        }
      });
    }
    return found;
  }

  function currentView() {
    var params = new URLSearchParams(window.location.search);
    var fromUrl = params.get("view");
    if (fromUrl) {
      return fromUrl;
    }
    if (document.querySelector("table.table tr[data-doc]")) {
      return "table";
    }
    if (document.querySelector(".j-line, .j-nest")) {
      return "json";
    }
    if (document.querySelector("article[data-doc]")) {
      return "list";
    }
    return "";
  }

  function make(tag, className, text) {
    var el = document.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (text !== undefined) {
      el.textContent = text;
    }
    return el;
  }

  function icon(name) {
    var paths = {
      check: '<path d="M20 6 9 17l-5-5"/>',
      x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
      undo: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>'
    };
    var span = make("span", "inline-icon");
    span.setAttribute("aria-hidden", "true");
    span.innerHTML =
      '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" ' +
      'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
      'stroke-linejoin="round">' +
      paths[name] +
      "</svg>";
    return span;
  }

  // ------------------------------------------------------------- toasts

  function showToast(flashCode) {
    var stack = document.getElementById("toast-stack");
    if (!stack) {
      stack = make("div", "toast-stack");
      stack.id = "toast-stack";
      document.body.appendChild(stack);
    }
    var code = flashCode || "saved_object";
    var message = FLASH_TEXT[code] || code;
    var toast = make("div", "toast notice notice-ok");
    toast.setAttribute("role", "status");
    toast.setAttribute("data-toast", "");
    toast.setAttribute("data-flash", code);
    toast.appendChild(make("span", "toast-text", message));
    var dismiss = make("button", "toast-close", "×");
    dismiss.type = "button";
    dismiss.setAttribute("data-toast-dismiss", "");
    dismiss.setAttribute("aria-label", "Dismiss notice");
    dismiss.addEventListener("click", function () {
      toast.remove();
    });
    toast.appendChild(dismiss);
    stack.appendChild(toast);
  }

  // ------------------------------------------------------------- dialog editor

  function ensureDialog() {
    var existing = document.querySelector("dialog.inline-dialog");
    if (existing) {
      return existing;
    }
    var dialog = make("dialog", "inline-dialog");
    var heading = make("h3", "inline-dialog-title");
    heading.setAttribute("data-dialog-title", "");
    dialog.appendChild(heading);

    var area = make("textarea", "inline-input inline-area inline-dialog-area");
    area.rows = 10;
    area.spellcheck = false;
    dialog.appendChild(area);

    var nullWrap = make("label", "inline-null");
    nullWrap.setAttribute("data-dialog-null", "");
    nullWrap.hidden = true;
    var box = make("input");
    box.type = "checkbox";
    box.addEventListener("change", function () {
      area.disabled = box.checked;
    });
    nullWrap.appendChild(box);
    nullWrap.appendChild(document.createTextNode(" Set to null"));
    dialog.appendChild(nullWrap);

    var actions = make("div", "inline-dialog-actions");
    var cancelBtn = make("button", "btn btn-secondary", "Cancel");
    cancelBtn.type = "button";
    cancelBtn.setAttribute("data-dialog-cancel", "");
    var applyBtn = make("button", "btn btn-primary", "Apply");
    applyBtn.type = "button";
    applyBtn.setAttribute("data-dialog-apply", "");
    actions.appendChild(cancelBtn);
    actions.appendChild(applyBtn);
    dialog.appendChild(actions);

    cancelBtn.addEventListener("click", function () {
      closeDialog();
    });
    applyBtn.addEventListener("click", function () {
      applyDialog();
    });
    area.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeDialog();
      } else if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        applyDialog();
      }
    });
    dialog.addEventListener("cancel", function (event) {
      event.preventDefault();
      closeDialog();
    });
    document.body.appendChild(dialog);
    return dialog;
  }

  function closeDialog() {
    var dialog = document.querySelector("dialog.inline-dialog");
    if (dialog) {
      if (typeof dialog.close === "function" && dialog.open) {
        try {
          dialog.close();
        } catch (_err) {
          dialog.open = false;
        }
      } else {
        dialog.open = false;
      }
    }
    if (dialogField) {
      dialogField.classList.remove("is-editing");
      dialogField = null;
    }
  }

  function applyDialog() {
    var field = dialogField;
    var dialog = document.querySelector("dialog.inline-dialog");
    if (!field || !dialog) {
      closeDialog();
      return;
    }
    var area = dialog.querySelector("textarea");
    var nullWrap = dialog.querySelector("[data-dialog-null]");
    var box = nullWrap && !nullWrap.hidden ? nullWrap.querySelector("input") : null;
    var nowNull = box ? box.checked : false;
    var now = nowNull ? currentText(field) : area.value.replace(/\r\n/g, "\n");
    closeDialog();
    setValue(field, now, nowNull);
  }

  function openDialogEditor(field) {
    var dialog = ensureDialog();
    dialogField = field;
    field.classList.add("is-editing");
    var name = field.getAttribute("data-field");
    dialog.querySelector("[data-dialog-title]").textContent = "Edit " + name;
    var area = dialog.querySelector("textarea");
    area.value = currentText(field);
    area.setAttribute("aria-label", "Edit " + name);
    var nullWrap = dialog.querySelector("[data-dialog-null]");
    var box = nullWrap.querySelector("input");
    if (field.hasAttribute("data-nullable")) {
      nullWrap.hidden = false;
      box.checked = currentNull(field);
      area.disabled = box.checked;
    } else {
      nullWrap.hidden = true;
      box.checked = false;
      area.disabled = false;
    }
    if (typeof dialog.showModal === "function") {
      try {
        dialog.showModal();
      } catch (_err) {
        dialog.open = true;
      }
    } else {
      dialog.open = true;
    }
    (area.disabled ? box : area).focus();
  }

  // ------------------------------------------------------------- one field

  function ownChild(field, selector) {
    var all = field.querySelectorAll(selector);
    for (var i = 0; i < all.length; i++) {
      if (all[i].closest("[data-field]") === field) {
        return all[i];
      }
    }
    return null;
  }

  function valueEl(field) {
    return ownChild(field, "[data-value]");
  }

  function isPathOverlap(a, b) {
    return a !== b && (b.indexOf(a + ".") === 0 || a.indexOf(b + ".") === 0);
  }

  function conflictingPending(doc, name) {
    var id = doc.getAttribute("data-id");
    var staged = pending[id] || {};
    var names = Object.keys(staged);
    for (var i = 0; i < names.length; i++) {
      if (isPathOverlap(name, names[i])) {
        return names[i];
      }
    }
    var editing = doc.querySelectorAll("[data-field].is-editing");
    for (var j = 0; j < editing.length; j++) {
      var other = editing[j].getAttribute("data-field");
      if (other && isPathOverlap(name, other)) {
        return other;
      }
    }
    return null;
  }

  function pendingEntry(field) {
    var doc = docOf(field);
    if (!doc) {
      return null;
    }
    return (pending[doc.getAttribute("data-id")] || {})[
      field.getAttribute("data-field")
    ] || null;
  }

  function currentText(field) {
    var entry = pendingEntry(field);
    return entry ? entry.now : field.getAttribute("data-old") || "";
  }

  function currentNull(field) {
    var entry = pendingEntry(field);
    return entry ? entry.nowNull : field.hasAttribute("data-null");
  }

  function shownText(text, isNull) {
    return isNull ? "null" : compact(text);
  }

  function parseDatetimeMeta(raw) {
    var text = String(raw || "").trim();
    var match = /^(\d{4}-\d{2}-\d{2})([ T])(\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(Z|[+-]\d{2}:\d{2})?$/.exec(
      text
    );
    if (!match) {
      return { local: "", sep: " ", tz: "", badge: "" };
    }
    var timePart = match[3].length === 5 ? match[3] + ":00" : match[3];
    var tz = match[4] || "";
    var badge = tz === "Z" || tz === "+00:00" || tz === "-00:00" ? "UTC" : tz;
    return {
      local: match[1] + "T" + timePart,
      sep: match[2],
      tz: tz,
      badge: badge
    };
  }

  function formatDatetimeValue(localVal, sep, tz) {
    if (!localVal) {
      return "";
    }
    var cleaned = localVal.replace(/\.0+$/, "");
    var normalized = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(cleaned)
      ? cleaned + ":00"
      : cleaned;
    return normalized.replace("T", sep || " ") + (tz || "");
  }

  function buildLookupWidget(field, text, lookupUrl) {
    var box = make("span", "inline-lookup");
    var input = make("input", "inline-input inline-lookup-input");
    input.type = "search";
    input.value = text;
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-autocomplete", "list");
    var listbox = make("ul", "inline-lookup-list");
    listbox.setAttribute("role", "listbox");
    listbox.hidden = true;
    box.appendChild(input);
    box.appendChild(listbox);

    var activeIndex = -1;
    var timer = null;
    var seq = 0;

    function clearTimer() {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
    }

    function closeList() {
      listbox.hidden = true;
      input.setAttribute("aria-expanded", "false");
      activeIndex = -1;
    }

    function optionEls() {
      return Array.prototype.slice.call(
        listbox.querySelectorAll('li[role="option"]')
      );
    }

    function setActive(index) {
      var opts = optionEls();
      if (opts.length === 0) {
        activeIndex = -1;
        return;
      }
      if (index < 0) {
        index = opts.length - 1;
      } else if (index >= opts.length) {
        index = 0;
      }
      activeIndex = index;
      opts.forEach(function (li, i) {
        var active = i === activeIndex;
        li.classList.toggle("is-active", active);
        li.setAttribute("aria-selected", active ? "true" : "false");
      });
    }

    function selectOption(li) {
      clearTimer();
      input.value = li.getAttribute("data-id") || "";
      closeList();
      keepEditor(field);
    }

    function renderItems(items) {
      listbox.innerHTML = "";
      activeIndex = -1;
      if (!items || items.length === 0) {
        var empty = make("li", "inline-lookup-empty", "No matching documents");
        empty.setAttribute("role", "status");
        listbox.appendChild(empty);
        listbox.hidden = false;
        input.setAttribute("aria-expanded", "true");
        return;
      }
      items.forEach(function (item) {
        var li = make("li", "inline-lookup-option");
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", "false");
        li.setAttribute("data-id", item.id);
        li.appendChild(make("span", "inline-lookup-label", item.label));
        li.appendChild(make("span", "inline-lookup-id mono", item.id));
        li.addEventListener("mousedown", function (event) {
          event.preventDefault();
        });
        li.addEventListener("click", function (event) {
          event.preventDefault();
          selectOption(li);
        });
        listbox.appendChild(li);
      });
      listbox.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function fetchLookup(query) {
      var current = ++seq;
      var sep = lookupUrl.indexOf("?") === -1 ? "?" : "&";
      var url = lookupUrl + sep + "q=" + encodeURIComponent(query);
      window
        .fetch(url, { credentials: "same-origin" })
        .then(function (reply) {
          if (current !== seq || !field.classList.contains("is-editing") || input.disabled) {
            return null;
          }
          if (!reply || !reply.ok) {
            closeList();
            return null;
          }
          return reply.json();
        })
        .then(function (data) {
          if (
            data === null ||
            current !== seq ||
            !field.classList.contains("is-editing") ||
            input.disabled
          ) {
            return;
          }
          renderItems(data && Array.isArray(data.items) ? data.items : []);
        })
        .catch(function () {
          if (current === seq) {
            closeList();
          }
        });
    }

    function scheduleLookup() {
      if (input.disabled) {
        return;
      }
      clearTimer();
      timer = window.setTimeout(function () {
        timer = null;
        if (field.classList.contains("is-editing") && !input.disabled) {
          fetchLookup(input.value);
        }
      }, 150);
    }

    input.addEventListener("focus", scheduleLookup);
    input.addEventListener("input", scheduleLookup);
    input.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown" && !listbox.hidden) {
        event.preventDefault();
        setActive(activeIndex + 1);
      } else if (event.key === "ArrowUp" && !listbox.hidden) {
        event.preventDefault();
        setActive(activeIndex <= 0 ? optionEls().length - 1 : activeIndex - 1);
      } else if (event.key === "Enter" && !listbox.hidden && activeIndex >= 0) {
        var opts = optionEls();
        if (opts[activeIndex]) {
          event.preventDefault();
          event.stopPropagation();
          selectOption(opts[activeIndex]);
        }
      } else if (event.key === "Escape" && !listbox.hidden) {
        event.preventDefault();
        event.stopPropagation();
        closeList();
      }
    });

    box._cleanupLookup = function () {
      clearTimer();
      seq += 1;
      closeList();
    };
    return { box: box, input: input, closeList: closeList };
  }

  function closeEditor(field) {
    var editor = ownChild(field, ".inline-editor");
    if (editor) {
      var lookup = editor.querySelector(".inline-lookup");
      if (lookup && typeof lookup._cleanupLookup === "function") {
        lookup._cleanupLookup();
      }
      editor.remove();
    }
    var changed = ownChild(field, ".inline-changed");
    var value = valueEl(field);
    if (pendingEntry(field) && changed) {
      changed.hidden = false;
      if (value) {
        value.hidden = true;
      }
    } else if (value) {
      value.hidden = false;
    }
    field.classList.remove("is-editing");
  }

  function openEditor(field) {
    if (!field || isSavingField(field) || field.classList.contains("is-editing")) {
      return;
    }
    var doc = docOf(field);
    var name = field.getAttribute("data-field") || "";
    if (doc && name) {
      var blocker = conflictingPending(doc, name);
      if (blocker) {
        if (blocker.indexOf(name + ".") === 0) {
          say("Save or undo nested changes under " + name + " before editing " + name + " as JSON.");
        } else {
          say("Save or undo " + blocker + " before editing " + name + ".");
        }
        return;
      }
    }
    var widget = field.getAttribute("data-widget");
    if (field.tagName === "TD" && (widget === "json" || widget === "textarea")) {
      openDialogEditor(field);
      return;
    }
    var value = valueEl(field);
    if (!value) {
      return;
    }
    if (field.tagName === "DETAILS") {
      field.open = true;
    }
    var changed = ownChild(field, ".inline-changed");
    if (changed) {
      changed.hidden = true;
    }
    var text = currentText(field);
    var input;
    var controlEl = null;
    var tzBadge = null;
    var onDisable = null;
    var named = field.getAttribute("data-options");
    var lookupUrl = field.getAttribute("data-lookup");
    if (widget === "bool" || named) {
      input = make("select", "inline-input");
      var choices = widget === "bool" ? ["true", "false"] : JSON.parse(named);
      if (text === "") {
        choices = [""].concat(choices);
      }
      choices.forEach(function (choice) {
        var option = make("option", "", choice === "" ? "(blank)" : choice);
        option.value = choice;
        input.appendChild(option);
      });
      input.value = text;
    } else if (widget === "datetime") {
      var dtMeta = parseDatetimeMeta(text || field.getAttribute("data-old") || "");
      input = make("input", "inline-input inline-datetime-input");
      input.type = "datetime-local";
      input.setAttribute("step", "1");
      input.value = text ? dtMeta.local : "";
      input.setAttribute("data-dt-sep", dtMeta.sep);
      input.setAttribute("data-dt-tz", dtMeta.tz);
      if (dtMeta.badge) {
        tzBadge = make("span", "inline-tz-badge", dtMeta.badge);
      }
    } else if (widget === "text" && lookupUrl) {
      var built = buildLookupWidget(field, text, lookupUrl);
      input = built.input;
      controlEl = built.box;
      onDisable = built.closeList;
    } else if (widget === "text") {
      input = make("input", "inline-input");
      input.type = "text";
      input.value = text;
      var inputMode = field.getAttribute("data-inputmode");
      if (inputMode) {
        input.setAttribute("inputmode", inputMode);
      }
    } else {
      input = make("textarea", "inline-input inline-area");
      input.value = text;
      input.rows = Math.min(14, Math.max(2, text.split("\n").length));
      input.spellcheck = false;
    }
    input.setAttribute("aria-label", "Edit " + field.getAttribute("data-field"));
    var wrap = make("span", "inline-editor");
    wrap.appendChild(controlEl || input);
    if (tzBadge) {
      wrap.appendChild(tzBadge);
    }
    if (field.hasAttribute("data-nullable")) {
      var control = make("label", "inline-null");
      var box = make("input");
      box.type = "checkbox";
      box.checked = currentNull(field);
      input.disabled = box.checked;
      box.addEventListener("change", function () {
        input.disabled = box.checked;
        if (box.checked && onDisable) {
          onDisable();
        }
      });
      control.appendChild(box);
      control.appendChild(document.createTextNode(" Set to null"));
      wrap.appendChild(control);
    }
    wrap.appendChild(
      make(
        "span",
        "inline-hint",
        input.tagName !== "TEXTAREA"
          ? "Enter keeps it, Esc cancels this field"
          : "Ctrl+Enter keeps it, Esc cancels this field"
      )
    );
    value.hidden = true;
    value.insertAdjacentElement("afterend", wrap);
    field.classList.add("is-editing");
    (input.disabled ? wrap.querySelector(".inline-null input") : input).focus();
    if (input.select && widget === "text" && !lookupUrl) {
      input.select();
    }
  }

  function keepEditor(field) {
    var input = ownChild(field, ".inline-input");
    if (!input) {
      return;
    }
    var now;
    if (input.type === "datetime-local") {
      now = formatDatetimeValue(
        input.value,
        input.getAttribute("data-dt-sep") || " ",
        input.getAttribute("data-dt-tz") || ""
      );
    } else {
      now = input.value.replace(/\r\n/g, "\n");
    }
    var box = ownChild(field, ".inline-null input");
    var nowNull = box ? box.checked : false;
    if (nowNull) {
      now = currentText(field);
    }
    closeEditor(field);
    setValue(field, now, nowNull);
  }

  function setValue(field, now, nowNull) {
    var doc = docOf(field);
    var id = doc.getAttribute("data-id");
    var name = field.getAttribute("data-field");
    var old = field.getAttribute("data-old") || "";
    var oldNull = field.hasAttribute("data-null");
    pending[id] = pending[id] || {};
    var shown = ownChild(field, ".inline-changed");
    if (shown) {
      shown.remove();
    }
    var unchanged = (oldNull && nowNull) || (!oldNull && !nowNull && now === old);
    if (unchanged) {
      delete pending[id][name];
      field.classList.remove("is-changed");
      var val = valueEl(field);
      if (val) {
        val.hidden = false;
      }
      refresh();
      return;
    }
    var entry = pending[id][name] || { force: false };
    entry.old = old;
    entry.oldNull = oldNull;
    entry.now = now;
    entry.nowNull = nowNull;
    pending[id][name] = entry;
    field.classList.add("is-changed");
    var box = make("span", "inline-changed");
    box.appendChild(make("s", "inline-old", shownText(old, oldNull)));
    box.appendChild(make("span", "inline-new", shownText(now, nowNull)));
    var undoBtn = make("button", "inline-undo");
    undoBtn.type = "button";
    undoBtn.setAttribute("data-inline-undo", name);
    undoBtn.setAttribute("aria-label", "Undo the change of " + name);
    undoBtn.title = "Undo this change";
    undoBtn.appendChild(icon("undo"));
    box.appendChild(undoBtn);
    valueEl(field).insertAdjacentElement("afterend", box);
    valueEl(field).hidden = true;
    refresh();
  }

  function undo(field) {
    var shown = ownChild(field, ".inline-changed");
    if (shown) {
      shown.remove();
    }
    var value = valueEl(field);
    if (value) {
      value.hidden = false;
    }
    var doc = docOf(field);
    var id = doc.getAttribute("data-id");
    var name = field.getAttribute("data-field");
    if (pending[id]) {
      delete pending[id][name];
    }
    field.classList.remove("is-changed", "has-conflict");
    dropConflict(id, name);
    dropProblem(id, name);
    refresh();
  }

  function applyRichValue(field, value, isNull, rich) {
    var target = valueEl(field);
    if (!target) {
      return;
    }
    if (field.tagName === "DETAILS") {
      // Keep <details> open state and structure; update text if no children list.
      if (rich && rich.text !== undefined && target.children.length === 0) {
        target.textContent = rich.text;
      }
      return;
    }
    if (rich && rich.html) {
      var tpl = document.createElement("template");
      tpl.innerHTML = rich.html;
      var parsed = tpl.content.firstElementChild;
      if (parsed) {
        target.textContent = parsed.textContent;
        if (parsed.className) {
          target.className = parsed.className;
        }
      } else {
        target.textContent = rich.text !== undefined ? rich.text : shownText(value, isNull);
      }
    } else if (rich && rich.text !== undefined) {
      target.textContent = rich.text;
    } else {
      target.textContent = shownText(value, isNull);
    }
    if (rich && rich.kind) {
      target.className = target.className.replace(/\bcell-[a-z0-9_-]+\b/g, "").trim();
      target.classList.add("cell-" + rich.kind);
    }
    if (rich && rich.full) {
      target.setAttribute("title", rich.full);
    }
  }

  function flashSaved(field) {
    field.classList.remove("saved-flash");
    field.classList.add("saved-flash");
    window.setTimeout(function () {
      field.classList.remove("saved-flash");
    }, 1200);
  }

  // The saved or accepted value becomes the new baseline and clears dirty state.
  function settle(field, value, isNull, rich, shouldFlash) {
    field.setAttribute("data-old", value);
    if (isNull) {
      field.setAttribute("data-null", "");
    } else {
      field.removeAttribute("data-null");
    }
    if (shouldFlash) {
      field.removeAttribute("data-unset");
    }
    applyRichValue(field, value, isNull, rich);
    undo(field);
    if (shouldFlash) {
      flashSaved(field);
    }
  }

  // ------------------------------------------------------------- notes (conflicts & errors)

  function dropNotes(selector, docAttr, fieldAttr, id, name) {
    document.querySelectorAll(selector).forEach(function (card) {
      if (
        card.getAttribute(docAttr) === id &&
        (name === null || card.getAttribute(fieldAttr) === name)
      ) {
        var row = card.closest("tr.inline-conflict-row");
        card.remove();
        if (row && !row.querySelector(".inline-conflict, .inline-problem")) {
          row.remove();
        }
      }
    });
  }

  function dropConflict(id, name) {
    dropNotes(
      ".inline-conflict",
      "data-conflict-doc",
      "data-conflict-field",
      id,
      name
    );
  }

  function dropProblem(id, name) {
    dropNotes(
      ".inline-problem",
      "data-problem-doc",
      "data-problem-field",
      id,
      name
    );
  }

  function placeUnderRow(rowOf, card) {
    var extra = rowOf.nextElementSibling;
    if (!extra || !extra.classList.contains("inline-conflict-row")) {
      extra = document.createElement("tr");
      extra.className = "inline-conflict-row";
      var cell = document.createElement("td");
      cell.colSpan = rowOf.children.length;
      extra.appendChild(cell);
      rowOf.insertAdjacentElement("afterend", extra);
    }
    extra.firstChild.appendChild(card);
  }

  function place(field, card) {
    var rowOf = field.closest("tr");
    if (rowOf) {
      placeUnderRow(rowOf, card);
    } else {
      field.appendChild(card);
    }
  }

  // ------------------------------------------------------------- the bars

  function hasConflict(doc) {
    return doc.querySelector(".has-conflict") !== null;
  }

  function setButtonSaving(btn, saving, idleLabel) {
    if (!btn) {
      return;
    }
    var existingSpinner = btn.querySelector(".inline-spinner");
    if (saving) {
      btn.setAttribute("aria-busy", "true");
      if (!existingSpinner) {
        btn.insertBefore(make("span", "inline-spinner"), btn.firstChild);
      }
      if (btn.lastChild) {
        btn.lastChild.textContent = "Saving…";
      }
    } else {
      btn.removeAttribute("aria-busy");
      if (existingSpinner) {
        existingSpinner.remove();
      }
      if (btn.lastChild && idleLabel) {
        btn.lastChild.textContent = idleLabel;
      }
    }
  }

  function refresh() {
    var n = total();
    var anySaving = isAnySaving();
    var bar = document.getElementById("inline-bar");
    if (bar) {
      bar.hidden = n === 0;
      var ids = changedDocs();
      var fields = [];
      ids.forEach(function (id) {
        fields = fields.concat(Object.keys(pending[id]));
      });
      var many = docs().length > 1;
      bar.querySelector("[data-inline-count]").textContent = many
        ? ids.length +
          " document" +
          (ids.length === 1 ? "" : "s") +
          " changed, " +
          n +
          " field" +
          (n === 1 ? "" : "s")
        : n + " change" + (n === 1 ? "" : "s") + " not saved";
      bar.querySelector("[data-inline-names]").textContent = many
        ? "Previous and Next are off until you save or cancel"
        : fields.join(", ");
      var saveAllBtn = bar.querySelector("[data-inline-save-all]");
      var cancelAllBtn = bar.querySelector("[data-inline-cancel-all]");
      setButtonSaving(saveAllBtn, anySaving, many ? "Save all" : "Save");
      if (saveAllBtn) {
        saveAllBtn.disabled = anySaving;
      }
      if (cancelAllBtn) {
        cancelAllBtn.disabled = anySaving;
        if (cancelAllBtn.lastChild) {
          cancelAllBtn.lastChild.textContent = many ? "Cancel all" : "Cancel";
        }
      }
    }
    docs().forEach(function (doc) {
      var id = doc.getAttribute("data-id");
      var docSaving = isSavingDoc(id);
      doc.querySelectorAll("[data-doc-normal]").forEach(function (el) {
        el.hidden = count(id) > 0;
      });
      var actions = doc.querySelector("[data-doc-actions]");
      if (actions) {
        actions.hidden = count(id) === 0;
        var saveBtn = actions.querySelector("[data-inline-save]");
        var cancelBtn = actions.querySelector("[data-inline-cancel]");
        setButtonSaving(saveBtn, docSaving, "Save");
        if (saveBtn) {
          saveBtn.disabled = docSaving || hasConflict(doc);
        }
        if (cancelBtn) {
          cancelBtn.disabled = docSaving;
        }
      }
    });
    document.querySelectorAll("[data-pager]").forEach(function (el) {
      if (n > 0) {
        el.setAttribute("data-was", el.getAttribute("href") || "");
        el.removeAttribute("href");
        el.setAttribute("aria-disabled", "true");
        el.classList.add("btn-off");
      } else if (el.hasAttribute("data-was")) {
        el.setAttribute("href", el.getAttribute("data-was"));
        el.removeAttribute("data-was");
        el.removeAttribute("aria-disabled");
        el.classList.remove("btn-off");
      }
    });
    document.body.classList.toggle("has-pending", n > 0);
  }

  function say(text) {
    var bar = document.getElementById("inline-bar");
    var line = bar ? bar.querySelector("[data-inline-say]") : null;
    if (line) {
      line.textContent = text;
    }
  }

  // ------------------------------------------------------------- saving

  function bodyFor(ids) {
    return {
      view: currentView(),
      documents: ids.map(function (id) {
        return {
          id: id,
          fields: Object.keys(pending[id]).map(function (name) {
            var entry = pending[id][name];
            return {
              name: name,
              old: entry.old,
              old_null: Boolean(entry.oldNull),
              new: entry.now,
              null: Boolean(entry.nowNull),
              force: Boolean(entry.force)
            };
          })
        };
      })
    };
  }

  function save(ids) {
    var home = root();
    var targetIds = ids.filter(function (id) {
      return count(id) > 0 && !isSavingDoc(id);
    });
    if (!home || targetIds.length === 0) {
      return;
    }
    say("");
    targetIds.forEach(function (id) {
      savingDocs[id] = true;
    });
    refresh();
    window
      .fetch(home.getAttribute("data-inline"), {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": meta()
        },
        body: JSON.stringify(bodyFor(targetIds))
      })
      .then(function (reply) {
        if (reply.ok) {
          return reply.json();
        }
        var answered = "The server answered " + reply.status + ".";
        return reply.json().then(
          function (body) {
            throw new Error(body && body.error ? body.error : answered);
          },
          function () {
            throw new Error(answered);
          }
        );
      })
      .then(function (answer) {
        targetIds.forEach(function (id) {
          delete savingDocs[id];
        });
        var savedFlash = null;
        (answer.results || []).forEach(function (result) {
          var fl = show(result);
          if (fl) {
            savedFlash = fl;
          }
        });
        if (savedFlash) {
          showToast(savedFlash);
        }
        refresh();
      })
      .catch(function (error) {
        targetIds.forEach(function (id) {
          delete savingDocs[id];
        });
        say("Nothing was saved. " + error.message);
        refresh();
      });
  }

  function makeProblemBox(id, fieldName, message, hint) {
    var box = make("div", "inline-problem notice notice-danger");
    box.setAttribute("role", "alert");
    box.setAttribute("data-problem-doc", id);
    if (fieldName) {
      box.setAttribute("data-problem-field", fieldName);
    }
    box.appendChild(make("span", "inline-problem-msg", message));
    if (hint) {
      box.appendChild(make("span", "inline-problem-hint", hint));
    }
    return box;
  }

  function placeDocProblem(doc, box) {
    if (doc.tagName === "TR") {
      placeUnderRow(doc, box);
    } else {
      doc.insertAdjacentElement("afterbegin", box);
    }
  }

  function problem(doc, errors, fieldErrors) {
    var id = doc.getAttribute("data-id");
    dropProblem(id, null);
    if (Array.isArray(fieldErrors) && fieldErrors.length > 0) {
      fieldErrors.forEach(function (fe) {
        var fieldName = fe.field || "";
        var prefix = fe.path ? fe.path + ": " : "";
        var text = prefix + (fe.message || "");
        var field = fieldName ? findField(id, fieldName) : null;
        var box = makeProblemBox(id, field ? fieldName : "", text, fe.hint || "");
        if (field) {
          place(field, box);
        } else {
          placeDocProblem(doc, box);
        }
      });
      return;
    }
    (errors || []).forEach(function (text) {
      var named = /^([^:]+): /.exec(text);
      var field = named ? findField(id, named[1]) : null;
      var box = makeProblemBox(id, field ? named[1] : "", text, "");
      if (field) {
        place(field, box);
      } else {
        placeDocProblem(doc, box);
      }
    });
  }

  function show(result) {
    var doc = findDoc(result.id);
    if (!doc) {
      return null;
    }
    if (result.status === "saved" || result.status === "unchanged") {
      var saved = pending[result.id] || {};
      var values = result.values || {};
      Object.keys(saved).forEach(function (name) {
        var field = findField(result.id, name);
        if (field) {
          var rich = values[name] || null;
          var nextOld = rich && rich.old !== undefined ? String(rich.old) : saved[name].now;
          var nextNull = rich && rich.null !== undefined ? Boolean(rich.null) : saved[name].nowNull;
          settle(field, nextOld, nextNull, rich, result.status === "saved");
        }
      });
      var ancestors = result.ancestors || {};
      Object.keys(ancestors).forEach(function (ancPath) {
        var ancField = findField(result.id, ancPath);
        if (ancField) {
          var anc = ancestors[ancPath];
          if (anc && anc.old !== undefined) {
            ancField.setAttribute("data-old", String(anc.old));
          }
          if (anc && anc.null) {
            ancField.setAttribute("data-null", "");
          } else {
            ancField.removeAttribute("data-null");
          }
        }
      });
      delete pending[result.id];
      problem(doc, [], []);
      return result.status === "saved" ? result.flash || "saved_object" : null;
    }
    if (result.status === "conflict") {
      problem(doc, [], []);
      (result.conflicts || []).forEach(function (item) {
        var currentVal = item.current !== undefined ? item.current : item.server || "";
        var currentNullVal = Boolean(item.null !== undefined ? item.null : item.server_null);
        conflict(result.id, item.name, currentVal, currentNullVal);
      });
      return null;
    }
    if (result.status === "missing") {
      problem(doc, ["This document no longer exists."], []);
      return null;
    }
    problem(doc, result.errors || ["The change was refused."], result.field_errors);
    return null;
  }

  function conflict(id, name, current, currentIsNull) {
    var field = findField(id, name);
    if (!field || !pending[id] || !pending[id][name]) {
      return;
    }
    field.classList.add("has-conflict");
    dropConflict(id, name);
    var card = make("div", "inline-conflict notice notice-danger");
    card.setAttribute("role", "alert");
    card.setAttribute("data-conflict-doc", id);
    card.setAttribute("data-conflict-field", name);
    card.appendChild(
      make(
        "span",
        "inline-conflict-text",
        name +
          " was changed by someone else while you edited. Server now: " +
          shownText(current, currentIsNull) +
          ", your value: " +
          shownText(pending[id][name].now, pending[id][name].nowNull) +
          ". Overwrite replaces what is saved with your value. " +
          "Discard drops your change and keeps what is saved now."
      )
    );
    var mine = make("button", "btn btn-danger");
    mine.type = "button";
    mine.setAttribute("data-inline-mine", name);
    mine.setAttribute("data-current", current);
    if (currentIsNull) {
      mine.setAttribute("data-current-null", "");
    }
    mine.appendChild(icon("check"));
    mine.appendChild(document.createTextNode(" Overwrite with my value"));
    var theirs = make("button", "btn btn-secondary");
    theirs.type = "button";
    theirs.setAttribute("data-inline-theirs", name);
    theirs.setAttribute("data-current", current);
    if (currentIsNull) {
      theirs.setAttribute("data-current-null", "");
    }
    theirs.appendChild(icon("undo"));
    theirs.appendChild(document.createTextNode(" Discard my change"));
    card.appendChild(mine);
    card.appendChild(theirs);
    place(field, card);
  }

  function cancelAll() {
    if (isAnySaving()) {
      return;
    }
    closeDialog();
    docs().forEach(function (doc) {
      fieldsOf(doc).forEach(function (field) {
        if (field.classList.contains("is-changed")) {
          undo(field);
        }
        closeEditor(field);
      });
      problem(doc, [], []);
    });
    pending = {};
    refresh();
  }

  // ------------------------------------------------------------- events

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") {
      return;
    }
    var target = event.target;
    if (!target || !target.closest) {
      return;
    }
    var pencil = target.closest('[data-inline-pencil][role="button"]');
    if (pencil) {
      event.preventDefault();
      openEditor(pencil.closest("[data-field]"));
    }
  });

  document.addEventListener(
    "click",
    function (event) {
      var target = event.target;
      if (!target.closest) {
        return;
      }
      var pencil = target.closest("[data-inline-pencil]");
      if (pencil) {
        event.preventDefault();
        openEditor(pencil.closest("[data-field]"));
        return;
      }
      var undoer = target.closest("[data-inline-undo]");
      if (undoer) {
        event.preventDefault();
        var undoField = undoer.closest("[data-field]");
        if (!isSavingField(undoField)) {
          undo(undoField);
        }
        return;
      }
      var mine = target.closest("[data-inline-mine]");
      if (mine) {
        var card = mine.closest(".inline-conflict");
        var id = card.getAttribute("data-conflict-doc");
        if (isSavingDoc(id)) {
          return;
        }
        var fieldName = card.getAttribute("data-conflict-field");
        var field = findField(id, fieldName);
        var serverCurrent = mine.getAttribute("data-current") || "";
        var serverNull = mine.hasAttribute("data-current-null");
        field.setAttribute("data-old", serverCurrent);
        if (serverNull) {
          field.setAttribute("data-null", "");
        } else {
          field.removeAttribute("data-null");
        }
        var entry = pending[id][fieldName];
        entry.old = serverCurrent;
        entry.oldNull = serverNull;
        entry.force = true;
        field.classList.remove("has-conflict");
        dropConflict(id, fieldName);
        refresh();
        var doc = findDoc(id);
        if (doc && !hasConflict(doc)) {
          save([id]);
        }
        return;
      }
      var theirs = target.closest("[data-inline-theirs]");
      if (theirs) {
        var heldCard = theirs.closest(".inline-conflict");
        var heldId = heldCard.getAttribute("data-conflict-doc");
        if (isSavingDoc(heldId)) {
          return;
        }
        var held = findField(
          heldId,
          heldCard.getAttribute("data-conflict-field")
        );
        settle(
          held,
          theirs.getAttribute("data-current") || "",
          theirs.hasAttribute("data-current-null"),
          null,
          false
        );
        return;
      }
      var one = target.closest("[data-inline-save]");
      if (one) {
        event.preventDefault();
        var oneDoc = docOf(one);
        if (oneDoc && !hasConflict(oneDoc)) {
          save([oneDoc.getAttribute("data-id")]);
        }
        return;
      }
      var cancel = target.closest("[data-inline-cancel]");
      if (cancel) {
        event.preventDefault();
        var own = docOf(cancel);
        var ownId = own.getAttribute("data-id");
        if (isSavingDoc(ownId)) {
          return;
        }
        fieldsOf(own).forEach(function (f) {
          if (f.classList.contains("is-changed")) {
            undo(f);
          }
          closeEditor(f);
        });
        delete pending[ownId];
        problem(own, [], []);
        refresh();
        return;
      }
      if (target.closest("[data-inline-save-all]")) {
        event.preventDefault();
        if (isAnySaving()) {
          return;
        }
        save(
          changedDocs().filter(function (id) {
            var doc = findDoc(id);
            return doc && !hasConflict(doc);
          })
        );
        return;
      }
      if (target.closest("[data-inline-cancel-all]")) {
        event.preventDefault();
        cancelAll();
        return;
      }
      var link = target.closest("a[href]");
      if (
        link &&
        total() > 0 &&
        !link.closest("[data-inline]") &&
        !link.hasAttribute("data-copy")
      ) {
        event.preventDefault();
        event.stopPropagation();
        say("Save or cancel your changes first.");
      }
    },
    true
  );

  document.addEventListener("dblclick", function (event) {
    var target = event.target;
    if (!target.closest || target.closest("a, button")) {
      return;
    }
    var trigger = target.closest("[data-field] [data-value], [data-field] .inline-changed");
    if (!trigger) {
      return;
    }
    var field = trigger.closest("[data-field]");
    if (field && field.hasAttribute("data-editable")) {
      openEditor(field);
    }
  });

  document.addEventListener("keydown", function (event) {
    if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === "s") {
      var activeField =
        event.target && event.target.closest ? event.target.closest("[data-field].is-editing") : null;
      if (activeField) {
        keepEditor(activeField);
      }
      var savable = changedDocs().filter(function (id) {
        var doc = findDoc(id);
        return doc && !hasConflict(doc) && !isSavingDoc(id);
      });
      if (savable.length > 0 && !isAnySaving()) {
        event.preventDefault();
        save(savable);
      }
      return;
    }
    var input = event.target;
    if (!input.matches || !input.matches(EDITING)) {
      return;
    }
    var field = input.closest("[data-field]");
    if (event.key === "Escape") {
      event.preventDefault();
      closeEditor(field);
    } else if (event.key === "Tab") {
      event.preventDefault();
      var doc = docOf(field);
      var list = doc
        ? Array.prototype.slice.call(doc.querySelectorAll("[data-field][data-editable]"))
        : [];
      var idx = list.indexOf(field);
      keepEditor(field);
      var next = idx >= 0 ? list[idx + (event.shiftKey ? -1 : 1)] : null;
      if (next) {
        openEditor(next);
      }
    } else if (event.key === "Enter") {
      var area = input.tagName === "TEXTAREA";
      if (!area || event.ctrlKey || event.metaKey) {
        event.preventDefault();
        keepEditor(field);
      }
    }
  });

  document.addEventListener("focusout", function (event) {
    var input = event.target;
    if (!input.matches || !input.matches(EDITING)) {
      return;
    }
    var field = input.closest("[data-field]");
    window.setTimeout(function () {
      var editor = field ? ownChild(field, ".inline-editor") : null;
      if (field && field.classList.contains("is-editing") && (!editor || !editor.contains(document.activeElement))) {
        keepEditor(field);
      }
    }, 0);
  });

  document.addEventListener(
    "submit",
    function (event) {
      if (total() > 0 && !event.target.closest("[data-inline], #chat")) {
        event.preventDefault();
        say("Save or cancel your changes first.");
      }
    },
    true
  );

  window.addEventListener("beforeunload", function (event) {
    if (total() > 0) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  document.addEventListener("htmx:afterSettle", function (event) {
    if (event.detail.target === document.body) {
      closeDialog();
      pending = {};
      savingDocs = {};
      refresh();
    }
  });

  document.addEventListener("htmx:beforeRequest", function (event) {
    if (total() > 0 && event.detail.boosted) {
      event.preventDefault();
      say("Save or cancel your changes first.");
    }
  });
})();
