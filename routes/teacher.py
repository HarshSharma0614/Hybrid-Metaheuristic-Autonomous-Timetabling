"""routes/teacher.py - everything under /teacher/ is for teacher accounts only.

A teacher only ever sees and changes THEIR OWN data: every query below filters on the
Teacher record linked to the signed-in user, and ids coming from the browser (a leave id, a
request id, a class entry id) are checked against that record before anything is read or changed.
"""
import datetime as dt
from collections import defaultdict

from flask import (Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for)
from flask_login import current_user
from sqlalchemy import func

from extensions import db, login_manager
from models import (DAYS, LEAVE_TYPES, ClassChangeRequest, Classroom, Department, LeaveRequest,
                    Notification, Program, SubstituteAssignment, Teacher, TeacherSlotFeedback,
                    TimeSlot)
from ml.services.registry import pseudonymise_teacher
from routes.crud_helpers import as_int
from schedule_service import Schedule, day_name, monday_of
from uploads import UploadError, delete_stored, save_document, save_profile_photo
from workflows import (WorkflowError, apply_for_leave, submit_change_request, withdraw_change_request,
                       withdraw_leave)

teacher_bp = Blueprint("teacher", __name__)


@teacher_bp.before_request
def require_teacher():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    if current_user.role != "teacher":
        abort(403)
    if current_user.teacher_profile is None:
        # a teacher login that is not linked to a faculty record yet: nothing to show
        return render_template("errors/error.html", code=403, title="Your faculty profile is not set up",
                               message="Ask an administrator to link your account to your faculty record."), 403


def me():
    return current_user.teacher_profile


# ------------------------------------------------------------------ shared helpers
def parse_date(text, default=None):
    try:
        return dt.datetime.strptime((text or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return default


def parse_time(text):
    for pattern in ("%H:%M", "%H:%M:%S"):
        try:
            return dt.datetime.strptime((text or "").strip(), pattern).time()
        except ValueError:
            pass
    return None


def programs_by_department():
    return {p.department_id: p for p in Program.query.all()}


def build_timetable_context(teacher, args):
    """Daily / weekly / upcoming view of ONE teacher - used by the teacher page and the admin page."""
    view = args.get("view", "week")
    if view not in ("day", "week", "upcoming"):
        view = "week"
    today = dt.date.today()
    date = parse_date(args.get("date"), today)
    schedule = Schedule()
    ctx = {"view": view, "date": date, "today": today, "teacher": teacher, "has_timetable": schedule.generation is not None,
           "programs": programs_by_department(), "now": dt.datetime.now()}

    monday = monday_of(date)
    week_sessions = schedule.sessions(monday, monday + dt.timedelta(days=5), teacher_id=teacher.id)
    own_week = [s for s in week_sessions if s.teacher_id == teacher.id and s.active]
    ctx["week_hours"] = round(sum(s.hours for s in own_week), 2)
    ctx["week_classes"] = len(own_week)
    ctx["recurring_hours"] = schedule.weekly_hours(teacher.id)
    ctx["recurring_classes"] = schedule.weekly_class_count(teacher.id)
    ctx["max_hours"] = teacher.max_weekly_hours
    ctx["load_percent"] = min(100, round(100 * ctx["recurring_hours"] / max(1, teacher.max_weekly_hours)))

    if view == "day":
        ctx["sessions"] = [s for s in week_sessions if s.date == date]
        ctx["prev_date"], ctx["next_date"] = date - dt.timedelta(days=1), date + dt.timedelta(days=1)
    elif view == "week":
        days = [monday + dt.timedelta(days=i) for i in range(6)]
        board = {d: [s for s in week_sessions if s.date == d] for d in days}
        ctx.update(days=days, board=board, week_sessions=week_sessions, monday=monday,
                   prev_date=monday - dt.timedelta(days=7), next_date=monday + dt.timedelta(days=7))
    else:
        horizon = max(today, date)
        sessions = [s for s in schedule.sessions(horizon, horizon + dt.timedelta(days=13), teacher_id=teacher.id)
                    if s.end_dt >= dt.datetime.now()]
        grouped = defaultdict(list)
        for s in sessions:
            grouped[s.date].append(s)
        ctx["grouped"] = dict(sorted(grouped.items()))
        ctx["upcoming_count"] = sum(1 for s in sessions if s.teacher_id == teacher.id and s.active)
    return ctx


# ------------------------------------------------------------------ dashboard
@teacher_bp.route("/dashboard")
def dashboard():
    t = me()
    schedule = Schedule()
    today = dt.date.today()
    now = dt.datetime.now()
    upcoming = [s for s in schedule.sessions(today, today + dt.timedelta(days=14), teacher_id=t.id)]
    today_sessions = [s for s in upcoming if s.date == today]
    next_session = next((s for s in upcoming if s.teacher_id == t.id and s.active and s.end_dt >= now), None)
    cover_duties = [s for s in upcoming if s.teacher_id == t.id and s.original_teacher_id != t.id
                    and s.status == "substituted" and s.end_dt >= now]
    stats = {
        "hours": schedule.weekly_hours(t.id), "classes": schedule.weekly_class_count(t.id),
        "max_hours": t.max_weekly_hours,
        "pending_leaves": LeaveRequest.query.filter_by(teacher_id=t.id, status="pending").count(),
        "pending_changes": ClassChangeRequest.query.filter_by(teacher_id=t.id, status="pending").count(),
        "subjects": len({e.course_id for e in schedule.entries if e.teacher_id == t.id}),
        "sections": len({e.section_id for e in schedule.entries if e.teacher_id == t.id}),
    }
    stats["load_percent"] = min(100, round(100 * stats["hours"] / max(1, t.max_weekly_hours)))
    recent = (Notification.query.filter_by(user_id=current_user.id)
              .order_by(Notification.created_at.desc()).limit(5).all())
    leave_now = schedule.teacher_on_leave(t.id, today)
    return render_template("teacher/dashboard.html", teacher=t, today=today, today_sessions=today_sessions,
                           next_session=next_session, cover_duties=cover_duties, stats=stats, recent=recent,
                           leave_now=leave_now, programs=programs_by_department(),
                           upcoming=[s for s in upcoming if s.date > today and s.active][:6])


# ------------------------------------------------------------------ timetable
@teacher_bp.route("/timetable")
def timetable():
    ctx = build_timetable_context(me(), request.args)
    return render_template("teacher/timetable.html", nav_endpoint="teacher.timetable", nav_kwargs={},
                           admin_view=False, **ctx)


# ------------------------------------------------------------------ leave
@teacher_bp.route("/leave", methods=["GET", "POST"])
def leave():
    t = me()
    errors, values = {}, {"leave_type": LEAVE_TYPES[0], "start_date": "", "end_date": "", "reason": ""}
    if request.method == "POST":
        values = {k: request.form.get(k, "").strip() for k in values}
        leave_type = values["leave_type"]
        start, end = parse_date(values["start_date"]), parse_date(values["end_date"])
        if leave_type not in LEAVE_TYPES:
            errors["leave_type"] = "Choose a leave type."
        if start is None:
            errors["start_date"] = "Choose the first day of leave."
        if end is None:
            errors["end_date"] = "Choose the last day of leave."
        if start and start < dt.date.today() - dt.timedelta(days=30):
            errors["start_date"] = "Leave cannot start more than 30 days in the past."
        if len(values["reason"]) < 5:
            errors["reason"] = "Please give a reason."
        elif len(values["reason"]) > 1000:
            errors["reason"] = "The reason can be at most 1000 characters."
        document = None
        upload = request.files.get("document")
        if upload and upload.filename:
            try:
                document = save_document(upload)
            except UploadError as problem:
                errors["document"] = str(problem)
        if not errors:
            try:
                apply_for_leave(t, leave_type, start, end, values["reason"], document)
            except WorkflowError as problem:
                errors["_form"] = str(problem)
                if document:
                    delete_stored("leave_documents", document[0])
            else:
                flash("Leave application submitted. The administrator has been notified.", "success")
                return redirect(url_for("teacher.leave"))
        elif document:
            delete_stored("leave_documents", document[0])
    leaves = LeaveRequest.query.filter_by(teacher_id=t.id).order_by(LeaveRequest.created_at.desc()).all()
    counts = {s: sum(1 for l in leaves if l.status == s) for s in ("pending", "approved", "rejected")}
    schedule = Schedule()
    affected = {l.id: len([s for s in schedule.leave_impact(l) if s.status in ("scheduled", "substituted", "cancelled")])
                for l in leaves if l.status == "approved"}
    return render_template("teacher/leave.html", leaves=leaves, counts=counts, errors=errors, values=values,
                           leave_types=LEAVE_TYPES, affected=affected, today=dt.date.today()), (400 if errors else 200)


@teacher_bp.route("/leave/<int:leave_id>/withdraw", methods=["POST"])
def leave_withdraw(leave_id):
    leave = db.session.get(LeaveRequest, leave_id)
    if leave is None or leave.teacher_id != me().id:
        abort(404)
    try:
        withdraw_leave(leave)
        flash("Leave application withdrawn.", "success")
    except WorkflowError as problem:
        flash(str(problem), "warning")
    return redirect(url_for("teacher.leave"))


# ------------------------------------------------------------------ cancel / postpone / substitute
def _upcoming_own_sessions(teacher, days=28):
    today = dt.date.today()
    now = dt.datetime.now()
    schedule = Schedule()
    return [s for s in schedule.sessions(today, today + dt.timedelta(days=days), teacher_id=teacher.id)
            if s.teacher_id == teacher.id and s.active and s.end_dt > now]


@teacher_bp.route("/changes", methods=["GET", "POST"])
def changes():
    t = me()
    errors, values = {}, {"class": "", "kind": "cancel", "reason": "", "new_date": "", "new_start": "",
                          "new_end": "", "new_room": "", "preferred": ""}
    preselect = request.args.get("class", "")
    if preselect:
        values["class"] = preselect
    if request.method == "POST":
        values = {k: request.form.get(k, "").strip() for k in values}
        entry_text, _, date_text = values["class"].partition("|")
        entry_id, class_date = as_int(entry_text), parse_date(date_text)
        kind = values["kind"]
        if not entry_id or not class_date:
            errors["class"] = "Choose the class."
        if kind not in ("cancel", "postpone", "substitute"):
            errors["kind"] = "Choose what you want to do."
        if len(values["reason"]) < 5:
            errors["reason"] = "Please give a reason."
        new_date, new_start, new_end = parse_date(values["new_date"]), parse_time(values["new_start"]), parse_time(values["new_end"])
        new_room = as_int(values["new_room"])
        if kind == "postpone":
            if new_date is None:
                errors["new_date"] = "Choose the new date."
            if new_start is None:
                errors["new_start"] = "Choose the new start time."
            if new_end is None:
                errors["new_end"] = "Choose the new end time."
            if not new_room or db.session.get(Classroom, new_room) is None:
                errors["new_room"] = "Choose a classroom."
        if not errors:
            try:
                submit_change_request(t, kind, entry_id, class_date, values["reason"], new_date=new_date,
                                      new_start=new_start, new_end=new_end, new_room_id=new_room,
                                      preferred_substitute_id=as_int(values["preferred"]))
            except WorkflowError as problem:
                errors["_form"] = str(problem)
            else:
                flash("Request sent to the administrator for approval.", "success")
                return redirect(url_for("teacher.changes"))
    requests_ = (ClassChangeRequest.query.filter_by(teacher_id=t.id)
                 .order_by(ClassChangeRequest.created_at.desc()).limit(50).all())
    rooms = Classroom.query.filter_by(available=True).order_by(Classroom.building, Classroom.room_number).all()
    colleagues = Teacher.query.filter(Teacher.id != t.id).order_by(Teacher.name).all()
    return render_template("teacher/changes.html", sessions=_upcoming_own_sessions(t), requests=requests_,
                           rooms=rooms, colleagues=colleagues, values=values, errors=errors,
                           today=dt.date.today()), (400 if errors else 200)


@teacher_bp.route("/changes/<int:request_id>/withdraw", methods=["POST"])
def change_withdraw(request_id):
    req = db.session.get(ClassChangeRequest, request_id)
    if req is None or req.teacher_id != me().id:
        abort(404)
    try:
        withdraw_change_request(req)
        flash("Request withdrawn.", "success")
    except WorkflowError as problem:
        flash(str(problem), "warning")
    return redirect(url_for("teacher.changes"))


@teacher_bp.route("/api/free-rooms")
def api_free_rooms():
    """Rooms that are free at a proposed postponement time (used live by the request form)."""
    entry_id = as_int(request.args.get("entry_id"))
    class_date = parse_date(request.args.get("date"))
    new_date = parse_date(request.args.get("new_date"))
    new_start, new_end = parse_time(request.args.get("start")), parse_time(request.args.get("end"))
    if not (entry_id and class_date and new_date and new_start and new_end) or new_end <= new_start:
        return jsonify(rooms=[], message="Pick the class, new date and times first.")
    schedule = Schedule()
    session = schedule.session_for(entry_id, class_date)
    if session is None or session.teacher_id != me().id:
        abort(404)
    rooms = schedule.free_rooms(session, new_date, new_start, new_end)
    return jsonify(rooms=[{"id": r.id, "label": f"{r.room_number} - {r.building}, floor {r.floor} ({r.capacity} seats)"}
                          for r in rooms], message=f"{len(rooms)} room(s) free.")


# ------------------------------------------------------------------ profile
@teacher_bp.route("/profile", methods=["GET", "POST"])
def profile():
    t = me()
    errors = {}
    if request.method == "POST":
        action = request.form.get("action", "details")
        if action == "details":
            phone = request.form.get("phone", "").strip()
            bio = request.form.get("bio", "").strip()
            if len(phone) > 30 or any(c not in "+0123456789 -()" for c in phone):
                errors["phone"] = "Enter a valid phone number."
            if len(bio) > 400:
                errors["bio"] = "The bio can be at most 400 characters."
            if not errors:
                t.phone, t.bio = phone or None, bio or None
                db.session.commit()
                flash("Profile updated.", "success")
                return redirect(url_for("teacher.profile"))
        elif action == "upload":
            upload = request.files.get("photo")
            if not upload or not upload.filename:
                errors["photo"] = "Choose an image file first."
            else:
                try:
                    stored = save_profile_photo(upload)
                except UploadError as problem:
                    errors["photo"] = str(problem)
                else:
                    delete_stored("avatars", t.photo_filename)
                    t.photo_filename, t.use_default_avatar = stored, False
                    db.session.commit()
                    flash("Profile photo updated.", "success")
                    return redirect(url_for("teacher.profile"))
        elif action == "default_avatar":
            t.use_default_avatar = True
            db.session.commit()
            flash("Switched back to your default avatar.", "success")
            return redirect(url_for("teacher.profile"))
        elif action == "use_photo":
            if t.photo_filename:
                t.use_default_avatar = False
                db.session.commit()
                flash("Using your uploaded photo.", "success")
            return redirect(url_for("teacher.profile"))
    schedule = Schedule()
    subjects = sorted({e.course for e in schedule.entries if e.teacher_id == t.id}, key=lambda c: c.code)
    return render_template("teacher/profile.html", teacher=t, errors=errors, subjects=subjects,
                           expertise=[x.course for x in t.expertise], hours=schedule.weekly_hours(t.id),
                           class_count=schedule.weekly_class_count(t.id)), (400 if errors else 200)


# ------------------------------------------------------------------ explicit slot preference feedback (Module C)
@teacher_bp.route("/slot-feedback", methods=["GET", "POST"])
def slot_feedback():
    """
    Collect explicit faculty slot preferences (preferred/not-preferred + optional 1..5 Likert rating)
    with pseudonymised `teacher_ref` and explicit consent notice for optional ML soft-preference scoring.
    """
    t = me()
    slots = sorted(
        TimeSlot.query.all(),
        key=lambda s: (DAYS.index(s.day) if s.day in DAYS else 99, s.slot_index),
    )
    existing_by_slot = {
        fb.timeslot_id: fb
        for fb in TeacherSlotFeedback.query.filter_by(teacher_id=t.id).all()
        if fb.timeslot_id is not None
    }

    if request.method == "POST":
        if request.form.get("consent_acknowledged") != "1":
            flash("Please acknowledge the voluntary consent notice before saving slot preferences.", "warning")
            return redirect(url_for("teacher.slot_feedback"))

        academic_year = (request.form.get("academic_year") or "2025-26").strip()[:20] or "2025-26"
        term = (request.form.get("term") or "Current").strip()[:30] or "Current"
        tref = pseudonymise_teacher(t.id)
        saved = 0

        for slot in slots:
            choice = (request.form.get(f"pref_{slot.id}") or "").strip()
            rating_raw = (request.form.get(f"rating_{slot.id}") or "").strip()
            if choice not in ("0", "1"):
                continue
            label = int(choice)
            rating = None
            if rating_raw:
                try:
                    rv = int(rating_raw)
                    if 1 <= rv <= 5:
                        rating = rv
                except ValueError:
                    rating = None
            start_min = slot.start_time.hour * 60 + slot.start_time.minute if slot.start_time else None

            rec = existing_by_slot.get(slot.id)
            if rec is None:
                rec = TeacherSlotFeedback(
                    teacher_id=t.id,
                    teacher_ref=tref,
                    timeslot_id=slot.id,
                    academic_year=academic_year,
                    term=term,
                    day_of_week=slot.day,
                    period_index=slot.slot_index,
                    start_minute=start_min,
                    preference_label=label,
                    preference_rating=rating,
                    feedback_source="teacher_portal",
                    consent_acknowledged=True,
                )
                db.session.add(rec)
            else:
                rec.teacher_ref = tref
                rec.academic_year = academic_year
                rec.term = term
                rec.day_of_week = slot.day
                rec.period_index = slot.slot_index
                rec.start_minute = start_min
                rec.preference_label = label
                rec.preference_rating = rating
                rec.consent_acknowledged = True
            saved += 1

        db.session.commit()
        if saved:
            flash(f"Saved {saved} explicit slot preference rating(s). Thank you!", "success")
        else:
            flash("Select Preferred or Not Preferred on at least one time slot to submit feedback.", "info")
        return redirect(url_for("teacher.slot_feedback"))

    return render_template(
        "teacher/slot_feedback.html",
        teacher=t,
        slots=slots,
        existing=existing_by_slot,
        teacher_ref=pseudonymise_teacher(t.id),
    )
