(function () {
  "use strict";

  const hero = document.getElementById("coachHero");
  const statusPill = document.getElementById("statusPill");
  const statusLabel = document.getElementById("statusLabel");
  const contextLine = document.getElementById("contextLine");
  const layers = Array.from(document.querySelectorAll(".p-layer"));

  function sendMsg(type, data) {
    window.parent.postMessage(Object.assign({ isStreamlitMessage: true, type: type }, data || {}), "*");
  }

  function syncHeight() {
    if (!hero) return;
    sendMsg("streamlit:setFrameHeight", { height: hero.offsetHeight + 4 });
  }

  window.addEventListener("message", function (ev) {
    if (!ev.data || ev.data.type !== "streamlit:render") return;
    const args = ev.data.args || {};
    const connected = Boolean(args.gemini_connected);
    const thinking = Boolean(args.is_thinking);
    const offlineNotice = String(args.offline_label || "").trim();
    const hint = String(args.context_hint || "");

    if (hero) {
      hero.classList.toggle("is-thinking", thinking);
    }
    if (statusPill && statusLabel) {
      const showPill = thinking || (!connected && Boolean(offlineNotice));
      statusPill.hidden = !showPill;
      statusPill.classList.remove("is-connected");
      statusPill.classList.toggle("is-offline", showPill);
      statusLabel.textContent = thinking ? "Thinking..." : offlineNotice;
    }
    if (contextLine) {
      contextLine.textContent = hint;
      contextLine.style.display = hint ? "block" : "none";
    }
    syncHeight();
  });

  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  syncHeight();
  window.addEventListener("resize", syncHeight);

  const reduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const coarse = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

  if (!reduced && !coarse && hero && layers.length) {
    let tx = 0;
    let ty = 0;
    let cx = 0;
    let cy = 0;
    let raf = 0;

    function tick() {
      cx += (tx - cx) * 0.12;
      cy += (ty - cy) * 0.12;
      const done = Math.abs(tx - cx) < 0.002 && Math.abs(ty - cy) < 0.002;
      for (let i = 0; i < layers.length; i++) {
        const el = layers[i];
        const depth = parseFloat(el.getAttribute("data-depth") || "0.05");
        el.style.setProperty("--px", (cx * depth * 95).toFixed(2) + "px");
        el.style.setProperty("--py", (cy * depth * 75).toFixed(2) + "px");
      }
      if (!done) {
        raf = window.requestAnimationFrame(tick);
      } else {
        raf = 0;
      }
    }

    function schedule() {
      if (!raf) raf = window.requestAnimationFrame(tick);
    }

    hero.addEventListener(
      "pointermove",
      function (ev) {
        const r = hero.getBoundingClientRect();
        if (!r.width || !r.height) return;
        tx = Math.max(-1, Math.min(1, ((ev.clientX - r.left) / r.width) * 2 - 1));
        ty = Math.max(-1, Math.min(1, ((ev.clientY - r.top) / r.height) * 2 - 1));
        schedule();
      },
      { passive: true }
    );

    hero.addEventListener("pointerleave", function () {
      tx = 0;
      ty = 0;
      schedule();
    });
  }
})();
