/* University Management upgrade: notification bell + the cancel/postpone request form. */
(function () {
  "use strict";
  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.content : ""; }
  function icons() { if (window.lucide && window.lucide.createIcons) window.lucide.createIcons(); }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }

  /* ---- bell ---- */
  document.querySelectorAll("[data-bell]").forEach(function (bell) {
    var btn = bell.querySelector("[data-bell-toggle]"), panel = bell.querySelector("[data-bell-panel]");
    var list = bell.querySelector("[data-bell-list]"), badge = bell.querySelector("[data-bell-count]");
    function setCount(n) { if (!badge) return; badge.hidden = !n; badge.textContent = n > 99 ? "99+" : n; }
    function load() {
      fetch(bell.dataset.recentUrl, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
        setCount(d.unread);
        list.innerHTML = d.items.length ? d.items.map(function (n) {
          return '<li class="' + (n.read ? "" : "unread") + '" data-id="' + n.id + '" data-link="' + esc(n.link || "") + '"><b>' + esc(n.title) +
            '</b><span>' + esc(n.message) + '</span><small>' + esc(n.when) + " UTC</small></li>";
        }).join("") : '<li class="muted bell-empty">You are all caught up.</li>';
      }).catch(function () { list.innerHTML = '<li class="muted bell-empty">Could not load notifications.</li>'; });
    }
    btn.addEventListener("click", function () {
      var open = panel.hidden; panel.hidden = !open; btn.setAttribute("aria-expanded", open); if (open) load();
    });
    document.addEventListener("click", function (e) { if (!bell.contains(e.target)) { panel.hidden = true; btn.setAttribute("aria-expanded", "false"); } });
    list.addEventListener("click", function (e) {
      var li = e.target.closest("li[data-id]"); if (!li) return;
      window.location.href = "/notifications/" + li.dataset.id + "/open";
    });
    bell.querySelector("[data-bell-readall]").addEventListener("click", function () {
      fetch(bell.dataset.readAllUrl, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf(), "X-Requested-With": "fetch" } })
        .then(function () { load(); });
    });
    setInterval(function () { if (panel.hidden) fetch(bell.dataset.recentUrl, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) { setCount(d.unread); }).catch(function () {}); }, 60000);
  });

  /* ---- cancel / postpone form ---- */
  var form = document.querySelector("[data-change-form]");
  if (form) {
    var boxes = form.querySelectorAll("[data-kind-box]");
    function showKind() {
      var kind = (form.querySelector('input[name="kind"]:checked') || {}).value;
      boxes.forEach(function (b) { b.hidden = b.dataset.kindBox !== kind; });
    }
    form.querySelectorAll('input[name="kind"]').forEach(function (r) { r.addEventListener("change", showKind); });
    showKind();
    var roomSel = form.querySelector("[data-all-rooms]"), hint = form.querySelector("[data-room-hint]");
    var allRooms = Array.prototype.map.call(roomSel.options, function (o) { return { v: o.value, t: o.textContent }; });
    function refreshRooms() {
      var cls = form.elements["class"].value, nd = form.elements["new_date"].value, s = form.elements["new_start"].value, e = form.elements["new_end"].value;
      if (!cls || !nd || !s || !e) return;
      var parts = cls.split("|");
      var url = form.dataset.roomsUrl + "?entry_id=" + encodeURIComponent(parts[0]) + "&date=" + encodeURIComponent(parts[1]) +
        "&new_date=" + encodeURIComponent(nd) + "&start=" + encodeURIComponent(s) + "&end=" + encodeURIComponent(e);
      fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
        var keep = roomSel.value;
        roomSel.innerHTML = '<option value="">Choose a classroom...</option>' + d.rooms.map(function (r) {
          return '<option value="' + r.id + '"' + (String(r.id) === keep ? " selected" : "") + ">" + esc(r.label) + "</option>";
        }).join("");
        hint.textContent = d.message;
      }).catch(function () { hint.textContent = "Could not check free rooms - the server will still validate your choice."; });
    }
    ["new_date", "new_start", "new_end", "class"].forEach(function (n) { form.elements[n].addEventListener("change", refreshRooms); });
  }
  document.addEventListener("DOMContentLoaded", icons);
})();
