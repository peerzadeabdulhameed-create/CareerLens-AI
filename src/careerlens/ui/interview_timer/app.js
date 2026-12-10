(function () {
  "use strict";

  const qBox = document.getElementById("clQuestionBox");
  const qClock = document.getElementById("clQuestionClock");
  const qBar = document.getElementById("clQuestionBar");
  const sClock = document.getElementById("clSessionClock");
  const statusPill = document.getElementById("clStatusPill");
  const pauseBtn = document.getElementById("clPauseBtn");
  const voiceBtn = document.getElementById("clVoiceBtn");
  const timeUpBanner = document.getElementById("clTimeUpBanner");
  const voiceStatus = document.getElementById("clVoiceStatus");

  let state = {
    questionLimitSec: 180,
    qAccumulatedMs: 0,
    qStartedEpochMs: 0,
    sessAccumulatedMs: 0,
    sessStartedEpochMs: 0,
    paused: false,
    status: "active",
  };

  let tickHandle = 0;
  let lastFrameHeight = 0;
  let recognition = null;
  let listening = false;
  let capturedSpeech = "";

  function makeNonce() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "tm-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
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

  function fmtClock(totalSeconds) {
    const s = Math.max(0, Math.floor(totalSeconds));
    const mins = Math.floor(s / 60);
    const secs = s % 60;
    return String(mins).padStart(2, "0") + ":" + String(secs).padStart(2, "0");
  }

  function computeElapsedMs() {
    const now = Date.now();
    const qExtra = !state.paused && state.qStartedEpochMs > 0 ? Math.max(0, now - state.qStartedEpochMs) : 0;
    const sExtra =
      !state.paused && state.sessStartedEpochMs > 0 ? Math.max(0, now - state.sessStartedEpochMs) : 0;
    return {
      qMs: state.qAccumulatedMs + qExtra,
      sMs: state.sessAccumulatedMs + sExtra,
    };
  }

  function renderClock() {
    const elapsed = computeElapsedMs();
    const limitMs = Math.max(30, state.questionLimitSec) * 1000;
    const remainingSec = Math.max(0, Math.ceil((limitMs - elapsed.qMs) / 1000));
    const ratioPct = Math.max(0, Math.min(100, ((limitMs - elapsed.qMs) / limitMs) * 100));

    if (qClock) qClock.textContent = fmtClock(remainingSec);
    if (sClock) sClock.textContent = fmtClock(elapsed.sMs / 1000);
    if (qBar) qBar.style.width = ratioPct.toFixed(1) + "%";

    const isExpired = remainingSec <= 0;
    const isWarn = !isExpired && remainingSec <= Math.max(20, Math.floor(state.questionLimitSec * 0.25));
    if (qBox) {
      qBox.classList.toggle("is-warn", isWarn);
      qBox.classList.toggle("is-expired", isExpired);
    }
    if (timeUpBanner) {
      timeUpBanner.hidden = !isExpired;
    }
    if (statusPill) {
      statusPill.textContent =
        state.status === "ended" || state.status === "completed"
          ? "Ended"
          : state.status === "review"
          ? "Reviewing Feedback"
          : state.paused
          ? "Paused"
          : "Running";
    }
    if (pauseBtn) {
      pauseBtn.disabled =
        state.status === "ended" || state.status === "completed" || state.status === "review";
      pauseBtn.textContent =
        state.status === "review"
          ? "Reviewing Feedback"
          : state.paused
          ? "Resume Timer"
          : "Pause Timer";
    }
    syncHeight();
  }

  function initVoiceButton() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!voiceBtn) return;
    if (!SpeechRec) {
      voiceBtn.disabled = true;
      voiceBtn.textContent = "Voice Unavailable";
      if (voiceStatus) {
        voiceStatus.textContent =
          "Browser speech recognition is unavailable here — type your answer in the text box below.";
      }
      syncHeight();
      return;
    }
    voiceBtn.disabled = false;
    if (voiceStatus && !voiceStatus.textContent) {
      voiceStatus.textContent = "Voice ready: click Voice Answer to dictate, or type directly below.";
    }
  }

  if (pauseBtn) {
    pauseBtn.addEventListener("click", function () {
      const elapsed = computeElapsedMs();
      sendMsg("streamlit:setComponentValue", {
        value: {
          nonce: makeNonce(),
          action: state.paused ? "resume" : "pause",
          q_elapsed_sec: Math.floor(elapsed.qMs / 1000),
          sess_elapsed_sec: Math.floor(elapsed.sMs / 1000),
        },
        dataType: "json",
      });
    });
  }

  if (voiceBtn) {
    voiceBtn.addEventListener("click", function () {
      const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SpeechRec) return;
      if (listening && recognition) {
        listening = false;
        recognition.stop();
        voiceBtn.classList.remove("is-listening");
        voiceBtn.textContent = "Voice Answer";
        return;
      }
      capturedSpeech = "";
      let lastInterim = "";
      recognition = new SpeechRec();
      recognition.continuous = true;
      recognition.interimResults = true;
      recognition.lang = "en-IN";
      listening = true;
      voiceBtn.classList.add("is-listening");
      voiceBtn.textContent = "Stop Dictation";
      if (voiceStatus) voiceStatus.textContent = "Requesting microphone permission...";

      recognition.onstart = function () {
        if (voiceStatus) {
          voiceStatus.textContent =
            "Microphone permission granted — listening... speak clearly, then click Stop Dictation.";
        }
        syncHeight();
      };

      recognition.onresult = function (event) {
        let finalSeg = "";
        let interimSeg = "";
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const piece = event.results[i][0] ? event.results[i][0].transcript : "";
          if (event.results[i].isFinal) {
            finalSeg += piece + " ";
          } else {
            interimSeg += piece + " ";
          }
        }
        if (finalSeg.trim()) {
          capturedSpeech = (capturedSpeech + " " + finalSeg).trim();
          lastInterim = "";
        } else if (interimSeg.trim()) {
          lastInterim = interimSeg.trim();
        }
        const livePreview = (capturedSpeech + " " + lastInterim).trim();
        if (voiceStatus && livePreview) {
          voiceStatus.textContent = "Heard: " + livePreview.slice(0, 90);
          syncHeight();
        }
      };

      recognition.onerror = function (err) {
        listening = false;
        voiceBtn.classList.remove("is-listening");
        voiceBtn.textContent = "Voice Answer";
        const code = err && err.error ? String(err.error) : "blocked";
        if (voiceStatus) {
          if (code === "not-allowed" || code === "service-not-allowed") {
            voiceStatus.textContent =
              "Microphone permission denied. Enable mic access in browser settings or type below.";
          } else if (code === "audio-capture") {
            voiceStatus.textContent =
              "No microphone hardware found — type your answer in the text box below.";
          } else if (code === "no-speech") {
            voiceStatus.textContent =
              "No speech detected. Retry voice dictation or type your answer below.";
          } else {
            voiceStatus.textContent =
              "Voice recognition unavailable (" + code + ") — type your answer below.";
          }
        }
        syncHeight();
      };

      recognition.onend = function () {
        listening = false;
        voiceBtn.classList.remove("is-listening");
        voiceBtn.textContent = "Voice Answer";
        const combined = (capturedSpeech || lastInterim || "").trim();
        if (combined) {
          if (voiceStatus) voiceStatus.textContent = "Appended dictated response to answer box.";
          sendMsg("streamlit:setComponentValue", {
            value: {
              nonce: makeNonce(),
              action: "voice_transcript",
              transcript: combined,
            },
            dataType: "json",
          });
        } else if (voiceStatus && !voiceStatus.textContent.includes("denied")) {
          voiceStatus.textContent = "Voice dictation stopped — type or edit your answer below.";
        }
        syncHeight();
      };

      try {
        recognition.start();
      } catch (_e) {
        listening = false;
        voiceBtn.classList.remove("is-listening");
        voiceBtn.textContent = "Voice Answer";
      }
    });
  }

  window.addEventListener("message", function (ev) {
    if (!ev.data || ev.data.type !== "streamlit:render") return;
    const args = ev.data.args || {};
    state.questionLimitSec = Number(args.question_limit_seconds || 180);
    state.qAccumulatedMs = Number(args.q_accumulated_ms || 0);
    state.qStartedEpochMs = Number(args.q_started_epoch_ms || 0);
    state.sessAccumulatedMs = Number(args.sess_accumulated_ms || 0);
    state.sessStartedEpochMs = Number(args.sess_started_epoch_ms || 0);
    state.paused = Boolean(args.paused);
    state.status = String(args.status || "active");
    initVoiceButton();
    renderClock();
  });

  if (tickHandle) window.clearInterval(tickHandle);
  tickHandle = window.setInterval(renderClock, 500);

  sendMsg("streamlit:componentReady", { apiVersion: 1 });
  syncHeight();
})();
