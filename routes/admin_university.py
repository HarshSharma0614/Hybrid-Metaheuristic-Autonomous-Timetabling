"""
routes/admin_university.py - administrator pages added by the University Management upgrade:

    /admin/faculty                    teacher cards (search, filter) and each teacher's profile page
    /admin/programs                   degree programmes (add / edit / delete) + subjects by semester
    /admin/leaves                     approve / reject leave, see the classes a leave affects
    /admin/class-changes              approve / reject cancel and postpone requests
    /admin/substitutes                classes that need cover, smart substitute suggestions, assign
    /admin/buildings, /admin/campus-manager   campus map data

These routes attach to admin_bp, so the blueprint's before_request already guarantees that only
signed-in administrators can reach them.
"""
import datetime as dt
import re

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from audit import record
from extensions import db
from models import (BUILDING_KINDS, Building, CampusPath, ClassChangeRequest, Classroom, Course, Department,
                    LeaveRequest, Program, SubstituteAssignment, Teacher, TeacherExpertise, User)
from routes.admin import admin_bp
from routes.admin_data import department_options
from routes.crud import Resource, field, option, register_resource
from routes.crud_helpers import (as_int, clean_choice, clean_fk, clean_int, clean_text, is_taken)
from routes.teacher import build_timetable_context, parse_date, programs_by_department
from schedule_service import Schedule, monday_of
from uploads import UploadError, delete_stored, save_profile_photo
from utils import is_valid_email, normalize_email, password_problems
from workflows import (WorkflowError, admin_cancel_class, assign_substitute, decide_change_request,
                       decide_leave, remove_substitute)


# ======================================================================== faculty
@admin_bp.route("/faculty")
def faculty_list():
    q = request.args.get("q", "").strip().lower()
    dept = as_int(request.args.get("department"))
    schedule = Schedule()
    teachers = Teacher.query.order_by(Teacher.name).all()
    cards = []
    for t in teachers:
        if dept and t.department_id != dept:
            continue
        subjects = sorted({e.course.name for e in schedule.entries if e.teacher_id == t.id})
        text = " ".join([t.name, t.email or "", t.employee_id or "", t.designation or "", t.department.name,
                         " ".join(subjects)]).lower()
        if q and q not in text:
            continue
        hours = schedule.weekly_hours(t.id)
        cards.append({"teacher": t, "subjects": subjects, "hours": hours,
                      "percent": min(100, round(100 * hours / max(1, t.max_weekly_hours))),
                      "on_leave": schedule.teacher_on_leave(t.id, dt.date.today()) is not None})
    return render_template("admin/faculty_list.html", cards=cards, q=request.args.get("q", ""), dept=dept,
                           departments=Department.query.order_by(Department.name).all())


@admin_bp.route("/faculty/<int:teacher_id>", methods=["GET", "POST"])
def faculty_detail(teacher_id):
    t = db.session.get(Teacher, teacher_id)
    if t is None:
        abort(404)
    errors = {}
    if request.method == "POST":
        action = request.form.get("action")
        if action == "upload":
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
                    flash(f"Photo updated for {t.name}.", "success")
                    return redirect(url_for("admin.faculty_detail", teacher_id=t.id))
        elif action == "default_avatar":
            t.use_default_avatar = True
            db.session.commit()
            flash(f"{t.name} now uses the default avatar.", "success")
            return redirect(url_for("admin.faculty_detail", teacher_id=t.id))
        elif action == "use_photo" and t.photo_filename:
            t.use_default_avatar = False
            db.session.commit()
            return redirect(url_for("admin.faculty_detail", teacher_id=t.id))
        elif action == "create_account":
            return _create_teacher_account(t)
    ctx = build_timetable_context(t, request.args)
    schedule = Schedule()
    subjects = sorted({e.course for e in schedule.entries if e.teacher_id == t.id}, key=lambda c: c.code)
    leaves = LeaveRequest.query.filter_by(teacher_id=t.id).order_by(LeaveRequest.created_at.desc()).limit(8).all()
    return render_template("admin/faculty_detail.html", teacher=t, errors=errors, subjects=subjects,
                           expertise=[x.course for x in t.expertise], leaves=leaves,
                           nav_endpoint="admin.faculty_detail", nav_kwargs={"teacher_id": t.id},
                           admin_view=True, **{k: v for k, v in ctx.items() if k != "teacher"}), (400 if errors else 200)


def _create_teacher_account(t):
    """Create a login for a teacher that has none (or reset the password of the linked one)."""
    password = request.form.get("password", "")
    email = normalize_email(t.email or request.form.get("email", ""))
    problems = password_problems(password)
    if not is_valid_email(email):
        flash("The teacher needs a valid email address first (edit the teacher).", "danger")
    elif problems:
        flash(" ".join(problems), "danger")
    elif t.user is not None:
        t.user.set_password(password)
        t.user.session_version += 1
        db.session.commit()
        flash("Password reset. The teacher is signed out everywhere.", "success")
    elif User.query.filter_by(email=email).first():
        flash("Another account already uses that email.", "danger")
    else:
        user = User(name=t.name, email=email, role="teacher", department_id=t.department_id)
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        t.user_id = user.id
        db.session.commit()
        flash(f"Login created for {t.name} ({email}).", "success")
    return redirect(url_for("admin.faculty_detail", teacher_id=t.id))


# ======================================================================== teacher form (extended)
def _extend_teacher_resource():
    """Add the faculty-profile fields to the existing Teachers form (keeps all its slot logic)."""
    from routes.admin_data import RESOURCES
    res = RESOURCES["teachers"]
    base_form, base_initial, base_validate, base_apply, base_row = (
        res.form_fields, res.initial, res.validate, res.apply, res.row)

    def form_fields(obj):
        fields = base_form(obj)
        extra = [
            field("employee_id", "Employee ID", required=False, hint="Unique, for example EMP1001."),
            field("designation", "Designation", required=False, hint="For example: Associate Professor"),
            field("gender", "Avatar style", "select", required=False,
                  options=[option("F", "Feminine anime avatar"), option("M", "Masculine anime avatar")],
                  blank="Feminine", hint="Only picks the default avatar's style."),
            field("phone", "Phone", required=False),
            field("max_weekly_hours", "Maximum weekly teaching hours", "number", min=1, max=40, required=False,
                  hint="Substitute suggestions never push a teacher past this limit."),
            field("expertise", "Subjects this teacher can teach", "checklist", required=False,
                  options=[option(c.id, f"{c.code} - {c.name}") for c in Course.query.order_by(Course.code)],
                  hint="Used to rank substitute teachers. Tick every subject they are qualified to cover."),
        ]
        return fields[:3] + extra + fields[3:]

    def initial(t):
        data = base_initial(t)
        if t is None:
            data.update(max_weekly_hours=18, expertise=[])
        else:
            data.update(employee_id=t.employee_id or "", designation=t.designation or "", gender=t.gender or "",
                        phone=t.phone or "", max_weekly_hours=t.max_weekly_hours,
                        expertise=[str(x.course_id) for x in t.expertise])
        return data

    def validate(form, obj):
        values, errors = base_validate(form, obj)
        emp = (form.get("employee_id") or "").strip().upper()
        if emp:
            if not re.fullmatch(r"[A-Z0-9-]{2,20}", emp):
                errors["employee_id"] = "Use letters, digits or hyphens only."
            elif is_taken(Teacher, Teacher.employee_id, emp, obj):
                errors["employee_id"] = "Another teacher already has this employee ID."
        gender = (form.get("gender") or "").strip()
        if gender not in ("", "F", "M"):
            errors["gender"] = "Choose a valid option."
        hours = clean_int(form, "max_weekly_hours", "Maximum weekly hours", errors, minimum=1, maximum=40, required=False)
        if hours is None and "max_weekly_hours" not in errors:
            hours = obj.max_weekly_hours if obj is not None else 18
        phone = (form.get("phone") or "").strip()
        if len(phone) > 30 or any(c not in "+0123456789 -()" for c in phone):
            errors["phone"] = "Enter a valid phone number."
        chosen = {as_int(v) for v in form.getlist("expertise")} - {None}
        valid = {c.id for c in Course.query.all()}
        if not chosen <= valid:
            errors["expertise"] = "A subject in the form no longer exists. Reload the page."
        values.update(employee_id=emp or None, designation=(form.get("designation") or "").strip()[:60] or None,
                      gender=gender or None, phone=phone or None, max_weekly_hours=hours, expertise=sorted(chosen))
        return values, errors

    def apply(t, values):
        base_apply(t, values)
        t.employee_id, t.designation, t.gender = values["employee_id"], values["designation"], values["gender"]
        t.phone, t.max_weekly_hours = values["phone"], values["max_weekly_hours"]
        if t.id is None:
            db.session.add(t)
            db.session.flush()
        wanted = set(values["expertise"])
        for x in list(t.expertise):
            if x.course_id not in wanted:
                db.session.delete(x)
        have = {x.course_id for x in t.expertise}
        for cid in wanted - have:
            db.session.add(TeacherExpertise(teacher_id=t.id, course_id=cid))
        if t.user is not None:                       # keep the login's name/email in step
            t.user.name = t.name
            if t.email:
                t.user.email = t.email.lower()

    def row(t):
        cells = base_row(t)
        cells.insert(1, t.employee_id or "-")
        cells.insert(3, t.designation or "-")
        return cells

    res.form_fields, res.initial, res.validate, res.apply, res.row = form_fields, initial, validate, apply, row
    res.headers = ["Name", "Employee ID", "Email", "Designation", "Department", "Availability", "Preferred slots", "Courses"]
    res.intro = ("Faculty profiles, availability and subject expertise. See Faculty for photos, timetables and logins. "
                 "The solver never schedules a teacher outside their available slots.")
    base_blockers = res.delete_blockers

    def delete_blockers(t):
        problems = base_blockers(t)
        pending = LeaveRequest.query.filter_by(teacher_id=t.id).count() + \
            SubstituteAssignment.query.filter((SubstituteAssignment.substitute_teacher_id == t.id) |
                                              (SubstituteAssignment.original_teacher_id == t.id)).count()
        if pending:
            problems.append("They have leave or substitute history - keep the record, or clear that history first.")
        return problems

    res.delete_blockers = delete_blockers


_extend_teacher_resource()


# ======================================================================== programs
class ProgramResource(Resource):
    key, singular, plural, icon = "programs", "program", "programs", "graduation-cap"
    model = Program
    headers = ["Code", "Programme", "Degree", "Department", "Semesters", "Subjects"]
    intro = ("Degree programmes and their subjects. Subjects (courses) are added under Courses and grouped here "
             "by semester - open a programme to see them.")

    def query(self, filters):
        return Program.query.order_by(Program.name)

    def row(self, p):
        count = Course.query.filter_by(department_id=p.department_id).count()
        return [p.code, p.name, p.degree, p.department.code, p.duration_semesters, count]

    def label_of(self, p):
        return f"program {p.code}"

    def form_fields(self, obj):
        return [field("name", "Programme name"), field("code", "Programme code", hint="For example: BTECH-CSE"),
                field("degree", "Degree", hint="B.Tech, B.Pharm, BA LL.B ..."),
                field("department_id", "Department", "select", options=department_options()),
                field("duration_semesters", "Number of semesters", "number", min=1, max=12),
                field("description", "Description", required=False)]

    def initial(self, p):
        if p is None:
            return {"duration_semesters": 8}
        return {"name": p.name, "code": p.code, "degree": p.degree, "department_id": p.department_id,
                "duration_semesters": p.duration_semesters, "description": p.description or ""}

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Programme name", errors, max_len=120)
        code = clean_text(form, "code", "Programme code", errors, max_len=20)
        degree = clean_text(form, "degree", "Degree", errors, max_len=30)
        dept = clean_fk(form, "department_id", "Department", errors, Department)
        sems = clean_int(form, "duration_semesters", "Number of semesters", errors, minimum=1, maximum=12)
        desc = clean_text(form, "description", "Description", errors, required=False, max_len=300)
        if code:
            code = code.upper()
            if not re.fullmatch(r"[A-Z0-9-]{2,20}", code):
                errors["code"] = "Use letters, digits or hyphens only."
            elif is_taken(Program, Program.code, code, obj):
                errors["code"] = "Another programme already uses this code."
        if name and is_taken(Program, Program.name, name, obj):
            errors["name"] = "Another programme already has this name."
        return {"name": name, "code": code, "degree": degree, "department_id": dept,
                "duration_semesters": sems, "description": desc}, errors

    def apply(self, p, values):
        for k, v in values.items():
            setattr(p, k, v)


register_resource(admin_bp, ProgramResource())


@admin_bp.route("/programs/<int:program_id>")
def programs_detail(program_id):
    program = db.session.get(Program, program_id)
    if program is None:
        abort(404)
    courses = (Course.query.filter_by(department_id=program.department_id)
               .order_by(Course.semester, Course.code).all())
    by_semester = {}
    for c in courses:
        by_semester.setdefault(c.semester, []).append(c)
    sections = sorted(program.department.sections, key=lambda s: (s.semester, s.name))
    teachers = Teacher.query.filter_by(department_id=program.department_id).order_by(Teacher.name).all()
    return render_template("admin/program_detail.html", program=program, by_semester=dict(sorted(by_semester.items())),
                           sections=sections, teachers=teachers)


# ======================================================================== leave approval
@admin_bp.route("/leaves")
def leaves_list():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip().lower()
    query = LeaveRequest.query.order_by(LeaveRequest.created_at.desc())
    if status in ("pending", "approved", "rejected", "cancelled"):
        query = query.filter_by(status=status)
    leaves = [l for l in query.all() if not q or q in (l.teacher.name + l.leave_type + l.reason).lower()]
    counts = {s: LeaveRequest.query.filter_by(status=s).count() for s in ("pending", "approved", "rejected")}
    schedule = Schedule()
    affected = {l.id: len(schedule.leave_impact(l)) for l in leaves if l.status in ("pending", "approved")}
    needs_cover = {l.id: sum(1 for s in schedule.leave_impact(l) if s.needs_cover) for l in leaves if l.status == "approved"}
    return render_template("admin/leaves_list.html", leaves=leaves, status=status, q=request.args.get("q", ""),
                           counts=counts, affected=affected, needs_cover=needs_cover)


@admin_bp.route("/leaves/<int:leave_id>")
def leaves_detail(leave_id):
    leave = db.session.get(LeaveRequest, leave_id)
    if leave is None:
        abort(404)
    schedule = Schedule()
    impact = schedule.leave_impact(leave)
    return render_template("admin/leave_detail.html", leave=leave, impact=impact, today=dt.date.today())


@admin_bp.route("/leaves/<int:leave_id>/decide", methods=["POST"])
def leaves_decide(leave_id):
    leave = db.session.get(LeaveRequest, leave_id)
    if leave is None:
        abort(404)
    approve = request.form.get("decision") == "approve"
    if request.form.get("decision") not in ("approve", "reject"):
        abort(400)
    try:
        affected = decide_leave(leave, approve, current_user, request.form.get("note"))
    except WorkflowError as problem:
        flash(str(problem), "warning")
        return redirect(url_for("admin.leaves_list"))
    if approve:
        flash(f"Leave approved. {len(affected)} class(es) are affected - assign substitutes below."
              if affected else "Leave approved. No classes are affected.", "success")
        return redirect(url_for("admin.leaves_detail", leave_id=leave.id))
    flash("Leave rejected.", "success")
    return redirect(url_for("admin.leaves_list"))


# ======================================================================== cancel / postpone requests
@admin_bp.route("/class-changes")
def changes_list():
    status = request.args.get("status", "pending")
    kind = request.args.get("kind", "")
    query = ClassChangeRequest.query.order_by(ClassChangeRequest.created_at.desc())
    if status in ("pending", "approved", "rejected", "withdrawn"):
        query = query.filter_by(status=status)
    if kind in ("cancel", "postpone", "substitute"):
        query = query.filter_by(kind=kind)
    counts = {s: ClassChangeRequest.query.filter_by(status=s).count() for s in ("pending", "approved", "rejected")}
    return render_template("admin/changes_list.html", requests=query.limit(200).all(), status=status, kind=kind,
                           counts=counts)


@admin_bp.route("/class-changes/<int:request_id>/decide", methods=["POST"])
def changes_decide(request_id):
    req = db.session.get(ClassChangeRequest, request_id)
    if req is None:
        abort(404)
    decision = request.form.get("decision")
    if decision not in ("approve", "reject"):
        abort(400)
    if decision == "approve" and req.kind == "substitute":
        entry_id = _entry_id_for(req)
        return redirect(url_for("admin.substitutes_find", entry_id=entry_id, date=req.class_date.isoformat(),
                                request_id=req.id))
    try:
        decide_change_request(req, decision == "approve", current_user, request.form.get("note"))
        flash("Request approved - students and teachers were notified." if decision == "approve"
              else "Request rejected.", "success")
    except WorkflowError as problem:
        flash(str(problem), "danger")
    return redirect(url_for("admin.changes_list"))


def _entry_id_for(req):
    schedule = Schedule()
    entry = schedule.by_key.get(req.class_key)
    if entry is None:
        abort(404)
    return entry.id


# ======================================================================== substitutes
@admin_bp.route("/substitutes")
def substitutes_list():
    """Classes that need cover (teacher on approved leave, nobody assigned) and existing assignments."""
    today = dt.date.today()
    horizon = today + dt.timedelta(days=int(request.args.get("days", 30) or 30))
    schedule = Schedule()
    needing = schedule.classes_needing_cover(today, min(horizon, today + dt.timedelta(days=120)))
    pending_requests = ClassChangeRequest.query.filter_by(kind="substitute", status="pending") \
        .order_by(ClassChangeRequest.class_date).all()
    assignments = (SubstituteAssignment.query.filter(SubstituteAssignment.class_date >= today)
                   .order_by(SubstituteAssignment.class_date).all())
    return render_template("admin/substitutes_list.html", needing=needing, pending_requests=pending_requests,
                           assignments=assignments, today=today, entry_ids={k: e.id for k, e in schedule.by_key.items()})


@admin_bp.route("/substitutes/find")
def substitutes_find():
    entry_id = as_int(request.args.get("entry_id"))
    date = parse_date(request.args.get("date"))
    if not entry_id or not date:
        abort(400)
    schedule = Schedule()
    session = schedule.session_for(entry_id, date)
    if session is None:
        abort(404)
    request_id = as_int(request.args.get("request_id"))
    req = db.session.get(ClassChangeRequest, request_id) if request_id else None
    preferred = req.preferred_substitute_id if req else None
    suitable, unsuitable = schedule.substitute_candidates(session, preferred)
    existing = SubstituteAssignment.query.filter_by(
        course_id=session.course_id, section_id=session.section_id, timeslot_id=session.timeslot_id,
        class_date=date).first()
    leave = schedule.teacher_on_leave(session.original_teacher_id, date)
    return render_template("admin/substitutes_find.html", session=session, entry_id=entry_id, suitable=suitable,
                           unsuitable=unsuitable, existing=existing, change_request=req, leave=leave,
                           today=dt.date.today())


@admin_bp.route("/substitutes/assign", methods=["POST"])
def substitutes_assign():
    entry_id, date = as_int(request.form.get("entry_id")), parse_date(request.form.get("date"))
    teacher_id = as_int(request.form.get("teacher_id"))
    if not (entry_id and date and teacher_id):
        abort(400)
    leave_id = as_int(request.form.get("leave_id"))
    request_id = as_int(request.form.get("request_id"))
    try:
        assign_substitute(current_user, entry_id, date, teacher_id, request.form.get("reason"),
                          leave_id=leave_id, request_id=request_id)
    except WorkflowError as problem:
        flash(str(problem), "danger")
        return redirect(url_for("admin.substitutes_find", entry_id=entry_id, date=date.isoformat(),
                                request_id=request_id or ""))
    flash("Substitute assigned. Students, the original teacher and the substitute were notified.", "success")
    return redirect(url_for("admin.substitutes_list"))


@admin_bp.route("/substitutes/<int:assignment_id>/remove", methods=["POST"])
def substitutes_remove(assignment_id):
    a = db.session.get(SubstituteAssignment, assignment_id)
    if a is None:
        abort(404)
    remove_substitute(current_user, a)
    flash("Substitute assignment removed.", "success")
    return redirect(url_for("admin.substitutes_list"))


@admin_bp.route("/classes/cancel", methods=["POST"])
def classes_cancel():
    """Admin cancels one dated class directly (for example one hit by a leave)."""
    entry_id, date = as_int(request.form.get("entry_id")), parse_date(request.form.get("date"))
    if not (entry_id and date):
        abort(400)
    try:
        admin_cancel_class(current_user, entry_id, date, request.form.get("reason"))
        flash("Class cancelled. Students and teachers were notified.", "success")
    except WorkflowError as problem:
        flash(str(problem), "danger")
    return redirect(request.form.get("next") if (request.form.get("next") or "").startswith("/admin/")
                    else url_for("admin.substitutes_list"))


# ======================================================================== campus manager
class BuildingResource(Resource):
    key, singular, plural, icon = "buildings", "building", "buildings", "building"
    model = Building
    headers = ["Building", "Code", "Type", "Floors", "Rooms", "Department", "GPS"]
    intro = ("Buildings shown on the Campus Map. Position and size are on a schematic plan (not GPS). "
             "Only fill in latitude/longitude if you know the real coordinates.")
    header_actions = [("Rooms & floors", "admin.campus_manager")]

    def query(self, filters):
        return Building.query.order_by(Building.name)

    def row(self, b):
        gps = "Yes" if b.latitude is not None and b.longitude is not None else "-"
        return [b.name, b.code, b.kind.capitalize(), b.floors, len(b.rooms),
                b.department.code if b.department else "-", gps]

    def label_of(self, b):
        return f"building {b.name}"

    def form_fields(self, obj):
        return [
            field("name", "Building name"), field("code", "Short code", hint="For example: CSB"),
            field("kind", "Type", "select", options=[option(k, k.capitalize()) for k in BUILDING_KINDS]),
            field("floors", "Number of floors", "number", min=1, max=12,
                  hint="Floor 0 is the ground floor, so 3 floors means floors 0, 1 and 2."),
            field("department_id", "Home department", "select", options=department_options(), required=False,
                  blank="None (shared building)", hint="The timetable solver prefers a department's own building."),
            field("color", "Colour on the map", hint="A hex colour such as #38bdf8"),
            field("plan_x", "Plan position X", "number", min=-200, max=200, hint="Schematic units, west (-) to east (+)."),
            field("plan_z", "Plan position Z", "number", min=-200, max=200, hint="Schematic units, north (-) to south (+)."),
            field("plan_w", "Plan width", "number", min=3, max=60), field("plan_d", "Plan depth", "number", min=3, max=60),
            field("latitude", "Latitude (optional)", "number", required=False, hint="Real GPS latitude, if known."),
            field("longitude", "Longitude (optional)", "number", required=False, hint="Real GPS longitude, if known."),
            field("description", "Description", required=False),
        ]

    def initial(self, b):
        if b is None:
            return {"kind": "academic", "floors": 2, "color": "#6d7cff", "plan_x": 0, "plan_z": 0, "plan_w": 18, "plan_d": 12}
        return {"name": b.name, "code": b.code, "kind": b.kind, "floors": b.floors,
                "department_id": b.department_id or "", "color": b.color, "plan_x": b.plan_x, "plan_z": b.plan_z,
                "plan_w": b.plan_w, "plan_d": b.plan_d,
                "latitude": "" if b.latitude is None else b.latitude,
                "longitude": "" if b.longitude is None else b.longitude, "description": b.description or ""}

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Building name", errors, max_len=80)
        code = clean_text(form, "code", "Code", errors, max_len=12)
        kind = clean_choice(form, "kind", "Type", errors, BUILDING_KINDS)
        floors = clean_int(form, "floors", "Floors", errors, minimum=1, maximum=12)
        dept = clean_fk(form, "department_id", "Department", errors, Department, required=False)
        color = (form.get("color") or "").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            errors["color"] = "Use a hex colour such as #38bdf8."

        def number(name_, label, lo, hi, required=True):
            raw = (form.get(name_) or "").strip()
            if raw == "":
                if required:
                    errors[name_] = f"{label} is required."
                return None
            try:
                v = float(raw)
            except ValueError:
                errors[name_] = f"{label} must be a number."
                return None
            if not lo <= v <= hi:
                errors[name_] = f"{label} must be between {lo:g} and {hi:g}."
                return None
            return v

        x, z = number("plan_x", "Position X", -200, 200), number("plan_z", "Position Z", -200, 200)
        w, d = number("plan_w", "Width", 3, 60), number("plan_d", "Depth", 3, 60)
        lat = number("latitude", "Latitude", -90, 90, required=False)
        lng = number("longitude", "Longitude", -180, 180, required=False)
        if (lat is None) != (lng is None):
            errors["latitude"] = "Enter both latitude and longitude, or leave both empty."
        desc = clean_text(form, "description", "Description", errors, required=False, max_len=300)
        if name and is_taken(Building, Building.name, name, obj):
            errors["name"] = "Another building already has this name."
        if code:
            code = code.upper()
            if not re.fullmatch(r"[A-Z0-9-]{2,12}", code):
                errors["code"] = "Use letters, digits or hyphens only."
            elif is_taken(Building, Building.code, code, obj):
                errors["code"] = "Another building already uses this code."
        if obj is not None and floors and not errors:
            top = max((r.floor for r in obj.rooms), default=0)
            if top >= floors:
                errors["floors"] = f"Room(s) are on floor {top}; move them first or allow at least {top + 1} floors."
        return {"name": name, "code": code, "kind": kind, "floors": floors, "department_id": dept, "color": color,
                "plan_x": x, "plan_z": z, "plan_w": w, "plan_d": d, "latitude": lat, "longitude": lng,
                "description": desc}, errors

    def apply(self, b, values):
        old_name = b.name
        for k, v in values.items():
            setattr(b, k, v)
        if old_name and old_name != b.name:                    # keep the text column in step
            for room in b.rooms:
                room.building = b.name

    def after_save(self, b):
        for room in b.rooms:
            room.building = b.name
        return []

    def delete_blockers(self, b):
        if b.rooms:
            return [f"It still has {len(b.rooms)} room(s). Move or delete them first."]
        return []

    def before_delete(self, b):
        CampusPath.query.filter((CampusPath.from_building_id == b.id) | (CampusPath.to_building_id == b.id)).delete()


register_resource(admin_bp, BuildingResource())


@admin_bp.route("/campus-manager", methods=["GET", "POST"])
def campus_manager():
    """Rooms of each building by floor + walkways. Changes here move rooms on the Campus Map."""
    if request.method == "POST":
        action = request.form.get("action")
        if action == "move_room":
            room = db.session.get(Classroom, as_int(request.form.get("room_id")) or 0)
            building = db.session.get(Building, as_int(request.form.get("building_id")) or 0)
            floor = as_int(request.form.get("floor"))
            if room is None or building is None or floor is None:
                flash("Choose a building and a floor.", "danger")
            elif not 0 <= floor < building.floors:
                flash(f"{building.name} has floors 0 to {building.floors - 1}.", "danger")
            else:
                before = f"{room.building} floor {room.floor}"
                room.building_id, room.floor, room.building = building.id, floor, building.name
                db.session.commit()
                record("update", "form", "classroom", f"room {room.room_number}", entity_id=room.id,
                       summary=f"Moved room {room.room_number} on the campus map", field="location",
                       old_value=before, new_value=f"{building.name} floor {floor}")
                db.session.commit()
                flash(f"Room {room.room_number} is now in {building.name}, floor {floor}.", "success")
        elif action == "add_path":
            a, b = as_int(request.form.get("from_id")), as_int(request.form.get("to_id"))
            if not a or not b or a == b or db.session.get(Building, a) is None or db.session.get(Building, b) is None:
                flash("Choose two different buildings.", "danger")
            elif CampusPath.query.filter(((CampusPath.from_building_id == a) & (CampusPath.to_building_id == b)) |
                                         ((CampusPath.from_building_id == b) & (CampusPath.to_building_id == a))).first():
                flash("Those buildings are already connected.", "warning")
            else:
                db.session.add(CampusPath(from_building_id=a, to_building_id=b))
                db.session.commit()
                flash("Walkway added.", "success")
        elif action == "delete_path":
            path = db.session.get(CampusPath, as_int(request.form.get("path_id")) or 0)
            if path is not None:
                db.session.delete(path)
                db.session.commit()
                flash("Walkway removed.", "success")
        return redirect(url_for("admin.campus_manager", b=request.form.get("b", "")))
    buildings = Building.query.order_by(Building.name).all()
    selected = db.session.get(Building, as_int(request.args.get("b")) or 0) or (buildings[0] if buildings else None)
    unplaced = Classroom.query.filter(Classroom.building_id.is_(None)).order_by(Classroom.room_number).all()
    floors = {}
    if selected:
        for f in range(selected.floors - 1, -1, -1):
            floors[f] = sorted((r for r in selected.rooms if r.floor == f), key=lambda r: r.room_number)
    paths = CampusPath.query.all()
    return render_template("admin/campus_manager.html", buildings=buildings, selected=selected, floors=floors,
                           unplaced=unplaced, paths=paths)
