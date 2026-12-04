/* forms.js - small helpers for the admin and student forms. */
(function () {
  "use strict";

  /* ---- Ask before deleting: <form data-confirm="Delete X?"> ---- */
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  /* ---- Filter forms that reload the page as soon as a choice is made ---- */
  document.querySelectorAll("form[data-autosubmit]").forEach(function (form) {
    form.querySelectorAll("select").forEach(function (select) {
      select.addEventListener("change", function () { form.submit(); });
    });
  });

  /* ---- Print button ---- */
  document.querySelectorAll("[data-print]").forEach(function (btn) {
    btn.addEventListener("click", function () { window.print(); });
  });

  /* ---- Availability grid: select all, clear, toggle a day column ---- */
  document.querySelectorAll("[data-slot-grid]").forEach(function (grid) {
    var boxes = function () { return grid.querySelectorAll('input[type="checkbox"]'); };

    var all = grid.querySelector("[data-grid-all]");
    var none = grid.querySelector("[data-grid-none]");
    if (all) all.addEventListener("click", function () { boxes().forEach(function (b) { b.checked = true; }); });
    if (none) none.addEventListener("click", function () { boxes().forEach(function (b) { b.checked = false; }); });

    grid.querySelectorAll("[data-grid-col]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var column = Array.prototype.filter.call(boxes(), function (b) { return b.dataset.day === btn.dataset.gridCol; });
        var allOn = column.every(function (b) { return b.checked; });
        column.forEach(function (b) { b.checked = !allOn; });
      });
    });
  });

  /* ---- Section select only lists sections of the chosen department and semester ---- */
  var section = document.querySelector('select[name="section_id"]');
  var dept = document.querySelector('select[name="department_id"]');
  var sem = document.querySelector('select[name="semester"]');
  if (section && dept && sem) {
    var refresh = function () {
      var d = dept.value, s = sem.value;
      Array.prototype.forEach.call(section.options, function (opt) {
        if (!opt.value) return;                        // keep the "Not set" option
        var match = (!d || opt.dataset.dept === d) && (!s || opt.dataset.sem === s);
        opt.hidden = !match;
        opt.disabled = !match;
        if (!match && opt.selected) section.value = "";
      });
    };
    dept.addEventListener("change", refresh);
    sem.addEventListener("change", refresh);
    refresh();
  }
})();
