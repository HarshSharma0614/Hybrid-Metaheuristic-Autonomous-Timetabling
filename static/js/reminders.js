/* reminders.js - student dashboard only.
   1) Keeps the "next class" line updated with a live countdown.
   2) If the student turned on browser reminders, asks for Notification
      permission (must be a user gesture) and then checks every 20s whether
      any class in their own weekly schedule is due to start within their
      chosen number of minutes - firing a real browser Notification, not a
      simulated one. Only works while this tab is open; that limitation is
      also explained on the Notifications settings page. */
(function () {
  "use strict";

  var DAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

  function readJSON(id, fallback) {
    var el = document.getElementById(id);
    if (!el) return fallback;
    try { return JSON.parse(el.textContent); } catch (e) { return fallback; }
  }

  /* ---- 1) live countdown on the "Next class" line ---- */
  var countdownEl = document.getElementById("next-class-countdown");
  if (countdownEl && countdownEl.dataset.nextClass) {
    var target = new Date(countdownEl.dataset.nextClass);
    var tick = function () {
      var diffMs = target - new Date();
      if (diffMs <= 0) { countdownEl.textContent = ""; return; }
      var mins = Math.round(diffMs / 60000);
      var text;
      if (mins < 60) text = "in " + mins + " min";
      else if (mins < 24 * 60) text = "in " + Math.round(mins / 60) + " h";
      else text = "in " + Math.round(mins / (60 * 24)) + " d";
      countdownEl.textContent = "(" + text + ")";
    };
    tick();
    window.setInterval(tick, 30000);
  }

  /* ---- 2) browser reminder scheduler ---- */
  var config = readJSON("student-reminder-config", null);
  var schedule = readJSON("student-schedule-data", []);
  if (!config || !config.enabled || (config.channel !== "browser" && config.channel !== "both")) return;
  if (!("Notification" in window) || !schedule.length) return;

  var notifiedKeys = new Set();

  function nextDateFor(dayName) {
    var today = new Date();
    var targetIdx = DAY_ORDER.indexOf(dayName);
    if (targetIdx === -1) return null;
    var todayIdx = (today.getDay() + 6) % 7; // JS Sunday=0 -> Monday=0
    var aheadDays = (targetIdx - todayIdx + 7) % 7;
    var d = new Date(today);
    d.setDate(d.getDate() + aheadDays);
    return d;
  }

  function checkDue() {
    var now = new Date();
    schedule.forEach(function (item) {
      var day = nextDateFor(item.day);
      if (!day) return;
      var parts = item.start.split(":");
      var when = new Date(day.getFullYear(), day.getMonth(), day.getDate(),
                          parseInt(parts[0], 10), parseInt(parts[1], 10));
      var minutesUntil = (when - now) / 60000;
      var key = item.code + ":" + when.toISOString().slice(0, 10) + ":" + item.start;
      if (minutesUntil > 0 && minutesUntil <= config.minutes && !notifiedKeys.has(key)) {
        notifiedKeys.add(key);
        try {
          new Notification(item.code + " starts at " + item.start, {
            body: item.name + " - room " + item.room,
            tag: key,
          });
        } catch (e) { /* some browsers restrict Notification() outside a service worker - ignore */ }
      }
    });
  }

  function startScheduler() {
    checkDue();
    window.setInterval(checkDue, 20000);
  }

  var btn = document.getElementById("enable-reminders-btn");
  if (Notification.permission === "granted") {
    startScheduler();
  } else if (Notification.permission === "default" && btn) {
    btn.hidden = false;
    btn.addEventListener("click", function () {
      Notification.requestPermission().then(function (perm) {
        if (perm === "granted") { btn.hidden = true; startScheduler(); }
      });
    });
  }
  // permission === "denied": nothing we can do from here; the settings page explains this.
})();
