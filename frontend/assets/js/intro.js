/* Al-Muriyat Equestrian Stable — Cinematic Horse Introduction Controller
   Exact sequence:
   1. Idle video (12s) loops muted indefinitely. No auto-transition / no timer.
   2. User clicks/taps #horse-trigger (or presses Enter/Space while #horse-trigger is focused).
   3. Idle stops; gallop video (4s) starts from time 0 and plays ONCE (never loops).
   4. Near gallop completion, a smooth fade-to-black veil darkens the scene gradually.
   5. Brief dark cinematic moment, then the main homepage smoothly fades into view.
   6. Does not replay during normal navigation (sessionStorage flag).
   7. Respects prefers-reduced-motion.
*/
(function () {
  "use strict";

  const INTRO_KEY = "am_intro_completed_v1";
  const FADE_LEAD_SECONDS = 0.65;
  const DARK_HOLD_MS = 280;
  const REVEAL_FADE_MS = 720;

  function prefersReducedMotion() {
    try {
      return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (_e) {
      return false;
    }
  }

  function initIntro() {
    const overlay = document.getElementById("intro-overlay");
    if (!overlay) return;

    const idleVideo = document.getElementById("horse-idle-video");
    const gallopVideo = document.getElementById("horse-gallop-video");
    const fadeVeil = document.getElementById("intro-fade-veil");
    const trigger = document.getElementById("horse-trigger");
    const audioBtn = document.getElementById("intro-audio-btn");
    const fallbackMsg = document.getElementById("intro-fallback-msg");
    const replayBtn = document.getElementById("replay-intro-btn");

    let transitioning = false;
    let soundEnabled = false;
    let holdTimer = null;
    let revealTimer = null;

    function clearTimers() {
      if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
      if (revealTimer) { clearTimeout(revealTimer); revealTimer = null; }
    }

    function hideIntroImmediate() {
      clearTimers();
      overlay.classList.add("is-hidden");
      overlay.classList.remove("is-transitioning", "is-dark-hold", "is-revealing-home");
      overlay.setAttribute("aria-hidden", "true");
      if (fadeVeil) fadeVeil.classList.remove("is-active");
      document.body.classList.remove("intro-active");
      document.body.classList.add("home-revealed");
      if (idleVideo) idleVideo.pause();
      if (gallopVideo) gallopVideo.pause();
    }

    function showIntro() {
      clearTimers();
      transitioning = false;
      overlay.classList.remove("is-hidden", "is-transitioning", "is-dark-hold", "is-revealing-home");
      overlay.setAttribute("aria-hidden", "false");
      if (fadeVeil) fadeVeil.classList.remove("is-active");
      document.body.classList.add("intro-active");
      document.body.classList.remove("home-revealed");
      if (trigger) trigger.disabled = false;
      if (fallbackMsg) fallbackMsg.hidden = true;

      if (gallopVideo) {
        gallopVideo.classList.remove("is-active");
        gallopVideo.pause();
        gallopVideo.currentTime = 0;
        gallopVideo.muted = true;
      }
      if (idleVideo) {
        idleVideo.classList.remove("is-stopped");
        idleVideo.muted = !soundEnabled;
        idleVideo.currentTime = 0;
        const p = idleVideo.play();
        if (p && typeof p.catch === "function") {
          p.catch(() => {
            if (fallbackMsg) {
              fallbackMsg.hidden = false;
              fallbackMsg.textContent = "اضغط على الشاشة لبدء العرض أو الدخول إلى الموقع.";
            }
          });
        }
      }
    }

    function completeIntroWithFade() {
      try {
        sessionStorage.setItem(INTRO_KEY, "1");
      } catch (_e) {}

      if (prefersReducedMotion()) {
        hideIntroImmediate();
        return;
      }

      // Ensure veil is fully darkened before brief cinematic beat
      if (fadeVeil) fadeVeil.classList.add("is-active");
      overlay.classList.add("is-dark-hold");

      holdTimer = setTimeout(() => {
        // Hide videos behind solid dark veil, then smoothly reveal homepage
        if (idleVideo) idleVideo.pause();
        if (gallopVideo) gallopVideo.pause();
        document.body.classList.remove("intro-active");
        document.body.classList.add("home-revealed");
        overlay.classList.add("is-revealing-home");
        overlay.setAttribute("aria-hidden", "true");

        revealTimer = setTimeout(() => {
          overlay.classList.add("is-hidden");
          overlay.classList.remove("is-transitioning", "is-dark-hold", "is-revealing-home");
          if (fadeVeil) fadeVeil.classList.remove("is-active");
        }, REVEAL_FADE_MS);
      }, DARK_HOLD_MS);
    }

    function startGallopSequence() {
      if (transitioning) return;
      transitioning = true;
      overlay.classList.add("is-transitioning");
      if (trigger) trigger.disabled = true;

      if (idleVideo) {
        idleVideo.pause();
        idleVideo.classList.add("is-stopped");
      }

      if (!gallopVideo) {
        completeIntroWithFade();
        return;
      }

      gallopVideo.loop = false;
      gallopVideo.currentTime = 0;
      gallopVideo.muted = !soundEnabled;
      gallopVideo.classList.add("is-active");

      let fadeStarted = false;
      let finished = false;

      const onTimeUpdate = () => {
        if (fadeStarted || finished || prefersReducedMotion()) return;
        const dur = gallopVideo.duration;
        if (Number.isFinite(dur) && dur > 1.0 && gallopVideo.currentTime >= Math.max(0, dur - FADE_LEAD_SECONDS)) {
          fadeStarted = true;
          if (fadeVeil) fadeVeil.classList.add("is-active");
        }
      };

      const cleanupListeners = () => {
        gallopVideo.removeEventListener("timeupdate", onTimeUpdate);
        gallopVideo.removeEventListener("ended", onEnded);
        gallopVideo.removeEventListener("error", onError);
      };

      const onEnded = () => {
        if (finished) return;
        finished = true;
        cleanupListeners();
        completeIntroWithFade();
      };

      // Graceful fallback only if video media errors
      const onError = () => {
        if (finished) return;
        finished = true;
        cleanupListeners();
        if (fallbackMsg) {
          fallbackMsg.hidden = false;
          fallbackMsg.textContent = "تعذّر تشغيل فيديو الجري؛ جارٍ فتح الموقع.";
        }
        completeIntroWithFade();
      };

      gallopVideo.addEventListener("timeupdate", onTimeUpdate);
      gallopVideo.addEventListener("ended", onEnded);
      gallopVideo.addEventListener("error", onError, { once: true });

      const playPromise = gallopVideo.play();
      if (playPromise && typeof playPromise.catch === "function") {
        playPromise.catch(() => {
          gallopVideo.muted = true;
          gallopVideo.play().catch(onError);
        });
      }
    }

    if (trigger) {
      trigger.addEventListener("click", () => startGallopSequence());
      // Keyboard: Enter/Space ONLY when #horse-trigger itself is focused (never global)
      trigger.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          startGallopSequence();
        }
      });
    }

    if (audioBtn) {
      audioBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        soundEnabled = !soundEnabled;
        if (idleVideo && !transitioning) idleVideo.muted = !soundEnabled;
        if (gallopVideo) gallopVideo.muted = !soundEnabled;
        audioBtn.setAttribute("aria-pressed", soundEnabled ? "true" : "false");
        audioBtn.textContent = soundEnabled ? "إيقاف الصوت" : "تشغيل الصوت";
      });
    }

    if (idleVideo) {
      idleVideo.addEventListener("error", () => {
        if (fallbackMsg) {
          fallbackMsg.hidden = false;
          fallbackMsg.textContent = "اضغط للدخول إلى إسطبل الموريات للفروسية.";
        }
      }, { once: true });
    }

    if (replayBtn) {
      replayBtn.addEventListener("click", (e) => {
        e.preventDefault();
        try { sessionStorage.removeItem(INTRO_KEY); } catch (_e) {}
        showIntro();
        if (trigger) trigger.focus();
      });
    }

    // Decide initial state
    let alreadySeen = false;
    try {
      alreadySeen = sessionStorage.getItem(INTRO_KEY) === "1";
    } catch (_e) {}

    const params = new URLSearchParams(window.location.search);
    if (params.get("intro") === "1") {
      alreadySeen = false;
    }

    if (alreadySeen) {
      hideIntroImmediate();
    } else {
      showIntro();
    }
  }

  document.addEventListener("DOMContentLoaded", initIntro);
})();
