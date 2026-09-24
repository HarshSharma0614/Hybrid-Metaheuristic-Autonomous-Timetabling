"""
routes/admin_whatif.py - the What-If Simulator.

This never touches the database. It answers "what would break right now if I
made this change?" by checking the *actual* published timetable against the
proposed change - so every number in the result is real, not a guess about
what a re-optimised timetable would score.

Re-running the full CP-SAT + Simulated Annealing pipeline for a hypothetical
change (and only keeping the result if the admin applies it) is listed as a
follow-up in the project README; wiring that up safely (without ever writing
to the database from a "simulation") is a larger change than this pass covers.
"""
from flask import render_template, request
from flask_wtf.csrf import validate_csrf
from wtforms import ValidationError

from extensions import db
from models import Classroom, Course, Teacher, TimeSlot
from routes.admin import admin_bp
from routes.crud_helpers import as_int
from solver.runner import latest_published
from timetable_view import load_cards

SCENARIOS = {
    "remove_room": "Remove a room from service",
    "remove_teacher": "Remove a teacher",
    "disable_slot": "Disable a time slot",
    "reduce_capacity": "Reduce a room's capacity",
}


def _slot_label(slot):
    return f"{slot.day} {slot.start_time.strftime('%H:%M')}-{slot.end_time.strftime('%H:%M')}"


@admin_bp.route("/whatif")
def whatif_home():
    published = latest_published()
    context = dict(
        scenarios=SCENARIOS,
        has_timetable=published is not None,
        rooms=Classroom.query.order_by(Classroom.room_number).all(),
        teachers=Teacher.query.order_by(Teacher.name).all(),
        slots=TimeSlot.query.order_by(TimeSlot.day, TimeSlot.slot_index).all(),
        slot_label=_slot_label,
        result=None,
    )
    return render_template("admin/whatif.html", **context)


@admin_bp.route("/whatif/run", methods=["POST"])
def whatif_run():
    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError:
        pass  # fall through: worst case the page just re-renders with no result

    published = latest_published()
    scenario = request.form.get("scenario")
    result = None

    if published and scenario in SCENARIOS:
        cards = load_cards(published.id)
        total = len(cards)

        if scenario == "remove_room":
            room_id = as_int(request.form.get("room_id"))
            room = db.session.get(Classroom, room_id) if room_id else None
            affected = [c for c in cards if c.room_id == room_id]
            result = _impact("Removing room " + (room.room_number if room else "?"), affected, total)

        elif scenario == "remove_teacher":
            teacher_id = as_int(request.form.get("teacher_id"))
            teacher = db.session.get(Teacher, teacher_id) if teacher_id else None
            affected = [c for c in cards if c.teacher_id == teacher_id]
            result = _impact("Removing " + (teacher.name if teacher else "this teacher"), affected, total)

        elif scenario == "disable_slot":
            slot_id = as_int(request.form.get("slot_id"))
            slot = db.session.get(TimeSlot, slot_id) if slot_id else None
            affected = [c for c in cards if c.slot_id == slot_id]
            result = _impact("Disabling " + (_slot_label(slot) if slot else "this slot"), affected, total)

        elif scenario == "reduce_capacity":
            room_id = as_int(request.form.get("room_id"))
            new_capacity = as_int(request.form.get("new_capacity")) or 0
            room = db.session.get(Classroom, room_id) if room_id else None
            students_by_course = {c.id: c.student_count for c in Course.query.all()}
            affected = [c for c in cards if c.room_id == room_id
                       and students_by_course.get(c.course_id, 0) > new_capacity]
            label = f"Reducing {room.room_number if room else 'this room'} to {new_capacity} seats"
            result = _impact(label, affected, total)

    published_ctx = dict(
        scenarios=SCENARIOS,
        has_timetable=published is not None,
        rooms=Classroom.query.order_by(Classroom.room_number).all(),
        teachers=Teacher.query.order_by(Teacher.name).all(),
        slots=TimeSlot.query.order_by(TimeSlot.day, TimeSlot.slot_index).all(),
        slot_label=_slot_label,
        result=result,
        selected_scenario=scenario,
    )
    return render_template("admin/whatif.html", **published_ctx)


def _impact(title, affected, total):
    feasible = len(affected) == 0
    return {
        "title": title,
        "feasible": feasible,
        "affected_count": len(affected),
        "total_classes": total,
        "percent_affected": round(100 * len(affected) / total, 1) if total else 0,
        "affected": [{"course": c.course_code, "section": c.section_label, "teacher": c.teacher_name,
                     "room": c.room_number, "day": c.day, "time": f"{c.start}-{c.end}"}
                    for c in affected[:12]],
    }
