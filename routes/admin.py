"""
routes/admin.py - everything under /admin/ is for administrators only.

The `before_request` function below runs before EVERY route in this blueprint,
including the ones added by admin_data.py and admin_users.py, so a new admin
page is protected automatically.
"""
import datetime as dt
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict

from flask import Blueprint, abort, current_app, flash, redirect, render_template, send_file, url_for
from flask_login import current_user
from sqlalchemy import func

from audit import record
from extensions import db, login_manager
from models import (DAYS, AuditLog, Classroom, ClassChangeRequest, Course, Department,
                    Generation, LeaveRequest, Section, SwapRequest, Teacher, TimeSlot,
                    TimetableEntry, User)
from solver.objective import SOFT_CONSTRAINTS
from solver.quality import compute_quality
from solver.runner import latest_published
from timetable_view import load_cards
from utils import local_now

admin_bp = Blueprint("admin", __name__)

ROOM_TYPE_LABELS = {"lecture": "Lecture halls", "lab": "Computer labs", "seminar": "Seminar rooms"}


def _next_class(cards):
    """The real next occurrence of a scheduled class from right now, walking forward
    day by day (wrapping into next week for a weekly-recurring timetable). Returns
    (card, datetime) or (None, None) if nothing is scheduled at all."""
    if not cards:
        return None, None
    now = local_now()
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

    today_name = local_now().strftime("%A")
    today_cards = sorted((c for c in cards if c.day == today_name), key=lambda c: c.period) if today_name in DAYS else []
    next_card, next_dt = _next_class(cards)

    # ---- Real Studio Telemetry for interactive Canvas & SVG graphs (zero fake data) ----
    from routes.admin_analytics import build_heatmap
    heatmap = build_heatmap(cards) if cards else {"days": [], "rows": [], "room_total": stats["rooms"], "teacher_total": stats["teachers"]}

    dept_lookup = {d.code: d.name for d in Department.query.all()}
    per_dept = Counter(c.department_code for c in cards)
    total_cards = len(cards) or 1
    dept_share = [
        {"code": code, "name": dept_lookup.get(code, code), "classes": count,
         "percent": round(100 * count / total_cards, 1)}
        for code, count in per_dept.most_common()
    ]

    # Department <-> Building real allocation topology
    room_building = {r.id: (r.building or "Main Block") for r in Classroom.query.all()}
    edge_counts = Counter((c.department_code, room_building.get(c.room_id, "Main Block")) for c in cards)
    bldg_counts = Counter(room_building.get(c.room_id, "Main Block") for c in cards)
    topology = {
        "depts": [{"id": d["code"], "label": d["code"], "name": d["name"], "classes": d["classes"]} for d in dept_share],
        "buildings": [{"id": b, "label": b, "classes": cnt} for b, cnt in bldg_counts.most_common()],
        "edges": [{"dept": d, "building": b, "classes": cnt} for (d, b), cnt in edge_counts.most_common()],
    }

    # Real Solver + Simulated Annealing report data from latest completed or latest generation
    report_gen = published or last_generation
    report = report_gen.get_report() if report_gen else {}
    solver_info = report.get("solver") or {}
    soft_info = report.get("soft") or {}
    opt_info = soft_info.get("optimizer") or {}
    before_total = (soft_info.get("before") or {}).get("total")
    after_total = (soft_info.get("after") or {}).get("total")
    drop_pct = (round(100 * (before_total - after_total) / before_total, 1)
                if before_total and after_total is not None and before_total > 0 else None)

    sa_trace = opt_info.get("trace") or []
    soft_names = {k: n for k, n, _, _ in SOFT_CONSTRAINTS}
    penalties = []
    if soft_info.get("before") and soft_info.get("after"):
        bw = soft_info["before"].get("weighted") or {}
        aw = soft_info["after"].get("weighted") or {}
        for k, label in soft_names.items():
            if k in bw or k in aw:
                penalties.append({"label": label, "before": round(float(bw.get(k, 0)), 1),
                                  "after": round(float(aw.get(k, 0)), 1)})

    solver_meta = {
        "run_id": report_gen.id if report_gen else None,
        "status": solver_info.get("solver_status") or (report_gen.status.upper() if report_gen else "IDLE"),
        "variables": solver_info.get("variables"),
        "classes_to_place": solver_info.get("classes_to_place") or stats["entries"],
        "wall_time": solver_info.get("wall_time"),
        "sa_iterations": opt_info.get("iterations"),
        "sa_accepted": opt_info.get("accepted"),
        "sa_improved": opt_info.get("improved"),
        "sa_seconds": opt_info.get("seconds"),
        "t_start": opt_info.get("t_start"),
        "t_end": opt_info.get("t_end"),
        "before_total": round(float(before_total), 1) if before_total is not None else None,
        "after_total": round(float(after_total), 1) if after_total is not None else None,
        "drop_pct": drop_pct,
    }

    recent_runs = Generation.query.order_by(Generation.generated_at.desc(), Generation.id.desc()).limit(6).all()
    recent_audits = AuditLog.query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(8).all()
    pending_leaves = LeaveRequest.query.filter_by(status="pending").count()
    pending_changes = ClassChangeRequest.query.filter_by(status="pending").count()
    pending_swaps = SwapRequest.query.filter_by(status="pending").count()
    pending_ops = {
        "leaves": pending_leaves,
        "changes": pending_changes,
        "swaps": pending_swaps,
        "total": pending_leaves + pending_changes + pending_swaps,
    }

    studio_data = {
        "heatmap": heatmap,
        "sa_trace": sa_trace,
        "penalties": penalties,
        "dept_share": dept_share,
        "topology": topology,
        "classes_per_day": classes_per_day,
        "solver_meta": solver_meta,
        "room_type_util": room_type_util,
        "teacher_workload": teacher_workload,
        "quality_score": quality["score"] if quality else 0,
        "has_timetable": published is not None,
    }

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
        dept_share=dept_share,
        solver_meta=solver_meta,
        recent_runs=recent_runs,
        recent_audits=recent_audits,
        pending_ops=pending_ops,
        studio_data=studio_data,
    )


@admin_bp.route("/backup/download")
def backup_download():
    """Create a consistent online backup of the SQLite database and download it."""
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if not uri.startswith("sqlite:///") or uri == "sqlite:///:memory:":
        flash("Direct file backup is only available for file-backed SQLite databases.", "warning")
        return redirect(url_for("admin.dashboard"))
    src_path = uri.replace("sqlite:///", "", 1)
    if not os.path.exists(src_path):
        flash("Database file not found.", "danger")
        return redirect(url_for("admin.dashboard"))
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        record("create", "form", "backup", "database.db", summary="Downloaded SQLite database backup")
        db.session.commit()
    except Exception:
        db.session.rollback()
    stamp = local_now().strftime("%Y%m%d_%H%M%S")
    return send_file(tmp_path, as_attachment=True, download_name=f"timetable_backup_{stamp}.db")


# Importing these files attaches their pages to admin_bp. Keep them at the bottom.
from routes import (admin_ai, admin_analytics, admin_attendance, admin_audit,  # noqa: E402,F401
                    admin_campus, admin_constraints, admin_data, admin_import, admin_ml,
                    admin_university, admin_preview, admin_swaps, admin_timetable, admin_users,
                    admin_whatif)
