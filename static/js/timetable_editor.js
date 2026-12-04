/* timetable_editor.js - manual override for the Timetable preview.
   Drag one class onto another time slot to move it there without regenerating the whole
   timetable. As the drag starts, every slot the class could legally move to is worked out
   right here in the browser (from the full entry list embedded in the page) and lit up green;
   slots that would clash light up red and refuse the drop. The move itself is still checked
   again on the server (routes/admin_preview.py timetable_move) before anything is saved -
   this file only decides what to *show* while dragging. */
(function () {
  "use strict";

  var table = document.getElementById("tt-edit-table");
  var dataEl = document.getElementById("tt-editor-data");
  var toggle = document.getElementById("tt-edit-toggle");
  var hint = document.getElementById("tt-edit-hint");
  var status = document.getElementById("tt-edit-status");
  var csrfEl = document.getElementById("tt-csrf-token");
  if (!table || !dataEl || !toggle) return;

  var data;
  try {
    data = JSON.parse(dataEl.textContent);
  } catch (e) {
    return;
  }
  var entriesById = {};
  data.entries.forEach(function (entry) { entriesById[entry.id] = entry; });

  /* ---- Edit mode on/off ---- */
  var editing = false;
  function setEditing(on) {
    editing = on;
    toggle.setAttribute("aria-pressed", on ? "true" : "false");
    toggle.classList.toggle("btn-primary", on);
    toggle.classList.toggle("btn-ghost", !on);
    table.classList.toggle("tt-editing", on);
    if (hint) hint.hidden = !on;
    if (!on) clearHighlights();
  }
  toggle.addEventListener("click", function () { setEditing(!editing); });

  function showStatus(message, tone) {
    if (!status) return;
    status.textContent = message;
    status.className = "tt-edit-status tone-" + (tone || "info");
    status.hidden = false;
    window.clearTimeout(showStatus._timer);
    showStatus._timer = window.setTimeout(function () { status.hidden = true; }, 6000);
  }

  function allSlotCells() {
    return table.querySelectorAll("td[data-slot-id]");
  }

  /* ---- Work out which real slots this entry could move to ----
     ok[slotId]      = true (a legal new home) or "current" (where it already is)
     blocked[slotId] = true (would break a hard rule) */
  function droppableSlots(entry) {
    var ok = {}, blocked = {};
    var busyTeacher = {}, busyRoom = {}, busySection = {};
    data.entries.forEach(function (other) {
      if (other.id === entry.id) return;
      if (other.teacher === entry.teacher) busyTeacher[other.slot] = true;
      if (other.room === entry.room) busyRoom[other.slot] = true;
      if (other.section === entry.section) busySection[other.slot] = true;
    });
    var availability = data.availability[entry.teacher];   // null = available in every slot
    allSlotCells().forEach(function (td) {
      var sid = Number(td.dataset.slotId);
      if (sid === entry.slot) { ok[sid] = "current"; return; }
      if (busyTeacher[sid] || busyRoom[sid] || busySection[sid]) { blocked[sid] = true; return; }
      if (availability && availability.indexOf(sid) === -1) { blocked[sid] = true; return; }
      ok[sid] = true;
    });
    return { ok: ok, blocked: blocked };
  }

  function paintHighlights(entry) {
    var result = droppableSlots(entry);
    allSlotCells().forEach(function (td) {
      var sid = Number(td.dataset.slotId);
      if (result.ok[sid] === "current") td.classList.add("drop-current");
      else if (result.ok[sid]) td.classList.add("drop-ok");
      else if (result.blocked[sid]) td.classList.add("drop-blocked");
    });
  }

  function clearHighlights() {
    allSlotCells().forEach(function (td) {
      td.classList.remove("drop-ok", "drop-blocked", "drop-current", "drop-target");
    });
  }

  /* ---- Mouse drag-and-drop ---- */
  var dragEntry = null;

  table.addEventListener("dragstart", function (e) {
    var card = e.target.closest(".tt-draggable");
    if (!editing || !card) { e.preventDefault(); return; }
    var entry = entriesById[Number(card.dataset.entryId)];
    if (!entry) { e.preventDefault(); return; }
    dragEntry = entry;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(entry.id));
    card.classList.add("is-dragging");
    paintHighlights(entry);
  });

  table.addEventListener("dragend", function () {
    clearHighlights();
    table.querySelectorAll(".is-dragging").forEach(function (c) { c.classList.remove("is-dragging"); });
    dragEntry = null;
  });

  table.addEventListener("dragover", function (e) {
    var td = e.target.closest("td[data-slot-id]");
    if (!td || !dragEntry || !td.classList.contains("drop-ok")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    td.classList.add("drop-target");
  });

  table.addEventListener("dragleave", function (e) {
    var td = e.target.closest("td[data-slot-id]");
    if (td) td.classList.remove("drop-target");
  });

  table.addEventListener("drop", function (e) {
    var td = e.target.closest("td[data-slot-id]");
    if (!td || !dragEntry || !td.classList.contains("drop-ok")) return;
    e.preventDefault();
    var entryId = dragEntry.id, slotId = td.dataset.slotId;
    clearHighlights();
    move(entryId, slotId);
  });

  /* ---- Keyboard fallback (native drag-and-drop is mouse/touch-only) ----
     Focus a class, press Enter or M to pick it up, then Enter on a lit-up slot to drop it. */
  var pending = null;
  table.addEventListener("keydown", function (e) {
    if (!editing) return;
    var card = e.target.closest(".tt-draggable");
    if (card && (e.key === "m" || e.key === "M" || e.key === "Enter")) {
      e.preventDefault();
      var entry = entriesById[Number(card.dataset.entryId)];
      if (!entry) return;
      clearHighlights();
      if (pending && pending.id === entry.id) {
        pending = null;
        showStatus("Cancelled.", "info");
        return;
      }
      pending = entry;
      paintHighlights(entry);
      showStatus("Picked up " + entry.course + ". Tab to a green slot and press Enter to move it there.", "info");
      return;
    }
    var td = e.target.closest("td[data-slot-id]");
    if (td && pending && e.key === "Enter" && td.classList.contains("drop-ok")) {
      e.preventDefault();
      var slotId = td.dataset.slotId, entryId = pending.id;
      pending = null;
      clearHighlights();
      move(entryId, slotId);
    }
  });

  table.addEventListener("click", function (e) {
    if (!editing || !pending) return;
    var td = e.target.closest("td[data-slot-id]");
    if (td && td.classList.contains("drop-ok")) {
      var slotId = td.dataset.slotId, entryId = pending.id;
      pending = null;
      clearHighlights();
      move(entryId, slotId);
    }
  });

  /* ---- Send the move to the server; it re-checks everything before saving ---- */
  function move(entryId, slotId) {
    var body = new URLSearchParams();
    body.set("entry_id", entryId);
    body.set("slot_id", slotId);
    body.set("csrf_token", csrfEl ? csrfEl.value : "");
    showStatus("Moving\u2026", "info");
    fetch(data.moveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body.toString(),
      credentials: "same-origin",
    })
      .then(function (r) { return r.json().then(function (json) { return { ok: r.ok, json: json }; }); })
      .then(function (res) {
        if (res.ok && res.json.ok) {
          if (res.json.moved === false) { showStatus(res.json.message, "info"); return; }
          window.location.reload();     // shows the moved class plus the flash confirmation
        } else {
          showStatus((res.json && res.json.message) || "That move is not allowed.", "danger");
        }
      })
      .catch(function () {
        showStatus("Could not reach the server. Check your connection and try again.", "danger");
      });
  }
})();
