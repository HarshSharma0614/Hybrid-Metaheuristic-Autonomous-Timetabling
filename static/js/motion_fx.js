/* ==========================================================================
   motion_fx.js — Interactive Light-Theme Motion & Micro-Interaction Engine
   1. Multi-color glowing particle constellation + cursor attraction + click shockwaves
   2. Smooth gliding cursor prism aura
   3. Per-card pointer spotlight + velvety 3D perspective tilt
   4. Magnetic buttons + liquid click ripples + colorful spark bursts
   5. Radial gauge draw-in animation + live dashboard clock
   ========================================================================== */
(function () {
  "use strict";

  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var finePointer = window.matchMedia && window.matchMedia("(pointer: fine)").matches;
  var root = document.documentElement;

  /* ---------- Theme-aware Sparkling White & Crimson color palettes ---------- */
  var PALETTES = {
    light:    ["#DA4453", "#F28B93", "#363636", "#E85D6B", "#46B450", "#63636E"],
    pastel:   ["#E85D6B", "#F28B93", "#DA4453", "#363636", "#F9C6CB", "#46B450"],
    sunset:   ["#B91C2C", "#DA4453", "#363636", "#F28B93", "#63636E", "#46B450"],
    mint:     ["#DA4453", "#46B450", "#363636", "#F28B93", "#63636E", "#B91C2C"],
    midnight: ["#DA4453", "#F28B93", "#FFFFFF", "#46B450", "#E85D6B", "#B6AEB2"]
  };

  function currentPalette() {
    var t = root.getAttribute("data-theme") || "light";
    return PALETTES[t] || PALETTES.light;
  }

  function hexToRgba(hex, alpha) {
    var h = hex.replace("#", "");
    var r = parseInt(h.substring(0, 2), 16);
    var g = parseInt(h.substring(2, 4), 16);
    var b = parseInt(h.substring(4, 6), 16);
    return "rgba(" + r + "," + g + "," + b + "," + alpha.toFixed(3) + ")";
  }

  /* ---------- 1. Live Dashboard Clock ---------- */
  function initClock() {
    var els = document.querySelectorAll("[data-live-clock]");
    if (!els.length) return;
    function update() {
      var now = new Date();
      var txt = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      var day = now.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
      els.forEach(function (el) { el.textContent = day + " \u2022 " + txt; });
    }
    update();
    window.setInterval(update, 1000);
  }

  /* ---------- 2. Animated Quality Gauge Sweep ---------- */
  function initGaugeAnimation() {
    if (reduceMotion) return;
    document.querySelectorAll(".quality-gauge .value[data-target-offset]").forEach(function (circle) {
      var target = circle.getAttribute("data-target-offset");
      circle.style.strokeDashoffset = "402";
      window.requestAnimationFrame(function () {
        window.requestAnimationFrame(function () {
          circle.style.strokeDashoffset = target;
        });
      });
    });
  }

  /* ---------- 3. Interactive Multi-Color Particle Canvas ---------- */
  function initParticles() {
    var canvas = document.getElementById("bg-particles");
    if (!canvas || reduceMotion) return;
    var ctx = canvas.getContext("2d");
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var w = window.innerWidth, h = window.innerHeight;
    var dots = [], waves = [], bursts = [];
    var pointer = { x: -9999, y: -9999, active: false };

    function resize() {
      w = window.innerWidth;
      h = window.innerHeight;
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      canvas.style.width = w + "px";
      canvas.style.height = h + "px";
    }

    function seed() {
      var pal = currentPalette();
      var count = Math.min(72, Math.max(32, Math.round((w * h) / 22000)));
      dots = [];
      for (var i = 0; i < count; i++) {
        dots.push({
          x: Math.random() * w,
          y: Math.random() * h,
          vx: (Math.random() - 0.5) * 0.45,
          vy: -0.18 - Math.random() * 0.42,
          r: 1.4 + Math.random() * 2.8,
          color: pal[i % pal.length],
          phase: Math.random() * Math.PI * 2,
          phaseSpeed: 0.015 + Math.random() * 0.025
        });
      }
    }

    document.addEventListener("theme:changed", function () {
      var pal = currentPalette();
      dots.forEach(function (d, i) { d.color = pal[i % pal.length]; });
    });

    if (finePointer) {
      window.addEventListener("mousemove", function (e) {
        pointer.x = e.clientX;
        pointer.y = e.clientY;
        pointer.active = true;
      }, { passive: true });
      window.addEventListener("mouseleave", function () {
        pointer.active = false;
      });
    }

    /* Emit expanding shockwave + particle sparkles on click anywhere */
    document.addEventListener("click", function (e) {
      var pal = currentPalette();
      var c1 = pal[Math.floor(Math.random() * pal.length)];
      var c2 = pal[Math.floor(Math.random() * pal.length)];
      waves.push({ x: e.clientX, y: e.clientY, r: 4, maxR: 135, alpha: 0.45, color: c1 });
      waves.push({ x: e.clientX, y: e.clientY, r: 2, maxR: 82, alpha: 0.35, color: c2 });
      for (var i = 0; i < 12; i++) {
        var ang = (Math.PI * 2 * i) / 12 + (Math.random() - 0.5) * 0.4;
        var spd = 1.6 + Math.random() * 2.8;
        bursts.push({
          x: e.clientX,
          y: e.clientY,
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd,
          r: 1.8 + Math.random() * 2.4,
          life: 1,
          color: pal[i % pal.length]
        });
      }
    }, { passive: true });

    function tick() {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      /* Constellation links between nearby dots */
      var linkDist = 135;
      ctx.lineWidth = 0.85;
      for (var i = 0; i < dots.length; i++) {
        var a = dots[i];
        for (var j = i + 1; j < dots.length; j++) {
          var b = dots[j];
          var dx = a.x - b.x, dy = a.y - b.y;
          var dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < linkDist) {
            ctx.strokeStyle = hexToRgba(a.color, 0.14 * (1 - dist / linkDist));
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
        /* Luminous magnetic threads toward cursor */
        if (pointer.active) {
          var pdx = pointer.x - a.x, pdy = pointer.y - a.y;
          var pdist = Math.sqrt(pdx * pdx + pdy * pdy);
          if (pdist < 175 && pdist > 4) {
            ctx.strokeStyle = hexToRgba(a.color, 0.28 * (1 - pdist / 175));
            ctx.lineWidth = 1.1;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(pointer.x, pointer.y);
            ctx.stroke();
            /* Gentle swirl attraction */
            a.x += (pdx / pdist) * 0.32;
            a.y += (pdy / pdist) * 0.32;
          }
        }
      }

      /* Draw & move floating particles with soft halo */
      for (var k = 0; k < dots.length; k++) {
        var d = dots[k];
        d.x += d.vx;
        d.y += d.vy;
        d.phase += d.phaseSpeed;
        if (d.y < -12) { d.y = h + 12; d.x = Math.random() * w; }
        if (d.x < -12) d.x = w + 12;
        if (d.x > w + 12) d.x = -12;

        var pulse = 0.42 + 0.45 * (0.5 + 0.5 * Math.sin(d.phase));
        ctx.fillStyle = hexToRgba(d.color, pulse * 0.22);
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r * 3.1, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = hexToRgba(d.color, pulse);
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
        ctx.fill();
      }

      /* Expanding click shockwaves */
      for (var s = waves.length - 1; s >= 0; s--) {
        var wv = waves[s];
        wv.r += (wv.maxR - wv.r) * 0.08 + 1.4;
        wv.alpha *= 0.93;
        if (wv.alpha < 0.015) { waves.splice(s, 1); continue; }
        ctx.strokeStyle = hexToRgba(wv.color, wv.alpha);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(wv.x, wv.y, wv.r, 0, Math.PI * 2);
        ctx.stroke();
      }

      /* Click sparkle bursts */
      for (var m = bursts.length - 1; m >= 0; m--) {
        var pt = bursts[m];
        pt.x += pt.vx;
        pt.y += pt.vy;
        pt.vx *= 0.95;
        pt.vy *= 0.95;
        pt.life -= 0.028;
        if (pt.life <= 0) { bursts.splice(m, 1); continue; }
        ctx.fillStyle = hexToRgba(pt.color, pt.life * 0.85);
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, pt.r * pt.life, 0, Math.PI * 2);
        ctx.fill();
      }

      window.requestAnimationFrame(tick);
    }

    resize();
    seed();
    window.addEventListener("resize", function () { resize(); seed(); });
    window.requestAnimationFrame(tick);
  }

  /* ---------- 4. Smooth Gliding Cursor Prism Aura ---------- */
  function initCursorAura() {
    var aura = document.getElementById("cursor-aura");
    if (!aura || reduceMotion || !finePointer) return;
    var tx = -500, ty = -500, cx = -500, cy = -500;
    window.addEventListener("mousemove", function (e) {
      document.body.classList.add("has-pointer");
      tx = e.clientX - 220;
      ty = e.clientY - 220;
    }, { passive: true });
    (function loop() {
      cx += (tx - cx) * 0.12;
      cy += (ty - cy) * 0.12;
      aura.style.transform = "translate3d(" + cx.toFixed(1) + "px," + cy.toFixed(1) + "px,0)";
      window.requestAnimationFrame(loop);
    })();
  }

  /* ---------- 5. Per-Card Spotlight & Velvety 3D Perspective Tilt ---------- */
  function initCardTiltAndSpotlight() {
    if (reduceMotion || !finePointer) return;

    var spotlightSel = ".studio-card, .dash-card, .kpi-card, .u-stat, .quick-action-btn, .stat-link, .dash-hero, .sess";
    var tiltSel = ".studio-kpi, .kpi-card, .quick-action-btn, .u-stat, .stat-link";

    document.querySelectorAll(spotlightSel).forEach(function (card) {
      var enableTilt = card.matches(tiltSel);
      card.addEventListener("mousemove", function (e) {
        var r = card.getBoundingClientRect();
        var x = e.clientX - r.left;
        var y = e.clientY - r.top;
        card.style.setProperty("--card-mx", x.toFixed(1) + "px");
        card.style.setProperty("--card-my", y.toFixed(1) + "px");

        if (enableTilt) {
          card.classList.add("is-tilting");
          var px = (x / r.width) - 0.5;
          var py = (y / r.height) - 0.5;
          var rx = (-py * 10).toFixed(2);
          var ry = (px * 10).toFixed(2);
          card.style.transform = "perspective(900px) rotateX(" + rx + "deg) rotateY(" + ry + "deg) translateY(-6px) scale(1.02)";
        }
      });

      card.addEventListener("mouseleave", function () {
        if (enableTilt) {
          card.classList.remove("is-tilting");
          card.style.transform = "";
        }
      });
    });

    /* Subtle magnetic pull on primary buttons */
    document.querySelectorAll(".btn-primary, .dash-hero-actions .btn").forEach(function (btn) {
      btn.addEventListener("mousemove", function (e) {
        var r = btn.getBoundingClientRect();
        var mx = (e.clientX - (r.left + r.width / 2)) * 0.18;
        var my = (e.clientY - (r.top + r.height / 2)) * 0.22;
        btn.style.transform = "translate3d(" + mx.toFixed(1) + "px," + (my - 3).toFixed(1) + "px,0) scale(1.03)";
      });
      btn.addEventListener("mouseleave", function () {
        btn.style.transform = "";
      });
    });
  }

  /* ---------- 6. Tactile Click Ripples & Spark Bursts ---------- */
  function initClickEffects() {
    if (reduceMotion) return;
    var rippleSel = ".btn, .studio-pill-btn, .studio-tab, .studio-kpi, .quick-action-btn, .nav-item, .kpi-card, .u-stat, .icon-btn, .schedule-row, .stat-link";

    document.addEventListener("click", function (e) {
      var target = e.target.closest && e.target.closest(rippleSel);
      if (target) {
        var r = target.getBoundingClientRect();
        var size = Math.max(r.width, r.height) * 2.1;
        var rip = document.createElement("span");
        rip.className = "fx-ripple";
        rip.style.width = size + "px";
        rip.style.height = size + "px";
        rip.style.left = (e.clientX - r.left) + "px";
        rip.style.top = (e.clientY - r.top) + "px";
        target.appendChild(rip);
        window.setTimeout(function () { rip.remove(); }, 680);

        /* Colorful DOM spark pop on interactive clicks */
        var pal = currentPalette();
        for (var i = 0; i < 8; i++) {
          var sp = document.createElement("span");
          sp.className = "fx-spark";
          var col = pal[i % pal.length];
          var ang = (Math.PI * 2 * i) / 8 + (Math.random() - 0.5) * 0.45;
          var dist = 26 + Math.random() * 34;
          sp.style.left = e.clientX + "px";
          sp.style.top = e.clientY + "px";
          sp.style.background = col;
          sp.style.color = col;
          sp.style.setProperty("--sx", (Math.cos(ang) * dist).toFixed(1) + "px");
          sp.style.setProperty("--sy", (Math.sin(ang) * dist).toFixed(1) + "px");
          document.body.appendChild(sp);
          window.setTimeout(function (node) { return function () { node.remove(); }; }(sp), 700);
        }
      }
    });
  }

  function boot() {
    initClock();
    initGaugeAnimation();
    initParticles();
    initCursorAura();
    initCardTiltAndSpotlight();
    initClickEffects();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
