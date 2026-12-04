"""routes/student.py - pages for student accounts (under /student/)."""
from datetime import date, datetime, timedelta

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, url_for, Response)
from flask_login import current_user
from sqlalchemy import or_

from calendar_feed import build_ics, feed_token
from extensions import db, login_manager
from models import (DAYS, MAX_SEMESTER, AttendanceRecord, Course, Department, Section,
                    SwapRequest, Teacher, TimetableEntry)
from models.models import utc_now
from routes.crud_helpers import as_int
from routes.admin_preview import send_export
from solver.runner import latest_published
from timetable_view import build_grid, department_colors, filter_cards, load_cards, next_occurrence
from utils import local_now, local_today

student_bp = Blueprint("student", __name__)


@student_bp.before_request
def require_student():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    if current_user.role != "student":
        abort(403)


@student_bp.route("/dashboard")
def dashboard():
    latest = latest_published()
    week = {}                                   # day -> that day's classes, in time order
    next_card, next_dt = None, None
    today_classes = []
    if latest is not None and current_user.section_id:
        entries = TimetableEntry.query.filter_by(generation_id=latest.id,
                                                 section_id=current_user.section_id).all()
        for entry in sorted(entries, key=lambda e: (DAYS.index(e.timeslot.day), e.timeslot.slot_index)):
            week.setdefault(entry.timeslot.day, []).append(entry)

        cards = [c for c in load_cards(latest.id) if c.section_id == current_user.section_id]
        now = local_now()
        next_card, next_dt = next_occurrence(cards, now)

        today_name = now.strftime("%A")
        today = local_today()
        checked_in_ids = {r.timetable_entry_id for r in AttendanceRecord.query.filter_by(
            student_id=current_user.id, class_date=today).all()}
        for c in sorted((c for c in cards if c.day == today_name), key=lambda c: c.period):
            start_dt = datetime.combine(today, datetime.strptime(c.start, "%H:%M").time())
            end_dt = datetime.combine(today, datetime.strptime(c.end, "%H:%M").time())
            today_classes.append({
                "card": c,
                "checked_in": c.entry_id in checked_in_ids,
                "can_checkin": (start_dt - timedelta(minutes=10)) <= now <= end_dt,
                "upcoming": now < start_dt,
                "over": now > end_dt,
            })

    pending_swap = SwapRequest.query.filter_by(student_id=current_user.id, status="pending").first()

    schedule_data = [
        {"day": e.timeslot.day, "start": e.timeslot.start_time.strftime("%H:%M"),
         "end": e.timeslot.end_time.strftime("%H:%M"), "code": e.course.code, "name": e.course.name,
         "room": e.classroom.room_number}
        for entries in week.values() for e in entries
    ]

    return render_template(
        "student_dashboard.html",
        latest=latest,
        week=week,
        calendar_feed_url=url_for("main.calendar_feed",
                                  token=feed_token(current_app, current_user.id), _external=True),
        next_card=next_card, next_dt=next_dt.isoformat() if next_dt else None,
        today_classes=today_classes,
        pending_swap=pending_swap,
        schedule_data=schedule_data,
    )


@student_bp.route("/profile", methods=["GET", "POST"])
def profile():
    """Students choose their own department, semester and section (their own row only)."""
    errors = {}
    values = {
        "department_id": current_user.department_id or "",
        "semester": current_user.semester or "",
        "section_id": current_user.section_id or "",
    }

    if request.method == "POST":
        values = {k: request.form.get(k, "") for k in values}
        dept = as_int(values["department_id"])
        semester = as_int(values["semester"])
        section_id = as_int(values["section_id"])

        if dept is not None and db.session.get(Department, dept) is None:
            errors["department_id"] = "Choose a department from the list."
        if semester is not None and not 1 <= semester <= MAX_SEMESTER:
            errors["semester"] = f"Choose a semester between 1 and {MAX_SEMESTER}."
        section = None
        if section_id is not None:
            section = db.session.get(Section, section_id)
            if section is None:
                errors["section_id"] = "Choose a section from the list."
            elif dept is None or semester is None:
                errors["section_id"] = "Choose your department and semester first."
            elif section.department_id != dept or section.semester != semester:
                errors["section_id"] = "That section belongs to a different department or semester."

        if not errors:
            current_user.department_id = dept
            current_user.semester = semester
            current_user.section_id = section.id if section else None
            db.session.commit()
            flash("Profile saved.", "success")
            return redirect(url_for("student.dashboard"))

    departments = Department.query.order_by(Department.name).all()
    sections = Section.query.order_by(Section.department_id, Section.semester, Section.name).all()
    return render_template("student_profile.html", errors=errors, values=values,
                           departments=departments, sections=sections,
                           max_semester=MAX_SEMESTER), (400 if errors else 200)


@student_bp.route("/courses")
def courses():
    """Course catalogue with search. Defaults to the student's own department and semester."""
    args = request.args
    q = args.get("q", "").strip()
    if "department" in args or "semester" in args:
        dept, semester = as_int(args.get("department")), as_int(args.get("semester"))
    else:
        dept, semester = current_user.department_id, current_user.semester

    query = Course.query.outerjoin(Teacher, Course.teacher_id == Teacher.id)
    if dept:
        query = query.filter(Course.department_id == dept)
    if semester:
        query = query.filter(Course.semester == semester)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(Course.name.ilike(like), Course.code.ilike(like),
                                 Teacher.name.ilike(like)))
    found = query.order_by(Course.department_id, Course.semester, Course.code).all()

    return render_template(
        "student_courses.html", courses=found, q=q, dept=dept, semester=semester,
        departments=Department.query.order_by(Department.name).all(), max_semester=MAX_SEMESTER,
    )


def _timetable_context():
    """Shared by the timetable page and the download: which section, which published run."""
    latest = latest_published()
    args = request.args
    if any(k in args for k in ("section_id", "department_id", "semester", "q")):
        section_id = as_int(args.get("section_id"))
    else:
        section_id = current_user.section_id              # first visit: the student's own section
    section = db.session.get(Section, section_id) if section_id else None
    return latest, section, args.get("q", "").strip()


@student_bp.route("/timetable")
def timetable():
    latest, section, q = _timetable_context()
    grid = None
    shown = 0
    if latest is not None and section is not None:
        cards = filter_cards(load_cards(latest.id), section_id=section.id, q=q)
        grid, shown = build_grid(cards), len(cards)
    colors = department_colors()
    return render_template(
        "student_timetable.html", latest=latest, section=section, grid=grid, shown=shown, q=q,
        departments=Department.query.order_by(Department.name).all(),
        sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
        max_semester=MAX_SEMESTER,
        selected_dept=section.department_id if section else as_int(request.args.get("department_id")),
        selected_sem=section.semester if section else as_int(request.args.get("semester")),
        legend_items=[(d.code, d.name, colors.get(d.id, 0)) for d in Department.query.order_by(Department.id)],
    )


@student_bp.route("/timetable/download")
def timetable_download():
    """Excel file of one section's published timetable."""
    latest, section, _ = _timetable_context()
    if latest is None or section is None:
        flash("Choose a section (and wait for a published timetable) before downloading.", "warning")
        return redirect(url_for("student.timetable"))
    response = send_export("section", section, latest)
    if response is None:
        flash("The Excel file could not be created. Please try again.", "danger")
        return redirect(url_for("student.timetable", section_id=section.id))
    return response


@student_bp.route("/timetable/calendar.ics")
def timetable_calendar():
    """A one-off .ics download of the signed-in student's own published schedule.
    For a link that stays in sync automatically, see main.calendar_feed."""
    latest = latest_published()
    if latest is None or not current_user.section_id:
        flash("Set your section in your profile once a timetable is published, then try again.", "warning")
        return redirect(url_for("student.dashboard"))
    entries = TimetableEntry.query.filter_by(generation_id=latest.id,
                                             section_id=current_user.section_id).all()
    section = db.session.get(Section, current_user.section_id)
    ics = build_ics(entries, f"{section.label} timetable" if section else "My timetable")
    return Response(ics, mimetype="text/calendar",
                    headers={"Content-Disposition": "attachment; filename=timetable.ics"})


@student_bp.route("/notifications", methods=["GET", "POST"])
def notifications():
    """Class-reminder preferences. Browser reminders run entirely in
    static/js/reminders.js from the schedule already on this page; email
    reminders are sent by reminders.py (see the `flask send-reminders` CLI
    command registered in app.py)."""
    errors = {}
    values = {
        "reminder_enabled": current_user.reminder_enabled,
        "reminder_minutes": current_user.reminder_minutes,
        "reminder_channel": current_user.reminder_channel,
    }
    if request.method == "POST":
        enabled = request.form.get("reminder_enabled") == "1"
        minutes = as_int(request.form.get("reminder_minutes"))
        channel = request.form.get("reminder_channel", "browser")
        values = {"reminder_enabled": enabled, "reminder_minutes": minutes, "reminder_channel": channel}
        if channel not in ("browser", "email", "both"):
            errors["reminder_channel"] = "Choose a valid option."
        if minutes is None or not (1 <= minutes <= 120):
            errors["reminder_minutes"] = "Choose a number of minutes between 1 and 120."
        if not errors:
            current_user.reminder_enabled = enabled
            current_user.reminder_minutes = minutes
            current_user.reminder_channel = channel
            db.session.commit()
            flash("Notification settings saved.", "success")
            return redirect(url_for("student.notifications"))
    return render_template(
        "student_notifications.html", errors=errors, values=values,
        mail_configured=bool(current_app.config.get("MAIL_SERVER")),
    ), (400 if errors else 200)


@student_bp.route("/swap-request", methods=["GET", "POST"])
def swap_request():
    """Ask to move into a different section of the same department and
    semester. One pending request at a time; an admin approves or denies it
    on the /admin/swap-requests page."""
    errors = {}
    pending = SwapRequest.query.filter_by(student_id=current_user.id, status="pending").first()

    if request.method == "POST":
        if pending:
            flash("You already have a pending swap request.", "warning")
            return redirect(url_for("student.swap_request"))
        if not current_user.department_id or not current_user.semester:
            errors["to_section_id"] = "Set your department and semester in your profile first."

        to_section_id = as_int(request.form.get("to_section_id"))
        reason = (request.form.get("reason") or "").strip()[:500]
        to_section = db.session.get(Section, to_section_id) if to_section_id else None

        if not errors:
            if to_section is None:
                errors["to_section_id"] = "Choose a section from the list."
            elif (to_section.department_id != current_user.department_id
                  or to_section.semester != current_user.semester):
                errors["to_section_id"] = "Choose a section in your own department and semester."
            elif to_section.id == current_user.section_id:
                errors["to_section_id"] = "That is already your current section."

        if not errors:
            db.session.add(SwapRequest(student_id=current_user.id, from_section_id=current_user.section_id,
                                       to_section_id=to_section.id, reason=reason or None))
            db.session.commit()
            flash("Swap request submitted. An administrator will review it.", "success")
            return redirect(url_for("student.swap_request"))

    sections = []
    if current_user.department_id and current_user.semester:
        sections = (Section.query
                   .filter_by(department_id=current_user.department_id, semester=current_user.semester)
                   .filter(Section.id != current_user.section_id)
                   .order_by(Section.name).all())
    history = (SwapRequest.query.filter_by(student_id=current_user.id)
              .order_by(SwapRequest.created_at.desc()).limit(20).all())
    return render_template("student_swap_request.html", errors=errors, pending=pending,
                           sections=sections, history=history), (400 if errors else 200)


@student_bp.route("/swap-request/<int:req_id>/cancel", methods=["POST"])
def swap_request_cancel(req_id):
    req = db.session.get(SwapRequest, req_id)
    if req is None or req.student_id != current_user.id:
        abort(404)
    if req.status != "pending":
        flash("Only a pending request can be cancelled.", "warning")
    else:
        req.status = "cancelled"
        req.decided_at = utc_now()
        db.session.commit()
        flash("Swap request cancelled.", "success")
    return redirect(url_for("student.swap_request"))


@student_bp.route("/attendance")
def attendance():
    """The student's own check-in history and a simple per-course tally."""
    records = (AttendanceRecord.query.filter_by(student_id=current_user.id)
              .order_by(AttendanceRecord.class_date.desc(), AttendanceRecord.checked_in_at.desc())
              .limit(100).all())
    by_course = {}
    for r in records:
        code = r.entry.course.code if r.entry and r.entry.course else "?"
        by_course[code] = by_course.get(code, 0) + 1
    return render_template("student_attendance.html", records=records, by_course=by_course)


@student_bp.route("/attendance/checkin", methods=["POST"])
def attendance_checkin():
    """Self check-in for one class, only while it is actually happening
    (from 10 minutes before it starts until it ends) and only for a class
    in the current student's own section on today's real published timetable."""
    entry_id = as_int(request.form.get("entry_id"))
    entry = db.session.get(TimetableEntry, entry_id) if entry_id else None
    latest = latest_published()

    if (entry is None or latest is None or entry.generation_id != latest.id
            or entry.section_id != current_user.section_id):
        abort(404)

    now = datetime.now()
    today = date.today()
    if entry.timeslot.day != now.strftime("%A"):
        flash("You can only check in to a class on the day it actually happens.", "warning")
        return redirect(url_for("student.dashboard"))

    start_dt = datetime.combine(today, entry.timeslot.start_time)
    end_dt = datetime.combine(today, entry.timeslot.end_time)
    if not (start_dt - timedelta(minutes=10) <= now <= end_dt):
        flash("Check-in is only open from 10 minutes before class starts until it ends.", "warning")
        return redirect(url_for("student.dashboard"))

    exists = AttendanceRecord.query.filter_by(student_id=current_user.id, timetable_entry_id=entry.id,
                                              class_date=today).first()
    if exists is None:
        db.session.add(AttendanceRecord(student_id=current_user.id, timetable_entry_id=entry.id, class_date=today))
        db.session.commit()
        flash(f"Checked in to {entry.course.code}. Have a great class!", "success")
    else:
        flash("You already checked in to this class today.", "info")
    return redirect(url_for("student.dashboard"))


# --------------------------------------------------------------------------
# University Management upgrade: live weekly schedule and faculty directory
# --------------------------------------------------------------------------
@student_bp.route("/week")
def week():
    """The student's real classes for one week, including cancellations, moves and substitutes."""
    from routes.teacher import parse_date
    from schedule_service import Schedule, monday_of
    today = date.today()
    ref = parse_date(request.args.get("date"), today)
    monday = monday_of(ref)
    sessions = []
    if current_user.section_id:
        sessions = Schedule().sessions(monday, monday + timedelta(days=5), section_id=current_user.section_id)
    days = [monday + timedelta(days=i) for i in range(6)]
    board = {d: [s for s in sessions if s.date == d] for d in days}
    changes = [s for s in sessions if s.status != "scheduled"]
    return render_template("student_week.html", days=days, board=board, changes=changes, today=today,
                           monday=monday, prev_date=monday - timedelta(days=7), next_date=monday + timedelta(days=7),
                           has_section=bool(current_user.section_id))


@student_bp.route("/faculty")
def faculty():
    """Teacher details: name, department, designation, contact and the subjects they teach."""
    q = request.args.get("q", "").strip().lower()
    mine_only = request.args.get("mine", "1" if current_user.section_id else "0") == "1"
    from schedule_service import Schedule
    schedule = Schedule()
    my_teacher_ids = set()
    if current_user.section_id:
        my_teacher_ids = {e.teacher_id for e in schedule.entries if e.section_id == current_user.section_id}
    cards = []
    for t in Teacher.query.order_by(Teacher.name).all():
        if mine_only and t.id not in my_teacher_ids:
            continue
        subjects = sorted({e.course.name for e in schedule.entries if e.teacher_id == t.id})
        text = " ".join([t.name, t.designation or "", t.department.name, " ".join(subjects)]).lower()
        if q and q not in text:
            continue
        cards.append({"teacher": t, "subjects": subjects})
    return render_template("student_faculty.html", cards=cards, q=request.args.get("q", ""), mine_only=mine_only,
                           has_section=bool(current_user.section_id))
