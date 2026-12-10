(function () {
  "use strict";

  const langPill = document.getElementById("clEdLangPill");
  const diffPill = document.getElementById("clEdDiffPill");
  const resetBtn = document.getElementById("clEdResetBtn");
  const syncState = document.getElementById("clEdSyncState");
  const gutterEl = document.getElementById("clEdGutter");
  const hiEl = document.getElementById("clEdHighlight");
  const hiCode = hiEl ? hiEl.querySelector("code") : null;
  const inputEl = document.getElementById("clEdInput");

  let currentProblemId = "";
  let currentLang = "python";
  let starterCode = "";
  let emitTimer = 0;
  let lastFrameHeight = 0;
  let lastRenderedServerCode = "";

  const KW_BY_LANG = {
    python: new Set([
      "def", "class", "return", "if", "elif", "else", "for", "while", "in", "not", "and", "or",
      "import", "from", "as", "pass", "break", "continue", "try", "except", "with", "yield",
      "lambda", "True", "False", "None",
    ]),
    dsa: new Set([
      "def", "class", "return", "if", "elif", "else", "for", "while", "in", "not", "and", "or",
      "import", "from", "as", "pass", "break", "continue", "try", "except", "with", "yield",
      "lambda", "True", "False", "None",
    ]),
    java: new Set([
      "public", "private", "protected", "class", "static", "void", "return", "if", "else",
      "for", "while", "new", "import", "true", "false", "null", "try", "catch", "throws",
    ]),
    sql: new Set([
      "SELECT", "FROM", "WHERE", "AND", "OR", "NOT", "AS", "GROUP", "BY", "HAVING", "ORDER",
      "ASC", "DESC", "JOIN", "INNER", "LEFT", "RIGHT", "ON", "WITH", "OVER", "PARTITION",
      "LIMIT", "DISTINCT", "IN", "IS", "NULL", "CASE", "WHEN", "THEN", "ELSE", "END",
    ]),
  };

  const TYPE_TOKENS = new Set([
    "int", "str", "list", "dict", "set", "tuple", "bool", "float", "String", "boolean",
    "List", "ArrayList", "HashMap", "PriorityQueue", "Arrays", "Comparator", "OrderedDict",
    "deque", "COUNT", "AVG", "ROUND", "SUM", "MIN", "MAX", "ROW_NUMBER", "RANK", "len",
    "range", "enumerate",
  ]);

  function makeNonce() {
    return "ed-" + Date.now() + "-" + Math.random().toString(36).slice(2, 7);
  }

  function sendMsg(type, payload) {
    window.parent.postMessage(
      Object.assign({ isStreamlitMessage: true, type: type }, payload || {}),
      "*"
    );
  }

  function syncHeight() {
    const h = Math.ceil(document.body.scrollHeight) + 6;
    if (h > 0 && h !== lastFrameHeight) {
      lastFrameHeight = h;
      sendMsg("streamlit:setFrameHeight", { height: h });
    }
  }

  function escHtml(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function highlightText(code, lang) {
    const kws = KW_BY_LANG[lang] || KW_BY_LANG.python;
    const isSql = lang === "sql";
    const commentRegex = isSql ? /--[^\n]*/ : lang === "java" ? /\/\/[^\n]*/ : /#[^\n]*/;
    const tokenRe = new RegExp(
      "(" +
        commentRegex.source +
        "|\"(?:\\\\.|[^\"\\\\])*\"|'(?:\\\\.|[^'\\\\])*'|\\b\\d+(?:\\.\\d+)?\\b|\\b[A-Za-z_][A-Za-z0-9_]*\\b)",
      "g"
    );

    let out = "";
    let lastIdx = 0;
    let m;
    while ((m = tokenRe.exec(code)) !== null) {
      if (m.index > lastIdx) {
        out += escHtml(code.slice(lastIdx, m.index));
      }
      const tok = m[0];
      if ((isSql && tok.startsWith("--")) || (lang === "java" && tok.startsWith("//")) || (!isSql && lang !== "java" && tok.startsWith("#"))) {
        out += '<span class="tok-cmt">' + escHtml(tok) + "</span>";
      } else if (tok.startsWith('"') || tok.startsWith("'")) {
        out += '<span class="tok-str">' + escHtml(tok) + "</span>";
      } else if (/^\d/.test(tok)) {
        out += '<span class="tok-num">' + escHtml(tok) + "</span>";
      } else if (kws.has(isSql ? tok.toUpperCase() : tok)) {
        out += '<span class="tok-kw">' + escHtml(tok) + "</span>";
      } else if (TYPE_TOKENS.has(isSql ? tok.toUpperCase() : tok)) {
        out += '<span class="tok-type">' + escHtml(tok) + "</span>";
      } else {
        out += escHtml(tok);
      }
      lastIdx = m.index + tok.length;
    }
    if (lastIdx < code.length) {
      out += escHtml(code.slice(lastIdx));
    }
    if (code.endsWith("\n")) out += " ";
    return out;
  }

  function renderHighlightAndGutter() {
    if (!inputEl || !hiCode || !gutterEl) return;
    const val = inputEl.value;
    const lines = val.split("\n").length;
    const nums = [];
    for (let i = 1; i <= lines; i++) nums.push(String(i));
    gutterEl.textContent = nums.join("\n");
    hiCode.innerHTML = highlightText(val, currentLang);
  }

  function emitCode(immediate) {
    if (!inputEl) return;
    if (emitTimer) window.clearTimeout(emitTimer);
    const delay = immediate ? 0 : 340;
    if (syncState) syncState.textContent = immediate ? "Synced" : "Typing...";
    emitTimer = window.setTimeout(function () {
      emitTimer = 0;
      if (syncState) syncState.textContent = "Synced";
      sendMsg("streamlit:setComponentValue", {
        value: {
          nonce: makeNonce(),
          problem_id: currentProblemId,
          code: inputEl.value,
        },
        dataType: "json",
      });
    }, delay);
  }

  if (inputEl) {
    inputEl.addEventListener("input", function () {
      renderHighlightAndGutter();
      emitCode(false);
    });
    inputEl.addEventListener("blur", function () {
      emitCode(true);
    });
    inputEl.addEventListener("scroll", function () {
      if (hiEl) {
        hiEl.scrollTop = inputEl.scrollTop;
        hiEl.scrollLeft = inputEl.scrollLeft;
      }
      if (gutterEl) gutterEl.scrollTop = inputEl.scrollTop;
    });
    inputEl.addEventListener("keydown", function (ev) {
      if (ev.key === "Tab") {
        ev.preventDefault();
        const start = inputEl.selectionStart;
        const end = inputEl.selectionEnd;
        const val = inputEl.value;
        inputEl.value = val.slice(0, start) + "    " + val.slice(end);
        inputEl.selectionStart = inputEl.selectionEnd = start + 4;
        renderHighlightAndGutter();
        emitCode(false);
      }
    });
  }

  if (resetBtn) {
    resetBtn.addEventListener("click", function () {
      if (!inputEl) return;
      inputEl.value = starterCode;
      renderHighlightAndGutter();
      emitCode(true);
    });
  }

  window.addEventListener("message", function (ev) {
    if (!ev.data || ev.data.type !== "streamlit:render") return;
    const args = ev.data.args || {};
    const pid = String(args.problem_id || "");
    const srvCode = String(args.code || "");
    currentLang = String(args.language || "python").toLowerCase();
    starterCode = String(args.starter_code || srvCode);

    if (langPill) langPill.textContent = currentLang.toUpperCase();
    if (diffPill) diffPill.textContent = String(args.difficulty || "medium").toUpperCase();

    if (pid !== currentProblemId || (srvCode !== lastRenderedServerCode && document.activeElement !== inputEl)) {
      currentProblemId = pid;
      lastRenderedServerCode = srvCode;
      if (inputEl && inputEl.value !== srvCode) {
        inputEl.value = srvCode;
      }
      renderHighlightAndGutter();
      if (syncState) syncState.textContent = "Ready";
    }
    syncHeight();
  });

  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  syncHeight();
})();
