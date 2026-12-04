"""routes/admin_attendance.py - a lightweight view of student self check-ins.

Nothing here is a formal attendance/gradebook system - it just shows who
tapped "I'm here" for which real, published class, on a given day.
"""
from datetime import date

from flask import render_template, request

from models import AttendanceRecord, Section, TimetableEntry
from routes.admin import admin_bp
from routes.crud_helpers import as_int
from solver.runner import latest_published
from timetable_view import load_cards


@admin_bp.route("/attendance")
def attendance():
    selected = request.args.get("date") or date.today().isoformat()
    try:
        day = date.fromisoformat(selected)
    except ValueError:
        day = date.today()
    section_id = as_int(request.args.get("section_id"))

    records_query = (AttendanceRecord.query
                     .join(TimetableEntry, AttendanceRecord.timetable_entry_id == TimetableEntry.id)
                     .filter(AttendanceRecord.class_date == day))
    if section_id:
        records_query = records_query.filter(TimetableEntry.section_id == section_id)
    records = records_query.order_by(AttendanceRecord.checked_in_at.desc()).all()

    checked_students = {}
    for r in records:
        checked_students.setdefault(r.timetable_entry_id, set()).add(r.student_id)

    classes_today = []
    latest = latest_published()
    if latest is not None:
        cards = load_cards(latest.id)
        if section_id:
            cards = [c for c in cards if c.section_id == section_id]
        day_name = day.strftime("%A")
        for c in sorted((c for c in cards if c.day == day_name), key=lambda c: c.period):
            classes_today.append({"card": c, "checked_in": len(checked_students.get(c.entry_id, set()))})

    return render_template(
        "admin/attendance.html", records=records, day=day, classes_today=classes_today,
        sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
        section_id=section_id,
    )
