"""
routes/admin_preview.py - the weekly timetable grid and Excel downloads (admin).

    /admin/timetable            interactive weekly grid with search and filters
    /admin/exports              choose what to download
    /admin/exports/download     the Excel file itself
"""
import logging

from flask import abort, flash, redirect, render_template, request, send_file, url_for

from export_excel import KINDS, build_workbook
from extensions import db
from models import Classroom, Department, Generation, Section, Teacher
from routes.admin import admin_bp
from routes.crud_helpers import as_int
from solver.runner import latest_published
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
    return render_template(
        "admin/timetable.html", gen=gen, runs=runs, grid=grid, shown=len(cards), total=len(all_cards),
        conflicts=conflicts, legend_items=legend, export=export,
        sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
        teachers=Teacher.query.order_by(Teacher.name).all(),
        rooms=Classroom.query.order_by(Classroom.room_number).all(),
        departments=Department.query.order_by(Department.code).all(),
        semesters=sorted({c.semester for c in all_cards}),
        selected={"section": section_id, "teacher": teacher_id, "room": room_id,
                  "department": department_id, "semester": semester, "q": q},
    )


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
