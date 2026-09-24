/* main.js - small, dependency-free helpers used on every page.
   Each block below is independent, so you can read them one at a time. */
(function () {
  "use strict";

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var root = document.documentElement;

  /* ---- Icons (Lucide). If the CDN is blocked the page still works without icons. ---- */
  function renderIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  }

  /* ---- Theme picker: System / Midnight / Aurora / Ocean / Light ----
     "system" is stored as the preference and kept in sync with the OS;
     the other four are fixed choices that override the OS setting. */
  var lightMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;

  function resolveTheme(pref) {
    if (pref !== "system") return pref;
    return (lightMedia && lightMedia.matches) ? "light" : "midnight";
  }
  function setTheme(pref) {
    var resolved = resolveTheme(pref);
    root.setAttribute("data-theme", resolved);
    root.setAttribute("data-theme-pref", pref);
    try { localStorage.setItem("theme", pref); } catch (e) { /* storage blocked: ignore */ }
    document.querySelectorAll("[data-theme-option]").forEach(function (b) {
      b.classList.toggle("active", b.dataset.themeOption === pref);
    });
  }
  if (lightMedia) {
    var onSystemChange = function () {
      if (root.getAttribute("data-theme-pref") === "system") setTheme("system");
    };
    if (lightMedia.addEventListener) lightMedia.addEventListener("change", onSystemChange);
    else if (lightMedia.addListener) lightMedia.addListener(onSystemChange); // older Safari
  }
  document.querySelectorAll("[data-theme-menu-toggle]").forEach(function (btn) {
    var menu = btn.parentElement.querySelector("[data-theme-menu]");
    if (!menu) return;
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      var open = menu.hasAttribute("hidden");
      document.querySelectorAll("[data-theme-menu]").forEach(function (m) { m.setAttribute("hidden", ""); });
      if (open) { menu.removeAttribute("hidden"); btn.setAttribute("aria-expanded", "true"); }
      else { btn.setAttribute("aria-expanded", "false"); }
    });
  });
  document.addEventListener("click", function () {
    document.querySelectorAll("[data-theme-menu]").forEach(function (m) { m.setAttribute("hidden", ""); });
    document.querySelectorAll("[data-theme-menu-toggle]").forEach(function (b) { b.setAttribute("aria-expanded", "false"); });
  });
  document.querySelectorAll("[data-theme-option]").forEach(function (btn) {
    btn.addEventListener("click", function () { setTheme(btn.dataset.themeOption); });
  });
  setTheme(root.getAttribute("data-theme-pref") || "system");

  /* ---- Loading screen (once per browser session) ---- */
  function hideLoader() {
    var loader = document.getElementById("page-loader");
    if (!loader) return;
    loader.classList.add("is-hidden");
    setTimeout(function () { root.classList.remove("show-loader"); }, 450);
    try { sessionStorage.setItem("loaderSeen", "1"); } catch (e) { /* ignore */ }
  }
  if (root.classList.contains("show-loader")) {
    var started = Date.now();
    window.addEventListener("load", function () {
      // Show the animation for at least 700 ms so it does not just flash.
      setTimeout(hideLoader, Math.max(0, 700 - (Date.now() - started)));
    });
    setTimeout(hideLoader, 4000); // safety net if "load" never fires
  }

  /* ---- Mobile: public menu and dashboard sidebar ---- */
  var navToggle = document.querySelector("[data-nav-toggle]");
  if (navToggle) {
    navToggle.addEventListener("click", function () {
      var open = document.querySelector(".site-header").classList.toggle("nav-open");
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }
  function setSidebar(open) {
    document.body.classList.toggle("sidebar-open", open);
    var btn = document.querySelector("[data-sidebar-open]");
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  document.querySelectorAll("[data-sidebar-open]").forEach(function (el) {
    el.addEventListener("click", function () { setSidebar(true); });
  });
  document.querySelectorAll("[data-sidebar-close]").forEach(function (el) {
    el.addEventListener("click", function () { setSidebar(false); });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") setSidebar(false);
  });

  /* ---- Toast messages: close button + auto-dismiss ---- */
  document.querySelectorAll(".toast").forEach(function (toast) {
    function remove() { toast.remove(); }
    var close = toast.querySelector(".toast-close");
    if (close) close.addEventListener("click", remove);
    setTimeout(remove, 7000);
  });

  /* ---- Scroll reveal ---- */
  var revealItems = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && !reduceMotion) {
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.12 });
    revealItems.forEach(function (el) { observer.observe(el); });
  } else {
    revealItems.forEach(function (el) { el.classList.add("is-visible"); });
  }

  /* ---- Layer 4: mouse + scroll parallax for the background shapes.
     Each .shape reads --mx/--my (set here) through its own --pf depth factor in CSS,
     so this one small loop drives every blob at a different strength. Eased with a
     lerp so it glides instead of snapping to the pointer. ---- */
  var bgShapes = document.querySelector(".bg-shapes");
  if (bgShapes && !reduceMotion) {
    var mouseX = 0, mouseY = 0, scrollOffset = 0, curX = 0, curY = 0;
    var fine = window.matchMedia("(pointer: fine)").matches;

    if (fine) {
      window.addEventListener("mousemove", function (e) {
        mouseX = (e.clientX / window.innerWidth - 0.5) * 40;
        mouseY = (e.clientY / window.innerHeight - 0.5) * 40;
      }, { passive: true });
    }
    window.addEventListener("scroll", function () {
      scrollOffset = -Math.min(window.scrollY * 0.04, 30);
    }, { passive: true });

    (function tickParallax() {
      var targetX = mouseX, targetY = mouseY + scrollOffset;
      curX += (targetX - curX) * 0.06;
      curY += (targetY - curY) * 0.06;
      bgShapes.style.setProperty("--mx", curX.toFixed(2) + "px");
      bgShapes.style.setProperty("--my", curY.toFixed(2) + "px");
      window.requestAnimationFrame(tickParallax);
    })();
  }

  /* ---- Layer 3: floating particles, drawn on a lightweight canvas ---- */
  (function particles() {
    var canvas = document.getElementById("bg-particles");
    if (!canvas || reduceMotion) return;
    var ctx = canvas.getContext("2d");
    var dots = [], dpr = Math.min(window.devicePixelRatio || 1, 2);
    var color = getComputedStyle(root).getPropertyValue("--particle").trim() || "rgba(139,146,255,.5)";
    var rgbMatch = color.match(/\d+(\.\d+)?/g) || [139, 146, 255];
    var pr = rgbMatch[0], pg = rgbMatch[1], pb = rgbMatch[2];
    function colorAt(alpha) { return "rgba(" + pr + "," + pg + "," + pb + "," + alpha.toFixed(2) + ")"; }

    function size() {
      canvas.width = window.innerWidth * dpr;
      canvas.height = window.innerHeight * dpr;
      canvas.style.width = window.innerWidth + "px";
      canvas.style.height = window.innerHeight + "px";
    }
    function seed() {
      var count = Math.min(55, Math.round((window.innerWidth * window.innerHeight) / 32000));
      dots = [];
      for (var i = 0; i < count; i++) {
        dots.push({
          x: Math.random() * window.innerWidth,
          y: Math.random() * window.innerHeight,
          r: 0.7 + Math.random() * 1.7,
          speed: 0.1 + Math.random() * 0.26,
          drift: (Math.random() - 0.5) * 0.15,
          twinklePhase: Math.random() * Math.PI * 2,
          twinkleSpeed: 0.008 + Math.random() * 0.014
        });
      }
    }
    function tick(ts) {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);

      // Faint constellation lines between nearby particles - capped distance keeps this cheap.
      var maxLinkDist = 120;
      ctx.lineWidth = 0.6;
      for (var i = 0; i < dots.length; i++) {
        for (var j = i + 1; j < dots.length; j++) {
          var dx = dots[i].x - dots[j].x, dy = dots[i].y - dots[j].y;
          var dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < maxLinkDist) {
            ctx.strokeStyle = colorAt(0.08 * (1 - dist / maxLinkDist));
            ctx.beginPath();
            ctx.moveTo(dots[i].x, dots[i].y);
            ctx.lineTo(dots[j].x, dots[j].y);
            ctx.stroke();
          }
        }
      }

      dots.forEach(function (d) {
        d.y -= d.speed;
        d.x += d.drift;
        d.twinklePhase += d.twinkleSpeed;
        if (d.y < -4) { d.y = window.innerHeight + 4; d.x = Math.random() * window.innerWidth; }
        if (d.x < -4) d.x = window.innerWidth + 4;
        if (d.x > window.innerWidth + 4) d.x = -4;
        var alpha = 0.35 + 0.35 * (0.5 + 0.5 * Math.sin(d.twinklePhase));
        ctx.fillStyle = colorAt(alpha);
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
        ctx.fill();
      });
      window.requestAnimationFrame(tick);
    }
    size(); seed();
    window.addEventListener("resize", function () { size(); seed(); });
    window.requestAnimationFrame(tick);
  })();

  /* ---- Number count-up on stat cards ---- */
  function countUp(el, from, to, duration, onDone) {
    if (reduceMotion || from === to) { el.textContent = to; if (onDone) onDone(); return; }
    var start = null;
    function frame(ts) {
      if (start === null) start = ts;
      var t = Math.min((ts - start) / duration, 1);
      var eased = 1 - Math.pow(1 - t, 3);
      el.textContent = Math.round(from + (to - from) * eased);
      if (t < 1) { window.requestAnimationFrame(frame); } else if (onDone) { onDone(); }
    }
    window.requestAnimationFrame(frame);
  }
  document.querySelectorAll("[data-count]").forEach(function (el) {
    countUp(el, 0, parseInt(el.dataset.count, 10) || 0, 900);
  });

  /* ---- Landing page: conflicts count down to zero as the sample timetable settles ---- */
  var conflictEl = document.getElementById("conflict-count");
  if (conflictEl) {
    var chips = document.querySelectorAll(".tt .chip").length;
    var delay = 350;                       // matches the CSS animation delay
    var duration = Math.max(600, chips * 85);
    var pill = conflictEl.closest(".tt-status");
    setTimeout(function () {
      countUp(conflictEl, parseInt(conflictEl.dataset.from, 10) || 0, 0, duration, function () {
        if (pill) pill.classList.add("is-clear");
      });
    }, reduceMotion ? 0 : delay);
  }

  /* ---- Login page: show/hide password ---- */
  document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = document.getElementById(btn.dataset.togglePassword);
      if (!input) return;
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
    });
  });

  /* ---- Login page: fill in the demo account (values are rendered by the server) ---- */
  document.querySelectorAll("[data-demo-email]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var email = document.getElementById("email");
      var password = document.getElementById("password");
      var role = document.querySelector('input[name="role"][value="' + btn.dataset.demoRole + '"]');
      if (email) email.value = btn.dataset.demoEmail;
      if (password) password.value = btn.dataset.demoPassword;
      if (role) role.checked = true;
    });
  });

  document.addEventListener("DOMContentLoaded", renderIcons);
  window.addEventListener("load", renderIcons);
})();
