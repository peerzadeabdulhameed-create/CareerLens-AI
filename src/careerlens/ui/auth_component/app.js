(function () {
  "use strict";

  const STAGE = document.getElementById("auth-stage");
  const STATUS_BANNER = document.getElementById("status-banner");

  const VIEWS = {
    login: document.getElementById("view-login"),
    register: document.getElementById("view-register"),
    recover: document.getElementById("view-recover"),
  };

  const FORMS = {
    login: document.getElementById("form-login"),
    register: document.getElementById("form-register"),
    recover: document.getElementById("form-recover"),
  };

  const BUTTONS = {
    login: document.getElementById("btn-sign-in"),
    register: document.getElementById("btn-create-account"),
    recover: document.getElementById("btn-reset-password"),
  };

  const MFA_GROUP = document.getElementById("mfa-group");
  const REG_PW_INPUT = document.getElementById("reg-password");
  const REG_PW_BOX = document.getElementById("reg-pw-strength");
  const REG_PW_BAR = document.getElementById("reg-pw-bar");
  const REG_PW_LABEL = document.getElementById("reg-pw-label");

  let activeMode = "login";
  let lastRenderedNonce = "";
  let pendingNonce = "";

  function makeNonce() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "n-" + Date.now() + "-" + Math.random().toString(36).slice(2, 9);
  }

  function sendStreamlitMessage(type, data) {
    window.parent.postMessage(
      Object.assign({ isStreamlitMessage: true, type: type }, data || {}),
      "*"
    );
  }

  function updateFrameHeight() {
    let parentHeight = 0;
    try {
      parentHeight = window.parent ? window.parent.innerHeight || 0 : 0;
    } catch (_err) {
      parentHeight = 0;
    }
    const contentHeight = Math.ceil(STAGE.scrollHeight || document.documentElement.scrollHeight || 720);
    const target = Math.max(parentHeight, contentHeight, 680);
    sendStreamlitMessage("streamlit:setFrameHeight", { height: target });
  }

  function setStatus(kind, message) {
    if (!message) {
      STATUS_BANNER.hidden = true;
      STATUS_BANNER.textContent = "";
      STATUS_BANNER.className = "status-banner";
      updateFrameHeight();
      return;
    }
    const safeKind = ["error", "warning", "success", "info"].includes(kind) ? kind : "info";
    STATUS_BANNER.className = "status-banner is-" + safeKind;
    STATUS_BANNER.textContent = message;
    STATUS_BANNER.hidden = false;
    updateFrameHeight();
  }

  let submitWatchdogTimer = 0;

  function setLoading(mode, loading) {
    const btn = BUTTONS[mode];
    if (!btn) return;
    btn.disabled = Boolean(loading);
    if (loading) {
      showWifiOverlay();
      if (submitWatchdogTimer) window.clearTimeout(submitWatchdogTimer);
      submitWatchdogTimer = window.setTimeout(clearAllLoaders, 15000);
    }
  }

  function clearAllLoaders() {
    if (submitWatchdogTimer) {
      window.clearTimeout(submitWatchdogTimer);
      submitWatchdogTimer = 0;
    }
    Object.keys(BUTTONS).forEach((k) => {
      const btn = BUTTONS[k];
      if (btn) btn.disabled = false;
    });
    if (splashDismissed && SPLASH) {
      dismissBootSplash();
    }
  }

  function switchMode(nextMode, clearBanner) {
    const target = VIEWS[nextMode] ? nextMode : "login";
    activeMode = target;
    Object.keys(VIEWS).forEach((key) => {
      const el = VIEWS[key];
      if (!el) return;
      if (key === target) {
        el.hidden = false;
        el.classList.remove("is-active");
        // Trigger clean re-entry animation on swap
        void el.offsetWidth;
        el.classList.add("is-active");
      } else {
        el.hidden = true;
        el.classList.remove("is-active");
      }
    });
    if (clearBanner) {
      setStatus("", "");
    }
    window.requestAnimationFrame(updateFrameHeight);
  }

  function submitToPython(payload) {
    const nonce = makeNonce();
    pendingNonce = nonce;
    const enriched = Object.assign({}, payload, { nonce: nonce });
    sendStreamlitMessage("streamlit:setComponentValue", {
      value: enriched,
      dataType: "json",
    });
  }

  /* ---------------- PASSWORD TOGGLES & LIVE STRENGTH ---------------- */

  document.querySelectorAll(".toggle-pw-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-target");
      const input = targetId ? document.getElementById(targetId) : null;
      if (!input) return;
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      btn.setAttribute("aria-pressed", reveal ? "true" : "false");
      btn.setAttribute("aria-label", reveal ? "Hide password" : "Show password");

      const openIcon = btn.querySelector(".icon-eye-open");
      const offIcon = btn.querySelector(".icon-eye-off");
      if (openIcon && offIcon) {
        openIcon.hidden = reveal;
        offIcon.hidden = !reveal;
      }

      if (targetId === "reg-password") {
        const regConfirm = document.getElementById("reg-confirm");
        if (regConfirm) regConfirm.type = reveal ? "text" : "password";
      } else if (targetId === "rec-password") {
        const recConfirm = document.getElementById("rec-confirm");
        if (recConfirm) recConfirm.type = reveal ? "text" : "password";
      }
    });
  });

  if (REG_PW_INPUT) {
    REG_PW_INPUT.addEventListener("input", () => {
      const val = REG_PW_INPUT.value || "";
      if (!val) {
        REG_PW_BOX.hidden = true;
        return;
      }
      REG_PW_BOX.hidden = false;
      let score = 0;
      if (val.length >= 8) score += 1;
      if (/[A-Z]/.test(val)) score += 1;
      if (/[a-z]/.test(val)) score += 1;
      if (/[0-9]/.test(val)) score += 1;

      const styles = [
        { pct: "25%", color: "#ef4444", label: "Weak (8+ chars, upper, lower, digit)" },
        { pct: "50%", color: "#f59e0b", label: "Fair — add upper, lower, or digit" },
        { pct: "75%", color: "#3b82f6", label: "Almost strong" },
        { pct: "100%", color: "#10b981", label: "Strong password" },
      ];
      const spec = styles[Math.max(0, score - 1)];
      REG_PW_BAR.style.width = spec.pct;
      REG_PW_BAR.style.backgroundColor = spec.color;
      REG_PW_LABEL.textContent = spec.label;
    });
  }

  /* ---------------- NAVIGATION BUTTONS (INSTANT CLIENT TRANSITION) ---------------- */

  document.getElementById("goto-register-btn")?.addEventListener("click", () => {
    switchMode("register", true);
  });

  document.getElementById("goto-recover-btn")?.addEventListener("click", () => {
    switchMode("recover", true);
  });

  document.getElementById("back-to-login-from-reg")?.addEventListener("click", () => {
    switchMode("login", true);
  });

  document.getElementById("back-to-login-from-rec")?.addEventListener("click", () => {
    switchMode("login", true);
  });

  /* ---------------- FORM SUBMISSIONS ---------------- */

  FORMS.login?.addEventListener("submit", (e) => {
    e.preventDefault();
    const identifier = (document.getElementById("login-identifier")?.value || "").trim();
    const password = document.getElementById("login-password")?.value || "";
    const totpCode = (document.getElementById("login-totp")?.value || "").trim();

    if (!identifier || !password) {
      setStatus("error", "Please enter both your email/username and password.");
      return;
    }

    setStatus("", "");
    setLoading("login", true);
    submitToPython({
      action: "login",
      identifier: identifier,
      password: password,
      totp_code: totpCode,
    });
  });

  FORMS.register?.addEventListener("submit", (e) => {
    e.preventDefault();
    const fullName = (document.getElementById("reg-full-name")?.value || "").trim();
    const username = (document.getElementById("reg-username")?.value || "").trim();
    const email = (document.getElementById("reg-email")?.value || "").trim();
    const password = document.getElementById("reg-password")?.value || "";
    const confirmPassword = document.getElementById("reg-confirm")?.value || "";
    const termsAccepted = Boolean(document.getElementById("reg-terms")?.checked);

    if (!fullName || !username || !email || !password) {
      setStatus("error", "Please complete all required registration fields.");
      return;
    }
    if (!termsAccepted) {
      setStatus("error", "Please acknowledge the Terms of Use and Privacy Policy to continue.");
      return;
    }
    if (password !== confirmPassword) {
      setStatus("error", "Password and confirmation do not match.");
      return;
    }

    setStatus("", "");
    setLoading("register", true);
    submitToPython({
      action: "register",
      full_name: fullName,
      username: username,
      email: email,
      password: password,
      confirm_password: confirmPassword,
      terms_accepted: termsAccepted,
    });
  });

  FORMS.recover?.addEventListener("submit", (e) => {
    e.preventDefault();
    const identifier = (document.getElementById("rec-identifier")?.value || "").trim();
    const token = (document.getElementById("rec-token")?.value || "").trim();
    const newPassword = document.getElementById("rec-password")?.value || "";
    const confirmPassword = document.getElementById("rec-confirm")?.value || "";

    if (!identifier || !token || !newPassword) {
      setStatus("error", "Enter your username/email, recovery token, and new password.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setStatus("error", "New passwords do not match.");
      return;
    }

    setStatus("", "");
    setLoading("recover", true);
    submitToPython({
      action: "recover",
      identifier: identifier,
      token: token,
      new_password: newPassword,
      confirm_password: confirmPassword,
    });
  });

  /* ---------------- STREAMLIT RENDER SYNC ---------------- */

  let initializedFromServer = false;

  function applyRenderArgs(args) {
    clearAllLoaders();

    const serverNonce = String(args.response_nonce || "");
    const isFreshResponse = Boolean(serverNonce && serverNonce !== lastRenderedNonce);

    if (!initializedFromServer) {
      initializedFromServer = true;
      if (args.mode && VIEWS[args.mode] && args.mode !== activeMode) {
        switchMode(args.mode, false);
      }
    } else if (isFreshResponse) {
      if (args.mode && VIEWS[args.mode] && args.mode !== activeMode) {
        switchMode(args.mode, false);
      }
    }

    if (serverNonce) {
      lastRenderedNonce = serverNonce;
    }
    pendingNonce = "";

    if (typeof args.status_message === "string" && args.status_message.length > 0) {
      setStatus(args.status_kind || "info", args.status_message);
    } else if (isFreshResponse) {
      setStatus("", "");
    }

    if (MFA_GROUP) {
      const mfaOn = Boolean(args.mfa_required);
      const wasHidden = MFA_GROUP.hidden;
      MFA_GROUP.hidden = !mfaOn;
      if (mfaOn && wasHidden) {
        document.getElementById("login-totp")?.focus();
      }
    }

    updateFrameHeight();
  }

  window.addEventListener("message", (event) => {
    const data = event && event.data;
    if (!data || data.type !== "streamlit:render") return;
    applyRenderArgs(data.args || {});
  });

  /* ---------------- 60FPS MOUSE PARALLAX ENGINE ---------------- */

  function setupParallax() {
    const reducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const coarsePointer =
      window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
    if (reducedMotion || coarsePointer) {
      return;
    }

    const layers = Array.from(document.querySelectorAll(".parallax-layer"));
    if (!layers.length) return;

    let targetX = 0;
    let targetY = 0;
    let currentX = 0;
    let currentY = 0;
    let rafId = 0;

    function tick() {
      currentX += (targetX - currentX) * 0.085;
      currentY += (targetY - currentY) * 0.085;

      const settled =
        Math.abs(targetX - currentX) < 0.001 && Math.abs(targetY - currentY) < 0.001;

      for (let i = 0; i < layers.length; i++) {
        const layer = layers[i];
        const depth = parseFloat(layer.getAttribute("data-depth") || "0.04");
        const px = (currentX * depth * 260).toFixed(2) + "px";
        const py = (currentY * depth * 220).toFixed(2) + "px";
        layer.style.setProperty("--px", px);
        layer.style.setProperty("--py", py);
      }

      if (!settled) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        rafId = 0;
      }
    }

    function scheduleTick() {
      if (!rafId) {
        rafId = window.requestAnimationFrame(tick);
      }
    }

    window.addEventListener(
      "pointermove",
      (ev) => {
        const rect = STAGE.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const nx = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
        const ny = ((ev.clientY - rect.top) / rect.height) * 2 - 1;
        targetX = Math.max(-1, Math.min(1, nx));
        targetY = Math.max(-1, Math.min(1, ny));
        scheduleTick();
      },
      { passive: true }
    );

    window.addEventListener("pointerleave", () => {
      targetX = 0;
      targetY = 0;
      scheduleTick();
    });
  }

  /* ---------------- UIVERSE PINK DEER LOADER LIFECYCLE ---------------- */

  const SPLASH = document.getElementById("cl-boot-splash");
  let splashDismissed = false;
  let streamlitRenderReceived = false;
  let splashHideTimer = 0;

  function showWifiOverlay() {
    if (!SPLASH) return;
    if (splashHideTimer) {
      window.clearTimeout(splashHideTimer);
      splashHideTimer = 0;
    }
    document.documentElement.classList.remove("cl-splash-skip");
    SPLASH.classList.remove("is-leaving");
    SPLASH.hidden = false;
  }

  function dismissBootSplash() {
    splashDismissed = true;
    if (!SPLASH || SPLASH.hidden) return;
    if (splashHideTimer) {
      window.clearTimeout(splashHideTimer);
    }
    SPLASH.classList.add("is-leaving");
    splashHideTimer = window.setTimeout(() => {
      SPLASH.hidden = true;
      SPLASH.classList.remove("is-leaving");
      document.documentElement.classList.add("cl-splash-skip");
      splashHideTimer = 0;
      updateFrameHeight();
    }, 260);
  }

  function setupBootSplash() {
    if (!SPLASH) {
      splashDismissed = true;
      return;
    }

    const reducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const minShowcaseMs = reducedMotion ? 120 : 650;
    const failsafeMaxMs = 1500;
    const splashStart = performance.now();

    function maybeFinishSplash() {
      if (splashDismissed) return;
      const elapsed = performance.now() - splashStart;
      if (streamlitRenderReceived && elapsed >= minShowcaseMs) {
        dismissBootSplash();
      }
    }

    window.addEventListener("message", (event) => {
      const data = event && event.data;
      if (data && data.type === "streamlit:render") {
        streamlitRenderReceived = true;
        const remaining = Math.max(0, minShowcaseMs - (performance.now() - splashStart));
        window.setTimeout(maybeFinishSplash, remaining);
      }
    });

    window.setTimeout(maybeFinishSplash, minShowcaseMs + 25);
    window.setTimeout(dismissBootSplash, failsafeMaxMs);
  }

  if (typeof window.ResizeObserver === "function") {
    const ro = new window.ResizeObserver(() => updateFrameHeight());
    ro.observe(STAGE);
  }
  window.addEventListener("resize", updateFrameHeight);

  setupBootSplash();
  setupParallax();
  sendStreamlitMessage("streamlit:componentReady", { apiVersion: 1 });
  updateFrameHeight();
})();
