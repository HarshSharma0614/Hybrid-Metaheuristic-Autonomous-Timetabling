"""
workflows.py - the actions behind leave, cancellation, postponement and substitution.

Routes call these functions; they validate, write the database rows and create the
notifications, and they raise WorkflowError(message) for anything the user can fix.
None of them ever edits or deletes a recurring TimetableEntry: every change is a
date-specific row (see models/university.py).

The functions add rows to the session and COMMIT at the end, so a half-finished
action is never saved.
"""
import datetime as dt

from extensions import db
from models import (ClassChangeRequest, LeaveRequest, SubstituteAssignment, Teacher, User)
from models.models import utc_now
from notifications import (admin_user_ids, notify, section_student_ids, teacher_user_id)
from schedule_service import Schedule, day_name, hhmm


class WorkflowError(Exception):
    """A problem the person can fix - the message is shown to them."""


def _fmt(date):
    return f"{date:%a %d %b %Y}"


def _class_text(s):
    return f"{s.course_code} {s.course_name} ({s.section_label}, {s.time_label}, {s.room_number})"


# ======================================================================== leave
def apply_for_leave(teacher, leave_type, start_date, end_date, reason, document=None):
    if end_date < start_date:
        raise WorkflowError("The last day of leave cannot be before the first day.")
    if (end_date - start_date).days > 180:
        raise WorkflowError("A single leave application can cover at most 180 days.")
    clash = LeaveRequest.query.filter(
        LeaveRequest.teacher_id == teacher.id, LeaveRequest.status.in_(["pending", "approved"]),
        LeaveRequest.start_date <= end_date, LeaveRequest.end_date >= start_date).first()
    if clash:
        raise WorkflowError(f"These dates overlap your {clash.status} leave "
                            f"({_fmt(clash.start_date)} to {_fmt(clash.end_date)}).")
    leave = LeaveRequest(teacher_id=teacher.id, leave_type=leave_type, start_date=start_date,
                         end_date=end_date, reason=reason)
    if document:
        leave.document_filename, leave.document_original_name = document
    db.session.add(leave)
    db.session.flush()
    notify(admin_user_ids(), f"Leave request from {teacher.name}",
           f"{leave_type}, {_fmt(start_date)} to {_fmt(end_date)} ({leave.days} day{'s' if leave.days != 1 else ''}).",
           "leave", "/admin/leaves")
    db.session.commit()
    return leave


def withdraw_leave(leave):
    if leave.status != "pending":
        raise WorkflowError("Only a pending application can be withdrawn.")
    leave.status = "cancelled"
    leave.decided_at = utc_now()
    db.session.commit()


def decide_leave(leave, approve, admin, note=None):
    if leave.status != "pending":
        raise WorkflowError(f"This application was already {leave.status}.")
    leave.status = "approved" if approve else "rejected"
    leave.admin_note = (note or "").strip()[:500] or None
    leave.decided_at, leave.decided_by_id = utc_now(), admin.id
    db.session.flush()
    affected = []
    if approve:
        affected = [s for s in Schedule().leave_impact(leave) if s.active or s.status == "scheduled"]
    teacher = leave.teacher
    if approve:
        msg = (f"Your {leave.leave_type} from {_fmt(leave.start_date)} to {_fmt(leave.end_date)} was approved."
               + (f" {len(affected)} of your classes fall in this period; the administrator will arrange "
                  f"cover or changes." if affected else " None of your classes fall in this period."))
        notify([teacher_user_id(teacher)], "Leave approved", msg, "leave", "/teacher/leave")
        if affected:
            notify(admin_user_ids(), f"{len(affected)} classes affected by {teacher.name}'s leave",
                   f"Assign substitutes or cancel the classes ({_fmt(leave.start_date)} to {_fmt(leave.end_date)}).",
                   "leave", f"/admin/leaves/{leave.id}")
    else:
        notify([teacher_user_id(teacher)], "Leave rejected",
               f"Your {leave.leave_type} from {_fmt(leave.start_date)} to {_fmt(leave.end_date)} was rejected."
               + (f" Note: {leave.admin_note}" if leave.admin_note else ""), "leave", "/teacher/leave")
    db.session.commit()
    return affected


# ======================================================================== change requests
def _find_session(schedule, entry_id, date):
    session = schedule.session_for(entry_id, date)
    if session is None:
        raise WorkflowError("That class does not run on the chosen date.")
    return session


def submit_change_request(teacher, kind, entry_id, class_date, reason, *, new_date=None, new_start=None,
                          new_end=None, new_room_id=None, preferred_substitute_id=None):
    if kind not in ("cancel", "postpone", "substitute"):
        raise WorkflowError("Choose what you want to do with the class.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise WorkflowError("Please give a reason (at least a few words).")
    if class_date < dt.date.today():
        raise WorkflowError("You cannot change a class whose date has already passed.")
    schedule = Schedule()
    session = _find_session(schedule, entry_id, class_date)
    if session.teacher_id != teacher.id:
        raise WorkflowError("You can only change classes that you teach.")
    if not session.active:
        raise WorkflowError(f"This class is already {session.status}.")
    if session.pending_kind:
        raise WorkflowError(f"A {session.pending_kind} request for this class is already waiting for approval.")
    req = ClassChangeRequest(kind=kind, teacher_id=teacher.id, course_id=session.course_id,
                             section_id=session.section_id, timeslot_id=session.timeslot_id,
                             class_date=class_date, reason=reason[:500])
    if kind == "postpone":
        if not (new_date and new_start and new_end and new_room_id):
            raise WorkflowError("Choose a new date, start time, end time and classroom.")
        problems = schedule.postponement_problems(session, new_date, new_start, new_end, new_room_id)
        if problems:
            raise WorkflowError(" ".join(problems))
        req.new_date, req.new_start, req.new_end, req.new_classroom_id = new_date, new_start, new_end, new_room_id
    if kind == "substitute" and preferred_substitute_id:
        other = db.session.get(Teacher, preferred_substitute_id)
        if other is None or other.id == teacher.id:
            raise WorkflowError("Choose a valid teacher to suggest, or leave it empty.")
        req.preferred_substitute_id = other.id
    db.session.add(req)
    db.session.flush()
    label = {"cancel": "cancel", "postpone": "postpone", "substitute": "get a substitute for"}[kind]
    notify(admin_user_ids(), f"{teacher.name} wants to {label} a class",
           f"{_class_text(session)} on {_fmt(class_date)}. Reason: {req.reason}", "cancellation" if kind == "cancel"
           else "postponement" if kind == "postpone" else "substitute", "/admin/class-changes")
    db.session.commit()
    return req


def withdraw_change_request(req):
    if req.status != "pending":
        raise WorkflowError("Only a pending request can be withdrawn.")
    req.status = "withdrawn"
    req.decided_at = utc_now()
    db.session.commit()


def _notify_class_audience(session, title, message, category, extra_user_ids=()):
    ids = list(section_student_ids(session.section_id)) + list(extra_user_ids)
    notify(ids, title, message, category, "/student/week")


def decide_change_request(req, approve, admin, note=None):
    """Approve or reject a cancel / postpone request. (A 'substitute' request is approved by
    assigning a substitute - see assign_substitute - and can only be rejected here.)"""
    if req.status != "pending":
        raise WorkflowError(f"This request was already {req.status}.")
    note = (note or "").strip()[:500] or None
    teacher_uid = teacher_user_id(req.teacher)
    schedule = Schedule()
    session = None
    for s in schedule.sessions(req.class_date, req.class_date):
        if s.key == req.class_key and s.moved_from is None:
            session = s
            break
    if not approve:
        req.status, req.admin_note = "rejected", note
        req.decided_at, req.decided_by_id = utc_now(), admin.id
        notify([teacher_uid], f"Request rejected: {req.kind}",
               f"Your request to {req.kind} {req.course.code} on {_fmt(req.class_date)} was rejected."
               + (f" Note: {note}" if note else ""), "cancellation" if req.kind == "cancel" else "postponement",
               "/teacher/changes")
        db.session.commit()
        return
    if req.kind == "substitute":
        raise WorkflowError("Assign a substitute teacher to approve a substitute request.")
    if session is None or not session.active:
        raise WorkflowError("This class is no longer scheduled on that date, so the request cannot be approved.")
    if req.kind == "postpone":
        problems = schedule.postponement_problems(session, req.new_date, req.new_start, req.new_end,
                                                  req.new_classroom_id)
        if problems:
            raise WorkflowError("Cannot approve - the new slot is no longer free: " + " ".join(problems))
    sub = SubstituteAssignment.query.filter_by(
        course_id=req.course_id, section_id=req.section_id, timeslot_id=req.timeslot_id,
        class_date=req.class_date).first()
    sub_uid = None
    if sub:                                                   # the class no longer needs cover
        sub_uid = teacher_user_id(sub.substitute_teacher)
        db.session.delete(sub)
    req.status, req.admin_note = "approved", note
    req.decided_at, req.decided_by_id = utc_now(), admin.id
    db.session.flush()
    if req.kind == "cancel":
        text = f"{_class_text(session)} on {_fmt(req.class_date)} is cancelled."
        _notify_class_audience(session, "Class cancelled", text + f" Reason: {req.reason}", "cancellation",
                               [teacher_uid, sub_uid])
        notify(admin_user_ids(), "Class cancelled", text, "cancellation", "/admin/class-changes")
    else:
        room = req.new_classroom
        text = (f"{session.course_code} ({session.section_label}) on {_fmt(req.class_date)} moves to "
                f"{_fmt(req.new_date)}, {hhmm(req.new_start)}-{hhmm(req.new_end)}, room {room.room_number}"
                f" ({room.building}).")
        _notify_class_audience(session, "Class postponed", text + f" Reason: {req.reason}", "postponement",
                               [teacher_uid, sub_uid])
        notify(admin_user_ids(), "Class postponed", text, "postponement", "/admin/class-changes")
    db.session.commit()


def admin_cancel_class(admin, entry_id, class_date, reason):
    """Admin cancels one dated class directly (for example one hit by a teacher's leave)."""
    reason = (reason or "").strip() or "Cancelled by the administration."
    schedule = Schedule()
    session = _find_session(schedule, entry_id, class_date)
    if not session.active:
        raise WorkflowError(f"This class is already {session.status}.")
    if class_date < dt.date.today():
        raise WorkflowError("That date has already passed.")
    req = ClassChangeRequest(kind="cancel", status="approved", teacher_id=session.original_teacher_id,
                             course_id=session.course_id, section_id=session.section_id,
                             timeslot_id=session.timeslot_id, class_date=class_date, reason=reason[:500],
                             admin_note="Cancelled directly by an administrator.",
                             decided_at=utc_now(), decided_by_id=admin.id)
    sub = SubstituteAssignment.query.filter_by(
        course_id=session.course_id, section_id=session.section_id, timeslot_id=session.timeslot_id,
        class_date=class_date).first()
    sub_uid = teacher_user_id(sub.substitute_teacher) if sub else None
    if sub:
        db.session.delete(sub)
    db.session.add(req)
    db.session.flush()
    text = f"{_class_text(session)} on {_fmt(class_date)} is cancelled."
    teacher_uid = teacher_user_id(db.session.get(Teacher, session.original_teacher_id))
    _notify_class_audience(session, "Class cancelled", text + f" Reason: {reason}", "cancellation",
                           [teacher_uid, sub_uid])
    db.session.commit()
    return req


# ======================================================================== substitutes
def assign_substitute(admin, entry_id, class_date, substitute_teacher_id, reason=None, *,
                      leave_id=None, request_id=None):
    schedule = Schedule()
    session = _find_session(schedule, entry_id, class_date)
    problems = schedule.substitute_problems(session, substitute_teacher_id)
    if problems:
        raise WorkflowError(" ".join(problems))
    substitute = db.session.get(Teacher, substitute_teacher_id)
    original = db.session.get(Teacher, session.original_teacher_id)
    existing = SubstituteAssignment.query.filter_by(
        course_id=session.course_id, section_id=session.section_id, timeslot_id=session.timeslot_id,
        class_date=class_date).first()
    previous_uid = None
    if existing:
        previous_uid = teacher_user_id(existing.substitute_teacher)
        assignment = existing
    else:
        assignment = SubstituteAssignment(course_id=session.course_id, section_id=session.section_id,
                                          timeslot_id=session.timeslot_id, class_date=class_date)
        db.session.add(assignment)
    assignment.original_teacher_id = session.original_teacher_id
    assignment.substitute_teacher_id = substitute.id
    assignment.reason = (reason or "").strip()[:300] or None
    assignment.leave_request_id = leave_id
    assignment.change_request_id = request_id
    assignment.assigned_by_id = admin.id
    if request_id:
        req = db.session.get(ClassChangeRequest, request_id)
        if req is not None and req.status == "pending":
            req.status, req.decided_at, req.decided_by_id = "approved", utc_now(), admin.id
            req.admin_note = f"Substitute assigned: {substitute.name}"
    db.session.flush()
    text = (f"{_class_text(session)} on {_fmt(class_date)} will be taught by {substitute.name} "
            f"instead of {original.name}.")
    _notify_class_audience(session, "Substitute teacher assigned", text, "substitute")
    notify([teacher_user_id(substitute)], "You are covering a class", text, "substitute", "/teacher/timetable")
    notify([teacher_user_id(original)], "Substitute assigned for your class", text, "substitute", "/teacher/timetable")
    if previous_uid and previous_uid != teacher_user_id(substitute):
        notify([previous_uid], "Cover assignment removed",
               f"You no longer cover {session.course_code} on {_fmt(class_date)}.", "substitute", "/teacher/timetable")
    db.session.commit()
    return assignment


def remove_substitute(admin, assignment):
    original = assignment.original_teacher
    sub_uid = teacher_user_id(assignment.substitute_teacher)
    text = (f"{assignment.course.code} ({assignment.section.label}) on {_fmt(assignment.class_date)}: "
            f"the substitute assignment was removed; {original.name} is due to teach it again.")
    notify(section_student_ids(assignment.section_id), "Teacher change reverted", text, "substitute", "/student/week")
    notify([sub_uid, teacher_user_id(original)], "Substitute assignment removed", text, "substitute")
    db.session.delete(assignment)
    db.session.commit()
