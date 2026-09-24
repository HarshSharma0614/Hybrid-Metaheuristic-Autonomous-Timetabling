/* dashboard.js - the admin dashboard's two live widgets.
   Both work from real data the server already computed; nothing here invents numbers. */
(function () {
  "use strict";

  /* ---- Next class countdown: server sends one real ISO datetime, we just count down to it ---- */
  var countdownEl = document.getElementById("next-class-countdown");
  if (countdownEl && countdownEl.dataset.nextDt) {
    var target = new Date(countdownEl.dataset.nextDt);
    function render() {
      var diff = target - new Date();
      if (diff <= 0) { countdownEl.textContent = "Starting now"; return; }
      var h = Math.floor(diff / 3600000);
      var m = Math.floor((diff % 3600000) / 60000);
      var s = Math.floor((diff % 60000) / 1000);
      var pad = function (n) { return String(n).padStart(2, "0"); };
      countdownEl.textContent = (h > 0 ? pad(h) + ":" : "") + pad(m) + ":" + pad(s);
    }
    render();
    setInterval(render, 1000);
  }

  /* ---- Inline "quick ask" AI box, posts to the same endpoint as the full assistant page ---- */
  var form = document.getElementById("ai-mini-form");
  var answerBox = document.getElementById("ai-mini-answer");
  if (form && answerBox) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var question = form.querySelector('[name="question"]').value.trim();
      if (!question) return;
      answerBox.textContent = "Thinking...";
      document.dispatchEvent(new CustomEvent("timmy:thinking-start"));
      var body = new URLSearchParams();
      body.set("question", question);
      body.set("csrf_token", form.querySelector('[name="csrf_token"]').value);
      fetch(form.dataset.askUrl, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString(),
      }).then(function (r) { return r.json().then(function (data) { return { ok: r.ok, data: data }; }); })
        .then(function (res) {
          document.dispatchEvent(new CustomEvent("timmy:thinking-stop"));
          answerBox.textContent = res.ok ? res.data.text : (res.data.error || "Something went wrong.");
          if (!res.ok) document.dispatchEvent(new CustomEvent("timmy:concerned", { detail: { text: res.data.error || "I couldn't answer that." } }));
        })
        .catch(function () {
          document.dispatchEvent(new CustomEvent("timmy:thinking-stop"));
          answerBox.textContent = "Could not reach the server.";
          document.dispatchEvent(new CustomEvent("timmy:concerned", { detail: { text: "I couldn't reach the server." } }));
        });
    });
  }
})();
