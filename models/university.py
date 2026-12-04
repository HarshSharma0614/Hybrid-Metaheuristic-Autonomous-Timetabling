"""
models/university.py - tables added by the University Management upgrade.

    Program                 a degree programme (B.Tech CSE, B.Pharm, ...)
    TeacherExpertise        which subjects (Course rows) a teacher is able to teach
    LeaveRequest            a teacher's leave application
    ClassChangeRequest      a teacher's request to cancel / postpone / get cover for ONE dated class
    SubstituteAssignment    an admin-approved cover teacher for ONE dated class
    Notification            database-backed notification shown by the bell and history page
    Building, CampusPath    the campus map

IMPORTANT DESIGN RULE: the recurring weekly timetable (TimetableEntry) is never edited
or deleted by a leave, cancellation, postponement or substitution. Those only ever create
rows in the tables above that are keyed by a real calendar date. A "class key" of
(course_id, section_id, timeslot_id) identifies the recurring class, so these exceptions
keep working even after the solver publishes a new timetable run.
"""
from sqlalchemy import CheckConstraint, UniqueConstraint

from extensions import db
from models.models import utc_now

LEAVE_TYPES = ["Casual Leave", "Sick Leave", "Earned Leave", "Academic / Conference",
               "Maternity / Paternity", "Other"]
LEAVE_STATUSES = ["pending", "approved", "rejected", "cancelled"]
CHANGE_KINDS = ["cancel", "postpone", "substitute"]
CHANGE_STATUSES = ["pending", "approved", "rejected", "withdrawn"]
BUILDING_KINDS = ["academic", "department", "library", "admin", "lab", "auditorium",
                  "cafeteria", "gate"]


class Program(db.Model):
    __tablename__ = "programs"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)       # "B.Tech Computer Science & Engineering"
    code = db.Column(db.String(20), unique=True, nullable=False)        # "BTECH-CSE"
    degree = db.Column(db.String(30), nullable=False, default="B.Tech")
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    duration_semesters = db.Column(db.Integer, nullable=False, default=8)
    description = db.Column(db.String(300), nullable=True)

    department = db.relationship("Department", backref=db.backref("programs", lazy=True))


class TeacherExpertise(db.Model):
    """A subject (Course) a teacher is qualified to teach. Used to rank substitute teachers."""
    __tablename__ = "teacher_expertise"
    __table_args__ = (UniqueConstraint("teacher_id", "course_id", name="uq_teacher_expertise"),)

    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True)

    teacher = db.relationship("Teacher", backref=db.backref("expertise", lazy=True,
                                                           cascade="all, delete-orphan", passive_deletes=True))
    course = db.relationship("Course", backref=db.backref("experts", lazy=True,
                                                          cascade="all, delete-orphan", passive_deletes=True))


class LeaveRequest(db.Model):
    __tablename__ = "leave_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'cancelled')", name="ck_leave_status"),
        CheckConstraint("end_date >= start_date", name="ck_leave_dates"),
    )

    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True)
    leave_type = db.Column(db.String(40), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    reason = db.Column(db.String(1000), nullable=False)
    document_filename = db.Column(db.String(80), nullable=True)         # stored name (random)
    document_original_name = db.Column(db.String(150), nullable=True)   # what the teacher called it
    status = db.Column(db.String(12), nullable=False, default="pending")
    admin_note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    decided_at = db.Column(db.DateTime, nullable=True)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    teacher = db.relationship("Teacher", backref=db.backref("leaves", lazy=True,
                                                           cascade="all, delete-orphan", passive_deletes=True))
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])

    @property
    def days(self):
        return (self.end_date - self.start_date).days + 1


class ClassChangeRequest(db.Model):
    """One teacher request about ONE class on ONE date: cancel it, move it, or find cover."""
    __tablename__ = "class_change_requests"
    __table_args__ = (
        CheckConstraint("kind IN ('cancel', 'postpone', 'substitute')", name="ck_change_kind"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'withdrawn')", name="ck_change_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(12), nullable=False)
    status = db.Column(db.String(12), nullable=False, default="pending")
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True)

    # which recurring class + which date
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey("sections.id", ondelete="CASCADE"), nullable=False)
    timeslot_id = db.Column(db.Integer, db.ForeignKey("timeslots.id", ondelete="CASCADE"), nullable=False)
    class_date = db.Column(db.Date, nullable=False, index=True)

    reason = db.Column(db.String(500), nullable=False)
    # postponement target
    new_date = db.Column(db.Date, nullable=True)
    new_start = db.Column(db.Time, nullable=True)
    new_end = db.Column(db.Time, nullable=True)
    new_classroom_id = db.Column(db.Integer, db.ForeignKey("classrooms.id", ondelete="SET NULL"), nullable=True)
    # substitute request: optional teacher the requester suggests
    preferred_substitute_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True)

    admin_note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    decided_at = db.Column(db.DateTime, nullable=True)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    teacher = db.relationship("Teacher", foreign_keys=[teacher_id],
                              backref=db.backref("change_requests", lazy=True,
                                                 cascade="all, delete-orphan", passive_deletes=True))
    course = db.relationship("Course")
    section = db.relationship("Section")
    timeslot = db.relationship("TimeSlot")
    new_classroom = db.relationship("Classroom")
    preferred_substitute = db.relationship("Teacher", foreign_keys=[preferred_substitute_id])
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])

    @property
    def class_key(self):
        return (self.course_id, self.section_id, self.timeslot_id)


class SubstituteAssignment(db.Model):
    """Cover teacher for one dated class. At most one per (class, date)."""
    __tablename__ = "substitute_assignments"
    __table_args__ = (
        UniqueConstraint("course_id", "section_id", "timeslot_id", "class_date", name="uq_substitute_class_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey("sections.id", ondelete="CASCADE"), nullable=False)
    timeslot_id = db.Column(db.Integer, db.ForeignKey("timeslots.id", ondelete="CASCADE"), nullable=False)
    class_date = db.Column(db.Date, nullable=False, index=True)
    original_teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False)
    substitute_teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"),
                                      nullable=False, index=True)
    reason = db.Column(db.String(300), nullable=True)
    leave_request_id = db.Column(db.Integer, db.ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True)
    change_request_id = db.Column(db.Integer, db.ForeignKey("class_change_requests.id", ondelete="SET NULL"),
                                  nullable=True)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    course = db.relationship("Course")
    section = db.relationship("Section")
    timeslot = db.relationship("TimeSlot")
    original_teacher = db.relationship("Teacher", foreign_keys=[original_teacher_id])
    substitute_teacher = db.relationship("Teacher", foreign_keys=[substitute_teacher_id])
    assigned_by = db.relationship("User", foreign_keys=[assigned_by_id])

    @property
    def class_key(self):
        return (self.course_id, self.section_id, self.timeslot_id)


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.String(600), nullable=False)
    category = db.Column(db.String(30), nullable=False, default="info")
    # leave | cancellation | postponement | substitute | timetable | profile | info
    link = db.Column(db.String(200), nullable=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)

    user = db.relationship("User", backref=db.backref("notifications", lazy=True,
                                                     cascade="all, delete-orphan", passive_deletes=True))


class Building(db.Model):
    """A building (or other place) on the campus map.

    plan_x / plan_z / plan_w / plan_d are positions on the SCHEMATIC map (arbitrary units,
    not metres and not GPS). latitude / longitude stay empty unless an administrator who
    knows the real coordinates types them in - the application never invents any.
    """
    __tablename__ = "buildings"
    __table_args__ = (CheckConstraint("floors >= 1", name="ck_building_floors"),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    code = db.Column(db.String(12), unique=True, nullable=False)
    kind = db.Column(db.String(20), nullable=False, default="academic")
    description = db.Column(db.String(300), nullable=True)
    floors = db.Column(db.Integer, nullable=False, default=1)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id", ondelete="SET NULL"), nullable=True)
    color = db.Column(db.String(9), nullable=False, default="#6d7cff")
    plan_x = db.Column(db.Float, nullable=False, default=0.0)
    plan_z = db.Column(db.Float, nullable=False, default=0.0)
    plan_w = db.Column(db.Float, nullable=False, default=14.0)
    plan_d = db.Column(db.Float, nullable=False, default=10.0)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    department = db.relationship("Department")
    rooms = db.relationship("Classroom", backref="building_ref", lazy=True)


class CampusPath(db.Model):
    """A walkway between two buildings. Used to draw paths and to route Find My Classroom."""
    __tablename__ = "campus_paths"
    __table_args__ = (UniqueConstraint("from_building_id", "to_building_id", name="uq_campus_path"),)

    id = db.Column(db.Integer, primary_key=True)
    from_building_id = db.Column(db.Integer, db.ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False)
    to_building_id = db.Column(db.Integer, db.ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False)

    from_building = db.relationship("Building", foreign_keys=[from_building_id])
    to_building = db.relationship("Building", foreign_keys=[to_building_id])
