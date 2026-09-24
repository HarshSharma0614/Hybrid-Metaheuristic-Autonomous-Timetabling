/* analytics.js - draws the Analytics charts with Chart.js from the numbers in the page.
   If Chart.js could not be loaded, the tables under each chart still show everything. */
(function () {
  "use strict";
  var dataNode = document.getElementById("analytics-data");
  if (!dataNode) return;
  var data = JSON.parse(dataNode.textContent);
  var charts = [];

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function pick(id) { return document.getElementById(id); }

  function draw() {
    charts.forEach(function (c) { c.destroy(); });
    charts = [];
    var text = css("--text"), muted = css("--muted"), grid = css("--border");
    var palette = ["#4f7cff", "#9b6bff", "#1fb5a6", "#f0a020", "#ec5b8a", "#8b92ff"];
    Chart.defaults.color = muted;
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;

    function scales(extra) {
      return Object.assign({
        x: { grid: { color: grid }, ticks: { color: muted } },
        y: { grid: { color: grid }, ticks: { color: muted }, beginAtZero: true }
      }, extra || {});
    }
    function make(id, config) {
      var canvas = pick(id);
      if (canvas) charts.push(new Chart(canvas, config));
    }
    var noLegend = { legend: { display: false } };

    if (data.rooms) {
      make("chart-rooms", { type: "bar", data: { labels: data.rooms.map(function (r) { return r.label; }),
        datasets: [{ label: "Slots used (%)", data: data.rooms.map(function (r) { return r.percent; }), backgroundColor: palette[0] }] },
        options: { plugins: noLegend, scales: scales({ y: { beginAtZero: true, max: 100, grid: { color: grid }, ticks: { color: muted, callback: function (v) { return v + "%"; } } } }) } });
      make("chart-teachers", { type: "bar", data: { labels: data.teachers.map(function (t) { return t.label; }),
        datasets: [{ label: "Classes per week", data: data.teachers.map(function (t) { return t.classes; }), backgroundColor: palette[1] }] },
        options: { indexAxis: "y", plugins: noLegend, scales: { x: { beginAtZero: true, grid: { color: grid }, ticks: { color: muted } }, y: { grid: { display: false }, ticks: { color: muted } } } } });
      make("chart-departments", { type: "doughnut", data: { labels: data.departments.map(function (d) { return d.label; }),
        datasets: [{ data: data.departments.map(function (d) { return d.classes; }), backgroundColor: palette, borderColor: css("--surface-solid") }] },
        options: { plugins: { legend: { position: "bottom", labels: { color: text } } } } });
      make("chart-days", { type: "bar", data: { labels: data.days.map(function (d) { return d.label; }),
        datasets: [{ label: "Classes", data: data.days.map(function (d) { return d.classes; }), backgroundColor: palette[2] }] },
        options: { plugins: noLegend, scales: scales() } });
    }
    if (data.penalties) {
      make("chart-penalties", { type: "bar", data: { labels: data.penalties.map(function (p) { return p.label; }),
        datasets: [{ label: "Before optimisation", data: data.penalties.map(function (p) { return p.before; }), backgroundColor: palette[4] },
                   { label: "After optimisation", data: data.penalties.map(function (p) { return p.after; }), backgroundColor: palette[0] }] },
        options: { indexAxis: "y", plugins: { legend: { labels: { color: text } } }, scales: { x: { beginAtZero: true, grid: { color: grid }, ticks: { color: muted } }, y: { grid: { display: false }, ticks: { color: muted } } } } });
    }
    make("chart-timings", { type: "bar", data: { labels: data.timings.map(function (t) { return t.label; }),
      datasets: [{ label: "CP-SAT", data: data.timings.map(function (t) { return t.cpsat; }), backgroundColor: palette[0] },
                 { label: "Annealing", data: data.timings.map(function (t) { return t.annealing; }), backgroundColor: palette[3] },
                 { label: "Other", data: data.timings.map(function (t) { return t.other; }), backgroundColor: palette[5] }] },
      options: { plugins: { legend: { labels: { color: text } } }, scales: { x: { stacked: true, grid: { color: grid }, ticks: { color: muted } }, y: { stacked: true, beginAtZero: true, grid: { color: grid }, ticks: { color: muted }, title: { display: true, text: "seconds", color: muted } } } } });
    make("chart-history", { type: "line", data: { labels: data.history.map(function (h) { return h.label; }),
      datasets: [{ label: "Soft penalty", data: data.history.map(function (h) { return h.score; }), borderColor: palette[0], backgroundColor: palette[0], tension: 0.25, spanGaps: true, pointRadius: 4 }] },
      options: { plugins: noLegend, scales: scales() } });
  }

  function start() {
    if (typeof window.Chart === "undefined") {
      var note = document.getElementById("charts-missing");
      if (note) note.hidden = false;
      document.querySelectorAll(".chart-box").forEach(function (b) { b.hidden = true; });
      document.querySelectorAll(".chart-card details").forEach(function (d) { d.open = true; });
      return;
    }
    draw();
    // Redraw with the right colours when the theme is switched.
    document.querySelectorAll("[data-theme-option]").forEach(function (btn) {
      btn.addEventListener("click", function () { setTimeout(draw, 50); });
    });
  }
  if (document.readyState === "complete") start(); else window.addEventListener("load", start);
})();
