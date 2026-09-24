"""
models/models.py - the database tables.

Each class below is one table. SQLAlchemy turns these Python classes into
SQLite tables, and relationships (db.relationship) let you write things like
`course.teacher.name` instead of writing SQL joins by hand.
"""
import json
import sqlite3
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint, event
from sqlalchemy.engine import Engine
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db

def utc_now():
    """Current UTC time (naive, so SQLite stores it simply)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
ROOM_TYPES = ["lecture", "lab", "seminar"]
MAX_SEMESTER = 10


@event.listens_for(Engine, "connect")
def _turn_on_sqlite_foreign_keys(dbapi_connection, _record):
    """SQLite ignores foreign keys unless you switch them on for every connection."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


# --------------------------------------------------------------------------
# Users
# --------------------------------------------------------------------------
class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'student')", name="ck_user_role"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="student")
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True)
    semester = db.Column(db.Integer, nullable=True)
    section_id = db.Column(db.Integer, db.ForeignKey("sections.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    # Class-reminder preferences (student side). Nullable/defaulted so existing
    # rows upgrade cleanly - see models/migrate.py.
    reminder_enabled = db.Column(db.Boolean, nullable=False, default=False)
    reminder_minutes = db.Column(db.Integer, nullable=False, default=15)
    reminder_channel = db.Column(db.String(10), nullable=False, default="browser")  # browser | email | both
    reminder_last_key = db.Column(db.String(40), nullable=True)   # dedupe: "<entry_id>:<date>" last emailed
    reminder_last_sent_at = db.Column(db.DateTime, nullable=True)

    # Passwords are never stored as plain text - only a salted hash.
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        return self.role == "admin"

    def __repr__(self):
        return f"<User {self.email} ({self.role})>"


# --------------------------------------------------------------------------
# Academic structure
# --------------------------------------------------------------------------
class Department(db.Model):
    __tablename__ = "departments"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    code = db.Column(db.String(10), unique=True, nullable=False)

    courses = db.relationship("Course", backref="department", lazy=True)
    teachers = db.relationship("Teacher", backref="department", lazy=True)
    sections = db.relationship("Section", backref="department", lazy=True)
    users = db.relationship("User", backref="department", lazy=True)

    def __repr__(self):
        return f"<Department {self.code}>"


class Section(db.Model):
    """
    A group of students who attend classes together, e.g. "CSE Semester 3 - A".
    The solver schedules every (course, section) pair, and the "student sections
    cannot overlap" rule is applied per section.
    """
    __tablename__ = "sections"
    __table_args__ = (
        UniqueConstraint("department_id", "semester", "name", name="uq_section"),
        CheckConstraint("student_count >= 0", name="ck_section_students"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), nullable=False)            # e.g. "A"
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    student_count = db.Column(db.Integer, nullable=False, default=0)

    students = db.relationship("User", backref="section", lazy=True)

    @property
    def label(self):
        return f"{self.department.code} Sem {self.semester} - {self.name}"


class Teacher(db.Model):
    __tablename__ = "teachers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    # JSON text such as "[1, 2, 5]" holding TimeSlot ids. NULL/empty = available all the time.
    availability = db.Column(db.Text, nullable=True)
    preferred_slots = db.Column(db.Text, nullable=True)

    courses = db.relationship("Course", backref="teacher", lazy=True)

    # Small helpers so the rest of the code never has to touch raw JSON.
    def get_availability(self):
        """Return a list of time-slot ids, or None when the teacher is always available."""
        return json.loads(self.availability) if self.availability else None

    def set_availability(self, slot_ids):
        self.availability = json.dumps(sorted(slot_ids)) if slot_ids else None

    def get_preferred_slots(self):
        return json.loads(self.preferred_slots) if self.preferred_slots else []

    def set_preferred_slots(self, slot_ids):
        self.preferred_slots = json.dumps(sorted(slot_ids)) if slot_ids else None


class Classroom(db.Model):
    __tablename__ = "classrooms"
    __table_args__ = (CheckConstraint("capacity > 0", name="ck_room_capacity"),)

    id = db.Column(db.Integer, primary_key=True)
    room_number = db.Column(db.String(30), unique=True, nullable=False)
    building = db.Column(db.String(60), nullable=False, default="Main Block")
    capacity = db.Column(db.Integer, nullable=False)
    room_type = db.Column(db.String(20), nullable=False, default="lecture")
    available = db.Column(db.Boolean, nullable=False, default=True)


class TimeSlot(db.Model):
    __tablename__ = "timeslots"
    __table_args__ = (UniqueConstraint("day", "slot_index", name="uq_day_slot"),)

    id = db.Column(db.Integer, primary_key=True)
    day = db.Column(db.String(12), nullable=False)             # "Monday" ... "Friday"
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    slot_index = db.Column(db.Integer, nullable=False)         # 0 = first period of the day

    @property
    def label(self):
        return f"{self.day} {self.start_time:%H:%M}-{self.end_time:%H:%M}"


class Course(db.Model):
    __tablename__ = "courses"
    __table_args__ = (
        CheckConstraint("weekly_classes BETWEEN 1 AND 10", name="ck_course_weekly"),
        CheckConstraint("student_count >= 0", name="ck_course_students"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    code = db.Column(db.String(20), unique=True, nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    # Left empty on purpose if unknown: the validator will report it instead of the database crashing.
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id"), nullable=True)
    room_type = db.Column(db.String(20), nullable=False, default="lecture")
    weekly_classes = db.Column(db.Integer, nullable=False, default=3)
    student_count = db.Column(db.Integer, nullable=False, default=0)  # used for the room-capacity rule


# --------------------------------------------------------------------------
# Solver output
# --------------------------------------------------------------------------
class Generation(db.Model):
    """One run of the solver. Every run is kept so history and analytics are possible."""
    __tablename__ = "generations"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default="pending")
    # pending | running | completed | infeasible | failed
    hard_constraint_violations = db.Column(db.Integer, nullable=False, default=0)
    soft_constraint_score = db.Column(db.Float, nullable=True)
    generated_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    runtime_seconds = db.Column(db.Float, nullable=True)
    message = db.Column(db.Text, nullable=True)   # one-line summary shown in lists
    stage = db.Column(db.String(30), nullable=True)   # which step a running job is on
    report = db.Column(db.Text, nullable=True)        # JSON: checks, issues, validation, solver stats

    def get_report(self):
        """The saved report as a dict (empty if none)."""
        return json.loads(self.report) if self.report else {}

    def set_report(self, data):
        self.report = json.dumps(data, default=str)

    entries = db.relationship(
        "TimetableEntry", backref="generation", lazy=True,
        cascade="all, delete-orphan", passive_deletes=True,
    )


class TimetableEntry(db.Model):
    """One scheduled class: (course, section) placed in a room at a time slot."""
    __tablename__ = "timetable_entries"
    # These unique rules are a last line of defence: even a buggy solver cannot
    # save a double-booked teacher, room or student section into the database.
    __table_args__ = (
        UniqueConstraint("generation_id", "classroom_id", "timeslot_id", name="uq_entry_room_time"),
        UniqueConstraint("generation_id", "teacher_id", "timeslot_id", name="uq_entry_teacher_time"),
        UniqueConstraint("generation_id", "section_id", "timeslot_id", name="uq_entry_section_time"),
    )

    id = db.Column(db.Integer, primary_key=True)
    generation_id = db.Column(
        db.Integer, db.ForeignKey("generations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id"), nullable=False)
    classroom_id = db.Column(db.Integer, db.ForeignKey("classrooms.id"), nullable=False)
    timeslot_id = db.Column(db.Integer, db.ForeignKey("timeslots.id"), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey("sections.id"), nullable=False)

    course = db.relationship("Course")
    teacher = db.relationship("Teacher")
    classroom = db.relationship("Classroom")
    timeslot = db.relationship("TimeSlot")
    section = db.relationship("Section")


class ConstraintSetting(db.Model):
    """Admin-editable soft constraints: switch on/off and choose a penalty weight."""
    __tablename__ = "constraint_settings"
    __table_args__ = (CheckConstraint("weight >= 0", name="ck_setting_weight"),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), unique=True, nullable=False)
    description = db.Column(db.String(255), nullable=True)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    weight = db.Column(db.Integer, nullable=False, default=1)


# --------------------------------------------------------------------------
# Student self-service: section-swap requests and lightweight attendance
# --------------------------------------------------------------------------
class SwapRequest(db.Model):
    """A student's request to move from their current section into another."""
    __tablename__ = "swap_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'denied', 'cancelled')", name="ck_swap_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    from_section_id = db.Column(db.Integer, db.ForeignKey("sections.id"), nullable=True)
    to_section_id = db.Column(db.Integer, db.ForeignKey("sections.id"), nullable=False)
    reason = db.Column(db.String(500), nullable=True)
    status = db.Column(db.String(10), nullable=False, default="pending")
    admin_note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    decided_at = db.Column(db.DateTime, nullable=True)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    student = db.relationship("User", foreign_keys=[student_id], backref="swap_requests")
    from_section = db.relationship("Section", foreign_keys=[from_section_id])
    to_section = db.relationship("Section", foreign_keys=[to_section_id])
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])


class AttendanceRecord(db.Model):
    """One student's self check-in for one real-world occurrence of one class.
    class_date is the actual calendar date, so the same weekly slot can be
    checked into once per week (the unique constraint below enforces that)."""
    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("student_id", "timetable_entry_id", "class_date", name="uq_attendance_once"),
    )

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    timetable_entry_id = db.Column(db.Integer, db.ForeignKey("timetable_entries.id", ondelete="CASCADE"),
                                   nullable=False, index=True)
    class_date = db.Column(db.Date, nullable=False)
    checked_in_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    student = db.relationship("User")
    entry = db.relationship("TimetableEntry")
