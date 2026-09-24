"""
routes/admin.py - everything under /admin/ is for administrators only.

The `before_request` function below runs before EVERY route in this blueprint,
including the ones added by admin_data.py and admin_users.py, so a new admin
page is protected automatically.
"""
import datetime as dt
from collections import Counter, defaultdict

from flask import Blueprint, abort, render_template
from flask_login import current_user
from sqlalchemy import func

from extensions import db, login_manager
from models import (DAYS, Classroom, Course, Department, Generation, Section,
                    Teacher, TimeSlot, TimetableEntry, User)
from solver.quality import compute_quality
from solver.runner import latest_published
from timetable_view import load_cards
from utils import uses_default_password

admin_bp = Blueprint("admin", __name__)

ROOM_TYPE_LABELS = {"lecture": "Lecture halls", "lab": "Computer labs", "seminar": "Seminar rooms"}


def _next_class(cards):
    """The real next occurrence of a scheduled class from right now, walking forward
    day by day (wrapping into next week for a weekly-recurring timetable). Returns
    (card, datetime) or (None, None) if nothing is scheduled at all."""
    if not cards:
        return None, None
    now = dt.datetime.now()
    for offset in range(8):  # today + a full week ahead is always enough
        day_date = now.date() + dt.timedelta(days=offset)
        day_name = day_date.strftime("%A")
        if day_name not in DAYS:
            continue
        for c in sorted((c for c in cards if c.day == day_name), key=lambda c: c.period):
            candidate = dt.datetime.combine(day_date, dt.datetime.strptime(c.start, "%H:%M").time())
            if candidate > now:
                return c, candidate
    return None, None


@admin_bp.before_request
def require_admin():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()   # redirects to the login page
    if not current_user.is_admin:
        abort(403)                            # logged in, but not an admin


@admin_bp.route("/dashboard")
def dashboard():
    last_generation = Generation.query.order_by(Generation.generated_at.desc()).first()

    # Every number below is counted from the real database.
    stats = {
        "departments": Department.query.count(),
        "courses": Course.query.count(),
        "teachers": Teacher.query.count(),
        "rooms": Classroom.query.count(),
        "sections": Section.query.count(),
        "timeslots": TimeSlot.query.count(),
        "students": User.query.filter_by(role="student").count(),
    }
    published = latest_published()
    stats["entries"] = (TimetableEntry.query.filter_by(generation_id=published.id).count()
                        if published else 0)
    # What to show under "Scheduling conflicts" for the most recent run.
    if last_generation is None or last_generation.status == "running":
        conflicts = None
    elif last_generation.status == "infeasible":
        conflicts = "Infeasible"
    elif last_generation.status == "failed":
        conflicts = "Failed"
    else:
        conflicts = last_generation.hard_constraint_violations

    # (label, done?, page where you do it)
    checklist = [
        ("Add departments", stats["departments"] > 0, "admin.departments_new"),
        ("Set up time slots", stats["timeslots"] > 0, "admin.timeslots_bulk"),
        ("Add teachers", stats["teachers"] > 0, "admin.teachers_new"),
        ("Add classrooms", stats["rooms"] > 0, "admin.classrooms_new"),
        ("Add student sections", stats["sections"] > 0, "admin.sections_new"),
        ("Add courses", stats["courses"] > 0, "admin.courses_new"),
        ("Generate a timetable", published is not None, "admin.generate"),
    ]
    courses_without_teacher = Course.query.filter(Course.teacher_id.is_(None)).count()

    # Room utilisation: share of (room x time slot) combinations actually used
    # by the published timetable. Real data only - 0 when nothing is published yet.
    capacity = stats["rooms"] * stats["timeslots"]
    room_utilization = round(100 * stats["entries"] / capacity) if capacity else None

    quality = compute_quality(last_generation)

    enrolled_students = db.session.query(func.sum(Section.student_count)).scalar() or 0

    # ---- Everything below is only meaningful once a timetable is published;
    #      cards stays [] otherwise and every widget shows its own empty state. ----
    cards = load_cards(published.id) if published else []

    per_day = Counter(c.day for c in cards)
    max_day = max(per_day.values()) if per_day else 0
    classes_per_day = [{"day": d, "classes": per_day.get(d, 0),
                        "percent": round(100 * per_day.get(d, 0) / max_day) if max_day else 0}
                       for d in DAYS]

    per_room = Counter(c.room_id for c in cards)
    type_percents = defaultdict(list)
    for room in Classroom.query.filter_by(available=True):
        pct = 100 * per_room.get(room.id, 0) / stats["timeslots"] if stats["timeslots"] else 0
        type_percents[room.room_type].append(pct)
    room_type_util = sorted(
        ({"label": ROOM_TYPE_LABELS.get(rt, rt.capitalize()), "percent": round(sum(v) / len(v))}
         for rt, v in type_percents.items() if v),
        key=lambda r: -r["percent"])

    per_teacher = Counter(c.teacher_name for c in cards)
    top_teachers = per_teacher.most_common(5)
    busiest = top_teachers[0][1] if top_teachers else 0
    teacher_workload = [{"name": n, "classes": k, "percent": round(100 * k / busiest) if busiest else 0}
                        for n, k in top_teachers]

    today_name = dt.datetime.now().strftime("%A")
    today_cards = sorted((c for c in cards if c.day == today_name), key=lambda c: c.period) if today_name in DAYS else []
    next_card, next_dt = _next_class(cards)

    return render_template(
        "admin_dashboard.html",
        stats=stats,
        conflicts=conflicts,
        last_generation=last_generation,
        checklist=checklist,
        courses_without_teacher=courses_without_teacher,
        soft_score=published.soft_constraint_score if published else None,
        room_utilization=room_utilization,
        quality=quality,
        enrolled_students=enrolled_students,
        has_timetable=published is not None,
        classes_per_day=classes_per_day,
        room_type_util=room_type_util,
        teacher_workload=teacher_workload,
        today_name=today_name,
        today_cards=today_cards,
        next_card=next_card,
        next_dt=next_dt.isoformat() if next_dt else None,
        default_password=uses_default_password(current_user),
    )


# Importing these files attaches their pages to admin_bp. Keep them at the bottom.
from routes import (admin_ai, admin_analytics, admin_attendance, admin_campus,  # noqa: E402,F401
                    admin_constraints, admin_data, admin_import, admin_preview,
                    admin_swaps, admin_timetable, admin_users, admin_whatif)
