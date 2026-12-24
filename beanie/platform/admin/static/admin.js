// The small amount of script the panel needs: the theme switch and the CSRF
// token on every request that htmx sends.
(function () {
  // The token is read when a request is sent, from the page as it is now. A
  // boosted request (a login, a link) swaps the body and keeps the head, so
  // before a swap the token of the new page is copied into the old head: the
  // page after a login holds the token of the new session, and a change made
  // at once (a log out) is not refused.
  var token = function () {
    return document.querySelector('meta[name="csrf-token"]');
  };
  var isSameOrigin = function (rawPath) {
    if (typeof rawPath !== "string" || !rawPath.trim()) {
      return false;
    }
    try {
      var target = new URL(rawPath, window.location.href);
      return (
        (target.protocol === "http:" || target.protocol === "https:") &&
        target.origin === window.location.origin
      );
    } catch (_err) {
      return false;
    }
  };
  var isHtmlContentType = function (xhr) {
    if (!xhr || typeof xhr.getResponseHeader !== "function") {
      return false;
    }
    var raw = xhr.getResponseHeader("Content-Type");
    if (typeof raw !== "string") {
      return false;
    }
    return raw.split(";")[0].trim().toLowerCase() === "text/html";
  };
  document.addEventListener("htmx:configRequest", function (event) {
    var meta = token();
    if (meta && isSameOrigin(event.detail && event.detail.path)) {
      event.detail.headers["X-CSRF-Token"] = meta.content;
    }
  });
  var nonHtmlErrorMessage = function (status) {
    if (status === 401) {
      return "Your session has ended. Please log in again.";
    }
    if (status === 403) {
      return "Action was refused (403). Reload the page and try again.";
    }
    if (status === 413) {
      return "The request is too large (413).";
    }
    if (status >= 500) {
      return "The server encountered an error (" + status + "). Please try again.";
    }
    return "The request could not be completed (" + status + ").";
  };
  document.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    var xhr = detail && detail.xhr;
    if (!isHtmlContentType(xhr)) {
      if (detail) {
        detail.shouldSwap = false;
      }
      if (xhr && typeof xhr.status === "number" && xhr.status >= 400) {
        xhr._beanieToasted = true;
        document.dispatchEvent(
          new CustomEvent("admin:toast", {
            detail: {
              message: nonHtmlErrorMessage(xhr.status),
              tone: "danger",
              persist: true,
            },
          })
        );
      }
      return;
    }
    var meta = token();
    var found = xhr.responseText
      ? xhr.responseText.match(/<meta name="csrf-token" content="([^"]*)"/)
      : null;
    if (meta && found) {
      meta.content = found[1];
    }
  });

  // Shift+Enter in the code of a notebook cell runs the cell.
  document.addEventListener("keydown", function (event) {
    var area = event.target;
    if (event.key !== "Enter" || !event.shiftKey || !area.matches) {
      return;
    }
    if (!area.matches("textarea.nb-code") || !area.form) {
      return;
    }
    event.preventDefault();
    area.form.requestSubmit();
  });

  // The delete window of a model with soft delete: marking or deleting for
  // good. The word is asked only for the permanent choice, the number only
  // for marking several. The server checks both again.
  var chooseDelete = function (form) {
    var hard = form.querySelector('input[name="hard"]:checked');
    var forHard = hard !== null && hard.value === "1";
    var word = form.querySelector("#delete-word-box");
    var count = form.querySelector("#delete-count-box");
    var button = form.querySelector("#delete-submit");
    if (word) {
      word.hidden = !forHard;
    }
    if (count) {
      count.hidden = forHard;
    }
    if (button) {
      button.textContent = forHard
        ? button.getAttribute("data-hard-label")
        : button.getAttribute("data-soft-label");
      button.classList.toggle("btn-danger-solid", forHard);
      button.classList.toggle("btn-primary", !forHard);
    }
  };
  document.addEventListener("change", function (event) {
    var radio = event.target;
    if (radio && radio.matches && radio.matches("#delete-form input[name=hard]")) {
      chooseDelete(radio.form);
    }
  });
  document.addEventListener("htmx:load", function () {
    var form = document.getElementById("delete-form");
    if (form && form.querySelector("#delete-submit")) {
      chooseDelete(form);
    }
  });
  var delForm = document.getElementById("delete-form");
  if (delForm && delForm.querySelector("#delete-submit")) {
    chooseDelete(delForm);
  }

  // The second menu on the left of a page can be folded; the choice stays.
  // The page is swapped by htmx, so this listens on the document.
  var SIDE_KEY = "beanie-side2-off";
  var sideOff = function () {
    try {
      return window.localStorage.getItem(SIDE_KEY) === "1";
    } catch (error) {
      return false;
    }
  };
  var showSide = function (off) {
    var layout = document.querySelector(".layout");
    var toggle = document.getElementById("side2-toggle");
    if (!layout || !toggle) {
      return;
    }
    layout.classList.toggle("side2-off", off);
    toggle.setAttribute("aria-expanded", off ? "false" : "true");
    toggle.setAttribute(
      "aria-label",
      off ? "Show the menu of this page" : "Hide the menu of this page"
    );
  };
  showSide(sideOff());
  document.addEventListener("htmx:afterSettle", function () {
    showSide(sideOff());
  });
  document.addEventListener("click", function (event) {
    var toggle = event.target.closest && event.target.closest("#side2-toggle");
    if (!toggle) {
      return;
    }
    var off = !document.querySelector(".layout").classList.contains("side2-off");
    showSide(off);
    try {
      window.localStorage.setItem(SIDE_KEY, off ? "1" : "0");
    } catch (error) {
      return;
    }
  });

  // Run all: the code cells run one after the other, top to bottom, and the
  // run stops at the first cell that fails.
  document.addEventListener("click", function (event) {
    var runAll = event.target.closest && event.target.closest("#run-all");
    if (!runAll) {
      return;
    }
    var ids = Array.prototype.map.call(
      document.querySelectorAll(".nb-cell form.nb-form"),
      function (form) {
        return form.closest(".nb-cell").id;
      }
    );
    runAll.disabled = true;
    var next = function () {
      var id = ids.shift();
      var cell = id ? document.getElementById(id) : null;
      if (!cell) {
        runAll.disabled = false;
        return;
      }
      var form = cell.querySelector("form.nb-form");
      var area = form.querySelector("textarea");
      window.htmx
        .ajax("POST", form.getAttribute("action"), {
          target: "#" + id,
          swap: "outerHTML",
          values: { code: area.value },
        })
        .then(function () {
          var after = document.getElementById(id);
          var failed = after && after.querySelector(".nb-error, .nb-note");
          if (failed) {
            runAll.disabled = false;
          } else {
            next();
          }
        });
    };
    next();
  });

  // Shared viewport-aware positioning helper for all anchored dropdowns/popovers
  // (.adder .drop, .adder .menu, .combo-list, .search-suggest).
  var positionDropdown = function (panel, anchor) {
    if (!panel || typeof panel.getBoundingClientRect !== "function") {
      return;
    }
    panel.classList.remove("drop-up", "drop-right");
    var rect = panel.getBoundingClientRect();
    var vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    var vh = window.innerHeight || document.documentElement.clientHeight || 800;
    var pad = 8;
    if (rect.right > vw - pad) {
      panel.classList.add("drop-right");
      rect = panel.getBoundingClientRect();
      if (rect.left < pad) {
        panel.classList.remove("drop-right");
      }
    }
    if (rect.bottom > vh - pad) {
      var anchorRect =
        anchor && typeof anchor.getBoundingClientRect === "function"
          ? anchor.getBoundingClientRect()
          : null;
      var spaceAbove = anchorRect ? anchorRect.top : rect.top;
      var spaceBelow = anchorRect ? vh - anchorRect.bottom : vh - rect.top;
      if (spaceAbove > spaceBelow) {
        panel.classList.add("drop-up");
      }
    }
  };
  window.beaniePositionDropdown = positionDropdown;

  // Pop-ups of the toolbar (the details.adder elements) close on a click
  // outside, on Escape, and when another one opens.
  var popups = function () {
    return document.querySelectorAll("details.adder[open]");
  };
  document.addEventListener("click", function (event) {
    popups().forEach(function (one) {
      if (!one.contains(event.target)) {
        one.removeAttribute("open");
      }
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented) {
      return;
    }
    if (
      document.querySelector(
        "details.adder[open] .combo-list:not([hidden]), .ac-menu:not([hidden])"
      )
    ) {
      return;
    }
    popups().forEach(function (one) {
      one.removeAttribute("open");
      var summary = one.querySelector("summary");
      if (summary && one.contains(document.activeElement)) {
        summary.focus();
      }
    });
  });
  document.addEventListener(
    "toggle",
    function (event) {
      var opened = event.target;
      if (!opened.matches || !opened.matches("details.adder") || !opened.open) {
        return;
      }
      popups().forEach(function (one) {
        if (one !== opened) {
          one.removeAttribute("open");
        }
      });
      var drop = opened.querySelector(".drop, .menu");
      if (drop) {
        positionDropdown(drop, opened);
      }
    },
    true
  );

  // Ctrl+Enter (or Cmd+Enter) in the query runs it.
  document.addEventListener("keydown", function (event) {
    var area = event.target;
    if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) {
      return;
    }
    if (!area.matches || !area.matches('textarea[name="q"]') || !area.form) {
      return;
    }
    event.preventDefault();
    var run =
      area.form.querySelector('button[value="run"]') ||
      (area.form.id
        ? document.querySelector(
            'button[form="' + area.form.id + '"][value="run"]'
          )
        : null);
    if (run) {
      run.click();
    }
  });

  // Ticking documents: a bar with what can be done with them appears, and
  // its links carry the ticked ids (at most 100).
  var LIMIT = 100;
  var update = function () {
    var bar = document.getElementById("sel-bar");
    var ticked = Array.prototype.map.call(
      document.querySelectorAll("input.pick:checked"),
      function (box) {
        return box.value;
      }
    );
    bar.hidden = ticked.length === 0;
    document.getElementById("sel-count").textContent = ticked.length;
    document.getElementById("sel-limit").hidden = ticked.length <= LIMIT;
    bar.querySelectorAll("[data-pick]").forEach(function (a) {
      var base = a.getAttribute("data-pick");
      var query = ticked
        .slice(0, LIMIT)
        .map(function (id) {
          return "ids=" + encodeURIComponent(id);
        })
        .join("&");
      var url = query ? base + (base.indexOf("?") < 0 ? "?" : "&") + query : base;
      a.setAttribute("href", url);
      if (a.hasAttribute("hx-get")) {
        a.setAttribute("hx-get", url);
        if (window.htmx) {
          window.htmx.process(a);
        }
      }
    });
    var all = document.querySelector("input.pick-all");
    var boxes = document.querySelectorAll("input.pick");
    if (all) {
      all.checked = boxes.length > 0 && ticked.length === boxes.length;
    }
  };
  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches) {
      return;
    }
    if (box.matches("input.pick-all")) {
      document.querySelectorAll("input.pick").forEach(function (one) {
        one.checked = box.checked;
      });
    }
    if (box.matches("input.pick, input.pick-all")) {
      update();
    }
  });
  document.addEventListener("click", function (event) {
    if (!event.target.closest("#sel-clear")) {
      return;
    }
    document.querySelectorAll("input.pick, input.pick-all").forEach(function (one) {
      one.checked = false;
    });
    update();
  });

  // A reference opens in place: the first click loads the document it points
  // to into the slot right after the link, the next click folds it and shows
  // it again. The page is swapped by htmx, so this listens on the document.
  document.addEventListener("click", function (event) {
    var toggle = event.target.closest && event.target.closest("[data-peek]");
    if (!toggle) {
      return;
    }
    var slot = null;
    var holder = null;
    var cell = toggle.closest(".peek") ? null : toggle.closest("tr");
    if (cell) {
      // in a table the card is a row under the row; the n-th expander of
      // a row opens the n-th card row after it
      var mine = Array.prototype.indexOf.call(
        cell.querySelectorAll("[data-peek]"),
        toggle
      );
      var next = cell.nextElementSibling;
      var seen = 0;
      while (next && next.classList.contains("peek-row")) {
        if (seen === mine) {
          holder = next;
          slot = next.querySelector(".peek");
          break;
        }
        seen += 1;
        next = next.nextElementSibling;
      }
    } else {
      var line = toggle.closest(".kv, .j-line, .doc-row");
      slot = line && line.nextElementSibling;
    }
    if (!slot || !slot.classList.contains("peek")) {
      return;
    }
    var show = function (open) {
      var parts = holder ? [holder, slot] : [slot];
      parts.forEach(function (part) {
        if (open) {
          part.removeAttribute("hidden");
        } else {
          part.setAttribute("hidden", "");
        }
      });
    };
    if (slot.hasAttribute("data-loaded")) {
      var closed = slot.hasAttribute("hidden");
      show(closed);
      toggle.setAttribute("aria-expanded", closed ? "true" : "false");
      return;
    }
    if (!window.htmx) {
      return;
    }
    toggle.setAttribute("aria-expanded", "true");
    show(true);
    window.htmx
      .ajax("GET", toggle.getAttribute("data-peek"), {
        target: slot,
        swap: "innerHTML",
      })
      .then(function () {
        slot.setAttribute("data-loaded", "");
      });
  });

  // Each group of the main menu folds; the closed groups are remembered.
  var GROUPS_KEY = "beanie-menu-closed";
  var closedGroups = function () {
    try {
      return JSON.parse(window.localStorage.getItem(GROUPS_KEY) || "[]");
    } catch (error) {
      return [];
    }
  };
  var showGroups = function () {
    var closed = closedGroups();
    document.querySelectorAll("details.nav-group").forEach(function (group) {
      group.open = closed.indexOf(group.getAttribute("data-group")) < 0;
    });
  };
  showGroups();
  document.addEventListener("htmx:afterSettle", showGroups);
  document.addEventListener(
    "toggle",
    function (event) {
      var group = event.target;
      if (!group.matches || !group.matches("details.nav-group")) {
        return;
      }
      var name = group.getAttribute("data-group");
      var closed = closedGroups().filter(function (one) {
        return one !== name;
      });
      if (!group.open) {
        closed.push(name);
      }
      try {
        window.localStorage.setItem(GROUPS_KEY, JSON.stringify(closed));
      } catch (error) {
        return;
      }
    },
    true
  );

  // The assistant panel: opens on the button, stays open while the pages
  // change (it is kept by htmx), and tells the server which page the person
  // is on and which documents are ticked.
  var syncChat = function () {
    var panel = document.getElementById("chat");
    if (panel) {
      var state = panel.hasAttribute("hidden") ? "false" : "true";
      document.querySelectorAll("#chat-toggle, [data-chat-toggle]").forEach(function (button) {
        button.setAttribute("aria-expanded", state);
      });
    }
  };
  var closeChat = function (returnFocus) {
    var panel = document.getElementById("chat");
    if (!panel || panel.hasAttribute("hidden")) {
      return false;
    }
    panel.setAttribute("hidden", "");
    syncChat();
    if (returnFocus) {
      var toggle = document.getElementById("chat-toggle");
      if (toggle) {
        toggle.focus();
      }
    }
    return true;
  };
  document.addEventListener("click", function (event) {
    if (event.target.closest && event.target.closest("[data-chat-close]")) {
      closeChat(true);
      return;
    }
    var button = event.target.closest && event.target.closest("#chat-toggle, [data-chat-toggle]");
    var panel = document.getElementById("chat");
    if (!button || !panel) {
      return;
    }
    var opening = panel.hasAttribute("hidden");
    if (opening) {
      panel.removeAttribute("hidden");
      var body = document.getElementById("chat-body");
      if (window.htmx && body) {
        window.htmx.trigger(body, "chat-open");
      }
    } else {
      panel.setAttribute("hidden", "");
    }
    syncChat();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented) {
      return;
    }
    if (document.querySelector("dialog[open]") || popups().length > 0) {
      return;
    }
    closeChat(true);
  });
  var toEnd = function () {
    var turns = document.querySelector("#chat-body .chat-turns");
    if (turns) {
      turns.scrollTop = turns.scrollHeight;
    }
  };
  document.addEventListener("htmx:afterSwap", function (event) {
    if (event.target && event.target.id === "chat-body") {
      toEnd();
    }
  });
  document.addEventListener("htmx:afterSettle", function (event) {
    syncChat();
    var target = (event.detail && event.detail.target) || event.target;
    if (
      target &&
      (target.id === "chat-context" ||
        (target.closest && target.closest("#chat-context")))
    ) {
      return;
    }
    var panel = document.getElementById("chat");
    if (panel && !panel.hasAttribute("hidden") && window.htmx) {
      window.htmx.trigger(document.body, "chat-refresh");
    }
  });
  document.addEventListener("htmx:configRequest", function (event) {
    var form = event.target;
    var path = event.detail.path || "";
    if (path.indexOf("assistant/context") >= 0) {
      event.detail.parameters["page_url"] = location.pathname + location.search;
      return;
    }
    if (!form || !form.querySelector || !form.querySelector("[data-chat-page]")) {
      return;
    }
    var ticked = Array.prototype.map.call(
      document.querySelectorAll('input[name="id"]:checked'),
      function (box) {
        return box.value;
      }
    );
    event.detail.parameters["page_url"] = location.pathname + location.search;
    event.detail.parameters["selected"] = ticked.slice(0, 20).join(",");
  });

  // The / key goes to the jump search, unless you are typing somewhere.
  document.addEventListener("keydown", function (event) {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) {
      return;
    }
    var target = event.target;
    if (
      target &&
      (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))
    ) {
      return;
    }
    var box = document.querySelector(".search input");
    if (box) {
      event.preventDefault();
      box.focus();
      box.select();
    }
  });

  // Top jump searchbox: live collection suggestions dropdown + inline feedback
  // when nothing matches on Enter.
  var readNavCollections = function () {
    var seen = {};
    var items = [];
    document.querySelectorAll('.sidebar a.nav-link[href*="/c/"]').forEach(function (a) {
      var nameEl = a.querySelector(".nav-name");
      var countEl = a.querySelector(".nav-count");
      var name = nameEl ? nameEl.textContent.trim() : a.textContent.trim();
      var href = a.getAttribute("href");
      if (!name || !href || seen[href]) {
        return;
      }
      seen[href] = true;
      items.push({
        name: name,
        href: href,
        count: countEl ? countEl.textContent.trim() : "",
      });
    });
    return items;
  };
  var hideSearchPanels = function () {
    var suggest = document.getElementById("search-suggest");
    var feedback = document.getElementById("search-feedback");
    var input = document.querySelector(".search input");
    if (suggest) {
      suggest.hidden = true;
      suggest.innerHTML = "";
    }
    if (feedback) {
      feedback.hidden = true;
      feedback.textContent = "";
    }
    if (input) {
      input.setAttribute("aria-expanded", "false");
    }
  };
  var renderSearchSuggestions = function (input) {
    var suggest = document.getElementById("search-suggest");
    var feedback = document.getElementById("search-feedback");
    if (!suggest) {
      return;
    }
    if (feedback) {
      feedback.hidden = true;
      feedback.textContent = "";
    }
    var q = input.value.trim().toLowerCase();
    if (!q) {
      suggest.hidden = true;
      suggest.innerHTML = "";
      input.setAttribute("aria-expanded", "false");
      return;
    }
    var all = readNavCollections();
    var starts = all.filter(function (c) {
      return c.name.toLowerCase().indexOf(q) === 0;
    });
    var contains = all.filter(function (c) {
      var low = c.name.toLowerCase();
      return low.indexOf(q) > 0;
    });
    var matches = starts.concat(contains).slice(0, 8);
    if (!matches.length) {
      suggest.hidden = true;
      suggest.innerHTML = "";
      input.setAttribute("aria-expanded", "false");
      return;
    }
    suggest.innerHTML = "";
    matches.forEach(function (item) {
      var link = document.createElement("a");
      link.className = "search-suggest-item";
      link.setAttribute("role", "option");
      link.setAttribute("href", item.href);
      var nameSpan = document.createElement("span");
      nameSpan.className = "mono";
      nameSpan.textContent = item.name;
      link.appendChild(nameSpan);
      if (item.count) {
        var countSpan = document.createElement("span");
        countSpan.className = "muted small";
        countSpan.textContent = item.count;
        link.appendChild(countSpan);
      }
      suggest.appendChild(link);
    });
    suggest.hidden = false;
    input.setAttribute("aria-expanded", "true");
    positionDropdown(suggest, input);
  };
  document.addEventListener("input", function (event) {
    var input = event.target;
    if (input && input.matches && input.matches(".search input")) {
      renderSearchSuggestions(input);
    }
  });
  document.addEventListener("keydown", function (event) {
    var input = event.target;
    if (!input || !input.matches || !input.matches(".search input")) {
      return;
    }
    var suggest = document.getElementById("search-suggest");
    if (event.key === "Escape") {
      hideSearchPanels();
      return;
    }
    if (!suggest || suggest.hidden) {
      return;
    }
    var options = Array.prototype.slice.call(
      suggest.querySelectorAll(".search-suggest-item")
    );
    if (!options.length) {
      return;
    }
    var idx = options.findIndex(function (el) {
      return el.classList.contains("is-active");
    });
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (idx >= 0) options[idx].classList.remove("is-active");
      options[(idx + 1) % options.length].classList.add("is-active");
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (idx >= 0) options[idx].classList.remove("is-active");
      options[(idx - 1 + options.length) % options.length].classList.add("is-active");
    } else if (event.key === "Enter" && idx >= 0) {
      event.preventDefault();
      var chosen = options[idx].getAttribute("href");
      hideSearchPanels();
      if (chosen) {
        window.location.assign(chosen);
      }
    }
  });
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.matches || !form.matches("form.search")) {
      return;
    }
    var input = form.querySelector("input");
    var feedback = document.getElementById("search-feedback");
    var suggest = document.getElementById("search-suggest");
    if (!input || !feedback) {
      return;
    }
    var text = input.value.trim();
    if (!text) {
      event.preventDefault();
      hideSearchPanels();
      return;
    }
    event.preventDefault();
    if (suggest) {
      suggest.hidden = true;
    }
    var action = form.getAttribute("action") || "/jump";
    var url = action + (action.indexOf("?") < 0 ? "?" : "&") + "go=" + encodeURIComponent(text);
    window
      .fetch(url, { headers: { "X-Jump-Check": "1", Accept: "application/json" } })
      .then(function (resp) {
        return resp.json();
      })
      .then(function (data) {
        if (!data || !data.found) {
          feedback.textContent = "No matching collection or document ID.";
          feedback.hidden = false;
          return;
        }
        window.location.assign(data.url || url);
      })
      .catch(function () {
        window.location.assign(url);
      });
  });
  document.addEventListener("click", function (event) {
    if (!event.target.closest || !event.target.closest(".search-wrap")) {
      hideSearchPanels();
    }
  });

  // Expand all and Collapse all open or close every nested value of the
  // documents shown.
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-toggle-all]");
    if (!button) {
      return;
    }
    var target = document.querySelector(button.getAttribute("data-target"));
    if (!target) {
      return;
    }
    var open = button.getAttribute("data-toggle-all") === "open";
    target.querySelectorAll("details").forEach(function (item) {
      item.open = open;
    });
  });

  // Buttons marked data-copy put the text of another element on the clipboard.
  document.addEventListener("click", function (event) {
    var target = event.target.closest("[data-copy]");
    if (!target) {
      return;
    }
    var source = document.querySelector(target.getAttribute("data-copy"));
    if (!source) {
      return;
    }
    var onCopied = function () {
      target.textContent = "Copied";
      showToast({ tone: "ok", message: "Copied to clipboard", ttl: 3500 });
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(source.textContent).then(onCopied, function () {
        showToast({ tone: "warn", message: "Could not access clipboard.", ttl: 3500 });
      });
    }
  });

  document.addEventListener("click", function (event) {
    if (!event.target.closest("#theme-toggle")) {
      return;
    }
    var root = document.documentElement;
    var current = root.getAttribute("data-theme");
    if (!current) {
      current = window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light";
    }
    var next = current === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    if (typeof window.beanieSyncThemeToggle === "function") {
      window.beanieSyncThemeToggle();
    }
    try {
      localStorage.setItem("beanie-admin-theme", next);
    } catch (error) {
      // the choice then lasts until the page is closed
    }
  });
  document.addEventListener("htmx:afterSettle", function () {
    if (typeof window.beanieSyncThemeToggle === "function") {
      window.beanieSyncThemeToggle();
    }
  });

  // Reusable native <dialog id="admin-dialog"> + #toast-stack for delete,
  // restore, create/duplicate drawer, and bulk actions without leaving the
  // current list or document.
  // Clearing #admin-dialog-body is deferred until after the current event tick
  // so HTMX can finish dispatching sibling HX-Trigger events (admin:toast,
  // admin:refresh-list) on the triggering <form> before it is detached.
  var dialogGeneration = 0;
  var clearDialogBody = function (gen) {
    if (gen !== dialogGeneration) {
      return;
    }
    var body = document.getElementById("admin-dialog-body");
    if (body) {
      body.innerHTML = "";
    }
  };
  var scheduleClearDialog = function () {
    var dialog = document.getElementById("admin-dialog");
    if (dialog) {
      dialog.classList.remove("admin-dialog-drawer");
    }
    var gen = ++dialogGeneration;
    queueMicrotask(function () {
      clearDialogBody(gen);
    });
  };
  var closeDialog = function () {
    var dialog = document.getElementById("admin-dialog");
    if (dialog && dialog.open && typeof dialog.close === "function") {
      dialog.close();
    }
    scheduleClearDialog();
  };
  var adminDialog = document.getElementById("admin-dialog");
  if (adminDialog) {
    adminDialog.addEventListener("close", scheduleClearDialog);
  }
  var isNoSwap = function (event) {
    var xhr = event.detail && event.detail.xhr;
    if (!xhr || typeof xhr.getResponseHeader !== "function") {
      return false;
    }
    var reswap = xhr.getResponseHeader("HX-Reswap");
    return typeof reswap === "string" && reswap.trim().toLowerCase() === "none";
  };
  document.addEventListener("htmx:afterSwap", function (event) {
    if (!event.target || event.target.id !== "admin-dialog-body" || isNoSwap(event)) {
      return;
    }
    // Cancel any pending deferred clear from a prior close so new content
    // swapped into #admin-dialog-body is never wiped during HTMX's settle wait.
    dialogGeneration += 1;
  });
  document.addEventListener("htmx:afterSettle", function (event) {
    if (!event.target || event.target.id !== "admin-dialog-body" || isNoSwap(event)) {
      return;
    }
    var dialog = document.getElementById("admin-dialog");
    if (dialog) {
      var isDrawer = !!event.target.querySelector('[data-dialog-mode="drawer"]');
      dialog.classList.toggle("admin-dialog-drawer", isDrawer);
    }
    if (
      dialog &&
      event.target.innerHTML.trim() &&
      !dialog.open &&
      typeof dialog.showModal === "function"
    ) {
      dialog.showModal();
    }
    var form = event.target.querySelector("#delete-form");
    if (form && form.querySelector("#delete-submit")) {
      chooseDelete(form);
    }
  });
  document.addEventListener("click", function (event) {
    var tabBtn = event.target.closest && event.target.closest("[data-create-tab]");
    if (tabBtn) {
      var drawer = tabBtn.closest("[data-create-drawer]");
      if (drawer) {
        var nextTab = tabBtn.getAttribute("data-create-tab");
        drawer.querySelectorAll("[data-create-tab]").forEach(function (btn) {
          var active = btn.getAttribute("data-create-tab") === nextTab;
          btn.classList.toggle("active", active);
          btn.setAttribute("aria-selected", active ? "true" : "false");
        });
        var modeInput = drawer.querySelector("[data-create-mode]");
        if (modeInput) {
          modeInput.value = nextTab;
        }
        drawer.querySelectorAll("[data-create-panel]").forEach(function (panel) {
          panel.hidden = panel.getAttribute("data-create-panel") !== nextTab;
        });
      }
      return;
    }
    var openTrigger = event.target.closest && event.target.closest("[data-dialog-open]");
    if (openTrigger) {
      var targetDialog = document.getElementById(openTrigger.getAttribute("data-dialog-open"));
      if (targetDialog && !targetDialog.open && typeof targetDialog.showModal === "function") {
        targetDialog.showModal();
      }
      return;
    }
    if (event.target.closest && event.target.closest("[data-dialog-close]")) {
      var nearest = event.target.closest("dialog");
      if (nearest && nearest.id !== "admin-dialog") {
        if (nearest.open && typeof nearest.close === "function") {
          nearest.close();
        }
        return;
      }
      closeDialog();
      return;
    }
    if (event.target && event.target.tagName === "DIALOG" && event.target.open) {
      if (event.target.id === "admin-dialog") {
        closeDialog();
      } else if (typeof event.target.close === "function") {
        event.target.close();
      }
    }
  });
  document.addEventListener("admin:close-dialog", closeDialog);

  var showToast = function (detail) {
    var stack = document.getElementById("toast-stack");
    var opts = detail || {};
    if (!stack || !opts.message) {
      return null;
    }
    var tone = opts.tone || opts.kind || "info";
    var isErr = tone === "err" || tone === "danger";
    var toast = document.createElement("div");
    if (tone === "danger") {
      toast.className = "toast toast-danger toast-err";
    } else if (tone === "err") {
      toast.className = "toast toast-err";
    } else {
      toast.className = "toast toast-" + tone;
    }
    toast.setAttribute("data-toast", "");
    toast.setAttribute("role", isErr ? "alert" : "status");

    var text = document.createElement("span");
    text.className = "toast-message";
    text.textContent = opts.message;
    toast.appendChild(text);

    if (opts.undo_url) {
      var undo = document.createElement("button");
      undo.type = "button";
      undo.className = "btn btn-small toast-undo";
      undo.textContent = opts.undo_label || "Undo";
      undo.setAttribute("data-undo-url", opts.undo_url);
      undo.addEventListener("click", function () {
        undo.disabled = true;
        if (window.htmx) {
          window.htmx
            .ajax("POST", opts.undo_url, {
              source: document.body,
              swap: "none",
            })
            .then(function () {
              if (toast.parentNode) {
                toast.remove();
              }
            });
        }
      });
      toast.appendChild(undo);
    }

    var dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "toast-close";
    dismiss.setAttribute("aria-label", "Dismiss");
    dismiss.textContent = "\u00d7";
    dismiss.addEventListener("click", function () {
      toast.remove();
    });
    toast.appendChild(dismiss);

    stack.appendChild(toast);
    if (window.htmx) {
      window.htmx.process(toast);
    }
    var persist = opts.persist === true || (isErr && typeof opts.ttl !== "number");
    if (!persist) {
      var ttl =
        typeof opts.ttl === "number"
          ? opts.ttl
          : opts.undo_url
            ? 10000
            : tone === "ok"
              ? 3500
              : 6000;
      window.setTimeout(function () {
        if (toast.parentNode) {
          toast.remove();
        }
      }, ttl);
    }
    return toast;
  };
  window.beanieToast = function (kind, message, opts) {
    var payload = { tone: kind || "info", message: message };
    if (opts && typeof opts === "object") {
      Object.keys(opts).forEach(function (k) {
        payload[k] = opts[k];
      });
    }
    return showToast(payload);
  };

  document.addEventListener("admin:toast", function (event) {
    showToast(event.detail);
  });

  document.addEventListener("htmx:responseError", function (event) {
    var xhr = event.detail && event.detail.xhr;
    if (xhr && xhr._beanieToasted) {
      return;
    }
    if (xhr) {
      xhr._beanieToasted = true;
    }
    var status = xhr && typeof xhr.status === "number" ? xhr.status : 0;
    showToast({
      tone: "err",
      message: status ? nonHtmlErrorMessage(status) : "Request failed. Please try again.",
      persist: true,
    });
  });

  document.addEventListener("htmx:sendError", function () {
    showToast({
      tone: "err",
      message: "Network error. Could not reach the server.",
      persist: true,
    });
  });

  var flushServerToast = function () {
    var stack = document.getElementById("toast-stack");
    if (!stack) {
      return;
    }
    var message = stack.getAttribute("data-toast-message");
    if (!message) {
      return;
    }
    var kind = stack.getAttribute("data-toast-kind") || "ok";
    stack.removeAttribute("data-toast-message");
    stack.removeAttribute("data-toast-kind");
    var trimmed = message.trim();
    document
      .querySelectorAll(".notice:not(.notice-danger)")
      .forEach(function (notice) {
        if ((notice.textContent || "").trim() === trimmed) {
          notice.remove();
        }
      });
    showToast({ tone: kind, message: message });
  };
  flushServerToast();
  document.addEventListener("htmx:afterSettle", flushServerToast);

  var applyNavCounts = function (counts) {
    if (!counts || typeof counts !== "object") {
      return;
    }
    Object.keys(counts).forEach(function (name) {
      var el = document.getElementById("nav-count-" + name);
      if (el) {
        el.textContent = String(counts[name]);
      }
    });
  };

  document.addEventListener("htmx:afterSwap", function (event) {
    if (!event.detail || !event.detail.target || event.detail.target.id !== "main") {
      return;
    }
    var xhr = event.detail.xhr;
    if (!xhr || typeof xhr.responseText !== "string") {
      return;
    }
    if (xhr.responseText.indexOf("nav-count-") === -1) {
      return;
    }
    if (typeof DOMParser !== "function") {
      return;
    }
    var parsed = new DOMParser().parseFromString(xhr.responseText, "text/html");
    parsed.querySelectorAll('[id^="nav-count-"]').forEach(function (fresh) {
      var current = document.getElementById(fresh.id);
      if (current) {
        current.textContent = fresh.textContent;
      }
    });
  });

  document.addEventListener("admin:refresh-list", function (event) {
    var detail = event.detail || {};
    if (detail.nav_counts) {
      applyNavCounts(detail.nav_counts);
    }
    if (detail.redirect_url) {
      if (window.htmx) {
        window.htmx
          .ajax("GET", detail.redirect_url, {
            target: "#main",
            select: "#main",
            swap: "outerHTML",
          })
          .then(function () {
            if (window.history && window.history.pushState) {
              window.history.pushState({ htmx: true }, "", detail.redirect_url);
            }
          });
      } else {
        window.location.assign(detail.redirect_url);
      }
      return;
    }
    if (detail.clear_selection) {
      document.querySelectorAll("input.pick, input.pick-all").forEach(function (one) {
        one.checked = false;
      });
      if (document.getElementById("sel-bar")) {
        update();
      }
    }
    if (Array.isArray(detail.removed_ids) && detail.removed_ids.length) {
      var removed = {};
      detail.removed_ids.forEach(function (id) {
        removed[String(id)] = true;
      });
      document.querySelectorAll("[data-doc][data-id]").forEach(function (el) {
        if (!removed[el.getAttribute("data-id")]) {
          return;
        }
        var next = el.nextElementSibling;
        while (next && next.classList.contains("peek-row")) {
          var after = next.nextElementSibling;
          next.remove();
          next = after;
        }
        el.remove();
      });
    }
    if (detail.reload_page && window.htmx) {
      var x = window.scrollX;
      var y = window.scrollY;
      window.htmx
        .ajax("GET", location.pathname + location.search, {
          target: "#main",
          select: "#main",
          swap: "outerHTML",
        })
        .then(function () {
          window.scrollTo(x, y);
        });
    }
  });
})();

// The role form: the collections switch, the presets, the ticks. What the
// role means (the sentences, the matches, the errors) is asked from the
// server on every change.
(function () {
  "use strict";

  function ask(form) {
    // the preview wrapper posts the form to the preview on change; after a
    // change made by this script no event comes, so say it
    (form.querySelector("[data-role-preview]") || form).dispatchEvent(
      new Event("change", { bubbles: true })
    );
  }

  function setCollections(form, value) {
    form.querySelector("[data-collections]").value = value;
    var per = value === "selected";
    var block = form.querySelector("[data-select]");
    block.hidden = !per;
    // what is not the chosen part is not posted: one value for the role
    block.querySelectorAll("textarea").forEach(function (box) {
      box.disabled = !per;
    });
  }

  function fill(form, button) {
    var rights = button.getAttribute("data-rows").split(",").filter(Boolean);
    var needs = button.getAttribute("data-needs") === "1";
    form.querySelectorAll('input[name="all"]').forEach(function (box) {
      box.checked = rights.indexOf(box.value) >= 0;
    });
    form.querySelector("[data-ceiling]").value = button.getAttribute("data-mode");
    var kept = form.querySelector("[data-collections]").value;
    setCollections(form, needs ? "selected" : kept === "non_sensitive" ? kept : "all");
    form.querySelector('input[name="assistant"]').checked = button.getAttribute("data-assistant") === "1";
    var direct = form.querySelector('input[name="notebook"]');
    if (direct) direct.checked = button.getAttribute("data-notebook") === "1";
    var extras = button.getAttribute("data-extra").split(",").filter(Boolean);
    form.querySelectorAll('input[name="extra"]').forEach(function (box) {
      box.checked = extras.indexOf(box.value) >= 0;
    });
    ask(form);
  }

  document.addEventListener("click", function (event) {
    var closeBtn = event.target.closest && event.target.closest("[data-close-drawer]");
    if (closeBtn) {
      var drawer = document.getElementById("schema-field-drawer");
      if (drawer) {
        drawer.innerHTML = "";
      }
      document.querySelectorAll(".schema-fields-card .schema-row.is-active").forEach(function (row) {
        row.classList.remove("is-active");
      });
      return;
    }
    var schemaRow = event.target.closest && event.target.closest(".schema-fields-card .schema-row");
    if (schemaRow) {
      var trigger = schemaRow.querySelector(".schema-dist-trigger");
      if (trigger) {
        document.querySelectorAll(".schema-fields-card .schema-row.is-active").forEach(function (row) {
          row.classList.remove("is-active");
        });
        schemaRow.classList.add("is-active");
        if (!event.target.closest("a, button")) {
          trigger.click();
        }
      }
      return;
    }
    var form = event.target.closest && event.target.closest("[data-role-form]");
    if (!form) return;
    var target = event.target.closest("button");
    if (target && target.hasAttribute("data-preset")) fill(form, target);
  });

  document.addEventListener("change", function (event) {
    var input = event.target;
    var form = input.closest && input.closest("[data-role-form]");
    if (!form || !input.matches) return;
    if (input.matches("[data-collections]")) setCollections(form, input.value);
    // a change by hand leaves the preset behind
    if (input.matches('[name="all"], [name="mode"], [name="collections"], [name="assistant"], [name$="_names"], [name$="_prefixes"]')) {
      form.querySelectorAll("[data-preset]").forEach(function (button) {
        button.classList.remove("on");
        button.setAttribute("aria-pressed", "false");
      });
      var custom = form.querySelector("[data-custom]");
      if (custom) custom.classList.add("on");
    }
  });
})();
