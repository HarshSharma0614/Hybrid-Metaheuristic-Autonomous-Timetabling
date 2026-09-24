/* enhance.js - Timmy & Tia AI mascots + page-transition veil.
   Loaded on every page (see base.html). createMascot() is a no-op for
   whichever character isn't in the DOM, so this stays a safe include on
   every page regardless of role. */
(function () {
  "use strict";
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var finePointer = window.matchMedia("(pointer: fine)").matches;

  /* ---------------------------------------------------------------------
     One mascot instance: idle blink/breathe, cursor-look, greeting,
     click-to-open, and the thinking/celebrate/concerned reactions any page
     can trigger with:
       document.dispatchEvent(new CustomEvent("timmy:thinking-start"))
       document.dispatchEvent(new CustomEvent("timmy:thinking-stop"))
       document.dispatchEvent(new CustomEvent("timmy:celebrate", {detail:{text}}))
       document.dispatchEvent(new CustomEvent("timmy:concerned", {detail:{text}}))
     (swap "timmy" for "tia" for the student mascot - same four events).
  --------------------------------------------------------------------- */
  function createMascot(key, greetings) {
    var el = document.getElementById(key);
    if (!el) return;

    var eyeL = document.getElementById(key + "-eye-l");
    var eyeR = document.getElementById(key + "-eye-r");
    var mouth = document.getElementById(key + "-mouth");
    var bubble = document.getElementById(key + "-bubble");
    var neutralMouth = mouth.getAttribute("d");
    var happyMouth = "M 45 57 Q 60 70 75 57";
    var concernedMouth = "M 48 61 Q 60 54 72 61";

    function say(text, ms) {
      if (!bubble) return;
      bubble.textContent = text;
      el.classList.add("show-bubble");
      window.clearTimeout(say._t);
      say._t = window.setTimeout(function () { el.classList.remove("show-bubble"); }, ms || 3200);
    }

    /* Blink at a random-ish interval so it feels alive, not mechanical. */
    if (!reduceMotion) {
      (function blinkLoop() {
        var delay = 2600 + Math.random() * 2600;
        window.setTimeout(function () {
          el.classList.add("is-blinking");
          window.setTimeout(function () { el.classList.remove("is-blinking"); }, 140);
          blinkLoop();
        }, delay);
      })();
    }

    /* Look toward the cursor, in a small range, only on fine-pointer
       (non-touch) desktops - eased so it glides, not snaps. */
    if (finePointer && !reduceMotion && eyeL && eyeR) {
      var curX = 0, curY = 0, targetX = 0, targetY = 0;
      document.addEventListener("mousemove", function (e) {
        var rect = el.getBoundingClientRect();
        var cx = rect.left + rect.width / 2, cy = rect.top + rect.height * 0.4;
        var dx = e.clientX - cx, dy = e.clientY - cy;
        var dist = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
        var max = 1.8;
        targetX = (dx / dist) * Math.min(max, dist / 60);
        targetY = (dy / dist) * Math.min(max, dist / 60);
      }, { passive: true });
      (function tick() {
        curX += (targetX - curX) * 0.12;
        curY += (targetY - curY) * 0.12;
        var t = "translate(" + curX.toFixed(1) + "px," + curY.toFixed(1) + "px)";
        eyeL.style.transform = t;
        eyeR.style.transform = t;
        window.requestAnimationFrame(tick);
      })();
    }

    /* Click / Enter opens the AI Assistant when the page gave a link, or
       just greets the person when there's nowhere to send them yet. */
    function activate() {
      var href = el.dataset.href;
      if (href) { window.location.href = href; return; }
      say("How can I help with your timetable?");
    }
    el.addEventListener("click", activate);
    el.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activate(); }
    });

    /* One friendly greeting per browser session, timed after the card
       entrance animations so it feels like the last thing to arrive. */
    var hour = new Date().getHours();
    var greeting = hour < 12 ? greetings.morning : hour < 18 ? greetings.afternoon : greetings.evening;
    try {
      if (!sessionStorage.getItem(key + "Greeted")) {
        sessionStorage.setItem(key + "Greeted", "1");
        window.setTimeout(function () {
          el.classList.add("is-waving");
          say(greeting, 3600);
          window.setTimeout(function () { el.classList.remove("is-waving"); }, 1500);
        }, reduceMotion ? 300 : 1000);
      }
    } catch (e) { /* storage blocked: skip the once-per-session greeting */ }

    function burstConfetti() {
      if (reduceMotion) return;
      var rect = el.getBoundingClientRect();
      var colors = ["var(--accent-lime)", "var(--accent-cyan)", "var(--accent-purple)", "var(--accent-amber)"];
      for (var i = 0; i < 14; i++) {
        var span = document.createElement("span");
        span.className = "m-confetti";
        span.style.left = (rect.left + rect.width / 2) + "px";
        span.style.top = (rect.top + rect.height * 0.15) + "px";
        span.style.background = colors[i % colors.length];
        var angle = Math.random() * Math.PI * 2;
        var dist = 40 + Math.random() * 50;
        span.style.setProperty("--cx", (Math.cos(angle) * dist).toFixed(0) + "px");
        span.style.setProperty("--cy", (-Math.abs(Math.sin(angle) * dist) - 20).toFixed(0) + "px");
        span.style.setProperty("--cr", Math.round(Math.random() * 360) + "deg");
        document.body.appendChild(span);
        window.setTimeout(function (node) { return function () { node.remove(); }; }(span), 950);
      }
    }

    document.addEventListener(key + ":thinking-start", function () {
      el.classList.add("is-thinking");
    });
    document.addEventListener(key + ":thinking-stop", function () {
      el.classList.remove("is-thinking");
    });
    document.addEventListener(key + ":celebrate", function (e) {
      el.classList.remove("is-concerned", "is-thinking");
      mouth.setAttribute("d", happyMouth);
      el.classList.add("is-celebrating");
      burstConfetti();
      say((e.detail && e.detail.text) || "Timetable generated successfully!", 4200);
      window.setTimeout(function () {
        el.classList.remove("is-celebrating");
        mouth.setAttribute("d", neutralMouth);
      }, 1900);
    });
    document.addEventListener(key + ":concerned", function (e) {
      el.classList.remove("is-thinking");
      mouth.setAttribute("d", concernedMouth);
      el.classList.add("is-concerned");
      say((e.detail && e.detail.text) || "Something needs your attention.", 4200);
      window.setTimeout(function () {
        el.classList.remove("is-concerned");
        mouth.setAttribute("d", neutralMouth);
      }, 3200);
    });
  }

  createMascot("timmy", {
    morning: "Good morning! Ready for today's schedule?",
    afternoon: "Hi there - need anything from your timetable?",
    evening: "Evening! I'm here if you need me."
  });
  createMascot("tia", {
    morning: "Good morning! Ready for today's classes? \uD83D\uDC4B",
    afternoon: "Hi! Need anything about your classes?",
    evening: "Evening! I'm here if you need me."
  });

  /* ---------------------------------------------------------------------
     Analytics occupancy heatmap: toggle between room-% and teacher-% shading.
     Pure DOM, independent of whether Chart.js loaded - harmless no-op on
     any page without a heatmap.
  --------------------------------------------------------------------- */
  var heatmapTabs = document.querySelectorAll("[data-heatmap-view]");
  if (heatmapTabs.length) {
    var cells = document.querySelectorAll(".heatmap-cell");
    heatmapTabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        heatmapTabs.forEach(function (t) { t.classList.remove("active"); t.setAttribute("aria-selected", "false"); });
        tab.classList.add("active");
        tab.setAttribute("aria-selected", "true");
        var view = tab.dataset.heatmapView;
        var key = view === "teacher_pct" ? "teacher" : "room";
        cells.forEach(function (cell) {
          var pct = cell.dataset[key] || "0";
          cell.style.setProperty("--pct", pct);
          var span = cell.querySelector("span");
          if (span) span.textContent = pct + "%";
        });
      });
    });
  }

  /* ---------------------------------------------------------------------
     Generic "copy to clipboard" button: <button data-copy-target="id">.
     Used by the student calendar-subscribe link; harmless no-op elsewhere.
  --------------------------------------------------------------------- */
  document.querySelectorAll("[data-copy-target]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = document.getElementById(btn.dataset.copyTarget);
      if (!input) return;
      var done = function () {
        var original = btn.innerHTML;
        btn.textContent = "Copied!";
        window.setTimeout(function () { btn.innerHTML = original; }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(input.value).then(done, function () {
          input.select(); document.execCommand("copy"); done();
        });
      } else {
        input.select();
        document.execCommand("copy");
        done();
      }
    });
  });

  /* ---------------------------------------------------------------------
     Subtle page-exit transition for same-page internal navigation
     (section 4 of the brief). Full server-rendered pages already fade IN
     via style.css's page-in animation; this adds a short fade/blur OUT
     before the browser actually navigates, so it reads as one continuous
     transition rather than an abrupt cut. Skipped entirely when the user
     prefers reduced motion.
  --------------------------------------------------------------------- */
  if (!reduceMotion) {
    var veil = document.createElement("div");
    veil.className = "page-veil";
    veil.setAttribute("aria-hidden", "true");
    document.body.appendChild(veil);

    document.addEventListener("click", function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var a = e.target.closest && e.target.closest("a[href]");
      if (!a) return;
      if (a.target && a.target !== "" && a.target !== "_self") return;
      if (a.hasAttribute("download")) return;
      var href = a.getAttribute("href") || "";
      if (!href || href.charAt(0) === "#" || href.indexOf("mailto:") === 0 || href.indexOf("tel:") === 0) return;
      var url;
      try { url = new URL(a.href, window.location.href); } catch (err) { return; }
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      e.preventDefault();
      document.body.classList.add("is-leaving");
      window.setTimeout(function () { window.location.href = a.href; }, 190);
    });
  }
})();
