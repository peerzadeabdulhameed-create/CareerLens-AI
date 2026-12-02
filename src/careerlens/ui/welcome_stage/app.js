(function () {
  "use strict";

  const stage = document.getElementById("stage");
  const layers = Array.from(document.querySelectorAll(".p-layer"));

  function sendMsg(type, data) {
    window.parent.postMessage(Object.assign({ isStreamlitMessage: true, type: type }, data || {}), "*");
  }

  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  sendMsg("streamlit:setFrameHeight", { height: 226 });

  const reduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const coarse = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

  if (!reduced && !coarse && stage && layers.length) {
    let tx = 0;
    let ty = 0;
    let cx = 0;
    let cy = 0;
    let raf = 0;

    function tick() {
      cx += (tx - cx) * 0.1;
      cy += (ty - cy) * 0.1;
      const done = Math.abs(tx - cx) < 0.002 && Math.abs(ty - cy) < 0.002;
      for (let i = 0; i < layers.length; i++) {
        const el = layers[i];
        const depth = parseFloat(el.getAttribute("data-depth") || "0.05");
        el.style.setProperty("--px", (cx * depth * 115).toFixed(2) + "px");
        el.style.setProperty("--py", (cy * depth * 95).toFixed(2) + "px");
      }
      stage.style.transform =
        "rotateY(" + (cx * 1.4).toFixed(2) + "deg) rotateX(" + (-cy * 1.2).toFixed(2) + "deg)";
      if (!done) {
        raf = window.requestAnimationFrame(tick);
      } else {
        raf = 0;
      }
    }

    function schedule() {
      if (!raf) raf = window.requestAnimationFrame(tick);
    }

    window.addEventListener(
      "pointermove",
      (ev) => {
        const r = stage.getBoundingClientRect();
        if (!r.width || !r.height) return;
        tx = Math.max(-1, Math.min(1, ((ev.clientX - r.left) / r.width) * 2 - 1));
        ty = Math.max(-1, Math.min(1, ((ev.clientY - r.top) / r.height) * 2 - 1));
        schedule();
      },
      { passive: true }
    );

    window.addEventListener("pointerleave", () => {
      tx = 0;
      ty = 0;
      schedule();
    });
  }
})();
