"""
routes/admin_preview.py - the weekly timetable grid and Excel downloads (admin).

    /admin/timetable            interactive weekly grid with search and filters
    /admin/exports              choose what to download
    /admin/exports/download     the Excel file itself
"""
import json
import logging

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy.exc import IntegrityError

from audit import record
from export_excel import KINDS, build_workbook
from extensions import db
from models import Classroom, Department, Generation, Section, Teacher, TimeSlot, TimetableEntry
from routes.admin import admin_bp
from routes.crud_helpers import as_int
from solver.runner import latest_published, resync_after_edit
from timetable_view import (build_grid, completed_runs, department_colors, filter_cards,
                            load_cards)

log = logging.getLogger(__name__)
FILTER_KEYS = ("section", "teacher", "room", "department", "semester", "q")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXPORT_MODELS = {"department": Department, "teacher": Teacher, "room": Classroom, "section": Section}


def pick_generation():
    """The run named by ?run=, else the newest valid one. Returns (generation or None, list of runs)."""
    runs = completed_runs()
    run_id = as_int(request.args.get("run"))
    if run_id:
        gen = db.session.get(Generation, run_id)
        if gen is None or gen.status != "completed":
            abort(404)
        return gen, runs
    return latest_published() or (runs[0] if runs else None), runs


def send_export(kind, target, gen):
    """Build an Excel file and return it as a download. Raises nothing: failures become a message."""
    try:
        buffer, filename = build_workbook(kind, gen, load_cards(gen.id), target)
    except Exception:                       # never show a stack trace to the user
        log.exception("Excel export failed")
        return None
    return send_file(buffer, mimetype=XLSX, as_attachment=True, download_name=filename)


@admin_bp.route("/timetable")
def timetable():
    gen, runs = pick_generation()
    if gen is None:
        return render_template("admin/timetable.html", gen=None, runs=runs)

    all_cards = load_cards(gen.id)
    conflicts = sum(1 for c in all_cards if c.conflict)

    section_id, teacher_id = as_int(request.args.get("section")), as_int(request.args.get("teacher"))
    room_id, department_id = as_int(request.args.get("room")), as_int(request.args.get("department"))
    semester, q = as_int(request.args.get("semester")), request.args.get("q", "").strip()

    # With no filters at all, open on one section so the grid is easy to read.
    if not any(k in request.args for k in FILTER_KEYS) and all_cards:
        section_id = min(all_cards, key=lambda c: c.section_label).section_id

    cards = filter_cards(all_cards, section_id, teacher_id, room_id, department_id, semester, q)
    grid = build_grid(cards)

    # "Export this view" downloads the most specific thing that is filtered.
    export = ("university", None)
    for kind, value in (("section", section_id), ("teacher", teacher_id),
                        ("room", room_id), ("department", department_id)):
        if value:
            export = (kind, value)
            break

    colors = department_colors()
    legend = [(d.code, d.name, colors.get(d.id, 0)) for d in Department.query.order_by(Department.id)]

    # Data for the drag-and-drop editor (see static/js/timetable_editor.js). Built from
    # *every* card in this run, not just the filtered/shown ones, so the client can highlight
    # a real conflict even when the class it would clash with is currently hidden by a filter.
    editor_data = json.dumps({
        "entries": [{"id": c.entry_id, "teacher": c.teacher_id, "room": c.room_id,
                    "section": c.section_id, "course": c.course_code, "slot": c.slot_id}
                   for c in all_cards],
        "availability": {t.id: t.get_availability() for t in Teacher.query.all()},
        "moveUrl": url_for("admin.timetable_move"),
    })

    return render_template(
        "admin/timetable.html", gen=gen, runs=runs, grid=grid, shown=len(cards), total=len(all_cards),
        conflicts=conflicts, legend_items=legend, export=export, editor_data=editor_data,
        sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
        teachers=Teacher.query.order_by(Teacher.name).all(),
        rooms=Classroom.query.order_by(Classroom.room_number).all(),
        departments=Department.query.order_by(Department.code).all(),
        semesters=sorted({c.semester for c in all_cards}),
        selected={"section": section_id, "teacher": teacher_id, "room": room_id,
                  "department": department_id, "semester": semester, "q": q},
    )


@admin_bp.route("/timetable/move", methods=["POST"])
def timetable_move():
    """
    Manual override: drag a single class to a new time slot without regenerating the whole
    timetable. Re-checks the same hard rules the solver itself enforces (rules 1, 2, 7, 8 -
    the ones a slot change alone can possibly break) before saving anything, and the three
    UniqueConstraints on timetable_entries are a last-resort backstop if two admins edit the
    same run at once. On success the run's stored validation and soft-constraint score are
    refreshed (see solver.runner.resync_after_edit) so the page never shows stale numbers.
    """
    entry_id, slot_id = as_int(request.form.get("entry_id")), as_int(request.form.get("slot_id"))
    entry = db.session.get(TimetableEntry, entry_id) if entry_id else None
    slot = db.session.get(TimeSlot, slot_id) if slot_id else None
    if entry is None or slot is None:
        return jsonify(ok=False, message="That class or time slot no longer exists. Reload the page."), 404

    gen = entry.generation
    if gen.status != "completed":
        return jsonify(ok=False, message="Only a completed timetable can be edited this way."), 400
    if entry.timeslot_id == slot.id:
        return jsonify(ok=True, message="That is already this class's slot.", moved=False)

    def clash(column, value):
        return (TimetableEntry.query.filter_by(generation_id=gen.id, timeslot_id=slot.id)
               .filter(getattr(TimetableEntry, column) == value, TimetableEntry.id != entry.id).first())

    if clash("teacher_id", entry.teacher_id):
        return jsonify(ok=False, message=f"{entry.teacher.name} already has a class at {slot.label}."), 409
    if clash("classroom_id", entry.classroom_id):
        return jsonify(ok=False,
                       message=f"Room {entry.classroom.room_number} is already booked at {slot.label}."), 409
    if clash("section_id", entry.section_id):
        return jsonify(ok=False, message=f"{entry.section.label} already has a class at {slot.label}."), 409
    availability = entry.teacher.get_availability()
    if availability is not None and slot.id not in availability:
        return jsonify(ok=False,
                       message=f"{entry.teacher.name} is not marked available at {slot.label}."), 409

    old_label, label = entry.timeslot.label, f"{entry.course.code} for {entry.section.label}"
    entry.timeslot_id = slot.id
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(ok=False, message="That slot was just taken. Reload the page and try again."), 409

    resync_after_edit(gen)
    record("move", "timetable", "timetable_entry", label, entity_id=entry.id,
          summary=f"Moved {label} from {old_label} to {slot.label} (run #{gen.id})",
          field="slot", old_value=old_label, new_value=slot.label, details={"generation_id": gen.id})
    db.session.commit()

    flash(f"Moved {label} to {slot.label}.", "success")
    return jsonify(ok=True, message=f"Moved to {slot.label}.", moved=True)


@admin_bp.route("/exports")
def exports():
    gen, runs = pick_generation()
    return render_template(
        "admin/exports.html", gen=gen, runs=runs,
        sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
        teachers=Teacher.query.order_by(Teacher.name).all(),
        rooms=Classroom.query.order_by(Classroom.room_number).all(),
        departments=Department.query.order_by(Department.code).all(),
    )


@admin_bp.route("/exports/download")
def exports_download():
    kind = request.args.get("kind", "")
    gen = db.session.get(Generation, as_int(request.args.get("run")) or 0)
    if kind not in KINDS or gen is None or gen.status != "completed":
        abort(404)
    target = None
    if kind != "university":
        target = db.session.get(EXPORT_MODELS[kind], as_int(request.args.get("id")) or 0)
        if target is None:
            abort(404)
    response = send_export(kind, target, gen)
    if response is None:
        flash("The Excel file could not be created. Please try again, and check the terminal for details.", "danger")
        return redirect(url_for("admin.exports", run=gen.id))
    return response
