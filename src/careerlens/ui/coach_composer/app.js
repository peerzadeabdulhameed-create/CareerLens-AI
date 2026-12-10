(function () {
  "use strict";

  const rootEl = document.getElementById("composerRoot");
  const plusBtn = document.getElementById("plusBtn");
  const plusMenu = document.getElementById("plusMenu");
  const menuMainView = document.getElementById("menuMainView");
  const menuQuestionsView = document.getElementById("menuQuestionsView");
  const menuBackBtn = document.getElementById("menuBackBtn");
  const menuQuestionsList = document.getElementById("menuQuestionsList");
  const resumeMenuSub = document.getElementById("resumeMenuSub");
  const resumeMenuBadge = document.getElementById("resumeMenuBadge");
  const profileMenuBadge = document.getElementById("profileMenuBadge");
  const promptInput = document.getElementById("promptInput");
  const sendBtn = document.getElementById("sendBtn");

  const MAX_TEXTAREA_HEIGHT = 136;
  const DEFAULT_QUESTIONS = [
    "Which career is right for me?",
    "What skills should I learn next?",
    "How can I improve my resume?",
    "Help me prepare for an internship.",
  ];

  let isThinking = false;
  let menuOpen = false;
  let showingQuestions = false;
  let activeConvId = "default";
  let lastAckNonce = "";
  let pendingSubmitNonce = "";
  let lastScrollSeq = -1;
  let suggestedQuestions = DEFAULT_QUESTIONS.slice();
  let lastFrameHeight = 0;

  // Parent scroll & mobile keyboard controller (always runs from persistent composer component)
  function getParentDoc() {
    try {
      return window.parent && window.parent.document ? window.parent.document : null;
    } catch (_e) {
      return null;
    }
  }

  function getScrollBox(doc) {
    return doc ? doc.querySelector(".st-key-cl_coach_scroll_box") : null;
  }

  function syncMobileViewportHeight() {
    try {
      const p = window.parent;
      const doc = getParentDoc();
      if (!p || !doc) return;
      const main = doc.querySelector('[data-testid="stMain"]');
      if (!main || !doc.querySelector(".cl-coach-page-marker")) return;
      if (p.visualViewport && p.visualViewport.height) {
        main.style.setProperty("--cl-coach-vh", Math.round(p.visualViewport.height) + "px");
      } else {
        main.style.removeProperty("--cl-coach-vh");
      }
    } catch (_e) {}
  }

  function ensureJumpButton(doc, box) {
    if (!doc || !box || !box.parentElement) return null;
    let btn = doc.getElementById("cl-coach-scroll-btn");
    if (!btn) {
      btn = doc.createElement("button");
      btn.id = "cl-coach-scroll-btn";
      btn.type = "button";
      btn.setAttribute("aria-label", "Scroll to latest message");
      btn.title = "Scroll to latest";
      btn.innerHTML =
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="2.4" stroke-linecap="round" ' +
        'stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"></line>' +
        '<polyline points="19 12 12 19 5 12"></polyline></svg>';
      btn.hidden = true;
      btn.addEventListener("click", function () {
        const curDoc = getParentDoc();
        const curBox = getScrollBox(curDoc);
        if (!curBox) return;
        window.parent.__clCoachUserScrolledUp = false;
        window.parent.__clCoachAutoUntil = Date.now() + 900;
        curBox.scrollTo({ top: curBox.scrollHeight, behavior: "smooth" });
        btn.hidden = true;
      });
      const dock = doc.querySelector(".st-key-cl_coach_composer_dock");
      if (dock && dock.parentElement) {
        dock.parentElement.insertBefore(btn, dock);
      } else {
        box.parentElement.appendChild(btn);
      }
    }
    return btn;
  }

  function updateScrollControls() {
    const doc = getParentDoc();
    const box = getScrollBox(doc);
    if (!doc || !box) return;
    const p = window.parent;
    const btn = ensureJumpButton(doc, box);
    const distFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
    const isOverflowing = box.scrollHeight > box.clientHeight + 24;
    const inProgrammaticScroll = Date.now() < (p.__clCoachAutoUntil || 0);
    const isAway = isOverflowing && distFromBottom > 80;
    if (!inProgrammaticScroll) {
      p.__clCoachUserScrolledUp = isAway;
    }
    if (btn) {
      btn.hidden = !(isAway && p.__clCoachUserScrolledUp);
    }
  }

  function scrollBoxToBottom(smooth) {
    const doc = getParentDoc();
    const box = getScrollBox(doc);
    if (!doc || !box) return;
    const p = window.parent;
    p.__clCoachAutoUntil = Date.now() + (smooth ? 850 : 300);
    if (smooth) {
      box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
    } else {
      box.scrollTop = box.scrollHeight;
    }
    const btn = doc.getElementById("cl-coach-scroll-btn");
    if (btn) btn.hidden = true;
  }

  function bindParentScrollController(forceScroll) {
    try {
      const p = window.parent;
      const doc = getParentDoc();
      if (!p || !doc) return;
      const box = getScrollBox(doc);
      if (!box) return;

      ensureJumpButton(doc, box);

      if (!p.__clCoachViewportBound) {
        p.__clCoachViewportBound = true;
        if (p.visualViewport) {
          p.visualViewport.addEventListener("resize", syncMobileViewportHeight);
        }
        p.addEventListener("resize", syncMobileViewportHeight);
      }
      syncMobileViewportHeight();

      if (!box.dataset.clBound) {
        box.dataset.clBound = "1";
        box.addEventListener("scroll", updateScrollControls, { passive: true });

        const onContentGrow = function () {
          if (!p.__clCoachUserScrolledUp) {
            scrollBoxToBottom(false);
          } else {
            updateScrollControls();
          }
        };

        const mutObs = new MutationObserver(onContentGrow);
        mutObs.observe(box, { childList: true, subtree: true, characterData: true });

        if (typeof ResizeObserver === "function" && box.firstElementChild) {
          const resObs = new ResizeObserver(onContentGrow);
          resObs.observe(box.firstElementChild);
        }
      }

      const hasTurns = Boolean(box.querySelector('.cl-msg-row, [class*="st-key-cl_bot_msg_"]'));
      if (forceScroll || (hasTurns && !box.dataset.clInitScrolled && !p.__clCoachUserScrolledUp)) {
        box.dataset.clInitScrolled = "1";
        p.__clCoachUserScrolledUp = false;
        scrollBoxToBottom(false);
        setTimeout(function () {
          if (!p.__clCoachUserScrolledUp) scrollBoxToBottom(false);
        }, 120);
        setTimeout(function () {
          if (!p.__clCoachUserScrolledUp) scrollBoxToBottom(false);
        }, 350);
      } else {
        updateScrollControls();
      }
    } catch (_e) {}
  }

  function makeNonce() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "n-" + Date.now() + "-" + Math.random().toString(36).slice(2, 9);
  }

  function sendMsg(type, data) {
    window.parent.postMessage(
      Object.assign({ isStreamlitMessage: true, type: type }, data || {}),
      "*"
    );
  }

  function draftStorageKey(convId) {
    return "cl_coach_draft_" + String(convId || "default");
  }

  function readSavedDraft(convId) {
    try {
      const store = window.parent && window.parent.sessionStorage ? window.parent.sessionStorage : window.sessionStorage;
      return store.getItem(draftStorageKey(convId)) || "";
    } catch (_err) {
      return "";
    }
  }

  function writeSavedDraft(convId, value) {
    try {
      const store = window.parent && window.parent.sessionStorage ? window.parent.sessionStorage : window.sessionStorage;
      if (value) {
        store.setItem(draftStorageKey(convId), value);
      } else {
        store.removeItem(draftStorageKey(convId));
      }
    } catch (_err) {}
  }

  function syncHeight() {
    if (!rootEl) return;
    const h = Math.ceil(rootEl.scrollHeight || rootEl.getBoundingClientRect().height || 74);
    if (h > 0 && h !== lastFrameHeight) {
      lastFrameHeight = h;
      sendMsg("streamlit:setFrameHeight", { height: h });
    }
  }

  function autoResizeInput() {
    if (!promptInput) return;
    promptInput.style.height = "auto";
    const nextHeight = Math.min(promptInput.scrollHeight, MAX_TEXTAREA_HEIGHT);
    promptInput.style.height = Math.max(36, nextHeight) + "px";
    promptInput.style.overflowY = promptInput.scrollHeight > MAX_TEXTAREA_HEIGHT ? "auto" : "hidden";
    syncHeight();
  }

  function updateSendButtonState() {
    if (!sendBtn || !promptInput) return;
    const hasText = promptInput.value.trim().length > 0;
    sendBtn.disabled = !hasText || isThinking;
  }

  function renderQuestionsList() {
    if (!menuQuestionsList) return;
    menuQuestionsList.innerHTML = "";
    const list = suggestedQuestions.length ? suggestedQuestions : DEFAULT_QUESTIONS;
    for (let i = 0; i < list.length; i++) {
      const q = String(list[i] || "").trim();
      if (!q) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "menu-q-item";
      btn.textContent = q;
      btn.addEventListener("click", function () {
        closeMenu();
        submitPromptText(q, true);
      });
      menuQuestionsList.appendChild(btn);
    }
  }

  function setMenuOpen(open, subQuestions) {
    menuOpen = Boolean(open);
    showingQuestions = menuOpen && Boolean(subQuestions);
    if (plusMenu) {
      plusMenu.hidden = !menuOpen;
    }
    if (menuMainView) {
      menuMainView.hidden = !menuOpen || showingQuestions;
    }
    if (menuQuestionsView) {
      menuQuestionsView.hidden = !menuOpen || !showingQuestions;
    }
    if (plusBtn) {
      plusBtn.classList.toggle("is-open", menuOpen);
      plusBtn.setAttribute("aria-expanded", menuOpen ? "true" : "false");
    }
    window.requestAnimationFrame(syncHeight);
  }

  function closeMenu() {
    if (!menuOpen) return;
    setMenuOpen(false, false);
  }

  function emitPayload(payload) {
    sendMsg("streamlit:setComponentValue", { value: payload });
  }

  function submitPromptText(rawText, fromSuggestion) {
    const clean = String(rawText || "").trim();
    if (!clean || isThinking) return;
    isThinking = true;
    updateSendButtonState();
    const nonce = makeNonce();
    if (!fromSuggestion) {
      pendingSubmitNonce = nonce;
    }
    try {
      window.parent.dispatchEvent(
        new window.parent.CustomEvent("cl:coach-typing-start", {
          detail: { text: clean },
        })
      );
    } catch (_e) {}
    closeMenu();
    emitPayload({
      nonce: nonce,
      type: "submit",
      text: clean,
    });
  }

  function handleAction(actionName) {
    if (actionName === "open_suggested") {
      renderQuestionsList();
      setMenuOpen(true, true);
      return;
    }
    closeMenu();
    emitPayload({
      nonce: makeNonce(),
      type: "action",
      action: actionName,
    });
  }

  if (plusBtn) {
    plusBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (menuOpen) {
        closeMenu();
      } else {
        setMenuOpen(true, false);
      }
    });
  }

  if (menuBackBtn) {
    menuBackBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      setMenuOpen(true, false);
    });
  }

  if (plusMenu) {
    const actionBtns = plusMenu.querySelectorAll("[data-action]");
    for (let i = 0; i < actionBtns.length; i++) {
      actionBtns[i].addEventListener("click", function (ev) {
        ev.stopPropagation();
        handleAction(this.getAttribute("data-action") || "");
      });
    }
  }

  if (promptInput) {
    promptInput.addEventListener("input", function () {
      writeSavedDraft(activeConvId, promptInput.value);
      updateSendButtonState();
      autoResizeInput();
    });

    promptInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && menuOpen) {
        ev.preventDefault();
        closeMenu();
        return;
      }
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        submitPromptText(promptInput.value, false);
      }
    });
  }

  if (sendBtn) {
    sendBtn.addEventListener("click", function () {
      submitPromptText(promptInput ? promptInput.value : "", false);
    });
  }

  document.addEventListener("pointerdown", function (ev) {
    if (!menuOpen) return;
    if (plusMenu && plusMenu.contains(ev.target)) return;
    if (plusBtn && plusBtn.contains(ev.target)) return;
    closeMenu();
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && menuOpen) {
      closeMenu();
    }
  });

  window.addEventListener("blur", function () {
    if (menuOpen) {
      setTimeout(function () {
        if (!document.hasFocus()) {
          closeMenu();
        }
      }, 20);
    }
  });

  // Close menu cleanly when clicking anywhere outside the component iframe or pressing Escape in parent
  function attachParentListeners() {
    try {
      const parentDoc = window.parent && window.parent.document;
      if (!parentDoc || parentDoc === document) return;

      const onParentPointerDown = function (ev) {
        if (!menuOpen) return;
        if (window.frameElement && (ev.target === window.frameElement || window.frameElement.contains(ev.target))) {
          return;
        }
        closeMenu();
      };
      const onParentKeyDown = function (ev) {
        if (ev.key === "Escape" && menuOpen) {
          closeMenu();
        }
      };

      parentDoc.addEventListener("pointerdown", onParentPointerDown, true);
      parentDoc.addEventListener("keydown", onParentKeyDown, true);
      window.addEventListener("pagehide", function () {
        try {
          parentDoc.removeEventListener("pointerdown", onParentPointerDown, true);
          parentDoc.removeEventListener("keydown", onParentKeyDown, true);
        } catch (_e) {}
      });
    } catch (_err) {}
  }

  window.addEventListener("message", function (ev) {
    if (!ev.data || ev.data.type !== "streamlit:render") return;
    const args = ev.data.args || {};

    isThinking = Boolean(args.is_thinking);
    const nextConvId = String(args.conv_id || "default");
    if (nextConvId !== activeConvId) {
      activeConvId = nextConvId;
      if (promptInput) {
        promptInput.value = readSavedDraft(activeConvId);
        autoResizeInput();
      }
    }

    const ackNonce = String(args.submitted_nonce || "");
    if (ackNonce && ackNonce !== lastAckNonce) {
      lastAckNonce = ackNonce;
      if (ackNonce === pendingSubmitNonce && promptInput) {
        promptInput.value = "";
        writeSavedDraft(activeConvId, "");
        pendingSubmitNonce = "";
        autoResizeInput();
      }
    }

    if (Array.isArray(args.suggested_questions) && args.suggested_questions.length) {
      suggestedQuestions = args.suggested_questions.slice();
    }

    const hasResume = Boolean(args.has_resume);
    const useResume = Boolean(args.use_resume);
    const resumeLabel = String(args.active_resume_name || "").trim();
    if (resumeMenuSub && resumeMenuBadge) {
      if (!hasResume) {
        resumeMenuSub.textContent = "No saved resume yet";
        resumeMenuBadge.textContent = "None";
        resumeMenuBadge.classList.remove("is-on");
      } else if (useResume) {
        resumeMenuSub.textContent = resumeLabel || "Saved resume attached";
        resumeMenuBadge.textContent = "On";
        resumeMenuBadge.classList.add("is-on");
      } else {
        resumeMenuSub.textContent = resumeLabel || "Click to attach saved resume";
        resumeMenuBadge.textContent = "Off";
        resumeMenuBadge.classList.remove("is-on");
      }
    }

    const includeProfile = args.include_profile !== false;
    if (profileMenuBadge) {
      profileMenuBadge.textContent = includeProfile ? "On" : "Off";
      profileMenuBadge.classList.toggle("is-on", includeProfile);
    }

    updateSendButtonState();
    autoResizeInput();

    const seq = Number(args.scroll_seq || 0);
    const shouldForce = seq > 0 && seq !== lastScrollSeq;
    if (shouldForce) {
      lastScrollSeq = seq;
    }
    bindParentScrollController(shouldForce);
  });

  // Restore draft on initial mount
  if (promptInput) {
    promptInput.value = readSavedDraft(activeConvId);
  }
  renderQuestionsList();
  attachParentListeners();
  updateSendButtonState();
  bindParentScrollController(false);
  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  window.requestAnimationFrame(function () {
    autoResizeInput();
    syncHeight();
  });
  window.addEventListener("resize", syncHeight);
})();
