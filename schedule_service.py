"""
schedule_service.py - turns the recurring weekly timetable + date-specific exceptions into
the REAL classes of real calendar dates.

The weekly timetable (TimetableEntry rows of the published solver run) is never modified.
For any date this module answers: which classes actually happen, who teaches them, where,
and which ones are cancelled / moved / covered by a substitute. Everything that talks about
"a class on a date" (teacher timetables, student schedule, campus map, substitute search,
conflict checks) goes through here so they all agree.
"""
import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import joinedload

from extensions import db
from models import (DAYS, ClassChangeRequest, Classroom, LeaveRequest, SubstituteAssignment,
                    Teacher, TeacherExpertise, TimeSlot, TimetableEntry)
from solver.runner import latest_published

ACTIVE_STATUSES = ("scheduled", "rescheduled", "substituted")


def day_name(date):
    """'Monday'..'Saturday', or None for a Sunday (no classes)."""
    return DAYS[date.weekday()] if date.weekday() < len(DAYS) else None


def monday_of(date):
    return date - dt.timedelta(days=date.weekday())


def hhmm(t):
    return f"{t:%H:%M}"


def hours_between(start, end):
    return round((dt.datetime.combine(dt.date.min, end) - dt.datetime.combine(dt.date.min, start)).seconds / 3600, 2)


def overlaps(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


@dataclass
class Session:
    """One real class on one real date."""
    date: dt.date
    entry_id: int
    course_id: int
    course_code: str
    course_name: str
    section_id: int
    section_label: str
    department_id: int
    semester: int
    timeslot_id: int
    start: dt.time
    end: dt.time
    room_id: int
    room_number: str
    building: str
    floor: int
    original_teacher_id: int
    original_teacher_name: str
    teacher_id: int                      # who actually teaches it (the substitute, if any)
    teacher_name: str
    status: str = "scheduled"            # scheduled | cancelled | postponed | rescheduled | substituted
    note: str = ""
    pending_kind: Optional[str] = None   # a request about this class is waiting for the admin
    needs_cover: bool = False            # teacher is on approved leave and nobody covers the class
    moved_from: Optional[dt.date] = None
    moved_to: Optional[dt.date] = None
    student_count: int = 0
    room_type: str = "lecture"
    extra: dict = field(default_factory=dict)

    @property
    def day(self):
        return day_name(self.date) or self.date.strftime("%A")

    @property
    def key(self):
        return (self.course_id, self.section_id, self.timeslot_id)

    @property
    def active(self):
        return self.status in ACTIVE_STATUSES

    @property
    def hours(self):
        return hours_between(self.start, self.end)

    @property
    def start_dt(self):
        return dt.datetime.combine(self.date, self.start)

    @property
    def end_dt(self):
        return dt.datetime.combine(self.date, self.end)

    @property
    def time_label(self):
        return f"{hhmm(self.start)}-{hhmm(self.end)}"

    @property
    def status_label(self):
        return {"scheduled": "Scheduled", "cancelled": "Cancelled", "postponed": "Postponed",
                "rescheduled": "Rescheduled class", "substituted": "Substitute teacher"}[self.status]


def class_key(entry):
    return (entry.course_id, entry.section_id, entry.timeslot_id)


class Schedule:
    """Everything needed to answer questions about the published timetable. Create one per
    request - it loads the weekly entries once and reuses them."""

    def __init__(self, generation=None):
        self.generation = generation or latest_published()
        self.entries = []
        if self.generation is not None:
            self.entries = (TimetableEntry.query.filter_by(generation_id=self.generation.id)
                            .options(joinedload(TimetableEntry.course), joinedload(TimetableEntry.teacher),
                                     joinedload(TimetableEntry.classroom), joinedload(TimetableEntry.timeslot),
                                     joinedload(TimetableEntry.section)).all())
        self.by_day = defaultdict(list)
        self.by_key = {}
        for e in self.entries:
            self.by_day[e.timeslot.day].append(e)
            self.by_key[class_key(e)] = e
        self._weekly_hours = None

    # ------------------------------------------------------------------ building sessions
    def _session_from_entry(self, entry, date):
        room = entry.classroom
        return Session(
            date=date, entry_id=entry.id, course_id=entry.course_id, course_code=entry.course.code,
            course_name=entry.course.name, section_id=entry.section_id, section_label=entry.section.label,
            department_id=entry.course.department_id, semester=entry.course.semester,
            timeslot_id=entry.timeslot_id, start=entry.timeslot.start_time, end=entry.timeslot.end_time,
            room_id=room.id, room_number=room.room_number, building=room.building, floor=room.floor or 0,
            original_teacher_id=entry.teacher_id, original_teacher_name=entry.teacher.name,
            teacher_id=entry.teacher_id, teacher_name=entry.teacher.name,
            student_count=entry.section.student_count, room_type=room.room_type)

    def sessions(self, start, end, *, teacher_id=None, section_id=None, room_id=None, course_id=None,
                 only_active=False):
        """All sessions between two dates (inclusive), in date/time order.

        teacher_id  keeps sessions the teacher teaches OR was originally due to teach
                    (so they still see a class a substitute is covering)
        """
        if self.generation is None or end < start:
            return []
        approved = ClassChangeRequest.query.filter(
            ClassChangeRequest.status == "approved",
            ClassChangeRequest.kind.in_(["cancel", "postpone"]),
            ((ClassChangeRequest.class_date.between(start, end)) | (ClassChangeRequest.new_date.between(start, end)))
        ).all()
        pending = ClassChangeRequest.query.filter(
            ClassChangeRequest.status == "pending", ClassChangeRequest.class_date.between(start, end)).all()
        subs = SubstituteAssignment.query.filter(SubstituteAssignment.class_date.between(start, end)).all()
        leaves = LeaveRequest.query.filter(LeaveRequest.status == "approved", LeaveRequest.start_date <= end,
                                           LeaveRequest.end_date >= start).all()

        cancelled = {(r.class_key, r.class_date): r for r in approved if r.kind == "cancel"}
        postponed = {(r.class_key, r.class_date): r for r in approved if r.kind == "postpone"}
        pending_by = {(r.class_key, r.class_date): r.kind for r in pending}
        sub_by = {(s.class_key, s.class_date): s for s in subs}
        leave_days = defaultdict(set)
        for lv in leaves:
            d = max(lv.start_date, start)
            while d <= min(lv.end_date, end):
                leave_days[lv.teacher_id].add(d)
                d += dt.timedelta(days=1)

        result = []
        date = start
        while date <= end:
            dname = day_name(date)
            for entry in (self.by_day.get(dname, []) if dname else []):
                s = self._session_from_entry(entry, date)
                k = (s.key, date)
                s.pending_kind = pending_by.get(k)
                if k in cancelled:
                    s.status, s.note = "cancelled", cancelled[k].reason
                elif k in postponed:
                    r = postponed[k]
                    s.status, s.moved_to = "postponed", r.new_date
                    s.note = f"Moved to {r.new_date:%a %d %b}, {hhmm(r.new_start)}-{hhmm(r.new_end)}"
                elif k in sub_by:
                    a = sub_by[k]
                    s.status = "substituted"
                    s.teacher_id, s.teacher_name = a.substitute_teacher_id, a.substitute_teacher.name
                    s.note = f"Covered by {a.substitute_teacher.name}"
                elif date in leave_days.get(s.original_teacher_id, ()):
                    s.needs_cover = True
                    s.note = f"{s.original_teacher_name} is on approved leave - no substitute assigned yet"
                result.append(s)
            # postponed classes that LAND on this date
            for (key, orig_date), r in postponed.items():
                if r.new_date == date and key in self.by_key:
                    s = self._session_from_entry(self.by_key[key], date)
                    s.status, s.moved_from = "rescheduled", orig_date
                    s.start, s.end = r.new_start, r.new_end
                    if r.new_classroom is not None:
                        rm = r.new_classroom
                        s.room_id, s.room_number, s.building, s.floor = rm.id, rm.room_number, rm.building, rm.floor or 0
                        s.room_type = rm.room_type
                    s.note = f"Moved from {orig_date:%a %d %b}. Reason: {r.reason}"
                    result.append(s)
            date += dt.timedelta(days=1)

        def keep(s):
            if only_active and not s.active:
                return False
            if teacher_id and teacher_id not in (s.teacher_id, s.original_teacher_id):
                return False
            if section_id and s.section_id != section_id:
                return False
            if room_id and s.room_id != room_id:
                return False
            if course_id and s.course_id != course_id:
                return False
            return True

        result = [s for s in result if keep(s)]
        result.sort(key=lambda s: (s.date, s.start, s.section_label))
        return result

    def session_for(self, entry_id, date):
        """The Session of one weekly entry on one date (or None if the entry does not run that day)."""
        entry = next((e for e in self.entries if e.id == entry_id), None)
        if entry is None or day_name(date) != entry.timeslot.day:
            return None
        for s in self.sessions(date, date):
            if s.key == class_key(entry) and s.moved_from is None:
                return s
        return None

    # ------------------------------------------------------------------ workload
    def weekly_hours(self, teacher_id):
        """Recurring weekly teaching hours of a teacher in the published timetable."""
        if self._weekly_hours is None:
            totals = defaultdict(float)
            for e in self.entries:
                totals[e.teacher_id] += hours_between(e.timeslot.start_time, e.timeslot.end_time)
            self._weekly_hours = totals
        return round(self._weekly_hours.get(teacher_id, 0.0), 2)

    def weekly_class_count(self, teacher_id):
        return sum(1 for e in self.entries if e.teacher_id == teacher_id)

    def hours_in_week_of(self, teacher_id, date):
        """Recurring hours + hours of cover classes this teacher was assigned in that week."""
        monday = monday_of(date)
        extra = sum(hours_between(s.timeslot.start_time, s.timeslot.end_time)
                    for s in SubstituteAssignment.query.filter(
                        SubstituteAssignment.substitute_teacher_id == teacher_id,
                        SubstituteAssignment.class_date.between(monday, monday + dt.timedelta(days=6))))
        return round(self.weekly_hours(teacher_id) + extra, 2)

    # ------------------------------------------------------------------ conflict checks
    def _busy(self, date, start, end, predicate, ignore_key=None):
        for s in self.sessions(date, date, only_active=True):
            if ignore_key is not None and s.key == ignore_key and s.moved_from is None:
                continue
            if overlaps(start, end, s.start, s.end) and predicate(s):
                return s
        return None

    def teacher_on_leave(self, teacher_id, date):
        return LeaveRequest.query.filter(
            LeaveRequest.teacher_id == teacher_id, LeaveRequest.status == "approved",
            LeaveRequest.start_date <= date, LeaveRequest.end_date >= date).first()

    def teacher_conflicts(self, teacher_id, date, start, end, ignore_key=None, check_availability_slot=None):
        """Reasons why this teacher cannot teach on `date` between start and end (empty = free)."""
        problems = []
        teacher = db.session.get(Teacher, teacher_id)
        leave = self.teacher_on_leave(teacher_id, date)
        if leave:
            problems.append(f"{teacher.name} is on approved leave on {date:%d %b %Y}.")
        clash = self._busy(date, start, end, lambda s: s.teacher_id == teacher_id, ignore_key)
        if clash:
            problems.append(f"{teacher.name} already teaches {clash.course_code} ({clash.section_label}) "
                            f"at {clash.time_label} on {date:%d %b}.")
        if check_availability_slot is not None:
            allowed = teacher.get_availability()
            if allowed is not None and check_availability_slot not in allowed:
                problems.append(f"{teacher.name} is not available in that time slot.")
        return problems

    def room_conflicts(self, room_id, date, start, end, ignore_key=None):
        room = db.session.get(Classroom, room_id)
        problems = []
        if room is None:
            return ["Choose a classroom."]
        if not room.available:
            problems.append(f"Room {room.room_number} is out of service.")
        clash = self._busy(date, start, end, lambda s: s.room_id == room_id, ignore_key)
        if clash:
            problems.append(f"Room {room.room_number} is already used by {clash.course_code} "
                            f"({clash.section_label}) at {clash.time_label} on {date:%d %b}.")
        return problems

    def section_conflicts(self, section_id, date, start, end, ignore_key=None):
        clash = self._busy(date, start, end, lambda s: s.section_id == section_id, ignore_key)
        if clash:
            return [f"That section already has {clash.course_code} at {clash.time_label} on {date:%d %b}."]
        return []

    # ------------------------------------------------------------------ postponement validation
    def postponement_problems(self, session, new_date, new_start, new_end, room_id, today=None):
        """Everything that makes a proposed new date/time/room impossible (empty list = OK)."""
        today = today or dt.date.today()
        problems = []
        if new_date < today:
            problems.append("The new date cannot be in the past.")
        if day_name(new_date) is None:
            problems.append("Classes cannot be held on Sunday. Choose Monday to Saturday.")
        if new_end <= new_start:
            problems.append("The end time must be after the start time.")
        if new_start < dt.time(7, 0) or new_end > dt.time(21, 0):
            problems.append("Classes must be held between 07:00 and 21:00.")
        if (new_date == session.date and new_start == session.start and new_end == session.end
                and room_id == session.room_id):
            problems.append("That is the same date, time and room as the original class.")
        if problems:
            return problems
        key = session.key
        problems += self.teacher_conflicts(session.teacher_id, new_date, new_start, new_end,
                                           ignore_key=key if new_date == session.date else None)
        problems += self.section_conflicts(session.section_id, new_date, new_start, new_end,
                                          ignore_key=key if new_date == session.date else None)
        problems += self.room_conflicts(room_id, new_date, new_start, new_end,
                                        ignore_key=key if new_date == session.date else None)
        room = db.session.get(Classroom, room_id)
        if room is not None:
            if room.capacity < session.student_count:
                problems.append(f"Room {room.room_number} seats {room.capacity} but the section has "
                                f"{session.student_count} students.")
            if session.room_type == "lab" and room.room_type != "lab":
                problems.append(f"{session.course_code} needs a laboratory.")
        return problems

    def free_rooms(self, session, new_date, new_start, new_end):
        """Rooms that could host the class at the proposed time (capacity, type and clash checked)."""
        rooms = []
        for room in Classroom.query.filter_by(available=True).order_by(Classroom.building, Classroom.room_number):
            if room.capacity < session.student_count:
                continue
            if session.room_type == "lab" and room.room_type != "lab":
                continue
            if session.room_type != "lab" and room.room_type == "lab":
                continue
            if self.room_conflicts(room.id, new_date, new_start, new_end):
                continue
            rooms.append(room)
        return rooms

    # ------------------------------------------------------------------ substitutes
    def free_timings(self, teacher, date):
        """The teacher's free periods on that date, as 'HH:MM-HH:MM' labels."""
        dname = day_name(date)
        if not dname or self.teacher_on_leave(teacher.id, date):
            return []
        allowed = teacher.get_availability()
        busy = [s for s in self.sessions(date, date, only_active=True) if s.teacher_id == teacher.id]
        free = []
        for slot in TimeSlot.query.filter_by(day=dname).order_by(TimeSlot.slot_index):
            if allowed is not None and slot.id not in allowed:
                continue
            if any(overlaps(slot.start_time, slot.end_time, b.start, b.end) for b in busy):
                continue
            free.append(f"{hhmm(slot.start_time)}-{hhmm(slot.end_time)}")
        return free

    def substitute_candidates(self, session, preferred_id=None):
        """Rank every other teacher for covering `session`.

        Returns (suitable, unsuitable). Each item: {"teacher", "score", "reasons", "workload",
        "max_hours", "free_timings"}; unsuitable items carry "blockers" instead of a score.
        Ranking: subject expertise (strongest), same department, light workload, and the
        teacher the requester suggested. A teacher is only SUITABLE when there is no leave,
        timetable or availability conflict and the weekly workload limit is respected.
        """
        course_id, dept_id = session.course_id, session.department_id
        expert_ids = {x.teacher_id for x in TeacherExpertise.query.filter_by(course_id=course_id)}
        suitable, unsuitable = [], []
        slot_id = session.timeslot_id
        for teacher in Teacher.query.options(joinedload(Teacher.department)).order_by(Teacher.name).all():
            if teacher.id == session.original_teacher_id or teacher.id == session.teacher_id:
                continue
            blockers = self.teacher_conflicts(teacher.id, session.date, session.start, session.end,
                                              check_availability_slot=slot_id)
            load = self.hours_in_week_of(teacher.id, session.date)
            if load + session.hours > teacher.max_weekly_hours:
                blockers.append(f"{teacher.name} would exceed the weekly limit of {teacher.max_weekly_hours} hours "
                                f"({load:g} h already + {session.hours:g} h).")
            item = {"teacher": teacher, "workload": load, "max_hours": teacher.max_weekly_hours,
                    "free_timings": self.free_timings(teacher, session.date)}
            if blockers:
                item["blockers"] = blockers
                unsuitable.append(item)
                continue
            score, reasons = 0, []
            if teacher.id in expert_ids:
                score += 50
                reasons.append("Subject expert")
            if teacher.department_id == dept_id:
                score += 25
                reasons.append("Same department")
            headroom = max(0.0, 1 - load / max(1, teacher.max_weekly_hours))
            score += round(headroom * 20)
            reasons.append(f"{load:g} of {teacher.max_weekly_hours} weekly hours used")
            if preferred_id and teacher.id == preferred_id:
                score += 15
                reasons.append("Suggested by the teacher")
            item["score"], item["reasons"] = score, reasons
            suitable.append(item)
        suitable.sort(key=lambda i: (-i["score"], i["workload"], i["teacher"].name))
        return suitable, unsuitable

    def substitute_problems(self, session, teacher_id, today=None):
        """Why `teacher_id` cannot cover this session (empty = fine). Used again at assignment time
        so a stale page can never create a double booking."""
        today = today or dt.date.today()
        problems = []
        if session.date < today:
            problems.append("That class date has already passed.")
        if session.status in ("cancelled", "postponed"):
            problems.append(f"The class is {session.status}; there is nothing to cover.")
        if teacher_id in (session.original_teacher_id,):
            problems.append("The substitute must be a different teacher.")
        teacher = db.session.get(Teacher, teacher_id)
        if teacher is None:
            return ["Choose a teacher."]
        problems += self.teacher_conflicts(teacher_id, session.date, session.start, session.end,
                                           check_availability_slot=session.timeslot_id)
        load = self.hours_in_week_of(teacher_id, session.date)
        existing = SubstituteAssignment.query.filter_by(
            course_id=session.course_id, section_id=session.section_id,
            timeslot_id=session.timeslot_id, class_date=session.date).first()
        if existing and existing.substitute_teacher_id == teacher_id:
            load -= session.hours                      # re-assigning the same person
        if load + session.hours > teacher.max_weekly_hours:
            problems.append(f"{teacher.name} would exceed the weekly limit of {teacher.max_weekly_hours} hours.")
        return problems

    # ------------------------------------------------------------------ leave impact
    def leave_impact(self, leave):
        """Sessions of the leave teacher that fall inside an approved/pending leave window."""
        sessions = self.sessions(leave.start_date, leave.end_date, teacher_id=leave.teacher_id)
        return [s for s in sessions if s.original_teacher_id == leave.teacher_id and s.moved_from is None
                and s.status != "rescheduled"]

    def classes_needing_cover(self, start, end):
        """Active classes in the range whose teacher is on approved leave and has no substitute."""
        return [s for s in self.sessions(start, end) if s.needs_cover]


def teacher_week_summary(schedule, teacher_id, date):
    monday = monday_of(date)
    sessions = schedule.sessions(monday, monday + dt.timedelta(days=5), teacher_id=teacher_id)
    own = [s for s in sessions if s.teacher_id == teacher_id and s.active]
    return {"sessions": sessions, "hours": round(sum(s.hours for s in own), 2), "count": len(own)}
