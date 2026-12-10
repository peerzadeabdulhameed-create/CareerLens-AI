(function () {
  "use strict";

  const STAGE = document.getElementById("ob-stage");
  const STEPS = {
    1: document.getElementById("ob-step-1"),
    2: document.getElementById("ob-step-2"),
    3: document.getElementById("ob-step-3"),
    4: document.getElementById("ob-step-4"),
  };
  const ARC_PROGRESS = document.getElementById("ob-arc-progress");
  const HORIZON = document.querySelector(".ob-horizon");
  const NODES = Array.from(document.querySelectorAll(".ob-node"));
  const NAME_FORM = document.getElementById("ob-name-form");
  const NAME_INPUT = document.getElementById("ob-name-input");
  const NAME_ERR = document.getElementById("ob-name-err");
  const SKIP_BTN = document.getElementById("ob-skip-btn");
  const ROLE_BTNS = Array.from(document.querySelectorAll(".ob-option-card"));

  const reducedMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let currentStep = 1;
  let transitioning = false;
  let submittedComplete = false;
  let initialNameApplied = false;
  let autoWelcomeTimer = 0;

  function makeNonce() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "ob-" + Date.now() + "-" + Math.random().toString(36).slice(2, 9);
  }

  function sendMsg(type, data) {
    window.parent.postMessage(
      Object.assign({ isStreamlitMessage: true, type: type }, data || {}),
      "*"
    );
  }

  function syncFrameHeight() {
    let parentH = 720;
    try {
      parentH = window.parent ? window.parent.innerHeight || 720 : 720;
    } catch (_err) {
      parentH = 720;
    }
    const targetH = Math.max(660, Math.min(parentH, 960));
    if (STAGE) {
      STAGE.style.height = targetH + "px";
    }
    sendMsg("streamlit:setFrameHeight", { height: targetH });
  }

  // Quadratic Bezier point matching SVG path `M -60 112 Q 600 8 1260 112`
  function bezierYRatio(t) {
    const p0y = 112;
    const p1y = 8;
    const p2y = 112;
    const ySvg = (1 - t) * (1 - t) * p0y + 2 * (1 - t) * t * p1y + t * t * p2y;
    return ySvg / 120;
  }

  function updateHorizonArc() {
    if (!HORIZON || !NODES.length) return;
    const rect = HORIZON.getBoundingClientRect();
    const w = rect.width || 1200;
    const h = rect.height || 120;

    // Position nodes relative to active step: active sits at apex t=0.50
    // Completed sit to the left (t ~ 0.14..0.28), upcoming sit to the right (t ~ 0.72..0.88)
    const activeIdx = Math.min(2, Math.max(0, currentStep - 1));
    NODES.forEach((node, idx) => {
      node.classList.remove("is-active", "is-done", "is-upcoming");
      let t = 0.5;
      if (idx === activeIdx) {
        node.classList.add("is-active");
        t = 0.5;
      } else if (idx < activeIdx) {
        node.classList.add("is-done");
        t = 0.14 + idx * 0.12;
      } else {
        node.classList.add("is-upcoming");
        t = 0.76 + (idx - activeIdx - 1) * 0.1;
      }
      const xSvg = (1 - t) * (1 - t) * -60 + 2 * (1 - t) * t * 600 + t * t * 1260;
      const px = (xSvg / 1200) * w;
      const py = bezierYRatio(t) * h;
      node.style.transform = "translate3d(" + px.toFixed(1) + "px, " + py.toFixed(1) + "px, 0)";
    });

    if (ARC_PROGRESS && typeof ARC_PROGRESS.getTotalLength === "function") {
      const len = ARC_PROGRESS.getTotalLength();
      ARC_PROGRESS.style.strokeDasharray = String(len);
      const frac = currentStep >= 4 ? 1.0 : currentStep === 3 ? 0.64 : currentStep === 2 ? 0.5 : 0.34;
      ARC_PROGRESS.style.strokeDashoffset = String(len * (1 - frac));
    }
  }

  function goToStep(nextStep) {
    if (transitioning || nextStep === currentStep || !STEPS[nextStep]) return;
    if (autoWelcomeTimer) {
      window.clearTimeout(autoWelcomeTimer);
      autoWelcomeTimer = 0;
    }

    const prevEl = STEPS[currentStep];
    const nextEl = STEPS[nextStep];
    const goingBack = nextStep < currentStep;
    transitioning = true;

    const exitDuration = reducedMotion ? 20 : 450;

    if (prevEl) {
      prevEl.classList.remove("is-active");
      prevEl.classList.add(goingBack ? "is-leaving-back" : "is-leaving");
    }

    currentStep = nextStep;
    updateHorizonArc();

    window.setTimeout(() => {
      if (prevEl) {
        prevEl.hidden = true;
        prevEl.classList.remove("is-leaving", "is-leaving-back");
      }
      if (nextEl) {
        nextEl.hidden = false;
        nextEl.classList.remove("is-active");
        void nextEl.offsetWidth;
        nextEl.classList.add("is-active");
      }
      transitioning = false;
      if (nextStep === 2 && NAME_INPUT) {
        window.setTimeout(() => {
          try {
            NAME_INPUT.focus({ preventScroll: true });
            const vlen = NAME_INPUT.value.length;
            NAME_INPUT.setSelectionRange(vlen, vlen);
          } catch (_err) {}
        }, reducedMotion ? 10 : 260);
      }
    }, exitDuration);
  }

  function finishOnboarding(selectedUserType) {
    if (submittedComplete) return;
    submittedComplete = true;
    const cleanName = (NAME_INPUT && NAME_INPUT.value ? NAME_INPUT.value : "").trim() || "Learner";

    const doneSub = document.getElementById("ob-done-sub");
    const doneHead = document.getElementById("ob-done-heading");
    if (doneHead) {
      doneHead.textContent = "Welcome, " + cleanName.split(/\s+/)[0];
    }
    if (doneSub) {
      doneSub.textContent = "Profile saved (" + selectedUserType + ") — opening your dashboard...";
    }

    goToStep(4);

    window.setTimeout(() => {
      if (STAGE) {
        STAGE.classList.add("is-exiting-to-dashboard");
      }
      window.setTimeout(() => {
        sendMsg("streamlit:setComponentValue", {
          value: {
            action: "complete",
            full_name: cleanName,
            user_type: selectedUserType,
            nonce: makeNonce(),
          },
        });
      }, reducedMotion ? 20 : 420);
    }, reducedMotion ? 60 : 880);
  }

  // Step 2 submit -> Step 3
  NAME_FORM?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const val = (NAME_INPUT?.value || "").trim();
    if (!val) {
      if (NAME_ERR) NAME_ERR.hidden = false;
      NAME_INPUT?.focus();
      return;
    }
    if (NAME_ERR) NAME_ERR.hidden = true;
    goToStep(3);
  });

  NAME_INPUT?.addEventListener("input", () => {
    if (NAME_ERR && NAME_INPUT.value.trim()) {
      NAME_ERR.hidden = true;
    }
  });

  // Step 3 selection -> Step 4 & complete
  ROLE_BTNS.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (submittedComplete || transitioning) return;
      ROLE_BTNS.forEach((b) => {
        b.classList.remove("is-selected");
        b.setAttribute("aria-checked", "false");
      });
      btn.classList.add("is-selected");
      btn.setAttribute("aria-checked", "true");
      const val = btn.getAttribute("data-value") || "College Student";
      window.setTimeout(() => finishOnboarding(val), reducedMotion ? 20 : 280);
    });
  });

  // Bottom arc nodes allow smooth backward navigation to completed steps
  NODES.forEach((node) => {
    node.addEventListener("click", () => {
      const target = Number(node.getAttribute("data-target") || "1");
      if (target < currentStep && target >= 1 && !submittedComplete) {
        goToStep(target);
      }
    });
  });

  // Skip button preserves non-blocking accessibility into dashboard
  SKIP_BTN?.addEventListener("click", () => {
    if (submittedComplete) return;
    submittedComplete = true;
    if (STAGE) STAGE.classList.add("is-exiting-to-dashboard");
    window.setTimeout(() => {
      sendMsg("streamlit:setComponentValue", {
        value: {
          action: "skip",
          nonce: makeNonce(),
        },
      });
    }, reducedMotion ? 20 : 320);
  });

  // Receive initial user name & args from Streamlit Python
  window.addEventListener("message", (event) => {
    const data = event && event.data;
    if (!data || data.type !== "streamlit:render") return;
    const args = data.args || {};
    if (!initialNameApplied && NAME_INPUT && typeof args.initial_name === "string") {
      NAME_INPUT.value = args.initial_name;
      initialNameApplied = true;
    }
    syncFrameHeight();
    updateHorizonArc();
  });

  window.addEventListener("resize", () => {
    syncFrameHeight();
    updateHorizonArc();
  });

  // Auto-advance Welcome headline cleanly into Step 2 ("What's your name?")
  autoWelcomeTimer = window.setTimeout(() => {
    if (currentStep === 1 && !transitioning) {
      goToStep(2);
    }
  }, reducedMotion ? 250 : 1850);

  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  syncFrameHeight();
  updateHorizonArc();
})();
