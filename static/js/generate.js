/* generate.js - live progress for a running timetable generation.
   Polls the status URL once a second, updates the step list, and reloads
   the page when the run has finished so the result is shown. */
(function () {
  "use strict";
  var panel = document.getElementById("progress");
  if (!panel) return;

  var stages = JSON.parse(panel.dataset.stages);
  var url = panel.dataset.statusUrl;
  var items = panel.querySelectorAll(".step-item");
  var fill = document.getElementById("progress-fill");
  var elapsed = document.getElementById("elapsed");
  var failures = 0;
  document.dispatchEvent(new CustomEvent("timmy:thinking-start"));

  function render(state) {
    var current = Math.max(0, stages.indexOf(state.stage));
    items.forEach(function (li, i) {
      li.classList.toggle("done", i < current);
      li.classList.toggle("active", i === current);
    });
    fill.style.width = Math.round(((current + 0.5) / stages.length) * 100) + "%";
    elapsed.textContent = Math.floor(state.elapsed);
  }

  function poll() {
    fetch(url, { headers: { "Accept": "application/json" }, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (state) {
        failures = 0;
        if (state.done) { window.location.reload(); return; }
        render(state);
        setTimeout(poll, 1000);
      })
      .catch(function () {
        failures += 1;
        if (failures > 10) {
          elapsed.parentNode.textContent = "Lost contact with the server. Reload the page to see the result.";
          document.dispatchEvent(new CustomEvent("timmy:thinking-stop"));
          document.dispatchEvent(new CustomEvent("timmy:concerned", { detail: { text: "Lost contact with the server." } }));
          return;
        }
        setTimeout(poll, 2000);
      });
  }
  poll();
})();
