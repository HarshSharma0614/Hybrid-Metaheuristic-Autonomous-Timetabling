/* ai_assistant.js - talks to /admin/ai-assistant/ask and renders the chat thread. */
(function () {
  "use strict";
  var form = document.getElementById("ai-form");
  var thread = document.getElementById("ai-thread");
  var input = document.getElementById("ai-question");
  if (!form || !thread || !input) return;

  function addMessage(role, text, source, provider) {
    var div = document.createElement("div");
    div.className = "ai-msg " + role;
    var p = document.createElement("pre");
    p.textContent = text;
    div.appendChild(p);
    if (role === "assistant" && source) {
      var tag = document.createElement("span");
      tag.className = "ai-source-tag";
      tag.textContent = source === "ai"
        ? (provider === "gemini" ? "Answered by Gemini AI · live university data connected" : "Answered by AI, grounded in your data")
        : "Answered directly from your data";
      div.appendChild(tag);
    }
    thread.appendChild(div);
    thread.scrollTop = thread.scrollHeight;
    return div;
  }

  function ask(question) {
    if (!question) return;
    addMessage("user", question);
    var thinking = addMessage("assistant", "Thinking...");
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
        thinking.remove();
        document.dispatchEvent(new CustomEvent("timmy:thinking-stop"));
        if (!res.ok) {
          addMessage("assistant", res.data.error || "Something went wrong.");
          document.dispatchEvent(new CustomEvent("timmy:concerned", { detail: { text: res.data.error || "I couldn't answer that." } }));
          return;
        }
        addMessage("assistant", res.data.text, res.data.source, res.data.provider);
      })
      .catch(function () {
        thinking.remove();
        document.dispatchEvent(new CustomEvent("timmy:thinking-stop"));
        addMessage("assistant", "Could not reach the server. Check your connection and try again.");
        document.dispatchEvent(new CustomEvent("timmy:concerned", { detail: { text: "I couldn't reach the server." } }));
      });
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var q = input.value.trim();
    input.value = "";
    ask(q);
  });

  document.querySelectorAll("[data-ai-suggest]").forEach(function (btn) {
    btn.addEventListener("click", function () { ask(btn.textContent.trim()); });
  });
})();
