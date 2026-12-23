// Query, Analysis, Notebook & Filter UX: universal Python + JSON/MQL syntax
// highlighting, model/schema-aware autocomplete, live syntax issue highlights,
// searchable field comboboxes, dynamic Join target fields, and typed operators.
(function () {
  "use strict";

  // ------------------------------------------------ syntax highlighting

  var JSON_TOKEN =
    /("(?:\\.|[^"\\])*")(\s*:)?|(\btrue\b|\bfalse\b)|(\bnull\b)|(-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

  var PY_KEYWORDS = {
    and: true,
    as: true,
    assert: true,
    async: true,
    await: true,
    break: true,
    class: true,
    continue: true,
    def: true,
    del: true,
    elif: true,
    else: true,
    except: true,
    finally: true,
    for: true,
    from: true,
    global: true,
    if: true,
    import: true,
    in: true,
    is: true,
    lambda: true,
    nonlocal: true,
    not: true,
    or: true,
    pass: true,
    raise: true,
    return: true,
    try: true,
    while: true,
    with: true,
    yield: true,
  };

  var PY_TOKEN =
    /(#[^\n]*)|((?:[rRbBuUfF]{0,2})(?:"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))|(\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d[\d_]*)?)\b)|(\b[A-Za-z_][A-Za-z0-9_]*\b)/g;

  function tokenizeJson(text) {
    var tokens = [];
    var pos = 0;
    var lastKey = null;
    JSON_TOKEN.lastIndex = 0;
    var match;
    while ((match = JSON_TOKEN.exec(text)) !== null) {
      if (match.index > pos) {
        var gap = text.slice(pos, match.index);
        tokens.push({ cls: null, text: gap });
        if (/[{},[\]]/.test(gap)) {
          lastKey = null;
        }
      }
      if (match[1] !== undefined) {
        var rawStr = match[1];
        var after = match[2] || "";
        if (after) {
          tokens.push({ cls: "syn-key", text: rawStr });
          tokens.push({ cls: null, text: after });
          lastKey = rawStr;
        } else {
          var strCls = "syn-string";
          if (lastKey === '"$oid"') {
            strCls = "syn-id";
          } else if (lastKey === '"$date"') {
            strCls = "syn-date";
          }
          tokens.push({ cls: strCls, text: rawStr });
          lastKey = null;
        }
      } else if (match[3] !== undefined) {
        tokens.push({ cls: "syn-bool", text: match[3] });
        lastKey = null;
      } else if (match[4] !== undefined) {
        tokens.push({ cls: "syn-null", text: match[4] });
        lastKey = null;
      } else {
        var rawNum = match[5];
        var numCls =
          rawNum.indexOf(".") >= 0 ||
          rawNum.indexOf("e") >= 0 ||
          rawNum.indexOf("E") >= 0
            ? "syn-dec"
            : "syn-int";
        tokens.push({ cls: numCls, text: rawNum });
        lastKey = null;
      }
      pos = JSON_TOKEN.lastIndex;
    }
    if (pos < text.length) {
      tokens.push({ cls: null, text: text.slice(pos) });
    }
    return tokens;
  }

  function tokenizePython(text) {
    var tokens = [];
    var pos = 0;
    PY_TOKEN.lastIndex = 0;
    var match;
    while ((match = PY_TOKEN.exec(text)) !== null) {
      if (match.index > pos) {
        tokens.push({ cls: null, text: text.slice(pos, match.index) });
      }
      if (match[1] !== undefined) {
        tokens.push({ cls: "syn-comment", text: match[1] });
      } else if (match[2] !== undefined) {
        tokens.push({ cls: "syn-string", text: match[2] });
      } else if (match[3] !== undefined) {
        var rawNum = match[3];
        var isBase = /^0[xXbBoO]/.test(rawNum);
        var isDec =
          !isBase &&
          (rawNum.indexOf(".") >= 0 ||
            rawNum.indexOf("e") >= 0 ||
            rawNum.indexOf("E") >= 0);
        tokens.push({ cls: isDec ? "syn-dec" : "syn-int", text: rawNum });
      } else {
        var word = match[4];
        var nextCh = text.charAt(PY_TOKEN.lastIndex);
        if (word === "True" || word === "False") {
          tokens.push({ cls: "syn-bool", text: word });
        } else if (word === "None") {
          tokens.push({ cls: "syn-null", text: word });
        } else if (Object.prototype.hasOwnProperty.call(PY_KEYWORDS, word)) {
          tokens.push({ cls: "syn-kw", text: word });
        } else if (/^[A-Z]/.test(word) && /[a-z]/.test(word)) {
          tokens.push({ cls: "syn-class", text: word });
        } else if (nextCh === "(") {
          tokens.push({ cls: "syn-fn", text: word });
        } else {
          tokens.push({ cls: null, text: word });
        }
      }
      pos = PY_TOKEN.lastIndex;
    }
    if (pos < text.length) {
      tokens.push({ cls: null, text: text.slice(pos) });
    }
    return tokens;
  }

  function appendToken(parent, cls, str) {
    if (!str) {
      return;
    }
    if (cls) {
      var span = document.createElement("span");
      span.className = cls;
      span.textContent = str;
      parent.appendChild(span);
    } else {
      parent.appendChild(document.createTextNode(str));
    }
  }

  function renderHighlighted(pre, text, lang, errorLine) {
    var tokens =
      lang === "python" ? tokenizePython(text) : tokenizeJson(text);
    var lines = [[]];
    tokens.forEach(function (tok) {
      var parts = tok.text.split("\n");
      for (var i = 0; i < parts.length; i += 1) {
        if (i > 0) {
          lines.push([]);
        }
        if (parts[i]) {
          lines[lines.length - 1].push({ cls: tok.cls, text: parts[i] });
        }
      }
    });

    var frag = document.createDocumentFragment();
    for (var lineIdx = 0; lineIdx < lines.length; lineIdx += 1) {
      if (lineIdx > 0) {
        frag.appendChild(document.createTextNode("\n"));
      }
      var lineTokens = lines[lineIdx];
      var isErr = errorLine && lineIdx + 1 === errorLine;
      var target = frag;
      if (isErr) {
        var errSpan = document.createElement("span");
        errSpan.className = "syn-err-line";
        frag.appendChild(errSpan);
        target = errSpan;
      }
      if (lineTokens.length === 0 && isErr) {
        target.appendChild(document.createTextNode(" "));
      } else {
        for (var j = 0; j < lineTokens.length; j += 1) {
          appendToken(target, lineTokens[j].cls, lineTokens[j].text);
        }
      }
    }
    if (text.endsWith("\n")) {
      frag.appendChild(document.createTextNode(" "));
    }
    pre.replaceChildren(frag);
  }

  // ------------------------------------------------ live issue checkers

  function lastNonEmptyLine(text) {
    var parts = text.split("\n");
    for (var i = parts.length - 1; i >= 0; i -= 1) {
      if (parts[i].trim() !== "") {
        return i + 1;
      }
    }
    return 1;
  }

  function checkJsonIssue(text) {
    if (!text.trim()) {
      return null;
    }
    try {
      JSON.parse(text);
      return null;
    } catch (err) {
      var msg = (err && err.message) || "Invalid JSON";
      var line = null;
      var lineMatch = msg.match(/\bline\s+(\d+)/i);
      if (lineMatch) {
        line = parseInt(lineMatch[1], 10);
      } else {
        var posMatch = msg.match(/\bposition\s+(\d+)/i);
        if (posMatch) {
          var pos = Math.min(parseInt(posMatch[1], 10), text.length);
          line = text.slice(0, pos).split("\n").length;
        } else {
          line = lastNonEmptyLine(text);
        }
      }
      return {
        line: line || 1,
        message: "Line " + (line || 1) + ": " + msg,
      };
    }
  }

  var PY_BLOCK_HEADER =
    /^(?:(?:async\s+)?(?:def|for|with)\b|class\b|if\b|elif\b|else\b|while\b|try\b|except\b|finally\b)/;

  function stripTrailingPythonComment(line) {
    var quote = null;
    var escaped = false;
    for (var i = 0; i < line.length; i += 1) {
      var ch = line.charAt(i);
      if (quote) {
        if (escaped) {
          escaped = false;
        } else if (ch === "\\") {
          escaped = true;
        } else if (ch === quote) {
          quote = null;
        }
      } else if (ch === "'" || ch === '"') {
        quote = ch;
      } else if (ch === "#") {
        return line.slice(0, i);
      }
    }
    return line;
  }

  function checkPythonIssue(text) {
    if (!text.trim()) {
      return null;
    }
    var stack = [];
    var pairs = { ")": "(", "]": "[", "}": "{" };
    var line = 1;
    var inStr = null; // "'", '"', "'''", '"""'
    var strLine = 1;
    var i = 0;
    while (i < text.length) {
      var ch = text.charAt(i);
      if (inStr) {
        if (ch === "\\" && inStr.length === 1) {
          i += 2;
          continue;
        }
        if (ch === "\n") {
          if (inStr.length === 1) {
            return {
              line: strLine,
              message: "Line " + strLine + ": Unclosed string literal",
            };
          }
          line += 1;
          i += 1;
          continue;
        }
        if (inStr.length === 3 && text.slice(i, i + 3) === inStr) {
          inStr = null;
          i += 3;
          continue;
        }
        if (inStr.length === 1 && ch === inStr) {
          inStr = null;
          i += 1;
          continue;
        }
        if (ch === "\\") {
          i += 2;
          continue;
        }
        i += 1;
        continue;
      }
      if (ch === "#") {
        while (i < text.length && text.charAt(i) !== "\n") {
          i += 1;
        }
        continue;
      }
      if (ch === "\n") {
        line += 1;
        i += 1;
        continue;
      }
      if (ch === "'" || ch === '"') {
        var triple = text.slice(i, i + 3);
        if (triple === "'''" || triple === '"""') {
          inStr = triple;
          strLine = line;
          i += 3;
        } else {
          inStr = ch;
          strLine = line;
          i += 1;
        }
        continue;
      }
      if (ch === "(" || ch === "[" || ch === "{") {
        stack.push({ ch: ch, line: line });
      } else if (ch === ")" || ch === "]" || ch === "}") {
        if (stack.length === 0) {
          return {
            line: line,
            message: "Line " + line + ": Unmatched '" + ch + "'",
          };
        }
        var top = stack.pop();
        if (top.ch !== pairs[ch]) {
          return {
            line: line,
            message:
              "Line " +
              line +
              ": Mismatched '" +
              ch +
              "' for '" +
              top.ch +
              "'",
          };
        }
      }
      i += 1;
    }
    if (inStr) {
      return {
        line: strLine,
        message: "Line " + strLine + ": Unclosed string literal",
      };
    }
    if (stack.length > 0) {
      var unclosed = stack[stack.length - 1];
      return {
        line: unclosed.line,
        message: "Line " + unclosed.line + ": Unclosed '" + unclosed.ch + "'",
      };
    }

    // Lightweight block colon & indentation check for top-level / simple blocks
    var rawLines = text.split("\n");
    var expectIndentFrom = null;
    for (var ln = 0; ln < rawLines.length; ln += 1) {
      var code = stripTrailingPythonComment(rawLines[ln]);
      var trimmed = code.trim();
      if (!trimmed) {
        continue;
      }
      var indent = rawLines[ln].match(/^[ \t]*/)[0].length;
      if (expectIndentFrom !== null) {
        if (indent <= expectIndentFrom) {
          return {
            line: ln + 1,
            message: "Line " + (ln + 1) + ": Expected an indented block",
          };
        }
        expectIndentFrom = null;
      }
      if (PY_BLOCK_HEADER.test(trimmed)) {
        if (trimmed.indexOf(":") < 0) {
          return {
            line: ln + 1,
            message: "Line " + (ln + 1) + ": Expected ':' at end of statement",
          };
        }
        if (trimmed.endsWith(":")) {
          expectIndentFrom = indent;
        }
      }
    }
    return null;
  }

  // ------------------------------------------------ editor sync & issues

  function parseJsonAttr(el, attr) {
    if (!el) {
      return null;
    }
    var raw = el.getAttribute(attr);
    if (!raw) {
      return null;
    }
    try {
      return JSON.parse(raw);
    } catch (_err) {
      return null;
    }
  }

  function editorParts(wrap) {
    var area = wrap.querySelector("textarea.query-editor, textarea.nb-code");
    var pre = wrap.querySelector(
      "pre.query-editor-highlight, pre.code-editor-highlight"
    );
    var lang =
      wrap.getAttribute("data-code-editor") ||
      (wrap.hasAttribute("data-json-editor") ? "json" : "python");
    var context =
      wrap.getAttribute("data-code-context") ||
      (lang === "python" ? "python" : "aggregate");
    var issue =
      wrap.nextElementSibling &&
      wrap.nextElementSibling.classList &&
      wrap.nextElementSibling.classList.contains("editor-issue")
        ? wrap.nextElementSibling
        : null;
    var menu = wrap.querySelector(".ac-menu");
    return {
      area: area,
      pre: pre,
      lang: lang,
      context: context,
      issue: issue,
      menu: menu,
    };
  }

  function syncEditor(wrap) {
    var parts = editorParts(wrap);
    if (!parts.area || !parts.pre) {
      return;
    }
    var issue =
      parts.lang === "python"
        ? checkPythonIssue(parts.area.value)
        : checkJsonIssue(parts.area.value);
    renderHighlighted(
      parts.pre,
      parts.area.value,
      parts.lang,
      issue ? issue.line : null
    );
    parts.pre.scrollTop = parts.area.scrollTop;
    parts.pre.scrollLeft = parts.area.scrollLeft;
    wrap.classList.toggle("has-issue", !!issue);
    if (parts.issue) {
      if (issue) {
        parts.issue.textContent = issue.message;
        parts.issue.hidden = false;
        wrap.style.setProperty("--ac-issue-h", parts.issue.offsetHeight + "px");
      } else {
        parts.issue.textContent = "";
        parts.issue.hidden = true;
        wrap.style.removeProperty("--ac-issue-h");
      }
    }
  }

  // ------------------------------------------------ autocomplete engine

  var BUILTIN_MQL_OPERATORS = [
    "$match",
    "$group",
    "$sort",
    "$limit",
    "$skip",
    "$project",
    "$addFields",
    "$set",
    "$unset",
    "$lookup",
    "$unwind",
    "$count",
    "$facet",
    "$eq",
    "$ne",
    "$gt",
    "$gte",
    "$lt",
    "$lte",
    "$in",
    "$nin",
    "$and",
    "$or",
    "$nor",
    "$not",
    "$exists",
    "$regex",
    "$sum",
    "$avg",
    "$min",
    "$max",
    "$first",
    "$last",
    "$push",
    "$addToSet",
    "$cond",
    "$ifNull",
  ];

  function normalizeItem(entry, defaultKind) {
    if (typeof entry === "string") {
      return {
        label: entry,
        kind: defaultKind || "item",
        detail: "",
        insert: null,
      };
    }
    if (entry && typeof entry === "object" && typeof entry.label === "string") {
      return {
        label: entry.label,
        kind: entry.kind || defaultKind || "item",
        detail: entry.detail || "",
        insert: typeof entry.insert === "string" ? entry.insert : null,
      };
    }
    return null;
  }

  function normalizeList(list, defaultKind) {
    if (!Array.isArray(list)) {
      return [];
    }
    var out = [];
    list.forEach(function (entry) {
      var item = normalizeItem(entry, defaultKind);
      if (item) {
        out.push(item);
      }
    });
    return out;
  }

  function dedupItems(items) {
    var seen = {};
    var out = [];
    items.forEach(function (item) {
      var key = item.label + "\0" + item.kind;
      if (!seen[key]) {
        seen[key] = true;
        out.push(item);
      }
    });
    return out;
  }

  function mergedMqlOperators(catalog) {
    var extra =
      catalog && Array.isArray(catalog.operators)
        ? normalizeList(catalog.operators, "op")
        : [];
    var builtins = BUILTIN_MQL_OPERATORS.map(function (op) {
      return { label: op, kind: "op", detail: "", insert: null };
    });
    return dedupItems(extra.concat(builtins));
  }

  function jsonBraceDepth(text) {
    var depth = 0;
    var inStr = false;
    var escaped = false;
    for (var i = 0; i < text.length; i += 1) {
      var ch = text.charAt(i);
      if (inStr) {
        if (escaped) {
          escaped = false;
        } else if (ch === "\\") {
          escaped = true;
        } else if (ch === '"') {
          inStr = false;
        }
      } else if (ch === '"') {
        inStr = true;
      } else if (ch === "{") {
        depth += 1;
      } else if (ch === "}") {
        depth = Math.max(0, depth - 1);
      }
    }
    return depth;
  }

  function isJsonValuePosition(beforeQuote) {
    var trimmed = beforeQuote.replace(/\s+$/, "");
    return trimmed.charAt(trimmed.length - 1) === ":";
  }

  function completionsCatalogFor(wrap) {
    var holder = wrap.hasAttribute("data-completions")
      ? wrap
      : wrap.closest("[data-completions]");
    return parseJsonAttr(holder, "data-completions");
  }

  function filterCandidates(items, prefix) {
    var lowPrefix = prefix.toLowerCase();
    var exactCase = [];
    var otherCase = [];
    items.forEach(function (item) {
      if (!prefix) {
        exactCase.push(item);
      } else if (item.label.indexOf(prefix) === 0) {
        exactCase.push(item);
      } else if (item.label.toLowerCase().indexOf(lowPrefix) === 0) {
        otherCase.push(item);
      }
    });
    return exactCase.concat(otherCase);
  }

  function isInsidePythonComment(lineBefore) {
    var quote = null;
    var escaped = false;
    for (var i = 0; i < lineBefore.length; i += 1) {
      var ch = lineBefore.charAt(i);
      if (quote) {
        if (escaped) {
          escaped = false;
        } else if (ch === "\\") {
          escaped = true;
        } else if (ch === quote) {
          quote = null;
        }
      } else if (ch === "'" || ch === '"') {
        quote = ch;
      } else if (ch === "#") {
        return true;
      }
    }
    return !!quote;
  }

  function countUnescapedQuotes(str) {
    var count = 0;
    var escaped = false;
    for (var i = 0; i < str.length; i += 1) {
      var ch = str.charAt(i);
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        count += 1;
      }
    }
    return count;
  }

  function jsonContextPools(context, catalog, text) {
    var fields = normalizeList(catalog && catalog.fields, "field");
    if (catalog && catalog.collection_fields) {
      var refCol = text.match(/"collection"\s*:\s*"([^"]+)"/);
      if (
        refCol &&
        Object.prototype.hasOwnProperty.call(
          catalog.collection_fields,
          refCol[1]
        )
      ) {
        fields = dedupItems(
          fields.concat(
            normalizeList(catalog.collection_fields[refCol[1]], "field")
          )
        );
      }
    }
    var fieldRefs = normalizeList(catalog && catalog.field_refs, "field");
    if (!fieldRefs.length && fields.length) {
      fieldRefs = fields.map(function (f) {
        return {
          label: "$" + f.label,
          kind: "field",
          detail: f.detail,
          insert: null,
        };
      });
    }
    var stages = normalizeList(catalog && catalog.stages, "stage");
    var accumulators = normalizeList(catalog && catalog.accumulators, "acc");
    var expressions = normalizeList(catalog && catalog.expressions, "expr");
    var operators =
      context === "update"
        ? normalizeList(catalog && catalog.operators, "update")
        : catalog && Array.isArray(catalog.operators)
          ? normalizeList(catalog.operators, "op")
          : mergedMqlOperators(catalog);
    return {
      fields: fields,
      fieldRefs: fieldRefs,
      stages: stages,
      accumulators: accumulators,
      expressions: expressions,
      operators: operators,
    };
  }

  function computeCompletions(lang, context, text, cursor, catalog, explicit) {
    var before = text.slice(0, cursor);
    var lineStart = before.lastIndexOf("\n") + 1;
    var lineBefore = before.slice(lineStart);

    if (lang === "python") {
      if (!catalog) {
        return null;
      }
      if (isInsidePythonComment(lineBefore)) {
        return null;
      }
      var memberMatch = lineBefore.match(
        /([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]*)$/
      );
      if (memberMatch) {
        var owner = memberMatch[1];
        var memberPrefix = memberMatch[2];
        var pool = [];
        if (
          catalog.models &&
          Object.prototype.hasOwnProperty.call(catalog.models, owner)
        ) {
          pool = pool.concat(normalizeList(catalog.model_methods, "fn"));
          normalizeList(catalog.models[owner], "field").forEach(function (f) {
            if (f.label.indexOf(".") < 0) {
              pool.push(f);
            }
          });
        } else if (
          catalog.helpers &&
          Object.prototype.hasOwnProperty.call(catalog.helpers, owner)
        ) {
          pool = pool.concat(normalizeList(catalog.helpers[owner], "fn"));
        }
        var memberMatches = filterCandidates(dedupItems(pool), memberPrefix);
        if (memberMatches.length === 0) {
          return null;
        }
        return {
          replaceStart: cursor - memberPrefix.length,
          prefix: memberPrefix,
          quoted: false,
          items: memberMatches.slice(0, 40),
        };
      }

      var symMatch = lineBefore.match(
        /(?:^|[^A-Za-z0-9_.])([A-Za-z_][A-Za-z0-9_]*)$/
      );
      if (symMatch || explicit) {
        var symPrefix = symMatch ? symMatch[1] : "";
        var symPool = [];
        if (catalog.models) {
          Object.keys(catalog.models).forEach(function (name) {
            symPool.push({
              label: name,
              kind: "model",
              detail: "Document",
              insert: null,
            });
          });
        }
        symPool = symPool.concat(normalizeList(catalog.globals, "var"));
        symPool = symPool.concat(normalizeList(catalog.keywords, "kw"));
        var symMatches = filterCandidates(dedupItems(symPool), symPrefix);
        if (
          symMatches.length === 0 ||
          (!explicit &&
            symMatches.length === 1 &&
            symMatches[0].label === symPrefix)
        ) {
          return null;
        }
        return {
          replaceStart: cursor - symPrefix.length,
          prefix: symPrefix,
          quoted: false,
          items: symMatches.slice(0, 30),
        };
      }
      return null;
    }

    // JSON / MQL completion (works even without custom data-completions)
    var resolvedContext = (catalog && catalog.context) || context || "aggregate";
    var pools = jsonContextPools(resolvedContext, catalog, text);
    var depth = jsonBraceDepth(before);
    var insideStr = countUnescapedQuotes(lineBefore) % 2 === 1;

    if (insideStr) {
      var colMatch = lineBefore.match(/"collection"\s*:\s*"([A-Za-z0-9_.\-]*)$/);
      if (colMatch && catalog && Array.isArray(catalog.collections)) {
        var colPrefix = colMatch[1];
        var colPool = normalizeList(catalog.collections, "collection");
        var colMatches = filterCandidates(colPool, colPrefix);
        if (
          colMatches.length > 0 &&
          (explicit ||
            !(colMatches.length === 1 && colMatches[0].label === colPrefix))
        ) {
          return {
            replaceStart: cursor - colPrefix.length,
            prefix: colPrefix,
            quoted: true,
            items: colMatches.slice(0, 20),
          };
        }
      }
      var jsonMatch = lineBefore.match(/"(\$?[A-Za-z0-9_.\-]*)$/);
      if (jsonMatch) {
        var jPrefix = jsonMatch[1];
        var quoteStart = cursor - jPrefix.length - 1;
        var inValPos = isJsonValuePosition(before.slice(0, quoteStart));
        var jPool = [];

        if (resolvedContext === "update") {
          if (depth <= 1) {
            jPool = pools.operators;
          } else if (jPrefix.charAt(0) === "$") {
            jPool = pools.operators;
          } else {
            jPool = pools.fields;
          }
        } else if (resolvedContext === "find") {
          if (jPrefix.charAt(0) === "$") {
            jPool = pools.operators;
          } else if (jPrefix.length >= 1) {
            jPool = pools.fields;
          } else if (explicit) {
            jPool = pools.fields.concat(pools.operators);
          }
        } else {
          // aggregate
          if (jPrefix.charAt(0) === "$") {
            jPool = inValPos
              ? pools.fieldRefs
                  .concat(pools.accumulators)
                  .concat(pools.expressions)
                  .concat(pools.stages)
                  .concat(pools.operators)
              : pools.stages
                  .concat(pools.accumulators)
                  .concat(pools.expressions)
                  .concat(pools.operators)
                  .concat(pools.fieldRefs);
          } else if (jPrefix.length >= 1) {
            jPool = pools.fields.concat([
              { label: "collection", kind: "key", detail: "collection name", insert: null },
              { label: "pipeline", kind: "key", detail: "aggregation stages", insert: null },
            ]);
          } else if (explicit) {
            jPool = inValPos
              ? pools.fieldRefs
                  .concat(pools.fields)
                  .concat(pools.expressions)
                  .concat(pools.accumulators)
              : depth <= 1
                ? pools.stages.concat(pools.fields).concat(pools.operators)
                : pools.fields
                    .concat(pools.operators)
                    .concat(pools.accumulators)
                    .concat(pools.stages)
                    .concat(pools.fieldRefs);
          }
        }

        if (!explicit && jPrefix.length === 0) {
          if (resolvedContext === "update" && depth >= 2) {
            // Show writable fields right after opening quote inside {"$set": {"
          } else {
            return null;
          }
        }

        var jMatches = filterCandidates(dedupItems(jPool), jPrefix);
        if (
          jMatches.length === 0 ||
          (!explicit &&
            jMatches.length === 1 &&
            jMatches[0].label === jPrefix)
        ) {
          return null;
        }
        return {
          replaceStart: cursor - jPrefix.length,
          prefix: jPrefix,
          quoted: true,
          items: jMatches.slice(0, 40),
        };
      }
      return null;
    }

    var bareOpMatch = lineBefore.match(/(?:^|[\s{[,:])(\$[A-Za-z0-9_]*)$/);
    if (bareOpMatch) {
      var barePrefix = bareOpMatch[1];
      var opPool =
        resolvedContext === "update"
          ? pools.operators
          : resolvedContext === "find"
            ? pools.operators
            : pools.stages
                .concat(pools.accumulators)
                .concat(pools.expressions)
                .concat(pools.operators)
                .concat(pools.fieldRefs);
      var opMatches = filterCandidates(dedupItems(opPool), barePrefix);
      if (
        opMatches.length === 0 ||
        (!explicit &&
          opMatches.length === 1 &&
          opMatches[0].label === barePrefix)
      ) {
        return null;
      }
      return {
        replaceStart: cursor - barePrefix.length,
        prefix: barePrefix,
        quoted: false,
        items: opMatches.slice(0, 30),
      };
    }

    if (explicit) {
      var explicitPool = [];
      if (resolvedContext === "update") {
        explicitPool = depth <= 1 ? pools.operators : pools.fields;
      } else if (resolvedContext === "find") {
        explicitPool = pools.fields.concat(pools.operators);
      } else {
        explicitPool =
          depth <= 1
            ? pools.stages.concat(pools.fields).concat(pools.operators)
            : pools.fields
                .concat(pools.operators)
                .concat(pools.accumulators)
                .concat(pools.stages)
                .concat(pools.fieldRefs);
      }
      var explicitItems = dedupItems(explicitPool);
      if (explicitItems.length > 0) {
        return {
          replaceStart: cursor,
          prefix: "",
          quoted: false,
          items: explicitItems.slice(0, 40),
        };
      }
    }
    return null;
  }

  function closeAutocomplete(wrap) {
    var menu = wrap ? wrap.querySelector(".ac-menu") : null;
    if (menu) {
      menu.hidden = true;
      menu.replaceChildren();
    }
    if (wrap) {
      wrap._acState = null;
    }
  }

  function closeAllAutocompletes(except) {
    document
      .querySelectorAll("[data-code-editor], [data-json-editor]")
      .forEach(function (wrap) {
        if (wrap !== except) {
          closeAutocomplete(wrap);
        }
      });
  }

  function renderLabelWithPrefix(parent, label, prefix) {
    if (prefix && label.toLowerCase().indexOf(prefix.toLowerCase()) === 0) {
      var mark = document.createElement("mark");
      mark.className = "ac-match";
      mark.textContent = label.slice(0, prefix.length);
      parent.appendChild(mark);
      if (label.length > prefix.length) {
        parent.appendChild(document.createTextNode(label.slice(prefix.length)));
      }
    } else {
      parent.textContent = label;
    }
  }

  function updateAutocomplete(wrap, explicit) {
    var parts = editorParts(wrap);
    if (!parts.area || !parts.menu) {
      return;
    }
    if (parts.area.selectionStart !== parts.area.selectionEnd) {
      closeAutocomplete(wrap);
      return;
    }
    var catalog = completionsCatalogFor(wrap);
    var res = computeCompletions(
      parts.lang,
      parts.context,
      parts.area.value,
      parts.area.selectionStart,
      catalog,
      !!explicit
    );
    if (!res || !res.items.length) {
      closeAutocomplete(wrap);
      return;
    }
    wrap._acState = {
      replaceStart: res.replaceStart,
      cursor: parts.area.selectionStart,
      quoted: !!res.quoted,
      items: res.items,
    };
    var frag = document.createDocumentFragment();
    res.items.forEach(function (item, index) {
      var li = document.createElement("li");
      li.className = "ac-option" + (index === 0 ? " is-active" : "");
      li.setAttribute("role", "option");
      li.setAttribute("data-value", item.insert || item.label);
      var kindSpan = document.createElement("span");
      kindSpan.className = "ac-kind ac-kind-" + item.kind;
      kindSpan.textContent = item.kind;
      var labelSpan = document.createElement("span");
      labelSpan.className = "ac-label";
      renderLabelWithPrefix(labelSpan, item.label, res.prefix || "");
      li.appendChild(kindSpan);
      li.appendChild(labelSpan);
      if (item.detail) {
        var detailSpan = document.createElement("span");
        detailSpan.className = "ac-detail";
        detailSpan.textContent = item.detail;
        li.appendChild(detailSpan);
      }
      frag.appendChild(li);
    });
    parts.menu.replaceChildren(frag);
    parts.menu.classList.remove("drop-up", "drop-right");
    parts.menu.hidden = false;
    positionAutocompleteAtCaret(wrap, parts.area, parts.menu);
  }

  var _charWidthCache = {};

  function measureCharWidth(cs) {
    var font =
      (cs.fontWeight || "400") +
      " " +
      (cs.fontSize || "13px") +
      " " +
      (cs.fontFamily || "monospace");
    if (_charWidthCache[font]) {
      return _charWidthCache[font];
    }
    var width = (parseFloat(cs.fontSize) || 13) * 0.6;
    try {
      var canvas = document.createElement("canvas");
      var ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.font = font;
        var measured = ctx.measureText("M").width;
        if (measured > 0) {
          width = measured;
        }
      }
    } catch (_err) {
      // Fallback to 0.6em when canvas measurement is unavailable.
    }
    _charWidthCache[font] = width;
    return width;
  }

  function positionAutocompleteAtCaret(wrap, area, menu) {
    var pos = area.selectionStart || 0;
    var before = area.value.slice(0, pos);
    var lines = before.split("\n");
    var row = lines.length - 1;
    var col = lines[row].length;
    var cs = window.getComputedStyle(area);
    var fontSize = parseFloat(cs.fontSize) || 13;
    var lineHeight = parseFloat(cs.lineHeight) || fontSize * 1.55;
    var padTop = parseFloat(cs.paddingTop) || 0;
    var padLeft = parseFloat(cs.paddingLeft) || 0;
    var charW = measureCharWidth(cs);
    var caretTop =
      area.offsetTop + padTop + (row + 1) * lineHeight - area.scrollTop + 4;
    var caretLeft = area.offsetLeft + padLeft + col * charW - area.scrollLeft;
    var wrapRect = wrap.getBoundingClientRect();
    var menuW = menu.offsetWidth || 280;
    var menuH = menu.offsetHeight || 200;
    var maxLeft = Math.max(0, window.innerWidth - wrapRect.left - menuW - 12);
    var left = Math.max(0, Math.min(caretLeft, maxLeft));
    var top = caretTop;
    if (wrapRect.top + top + menuH > window.innerHeight - 12) {
      var above =
        area.offsetTop + padTop + row * lineHeight - area.scrollTop - menuH - 4;
      if (wrapRect.top + above >= 8) {
        top = above;
      }
    }
    menu.style.setProperty("--ac-top", Math.round(top) + "px");
    menu.style.setProperty("--ac-left", Math.round(left) + "px");
  }

  function acceptAutocomplete(wrap, value) {
    var parts = editorParts(wrap);
    var state = wrap._acState;
    if (!parts.area || !state) {
      return;
    }
    var text = parts.area.value;
    var before = text.slice(0, state.replaceStart);
    var after = text.slice(state.cursor);
    var inserted = value;
    if (parts.lang !== "python" && !state.quoted) {
      var hasOpenQuote = before.endsWith('"');
      var hasCloseQuote = after.charAt(0) === '"';
      inserted =
        (hasOpenQuote ? "" : '"') + value + (hasCloseQuote ? "" : '"');
    }
    parts.area.value = before + inserted + after;
    var nextPos = before.length + inserted.length;
    parts.area.selectionStart = nextPos;
    parts.area.selectionEnd = nextPos;
    closeAutocomplete(wrap);
    syncEditor(wrap);
    parts.area.focus();
  }

  function moveAcActive(menu, delta) {
    var items = Array.prototype.slice.call(menu.querySelectorAll(".ac-option"));
    if (!items.length) {
      return;
    }
    var idx = items.findIndex(function (el) {
      return el.classList.contains("is-active");
    });
    if (idx >= 0) {
      items[idx].classList.remove("is-active");
    }
    var next =
      idx < 0
        ? delta > 0
          ? 0
          : items.length - 1
        : (idx + delta + items.length) % items.length;
    items[next].classList.add("is-active");
    if (typeof items[next].scrollIntoView === "function") {
      items[next].scrollIntoView({ block: "nearest" });
    }
  }

  function applySmartEnter(area, lang) {
    var start = area.selectionStart;
    var end = area.selectionEnd;
    var text = area.value;
    var lineStart = text.lastIndexOf("\n", start - 1) + 1;
    var lineBefore = text.slice(lineStart, start);
    var baseIndent = lineBefore.match(/^[ \t]*/)[0];
    var trimmedBefore = lineBefore.trim();
    var step = lang === "python" ? "    " : "  ";
    var prevCh = trimmedBefore.charAt(trimmedBefore.length - 1);
    var nextCh = text.charAt(end);
    var isPair =
      start === end &&
      ((prevCh === "{" && nextCh === "}") ||
        (prevCh === "[" && nextCh === "]") ||
        (lang === "python" && prevCh === "(" && nextCh === ")"));
    if (isPair) {
      var mid = "\n" + baseIndent + step + "\n" + baseIndent;
      area.value = text.slice(0, start) + mid + text.slice(end);
      var midPos = start + 1 + baseIndent.length + step.length;
      area.selectionStart = midPos;
      area.selectionEnd = midPos;
      return;
    }
    var opensBlock =
      lang === "python"
        ? prevCh === ":" || prevCh === "(" || prevCh === "[" || prevCh === "{"
        : prevCh === "{" || prevCh === "[";
    var insert = "\n" + baseIndent + (opensBlock ? step : "");
    area.value = text.slice(0, start) + insert + text.slice(end);
    var nextPos = start + insert.length;
    area.selectionStart = nextPos;
    area.selectionEnd = nextPos;
  }

  function applySmartTab(area, lang, dedent) {
    var start = area.selectionStart;
    var end = area.selectionEnd;
    var text = area.value;
    var step = lang === "python" ? "    " : "  ";
    var stepLen = step.length;
    if (!dedent && start === end) {
      area.value = text.slice(0, start) + step + text.slice(end);
      area.selectionStart = start + stepLen;
      area.selectionEnd = start + stepLen;
      return;
    }
    var lineStart = text.lastIndexOf("\n", start - 1) + 1;
    var lineEnd = text.indexOf("\n", end);
    if (lineEnd < 0) {
      lineEnd = text.length;
    }
    var block = text.slice(lineStart, lineEnd);
    var lines = block.split("\n");
    var firstDelta = 0;
    var totalDelta = 0;
    var updated = lines.map(function (line, idx) {
      if (dedent) {
        var removed = 0;
        if (line.indexOf(step) === 0) {
          removed = stepLen;
        } else if (line.charAt(0) === "\t") {
          removed = 1;
        } else {
          var spaces = line.match(/^ +/);
          if (spaces) {
            removed = Math.min(spaces[0].length, stepLen);
          }
        }
        if (idx === 0) {
          firstDelta = -removed;
        }
        totalDelta -= removed;
        return line.slice(removed);
      }
      if (idx === 0) {
        firstDelta = stepLen;
      }
      totalDelta += stepLen;
      return step + line;
    });
    area.value = text.slice(0, lineStart) + updated.join("\n") + text.slice(lineEnd);
    area.selectionStart = Math.max(lineStart, start + firstDelta);
    area.selectionEnd = Math.max(area.selectionStart, end + totalDelta);
  }

  function applyAutoPairOrSkip(area, lang, key) {
    var start = area.selectionStart;
    var end = area.selectionEnd;
    if (start !== end) {
      return false;
    }
    var text = area.value;
    var lineStart = text.lastIndexOf("\n", start - 1) + 1;
    var lineBefore = text.slice(lineStart, start);
    var prevCh = start > 0 ? text.charAt(start - 1) : "";
    var nextCh = text.charAt(start);

    // Backspace inside empty pair deletes both characters
    if (key === "Backspace") {
      var isEmptyPair =
        (prevCh === "{" && nextCh === "}") ||
        (prevCh === "[" && nextCh === "]") ||
        (prevCh === '"' && nextCh === '"') ||
        (lang === "python" && prevCh === "(" && nextCh === ")");
      if (!isEmptyPair) {
        return false;
      }
      area.value = text.slice(0, start - 1) + text.slice(start + 1);
      area.selectionStart = start - 1;
      area.selectionEnd = start - 1;
      return true;
    }

    // Smart skip-over for closing brackets/parens
    if (
      (key === "}" || key === "]" || (lang === "python" && key === ")")) &&
      nextCh === key
    ) {
      area.selectionStart = start + 1;
      area.selectionEnd = start + 1;
      return true;
    }

    // Quote auto-close and smart skip-over
    if (key === '"') {
      var oddQuotes = countUnescapedQuotes(lineBefore) % 2 === 1;
      if (nextCh === '"' && oddQuotes) {
        area.selectionStart = start + 1;
        area.selectionEnd = start + 1;
        return true;
      }
      if (!oddQuotes && !/[A-Za-z0-9_"]/.test(nextCh)) {
        area.value = text.slice(0, start) + '""' + text.slice(start);
        area.selectionStart = start + 1;
        area.selectionEnd = start + 1;
        return true;
      }
      return false;
    }

    // Opening bracket/brace/paren auto-close
    var closeMap = lang === "python" ? { "{": "}", "[": "]", "(": ")" } : { "{": "}", "[": "]" };
    if (Object.prototype.hasOwnProperty.call(closeMap, key)) {
      var inStringOrComment =
        lang === "python"
          ? isInsidePythonComment(lineBefore)
          : countUnescapedQuotes(lineBefore) % 2 === 1;
      if (inStringOrComment || /[A-Za-z0-9_]/.test(nextCh)) {
        return false;
      }
      area.value = text.slice(0, start) + key + closeMap[key] + text.slice(start);
      area.selectionStart = start + 1;
      area.selectionEnd = start + 1;
      return true;
    }
    return false;
  }

  function enhanceEditors() {
    document
      .querySelectorAll("[data-code-editor], [data-json-editor]")
      .forEach(function (wrap) {
        if (wrap.classList.contains("is-enhanced")) {
          return;
        }
        var parts = editorParts(wrap);
        if (!parts.area || !parts.pre) {
          return;
        }
        wrap.classList.add("is-enhanced");
        syncEditor(wrap);
        parts.area.addEventListener("input", function () {
          syncEditor(wrap);
          updateAutocomplete(wrap, false);
        });
        parts.area.addEventListener("scroll", function () {
          parts.pre.scrollTop = parts.area.scrollTop;
          parts.pre.scrollLeft = parts.area.scrollLeft;
        });
        parts.area.addEventListener("blur", function () {
          closeAutocomplete(wrap);
        });
        parts.area.addEventListener("keydown", function (event) {
          if (
            (event.ctrlKey || event.metaKey) &&
            (event.code === "Space" || event.key === " ") &&
            !event.altKey
          ) {
            event.preventDefault();
            event.stopPropagation();
            updateAutocomplete(wrap, true);
            return;
          }
          var menuOpen = parts.menu && !parts.menu.hidden;
          if (menuOpen) {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              moveAcActive(parts.menu, 1);
              return;
            }
            if (event.key === "ArrowUp") {
              event.preventDefault();
              moveAcActive(parts.menu, -1);
              return;
            }
            if (
              (event.key === "Enter" &&
                !event.shiftKey &&
                !event.ctrlKey &&
                !event.metaKey) ||
              (event.key === "Tab" && !event.shiftKey)
            ) {
              var active = parts.menu.querySelector(".ac-option.is-active");
              if (active) {
                event.preventDefault();
                event.stopPropagation();
                acceptAutocomplete(
                  wrap,
                  active.getAttribute("data-value") || active.textContent
                );
                return;
              }
            }
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              closeAutocomplete(wrap);
              return;
            }
          }
          if (
            !event.ctrlKey &&
            !event.metaKey &&
            !event.altKey &&
            applyAutoPairOrSkip(parts.area, parts.lang, event.key)
          ) {
            event.preventDefault();
            syncEditor(wrap);
            updateAutocomplete(wrap, false);
            return;
          }
          if (
            event.key === "Enter" &&
            !event.shiftKey &&
            !event.ctrlKey &&
            !event.metaKey &&
            !event.altKey
          ) {
            event.preventDefault();
            applySmartEnter(parts.area, parts.lang);
            closeAutocomplete(wrap);
            syncEditor(wrap);
          } else if (
            event.key === "Tab" &&
            !event.ctrlKey &&
            !event.metaKey &&
            !event.altKey
          ) {
            event.preventDefault();
            applySmartTab(parts.area, parts.lang, event.shiftKey);
            closeAutocomplete(wrap);
            syncEditor(wrap);
          }
        });
      });
  }

  function enhanceReadOnlyBlocks() {
    document.querySelectorAll("[data-highlight]").forEach(function (el) {
      if (el.querySelector(".syn-kw, .syn-key, .syn-string, .syn-int, .syn-comment, .syn-bool, .syn-null, .syn-fn, .syn-class")) {
        return;
      }
      var lang = el.getAttribute("data-highlight");
      if (lang === "python" || lang === "json") {
        renderHighlighted(el, el.textContent || "", lang, null);
      }
    });
  }

  // ------------------------------------------------ searchable field combobox

  function joinFieldsFor(form) {
    var map = parseJsonAttr(form, "data-join-fields");
    if (!map) {
      return [];
    }
    var select = form.querySelector("[data-join-collection]");
    var name = select ? select.value : "";
    var items = map[name];
    return Array.isArray(items) ? items : [];
  }

  function optionsForCombo(combo) {
    if (combo.getAttribute("data-combo-role") === "join-there") {
      var form = combo.closest("form");
      return form ? joinFieldsFor(form) : [];
    }
    var listId = combo.getAttribute("data-combo-list");
    if (!listId) {
      return [];
    }
    var dl = document.getElementById(listId);
    if (!dl) {
      return [];
    }
    var out = [];
    dl.querySelectorAll("option").forEach(function (opt) {
      var v = opt.getAttribute("value");
      if (v !== null && v !== "") {
        out.push(v);
      }
    });
    return out;
  }

  function closeAllCombos(except) {
    document.querySelectorAll("[data-combo]").forEach(function (combo) {
      if (combo === except) {
        return;
      }
      var list = combo.querySelector(".combo-list");
      var input = combo.querySelector(".combo-input");
      if (list) {
        list.hidden = true;
      }
      if (input) {
        input.setAttribute("aria-expanded", "false");
      }
    });
  }

  function openCombo(combo, showAll) {
    var input = combo.querySelector(".combo-input");
    var list = combo.querySelector(".combo-list");
    if (!input || !list) {
      return;
    }
    closeAllCombos(combo);
    var all = optionsForCombo(combo);
    var current = input.value.trim();
    var query = current.toLowerCase();
    var filtered;
    if (showAll || !query) {
      filtered = all;
    } else {
      var prefix = [];
      var substr = [];
      all.forEach(function (item) {
        var low = item.toLowerCase();
        if (low.indexOf(query) === 0) {
          prefix.push(item);
        } else if (low.indexOf(query) > 0) {
          substr.push(item);
        }
      });
      filtered = prefix.concat(substr);
    }
    var frag = document.createDocumentFragment();
    if (filtered.length === 0) {
      var empty = document.createElement("li");
      empty.className = "combo-empty";
      empty.textContent = "No matching fields";
      frag.appendChild(empty);
    } else {
      filtered.forEach(function (item) {
        var li = document.createElement("li");
        li.className = "combo-option mono";
        if (item === current) {
          li.classList.add("is-selected");
        }
        li.setAttribute("role", "option");
        li.setAttribute("data-value", item);
        li.title = item;
        li.textContent = item;
        frag.appendChild(li);
      });
    }
    list.replaceChildren(frag);
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    if (typeof window.beaniePositionDropdown === "function") {
      window.beaniePositionDropdown(list, combo);
    }
  }

  function chooseComboOption(combo, value) {
    var input = combo.querySelector(".combo-input");
    var list = combo.querySelector(".combo-list");
    if (!input) {
      return;
    }
    input.value = value;
    if (list) {
      list.hidden = true;
    }
    input.setAttribute("aria-expanded", "false");
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function moveActive(list, delta) {
    var items = Array.prototype.slice.call(
      list.querySelectorAll(".combo-option")
    );
    if (!items.length) {
      return;
    }
    var idx = items.findIndex(function (el) {
      return el.classList.contains("is-active");
    });
    if (idx >= 0) {
      items[idx].classList.remove("is-active");
    }
    var next =
      idx < 0
        ? delta > 0
          ? 0
          : items.length - 1
        : (idx + delta + items.length) % items.length;
    items[next].classList.add("is-active");
    if (typeof items[next].scrollIntoView === "function") {
      items[next].scrollIntoView({ block: "nearest" });
    }
  }

  // ----------------------------------------- type-dependent filter operators

  function syncFormOps(form) {
    var select = form.querySelector("[data-op-select]");
    if (!select) {
      return;
    }
    if (!select._beanieAllOps) {
      select._beanieAllOps = Array.prototype.map.call(
        select.options,
        function (opt) {
          return { value: opt.value, label: opt.textContent };
        }
      );
    }
    var fieldInput = form.querySelector('input[name="field"], input[name="a1"]');
    var fieldName = fieldInput ? fieldInput.value.trim() : "";
    var map = parseJsonAttr(form, "data-field-ops") || {};
    var allowed =
      fieldName && Object.prototype.hasOwnProperty.call(map, fieldName)
        ? map[fieldName]
        : null;
    var previous = select.value;
    var frag = document.createDocumentFragment();
    var kept = false;
    select._beanieAllOps.forEach(function (item) {
      if (allowed && allowed.indexOf(item.value) < 0) {
        return;
      }
      var opt = document.createElement("option");
      opt.value = item.value;
      opt.textContent = item.label;
      if (item.value === previous) {
        opt.selected = true;
        kept = true;
      }
      frag.appendChild(opt);
    });
    select.replaceChildren(frag);
    if (!kept && select.options.length > 0) {
      select.selectedIndex = 0;
    }
    syncDateFieldHint(form, fieldName, select.value);
  }

  function syncDateFieldHint(form, fieldName, opValue) {
    var valInput = form.querySelector('input[name="a3"], input[name="value"]');
    if (!valInput) {
      return;
    }
    if (valInput._beanieDefaultPlaceholder === undefined) {
      valInput._beanieDefaultPlaceholder = valInput.getAttribute("placeholder") || "";
    }
    var dateFields = parseJsonAttr(form, "data-date-fields");
    var isDate =
      Array.isArray(dateFields) &&
      fieldName !== "" &&
      dateFields.indexOf(fieldName) >= 0;
    var needsValue = opValue !== "exists" && opValue !== "missing";
    var picker = form.querySelector("input.date-pick");
    if (isDate && needsValue) {
      valInput.placeholder = "YYYY-MM-DD or 2025";
      if (picker) {
        picker.hidden = false;
        var current = valInput.value.trim();
        if (/^\d{4}-\d{2}-\d{2}/.test(current)) {
          picker.value = current.slice(0, 10);
        }
      }
    } else {
      valInput.placeholder = valInput._beanieDefaultPlaceholder;
      if (picker) {
        picker.hidden = true;
      }
    }
  }

  function syncAllFilterForms() {
    document.querySelectorAll("form[data-field-ops]").forEach(syncFormOps);
  }

  // ------------------------------------------------ delegated event handlers

  document.addEventListener("focusin", function (event) {
    var input = event.target;
    var activeCombo =
      input && input.closest ? input.closest("[data-combo]") : null;
    closeAllCombos(activeCombo);
    if (input && input.matches && input.matches(".combo-input") && activeCombo) {
      openCombo(activeCombo, true);
    }
  });

  document.addEventListener("focusout", function (event) {
    var input = event.target;
    if (!input || !input.matches || !input.matches(".combo-input")) {
      return;
    }
    var combo = input.closest("[data-combo]");
    var next = event.relatedTarget;
    if (combo && next && combo.contains(next)) {
      return;
    }
    closeAllCombos(null);
  });

  document.addEventListener("click", function (event) {
    var stepCancel =
      event.target.closest && event.target.closest("[data-step-cancel]");
    if (stepCancel) {
      var editorDetails = stepCancel.closest("details.step-editor");
      if (editorDetails) {
        editorDetails.open = false;
      }
      return;
    }
    var editableCard =
      event.target.closest && event.target.closest(".step-card-editable");
    if (
      editableCard &&
      !event.target.closest(".step-x") &&
      !event.target.closest("details.step-editor")
    ) {
      var cardEditor = editableCard.querySelector("details.step-editor");
      if (cardEditor) {
        cardEditor.open = !cardEditor.open;
      }
      return;
    }
    var acOpt = event.target.closest && event.target.closest(".ac-option");
    if (acOpt) {
      var acWrap = acOpt.closest("[data-code-editor], [data-json-editor]");
      if (acWrap) {
        event.preventDefault();
        event.stopPropagation();
        acceptAutocomplete(
          acWrap,
          acOpt.getAttribute("data-value") || acOpt.textContent
        );
      }
      return;
    }
    var opt = event.target.closest && event.target.closest(".combo-option");
    if (opt) {
      var optCombo = opt.closest("[data-combo]");
      if (optCombo) {
        event.preventDefault();
        event.stopPropagation();
        chooseComboOption(
          optCombo,
          opt.getAttribute("data-value") || opt.textContent
        );
      }
      return;
    }
    var toggle =
      event.target.closest && event.target.closest(".combo-toggle");
    if (toggle) {
      var combo = toggle.closest("[data-combo]");
      if (!combo) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      var list = combo.querySelector(".combo-list");
      var input = combo.querySelector(".combo-input");
      if (list && !list.hidden) {
        list.hidden = true;
        if (input) {
          input.setAttribute("aria-expanded", "false");
        }
      } else {
        openCombo(combo, true);
        if (input) {
          input.focus();
        }
      }
      return;
    }
    var input = event.target.closest && event.target.closest(".combo-input");
    if (input) {
      var owner = input.closest("[data-combo]");
      if (owner) {
        openCombo(owner, true);
      }
      return;
    }
    if (!event.target.closest || !event.target.closest("[data-combo]")) {
      closeAllCombos(null);
    }
    if (
      !event.target.closest ||
      !event.target.closest("[data-code-editor], [data-json-editor]")
    ) {
      closeAllAutocompletes(null);
    }
  });

  document.addEventListener("mousedown", function (event) {
    var opt =
      event.target.closest &&
      event.target.closest(".combo-option, .ac-option");
    if (!opt) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
  });

  document.addEventListener("input", function (event) {
    var target = event.target;
    if (!target || !target.matches) {
      return;
    }
    if (target.matches(".combo-input")) {
      var combo = target.closest("[data-combo]");
      if (combo) {
        openCombo(combo, false);
      }
    }
    if (target.matches("input.date-pick")) {
      var pickForm = target.closest("form");
      var textInput =
        pickForm &&
        pickForm.querySelector('input[name="a3"], input[name="value"]');
      if (textInput && target.value) {
        textInput.value = target.value;
        textInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
      return;
    }
    var form = target.closest("form[data-field-ops]");
    if (
      form &&
      target.matches('input[name="field"], input[name="a1"], [data-op-select]')
    ) {
      syncFormOps(form);
    }
  });

  function syncShowAxes(form) {
    if (!form) {
      return;
    }
    var select = form.querySelector("[data-show-select]");
    if (!select) {
      return;
    }
    var kind = select.value;
    var xAxis = form.querySelector('[data-show-axis="x"]');
    var yAxis = form.querySelector('[data-show-axis="y"]');
    var valAxis = form.querySelector('[data-show-axis="value"]');
    if (xAxis) {
      xAxis.hidden = kind === "table";
    }
    if (yAxis) {
      yAxis.hidden = kind === "table" || kind === "histogram";
    }
    if (valAxis) {
      valAxis.hidden = kind !== "heatmap";
    }
  }

  document.querySelectorAll("form[data-show-form]").forEach(syncShowAxes);

  document.addEventListener("change", function (event) {
    var target = event.target;
    if (!target || !target.matches) {
      return;
    }
    if (target.matches("[data-show-select]")) {
      syncShowAxes(target.closest("form[data-show-form]"));
      return;
    }
    if (target.matches("[data-join-collection]")) {
      var joinForm = target.closest("form[data-join-fields]");
      if (!joinForm) {
        return;
      }
      var thereCombo = joinForm.querySelector('[data-combo-role="join-there"]');
      if (!thereCombo) {
        return;
      }
      var thereInput = thereCombo.querySelector(".combo-input");
      var fields = joinFieldsFor(joinForm);
      if (
        thereInput &&
        thereInput.value.trim() &&
        fields.indexOf(thereInput.value.trim()) < 0
      ) {
        thereInput.value = "";
      }
      var list = thereCombo.querySelector(".combo-list");
      if (list && !list.hidden) {
        openCombo(thereCombo, true);
      }
      return;
    }
    if (target.matches("input.date-pick")) {
      var pickForm = target.closest("form");
      var textInput =
        pickForm &&
        pickForm.querySelector('input[name="a3"], input[name="value"]');
      if (textInput && target.value) {
        textInput.value = target.value;
        textInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
      return;
    }
    var form = target.closest("form[data-field-ops]");
    if (
      form &&
      target.matches('input[name="field"], input[name="a1"], [data-op-select]')
    ) {
      syncFormOps(form);
    }
  });

  document.addEventListener(
    "keydown",
    function (event) {
      var target = event.target;
      if (!target || !target.matches || !target.matches(".combo-input")) {
        return;
      }
      var combo = target.closest("[data-combo]");
      if (!combo) {
        return;
      }
      var list = combo.querySelector(".combo-list");
      if (!list) {
        return;
      }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (list.hidden) {
          openCombo(combo, true);
        }
        moveActive(list, 1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) {
          openCombo(combo, true);
        }
        moveActive(list, -1);
      } else if (event.key === "Enter" && !list.hidden) {
        var active = list.querySelector(".combo-option.is-active");
        if (active) {
          event.preventDefault();
          chooseComboOption(
            combo,
            active.getAttribute("data-value") || active.textContent
          );
        }
      } else if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        event.stopPropagation();
        list.hidden = true;
        target.setAttribute("aria-expanded", "false");
      }
    },
    true
  );

  function init() {
    enhanceEditors();
    enhanceReadOnlyBlocks();
    syncAllFilterForms();
  }

  init();
  document.addEventListener("htmx:afterSwap", init);
  document.addEventListener("htmx:afterSettle", init);
})();
