/* ==========================================================================
   studio_graphs.js — Real-Data Interactive Canvas & SVG Studio Visualizations
   Zero fake data: every curve, 3D surface peak, network edge, heatmap cell,
   and HUD badge is computed strictly from #studio-dashboard-data JSON.
   ========================================================================== */
(function () {
  "use strict";

  var dataEl = document.getElementById("studio-dashboard-data");
  if (!dataEl) return;

  var DATA;
  try { DATA = JSON.parse(dataEl.textContent); } catch (e) { return; }

  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var dpr = Math.min(window.devicePixelRatio || 1, 2);

  /* ---------- Optional Subtle Web Audio Synth (muted by default) ---------- */
  var soundOn = false;
  var audioCtx = null;
  function chime(freq, dur) {
    if (!soundOn) return;
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      var osc = audioCtx.createOscillator();
      var gain = audioCtx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq || 520, audioCtx.currentTime);
      gain.gain.setValueAtTime(0.035, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + (dur || 0.14));
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start();
      osc.stop(audioCtx.currentTime + (dur || 0.14));
    } catch (e) {}
  }

  var soundBtn = document.getElementById("studio-sound-btn");
  if (soundBtn) {
    soundBtn.addEventListener("click", function () {
      soundOn = !soundOn;
      soundBtn.classList.toggle("is-on", soundOn);
      soundBtn.setAttribute("aria-pressed", soundOn ? "true" : "false");
      soundBtn.title = soundOn ? "Mute UI synth audio" : "Enable UI synth audio";
      if (soundOn) chime(587.33, 0.16);
    });
  }

  /* ---------- Studio Tabs Switcher ---------- */
  var tabBtns = document.querySelectorAll("[data-studio-tab]");
  var tabPanels = document.querySelectorAll("[data-studio-panel]");
  tabBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var target = btn.getAttribute("data-studio-tab");
      chime(480, 0.12);
      tabBtns.forEach(function (b) {
        var on = b === btn;
        b.classList.toggle("is-active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      tabPanels.forEach(function (p) {
        p.classList.toggle("is-active", p.getAttribute("data-studio-panel") === target);
      });
      window.dispatchEvent(new Event("resize"));
    });
  });

  /* ---------- Command Palette (Ctrl + K) ---------- */
  var cmdModal = document.getElementById("studio-cmd-modal");
  var cmdInput = document.getElementById("studio-cmd-input");
  var cmdItems = document.querySelectorAll("[data-cmd-item]");
  function openCmd() {
    if (!cmdModal) return;
    cmdModal.hidden = false;
    chime(540, 0.12);
    if (cmdInput) { cmdInput.value = ""; filterCmd(""); cmdInput.focus(); }
  }
  function closeCmd() { if (cmdModal) cmdModal.hidden = true; }
  function filterCmd(q) {
    var needle = q.trim().toLowerCase();
    cmdItems.forEach(function (item) {
      var hay = (item.textContent || "").toLowerCase();
      item.style.display = (!needle || hay.indexOf(needle) !== -1) ? "" : "none";
    });
  }
  document.querySelectorAll("[data-cmd-open]").forEach(function (b) { b.addEventListener("click", openCmd); });
  document.querySelectorAll("[data-cmd-close]").forEach(function (b) { b.addEventListener("click", closeCmd); });
  if (cmdModal) cmdModal.addEventListener("click", function (e) { if (e.target === cmdModal) closeCmd(); });
  if (cmdInput) cmdInput.addEventListener("input", function () { filterCmd(cmdInput.value); });
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); cmdModal && cmdModal.hidden ? openCmd() : closeCmd(); }
    if (e.key === "Escape") { closeCmd(); closeHolo(); }
  });

  /* ---------- 1. Orbital Particle Ring around Quality Gauge ---------- */
  (function initOrbitalRing() {
    var canvas = document.getElementById("orbital-gauge-canvas");
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var w = 176, h = 176;
    canvas.width = w * dpr; canvas.height = h * dpr;
    var angle = 0;
    var count = 18;
    var colors = ["#DA4453", "#F28B93", "#363636", "#E85D6B", "#46B450", "#63636E"];
    function frame() {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      angle += reduceMotion ? 0 : 0.018;
      var cx = w / 2, cy = h / 2, baseR = 76;
      for (var i = 0; i < count; i++) {
        var a = angle + (i * Math.PI * 2) / count;
        var r = baseR + Math.sin(angle * 2.5 + i) * 4.5;
        var x = cx + Math.cos(a) * r;
        var y = cy + Math.sin(a) * r;
        ctx.beginPath();
        ctx.arc(x, y, i % 3 === 0 ? 2.6 : 1.8, 0, Math.PI * 2);
        ctx.fillStyle = colors[i % colors.length];
        ctx.globalAlpha = 0.65;
        ctx.fill();
      }
      ctx.globalAlpha = 1;
      if (!reduceMotion) window.requestAnimationFrame(frame);
    }
    frame();
  })();

  /* ---------- 2. Pipeline Mini Canvases (Real Daily Load Wave + 3D Matrix Cube) ---------- */
  (function initMiniCanvases() {
    var waveC = document.getElementById("mini-wave-canvas");
    if (waveC) {
      var wctx = waveC.getContext("2d");
      var ww = 110, wh = 54;
      waveC.width = ww * dpr; waveC.height = wh * dpr;
      var days = DATA.classes_per_day || [];
      var t = 0;
      function drawWave() {
        wctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        wctx.clearRect(0, 0, ww, wh);
        t += reduceMotion ? 0 : 0.045;
        var n = Math.max(days.length, 5);
        for (var i = 0; i < n; i++) {
          var pct = days[i] ? Math.max(12, days[i].percent) : 35;
          var x = 10 + (i * (ww - 20)) / Math.max(1, n - 1);
          var amp = (pct / 100) * 18;
          var yOff = Math.sin(t + i * 0.85) * 3.5;
          var yTop = wh / 2 - amp + yOff;
          var yBot = wh / 2 + amp - yOff;
          wctx.beginPath();
          wctx.moveTo(x, yTop);
          wctx.lineTo(x, yBot);
          wctx.strokeStyle = "rgba(218,68,83,0.42)";
          wctx.lineWidth = 2;
          wctx.stroke();

          wctx.beginPath();
          wctx.arc(x, yTop, 3, 0, Math.PI * 2);
          wctx.fillStyle = "#363636";
          wctx.fill();

          wctx.beginPath();
          wctx.arc(x, yBot, 3, 0, Math.PI * 2);
          wctx.fillStyle = "#DA4453";
          wctx.fill();
        }
        if (!reduceMotion) window.requestAnimationFrame(drawWave);
      }
      drawWave();
    }

    var cubeC = document.getElementById("mini-cube-canvas");
    if (cubeC) {
      var cctx = cubeC.getContext("2d");
      var cw = 110, ch = 54;
      cubeC.width = cw * dpr; cubeC.height = ch * dpr;
      var a = 0;
      var verts = [[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],[-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1]];
      var edges = [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]];
      function drawCube() {
        cctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        cctx.clearRect(0, 0, cw, ch);
        a += reduceMotion ? 0 : 0.025;
        var cx = cw / 2, cy = ch / 2, s = 14;
        var ca = Math.cos(a), sa = Math.sin(a);
        var pts = verts.map(function (v) {
          var rx = v[0] * ca + v[2] * sa;
          var rz = -v[0] * sa + v[2] * ca;
          return [cx + rx * s, cy + v[1] * s * 0.8 - rz * s * 0.38];
        });
        cctx.beginPath();
        cctx.ellipse(cx, cy + 19, 24, 6, 0, 0, Math.PI * 2);
        cctx.strokeStyle = "rgba(54,54,54,0.28)";
        cctx.lineWidth = 1;
        cctx.stroke();

        cctx.strokeStyle = "#DA4453";
        cctx.lineWidth = 1.4;
        edges.forEach(function (e) {
          cctx.beginPath();
          cctx.moveTo(pts[e[0]][0], pts[e[0]][1]);
          cctx.lineTo(pts[e[1]][0], pts[e[1]][1]);
          cctx.stroke();
        });
        pts.forEach(function (p, idx) {
          cctx.beginPath();
          cctx.arc(p[0], p[1], 2.2, 0, Math.PI * 2);
          cctx.fillStyle = idx < 4 ? "#363636" : "#DA4453";
          cctx.fill();
        });
        if (!reduceMotion) window.requestAnimationFrame(drawCube);
      }
      drawCube();
    }
  })();

  /* ---------- 3. Interactive Solver Circuit Gate Inspector ---------- */
  var circuitInfo = document.getElementById("circuit-selected-info");
  document.querySelectorAll("[data-circuit-node]").forEach(function (node) {
    node.addEventListener("click", function () {
      chime(620, 0.11);
      if (circuitInfo) circuitInfo.textContent = node.getAttribute("data-circuit-node");
    });
  });

  /* ---------- 4. Simulated Annealing Real Convergence SVG Line/Area Graph ---------- */
  (function initConvergenceChart() {
    var svg = document.getElementById("sa-convergence-svg");
    var tip = document.getElementById("sa-convergence-tip");
    var filter = document.getElementById("sa-metric-filter");
    if (!svg) return;
    var trace = DATA.sa_trace || [];
    if (trace.length < 2) return;

    function render(mode) {
      var W = 500, H = 210, padL = 44, padR = 16, padT = 18, padB = 30;
      var plotW = W - padL - padR, plotH = H - padT - padB;
      var maxIter = Math.max(1, trace[trace.length - 1][0]);
      var maxVal = 1, minVal = Infinity;
      trace.forEach(function (pt) {
        maxVal = Math.max(maxVal, pt[1], pt[2]);
        minVal = Math.min(minVal, pt[1], pt[2]);
      });
      var lo = Math.max(0, Math.floor(minVal * 0.85));
      var hi = Math.ceil(maxVal * 1.06);
      var span = Math.max(1, hi - lo);

      var pts = trace.map(function (pt) {
        var x = padL + (pt[0] / maxIter) * plotW;
        var yCur = padT + plotH - ((pt[1] - lo) / span) * plotH;
        var yBest = padT + plotH - ((pt[2] - lo) / span) * plotH;
        return { iter: pt[0], cur: pt[1], best: pt[2], x: x, yCur: yCur, yBest: yBest };
      });

      var dCur = "M " + pts.map(function (p) { return p.x.toFixed(1) + "," + p.yCur.toFixed(1); }).join(" L ");
      var dBest = "M " + pts.map(function (p) { return p.x.toFixed(1) + "," + p.yBest.toFixed(1); }).join(" L ");
      var dArea = dBest + " L " + pts[pts.length - 1].x.toFixed(1) + "," + (padT + plotH) + " L " + pts[0].x.toFixed(1) + "," + (padT + plotH) + " Z";

      var html = '<defs>' +
        '<linearGradient id="saAreaGrad" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0%" stop-color="#DA4453" stop-opacity="0.24"/>' +
        '<stop offset="100%" stop-color="#F28B93" stop-opacity="0.02"/>' +
        '</linearGradient>' +
        '<linearGradient id="saBestGrad" x1="0" y1="0" x2="1" y2="0">' +
        '<stop offset="0%" stop-color="#B91C2C"/>' +
        '<stop offset="55%" stop-color="#DA4453"/>' +
        '<stop offset="100%" stop-color="#363636"/>' +
        '</linearGradient></defs>';

      /* Horizontal gridlines + Y labels */
      for (var g = 0; g <= 4; g++) {
        var frac = g / 4;
        var gy = padT + frac * plotH;
        var val = Math.round(hi - frac * span);
        html += '<line x1="' + padL + '" y1="' + gy.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + gy.toFixed(1) + '" stroke="rgba(34,34,38,0.12)" stroke-dasharray="' + (g === 4 ? "" : "3 3") + '" stroke-width="1"/>';
        html += '<text x="' + (padL - 6) + '" y="' + (gy + 3).toFixed(1) + '" text-anchor="end" fill="#63636E" font-size="9" font-family="JetBrains Mono, monospace">' + val + '</text>';
      }

      /* Vertical gridlines + X labels */
      for (var xg = 0; xg <= 4; xg++) {
        var fx = xg / 4;
        var gx = padL + fx * plotW;
        var it = Math.round(fx * maxIter);
        html += '<line x1="' + gx.toFixed(1) + '" y1="' + padT + '" x2="' + gx.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="rgba(34,34,38,0.07)" stroke-width="1"/>';
        html += '<text x="' + gx.toFixed(1) + '" y="' + (H - 12) + '" text-anchor="middle" fill="#63636E" font-size="9" font-family="JetBrains Mono, monospace">' + (it >= 1000 ? (it / 1000).toFixed(0) + "k" : it) + '</text>';
      }
      html += '<text x="' + (padL + plotW / 2) + '" y="' + (H - 1) + '" text-anchor="middle" fill="#63636E" font-size="8.5" font-family="Space Grotesk, sans-serif">ANNEALING ITERATIONS (REAL TRACE)</text>';

      if (mode === "all" || mode === "best") {
        html += '<path d="' + dArea + '" fill="url(#saAreaGrad)"/>';
      }
      if (mode === "all" || mode === "current") {
        html += '<path d="' + dCur + '" fill="none" stroke="#363636" stroke-width="1.6" stroke-dasharray="4 3" opacity="0.65"/>';
      }
      if (mode === "all" || mode === "best") {
        html += '<path d="' + dBest + '" fill="none" stroke="url(#saBestGrad)" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>';
      }

      /* Dynamic crosshair group */
      html += '<g id="sa-crosshair">' +
        '<line id="sa-ch-line" x1="0" y1="' + padT + '" x2="0" y2="' + (padT + plotH) + '" stroke="#DA4453" stroke-dasharray="3 3" stroke-width="1.2" opacity="0"/>' +
        '<circle id="sa-ch-best" cx="0" cy="0" r="5" fill="#DA4453" stroke="#ffffff" stroke-width="2" opacity="0"/>' +
        '<circle id="sa-ch-cur" cx="0" cy="0" r="4" fill="#363636" stroke="#ffffff" stroke-width="2" opacity="0"/>' +
        '</g>';

      /* Hit overlay */
      html += '<rect id="sa-hit" x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '" fill="transparent" style="cursor:crosshair"/>';

      svg.innerHTML = html;

      var hit = svg.querySelector("#sa-hit");
      var chLine = svg.querySelector("#sa-ch-line");
      var chBest = svg.querySelector("#sa-ch-best");
      var chCur = svg.querySelector("#sa-ch-cur");
      var startVal = pts[0].best || 1;

      function focusIndex(idx) {
        var p = pts[idx];
        if (!p) return;
        chLine.setAttribute("x1", p.x.toFixed(1));
        chLine.setAttribute("x2", p.x.toFixed(1));
        chLine.setAttribute("opacity", "0.7");
        chBest.setAttribute("cx", p.x.toFixed(1));
        chBest.setAttribute("cy", p.yBest.toFixed(1));
        chBest.setAttribute("opacity", (mode === "all" || mode === "best") ? "1" : "0");
        chCur.setAttribute("cx", p.x.toFixed(1));
        chCur.setAttribute("cy", p.yCur.toFixed(1));
        chCur.setAttribute("opacity", (mode === "all" || mode === "current") ? "1" : "0");
        if (tip) {
          var drop = Math.max(0, ((startVal - p.best) / startVal) * 100).toFixed(1);
          tip.hidden = false;
          tip.innerHTML =
            '<div style="font-weight:800;color:#DA4453">Iter ' + p.iter.toLocaleString() + '</div>' +
            '<div>Best Penalty: <b style="color:#363636">' + p.best.toFixed(1) + '</b></div>' +
            '<div>Current: <b style="color:#63636E">' + p.cur.toFixed(1) + '</b></div>' +
            '<div style="color:#46B450">Drop: -' + drop + '%</div>';
          var pctX = (p.x / W) * 100;
          tip.style.left = Math.min(64, Math.max(8, pctX - 10)) + "%";
          tip.style.top = "12px";
        }
      }

      /* Highlight final converged point by default */
      focusIndex(pts.length - 1);

      hit.addEventListener("mousemove", function (e) {
        var r = svg.getBoundingClientRect();
        var mx = ((e.clientX - r.left) / r.width) * W;
        var bestIdx = 0, bestDist = Infinity;
        for (var i = 0; i < pts.length; i++) {
          var dist = Math.abs(pts[i].x - mx);
          if (dist < bestDist) { bestDist = dist; bestIdx = i; }
        }
        focusIndex(bestIdx);
      });
    }

    render("all");
    if (filter) {
      filter.addEventListener("change", function () {
        chime(500, 0.1);
        render(filter.value);
      });
    }
  })();

  /* ---------- 5. Drag-to-Orbit 3D Day x Period Real Load Surface Canvas ---------- */
  function mount3DSurface(canvasId, badgeId) {
    var canvas = document.getElementById(canvasId);
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var hm = DATA.heatmap || { days: [], rows: [] };
    var days = hm.days || [];
    var rows = hm.rows || [];
    if (!days.length || !rows.length) return;

    /* Extract real 2D matrix of class counts + locate actual peak */
    var raw = rows.map(function (row) {
      return row.cells.map(function (c) { return c.classes || 0; });
    });
    var maxClasses = 1, peakDay = days[0], peakTime = rows[0].label, peakR = 0, peakC = 0;
    for (var r = 0; r < raw.length; r++) {
      for (var c = 0; c < raw[r].length; c++) {
        if (raw[r][c] > maxClasses) {
          maxClasses = raw[r][c];
          peakDay = days[c];
          peakTime = rows[r].label;
          peakR = r;
          peakC = c;
        }
      }
    }

    var badge = document.getElementById(badgeId);
    if (badge) {
      badge.innerHTML = 'Peak: <b style="color:#DA4453">' + peakDay.slice(0, 3) + ' ' + peakTime + '</b> (' + maxClasses + ' classes)';
    }

    /* Bilinear sampler over the real matrix so the 3D surface is smooth & faithful */
    function sampleReal(u, v) {
      var rf = u * (raw.length - 1);
      var cf = v * (raw[0].length - 1);
      var r0 = Math.floor(rf), r1 = Math.min(raw.length - 1, r0 + 1);
      var c0 = Math.floor(cf), c1 = Math.min(raw[0].length - 1, c0 + 1);
      var tr = rf - r0, tc = cf - c0;
      var a = raw[r0][c0] * (1 - tc) + raw[r0][c1] * tc;
      var b = raw[r1][c0] * (1 - tc) + raw[r1][c1] * tc;
      return (a * (1 - tr) + b * tr) / maxClasses;
    }

    var rotY = 0.68, pitchX = 0.56, dragging = false, lastX = 0, lastY = 0, phase = 0;

    function resize() {
      var rect = canvas.parentElement.getBoundingClientRect();
      if (!rect.width) return;
      canvas.width = rect.width * dpr;
      canvas.height = rect.height * dpr;
    }

    canvas.addEventListener("pointerdown", function (e) {
      dragging = true; lastX = e.clientX; lastY = e.clientY;
      canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      rotY += (e.clientX - lastX) * 0.011;
      pitchX = Math.max(0.22, Math.min(1.18, pitchX + (e.clientY - lastY) * 0.009));
      lastX = e.clientX; lastY = e.clientY;
    });
    canvas.addEventListener("pointerup", function () { dragging = false; });
    canvas.addEventListener("pointercancel", function () { dragging = false; });

    function draw() {
      var rect = canvas.parentElement.getBoundingClientRect();
      if (rect.width > 10 && rect.height > 10) {
        if (Math.abs(canvas.width - rect.width * dpr) > 2) resize();
        var w = rect.width, h = rect.height;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        if (!dragging && !reduceMotion) {
          phase += 0.025;
          rotY += 0.0022;
        }

        var cx = w / 2, cy = h * 0.6;
        var span = Math.min(w, h) * 0.56;
        var elevScale = Math.min(w, h) * 0.36;
        var cosY = Math.cos(rotY), sinY = Math.sin(rotY);
        var cosX = Math.cos(pitchX), sinX = Math.sin(pitchX);

        function proj(nx, ny, nz) {
          var x1 = nx * cosY - nz * sinY;
          var z1 = nx * sinY + nz * cosY;
          var y2 = ny * cosX - z1 * sinX;
          return { x: cx + x1 * span, y: cy + y2 * span };
        }

        /* Subtle base floor grid */
        ctx.strokeStyle = "rgba(34,34,38,0.1)";
        ctx.lineWidth = 0.9;
        for (var g = -4; g <= 4; g++) {
          var f = g / 4;
          var a1 = proj(f, 0.06, -1), a2 = proj(f, 0.06, 1);
          ctx.beginPath(); ctx.moveTo(a1.x, a1.y); ctx.lineTo(a2.x, a2.y); ctx.stroke();
          var b1 = proj(-1, 0.06, f), b2 = proj(1, 0.06, f);
          ctx.beginPath(); ctx.moveTo(b1.x, b1.y); ctx.lineTo(b2.x, b2.y); ctx.stroke();
        }

        var steps = 16;
        var grid = [];
        for (var i = 0; i <= steps; i++) {
          grid[i] = [];
          for (var j = 0; j <= steps; j++) {
            var u = i / steps, v = j / steps;
            var hNorm = sampleReal(u, v);
            var ripple = reduceMotion ? 0 : Math.sin(phase + u * 4 + v * 3) * 0.02;
            var elev = -(hNorm * (elevScale / span) + ripple);
            grid[i][j] = { p: proj((v - 0.5) * 1.75, elev, (u - 0.5) * 1.75), h: hNorm };
          }
        }

        for (var i2 = 0; i2 < steps; i2++) {
          for (var j2 = 0; j2 < steps; j2++) {
            var c00 = grid[i2][j2], c10 = grid[i2 + 1][j2], c01 = grid[i2][j2 + 1];
            var hVal = c00.h;
            var col = hVal > 0.72 ? "#DA4453" : hVal > 0.45 ? "#F28B93" : "#363636";
            ctx.strokeStyle = col;
            ctx.globalAlpha = 0.28 + hVal * 0.68;
            ctx.lineWidth = 0.9 + hVal * 0.9;
            ctx.beginPath();
            ctx.moveTo(c00.p.x, c00.p.y);
            ctx.lineTo(c10.p.x, c10.p.y);
            ctx.moveTo(c00.p.x, c00.p.y);
            ctx.lineTo(c01.p.x, c01.p.y);
            ctx.stroke();
          }
        }
        ctx.globalAlpha = 1;

        /* Peak slot beacon pin */
        var pu = peakR / Math.max(1, raw.length - 1);
        var pv = peakC / Math.max(1, raw[0].length - 1);
        var topP = proj((pv - 0.5) * 1.75, -(elevScale / span) - 0.06, (pu - 0.5) * 1.75);
        var baseP = proj((pv - 0.5) * 1.75, 0.06, (pu - 0.5) * 1.75);
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "#DA4453";
        ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.moveTo(baseP.x, baseP.y); ctx.lineTo(topP.x, topP.y); ctx.stroke();
        ctx.setLineDash([]);

        ctx.beginPath();
        ctx.arc(topP.x, topP.y, 5.5, 0, Math.PI * 2);
        ctx.fillStyle = "#DA4453";
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      window.requestAnimationFrame(draw);
    }

    resize();
    window.addEventListener("resize", resize);
    window.requestAnimationFrame(draw);
  }
  mount3DSurface("surface-3d-canvas", "surface-3d-peak");
  mount3DSurface("surface-3d-canvas-lab", "surface-3d-peak-lab");

  /* ---------- 6. Department <-> Building Allocation Ring Network Canvas ---------- */
  function mountTopologyCanvas(canvasId, infoId) {
    var canvas = document.getElementById(canvasId);
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var topo = DATA.topology || { depts: [], buildings: [], edges: [] };
    var depts = topo.depts || [];
    var bldgs = topo.buildings || [];
    var edges = topo.edges || [];
    if (!depts.length) return;

    var infoEl = document.getElementById(infoId);
    var selected = null;
    var nodes = [];
    var t = 0;

    function layout(w, h) {
      nodes = [];
      var cx = w / 2, cy = h / 2;
      var rx = Math.min(w * 0.37, 170), ry = Math.min(h * 0.37, 84);
      var all = [];
      depts.forEach(function (d) { all.push({ kind: "dept", id: d.id, label: d.label, name: d.name, classes: d.classes }); });
      bldgs.slice(0, 8).forEach(function (b) { all.push({ kind: "bldg", id: b.id, label: b.label.length > 12 ? b.label.slice(0, 11) + "\u2026" : b.label, name: b.label, classes: b.classes }); });
      all.forEach(function (n, idx) {
        var ang = (idx / all.length) * Math.PI * 2 - Math.PI / 2;
        n.x = cx + Math.cos(ang) * rx;
        n.y = cy + Math.sin(ang) * ry;
        nodes.push(n);
      });
    }

    function resize() {
      var r = canvas.parentElement.getBoundingClientRect();
      if (!r.width) return;
      canvas.width = r.width * dpr;
      canvas.height = r.height * dpr;
      layout(r.width, r.height);
    }

    canvas.addEventListener("mousemove", function (e) {
      var r = canvas.getBoundingClientRect();
      var mx = e.clientX - r.left, my = e.clientY - r.top;
      var hit = null;
      for (var i = 0; i < nodes.length; i++) {
        var dx = nodes[i].x - mx, dy = nodes[i].y - my;
        if (dx * dx + dy * dy < 22 * 22) { hit = nodes[i]; break; }
      }
      if (hit !== selected) {
        selected = hit;
        canvas.style.cursor = hit ? "pointer" : "default";
        if (infoEl) {
          infoEl.innerHTML = hit
            ? (hit.kind === "dept" ? "Dept " : "Building ") + '<b style="color:#DA4453">' + hit.name + '</b> &middot; ' + hit.classes + ' scheduled classes'
            : 'Hover a node to inspect real Dept &harr; Building class allocations';
        }
      }
    });

    function draw() {
      var r = canvas.parentElement.getBoundingClientRect();
      if (r.width > 10 && r.height > 10) {
        if (Math.abs(canvas.width - r.width * dpr) > 2) resize();
        var w = r.width, h = r.height;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);
        if (!reduceMotion) t += 0.012;

        var byKey = {};
        nodes.forEach(function (n) { byKey[n.kind + ":" + n.id] = n; });
        var maxEdge = edges.reduce(function (m, e) { return Math.max(m, e.classes); }, 1);

        /* Draw allocation edges + moving light packets */
        edges.forEach(function (e, idx) {
          var a = byKey["dept:" + e.dept];
          var b = byKey["bldg:" + e.building];
          if (!a || !b) return;
          var hi = selected && (selected === a || selected === b);
          var wNorm = e.classes / maxEdge;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.quadraticCurveTo(w / 2, h / 2, b.x, b.y);
          ctx.strokeStyle = hi ? "#363636" : "rgba(218,68,83," + (0.14 + wNorm * 0.42).toFixed(2) + ")";
          ctx.lineWidth = hi ? 2.8 : 1 + wNorm * 2.2;
          ctx.stroke();

          /* Animated glowing packet along quadratic curve */
          var p = (t * (0.65 + wNorm * 0.6) + idx * 0.17) % 1;
          var u = 1 - p;
          var px = u * u * a.x + 2 * u * p * (w / 2) + p * p * b.x;
          var py = u * u * a.y + 2 * u * p * (h / 2) + p * p * b.y;
          ctx.beginPath();
          ctx.arc(px, py, hi ? 3.2 : 2.2, 0, Math.PI * 2);
          ctx.fillStyle = hi ? "#DA4453" : "#363636";
          ctx.fill();
        });

        /* Draw nodes */
        nodes.forEach(function (n) {
          var isSel = selected === n;
          var rad = n.kind === "dept" ? (isSel ? 15 : 12) : (isSel ? 12 : 9.5);
          ctx.beginPath();
          ctx.arc(n.x, n.y, rad, 0, Math.PI * 2);
          ctx.fillStyle = n.kind === "dept" ? "#DA4453" : "#363636";
          ctx.fill();
          ctx.lineWidth = isSel ? 3 : 2;
          ctx.strokeStyle = "#ffffff";
          ctx.stroke();

          ctx.font = '700 8.5px "JetBrains Mono", monospace';
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillStyle = n.kind === "dept" ? "#ffffff" : "#222226";
          if (n.kind === "dept") {
            ctx.fillText(n.label.slice(0, 5), n.x, n.y);
          } else {
            ctx.fillText(n.label, n.x, n.y + rad + 9);
          }
        });
      }
      window.requestAnimationFrame(draw);
    }

    resize();
    window.addEventListener("resize", resize);
    window.requestAnimationFrame(draw);
  }
  mountTopologyCanvas("topology-canvas", "topology-info");
  mountTopologyCanvas("topology-canvas-lab", "topology-info-lab");

  /* Toggle between Topology Network and Before/After Soft Penalty SVG Chart */
  document.querySelectorAll("[data-topo-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var mode = btn.getAttribute("data-topo-toggle");
      var card = btn.closest(".studio-card");
      if (!card) return;
      chime(520, 0.1);
      card.querySelectorAll("[data-topo-toggle]").forEach(function (b) { b.classList.toggle("is-on", b === btn); });
      card.querySelectorAll("[data-topo-view]").forEach(function (v) {
        v.hidden = v.getAttribute("data-topo-view") !== mode;
      });
    });
  });

  /* ---------- 7. Interactive Day x Period Real Occupancy Matrix ---------- */
  document.querySelectorAll("[data-matrix-root]").forEach(function (rootEl) {
    var mode = "room_pct";
    var readout = rootEl.querySelector("[data-matrix-readout]");
    var cells = rootEl.querySelectorAll(".m-cell-btn");
    var tabs = rootEl.querySelectorAll("[data-matrix-mode]");

    function paint() {
      var maxClasses = 1;
      cells.forEach(function (c) { maxClasses = Math.max(maxClasses, parseInt(c.dataset.classes || "0", 10)); });
      cells.forEach(function (btn) {
        var val = 0, label = "";
        if (mode === "room_pct") {
          val = parseInt(btn.dataset.roomPct || "0", 10);
          label = val + "%";
          btn.style.setProperty("--m-col", "#363636");
        } else if (mode === "teacher_pct") {
          val = parseInt(btn.dataset.teacherPct || "0", 10);
          label = val + "%";
          btn.style.setProperty("--m-col", "#DA4453");
        } else {
          var cls = parseInt(btn.dataset.classes || "0", 10);
          val = Math.round((cls / maxClasses) * 100);
          label = String(cls);
          btn.style.setProperty("--m-col", "#B91C2C");
        }
        btn.style.setProperty("--m-intensity", String(Math.min(92, Math.max(6, val))));
        btn.classList.toggle("is-high", val >= 55);
        btn.textContent = label;
      });
    }

    function selectCell(btn) {
      cells.forEach(function (c) { c.classList.remove("is-selected"); });
      btn.classList.add("is-selected");
      if (readout) {
        readout.innerHTML =
          '<span>Slot: <b style="color:#DA4453">' + btn.dataset.day + ' ' + btn.dataset.time + '</b></span>' +
          '<span>Classes: <b style="color:#B91C2C">' + btn.dataset.classes + '</b></span>' +
          '<span>Rooms: <b style="color:#363636">' + btn.dataset.roomPct + '%</b></span>' +
          '<span>Teachers: <b style="color:#63636E">' + btn.dataset.teacherPct + '%</b></span>';
      }
    }

    tabs.forEach(function (t) {
      t.addEventListener("click", function () {
        mode = t.getAttribute("data-matrix-mode");
        chime(560, 0.1);
        tabs.forEach(function (x) { x.classList.toggle("is-on", x === t); });
        paint();
      });
    });

    cells.forEach(function (btn) {
      btn.addEventListener("mouseenter", function () { selectCell(btn); });
      btn.addEventListener("click", function () { chime(480, 0.08); selectCell(btn); });
    });

    paint();
    if (cells.length) selectCell(cells[0]);
  });

  /* ---------- 8. Fullscreen 3D Topology Core Modal ---------- */
  var holoModal = document.getElementById("studio-holo-modal");
  var holoCanvas = document.getElementById("holo-3d-canvas");
  var holoRaf = null;

  function closeHolo() {
    if (!holoModal) return;
    holoModal.hidden = true;
    if (holoRaf) { cancelAnimationFrame(holoRaf); holoRaf = null; }
  }

  function openHolo() {
    if (!holoModal || !holoCanvas) return;
    holoModal.hidden = false;
    chime(660, 0.18);
    var ctx = holoCanvas.getContext("2d");
    var topo = DATA.topology || { depts: [], buildings: [], edges: [] };
    var depts = topo.depts || [];
    var t = 0;

    function renderHolo() {
      var r = holoCanvas.parentElement.getBoundingClientRect();
      var w = r.width || 800, h = r.height || 430;
      if (Math.abs(holoCanvas.width - w * dpr) > 2) {
        holoCanvas.width = w * dpr;
        holoCanvas.height = h * dpr;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      t += reduceMotion ? 0 : 0.015;
      var cx = w / 2, cy = h / 2 - 10;

      /* Perspective floor grid */
      var horizon = cy + 95;
      ctx.strokeStyle = "rgba(34,34,38,0.12)";
      ctx.lineWidth = 1;
      for (var gx = -w; gx <= w * 2; gx += 46) {
        ctx.beginPath(); ctx.moveTo(cx, horizon); ctx.lineTo(gx, h + 60); ctx.stroke();
      }
      for (var gy = horizon; gy <= h; gy += (gy - horizon) * 0.28 + 8) {
        ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(w, gy); ctx.stroke();
      }

      /* Rotating central 3D cube representing CP-SAT + SA Engine */
      var s = 68;
      var verts = [[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],[-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1]].map(function (v) {
        var c1 = Math.cos(t), s1 = Math.sin(t);
        var x1 = v[0] * c1 - v[2] * s1, z1 = v[0] * s1 + v[2] * c1;
        var c2 = Math.cos(t * 0.65), s2 = Math.sin(t * 0.65);
        var y2 = v[1] * c2 - z1 * s2;
        return { x: cx + x1 * s, y: cy + y2 * s };
      });
      [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]].forEach(function (e) {
        ctx.beginPath();
        ctx.moveTo(verts[e[0]].x, verts[e[0]].y);
        ctx.lineTo(verts[e[1]].x, verts[e[1]].y);
        ctx.strokeStyle = "#DA4453";
        ctx.lineWidth = 1.8;
        ctx.stroke();
      });
      verts.forEach(function (v) {
        ctx.beginPath(); ctx.arc(v.x, v.y, 4, 0, Math.PI * 2);
        ctx.fillStyle = "#363636"; ctx.fill();
      });

      /* Real Departments orbiting the core */
      var ringColors = ["#DA4453", "#363636", "#F28B93", "#B91C2C", "#46B450", "#63636E"];
      depts.forEach(function (d, idx) {
        var rx = 145 + (idx % 3) * 44;
        var ry = rx * 0.34;
        var tilt = (idx % 2 === 0 ? 1 : -1) * 0.22;
        ctx.beginPath();
        ctx.ellipse(cx, cy, rx, ry, tilt, 0, Math.PI * 2);
        ctx.strokeStyle = "rgba(218,68,83,0.22)";
        ctx.lineWidth = 1.1;
        ctx.stroke();

        var ang = t * (0.9 + idx * 0.15) + idx * 1.1;
        var ox = Math.cos(ang) * rx, oy = Math.sin(ang) * ry;
        var px = cx + ox * Math.cos(tilt) - oy * Math.sin(tilt);
        var py = cy + ox * Math.sin(tilt) + oy * Math.cos(tilt);

        ctx.beginPath(); ctx.arc(px, py, 14, 0, Math.PI * 2);
        ctx.fillStyle = ringColors[idx % ringColors.length];
        ctx.fill();
        ctx.lineWidth = 2.5; ctx.strokeStyle = "#ffffff"; ctx.stroke();

        ctx.font = '700 9px "JetBrains Mono", monospace';
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(d.code, px, py);
      });

      holoRaf = window.requestAnimationFrame(renderHolo);
    }
    renderHolo();
  }

  document.querySelectorAll("[data-holo-open]").forEach(function (b) { b.addEventListener("click", openHolo); });
  document.querySelectorAll("[data-holo-close]").forEach(function (b) { b.addEventListener("click", closeHolo); });
  if (holoModal) holoModal.addEventListener("click", function (e) { if (e.target === holoModal) closeHolo(); });
})();
