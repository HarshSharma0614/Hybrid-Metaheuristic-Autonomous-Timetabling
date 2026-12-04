"""
solver/problem.py - the scheduling problem as plain Python objects.

The solver, the precheck and the validator never touch the database. They only
see a `Problem`, which `load_problem()` builds from the current database
contents. That keeps them easy to test and easy to understand.

Vocabulary
    slot        one class period, e.g. Monday 09:00-10:00
    section     a group of students who attend all their classes together
    requirement "section X must get N classes of course C every week"
    assignment  one scheduled class: (course, section) in a room at a slot
"""
from dataclasses import dataclass, field
from datetime import datetime as dt, date as ddate
from typing import Dict, FrozenSet, List, Optional, Tuple

from models import Classroom, Course, Section, Teacher, TimeSlot, DAYS


@dataclass(frozen=True)
class SlotInfo:
    id: int
    day: str
    index: int
    start: str
    end: str
    duration_minutes: int = 60

    @property
    def label(self):
        return f"{self.day} {self.start}-{self.end}"

    @property
    def duration_hours(self):
        return self.duration_minutes / 60.0


@dataclass(frozen=True)
class RoomInfo:
    id: int
    number: str
    capacity: int
    room_type: str
    available: bool


@dataclass(frozen=True)
class TeacherInfo:
    id: int
    name: str
    availability: Optional[FrozenSet[int]]      # None = free in every slot
    preferred: FrozenSet[int]
    max_weekly_hours: Optional[int] = None


@dataclass(frozen=True)
class CourseInfo:
    id: int
    code: str
    name: str
    department_id: int
    semester: int
    teacher_id: Optional[int]
    room_type: str
    weekly_classes: int
    students: int


@dataclass(frozen=True)
class SectionInfo:
    id: int
    label: str
    department_id: int
    semester: int
    students: int


@dataclass(frozen=True)
class Requirement:
    course_id: int
    section_id: int
    count: int
    students: int = 0


@dataclass(frozen=True)
class Assignment:
    """One scheduled class."""
    course_id: int
    section_id: int
    teacher_id: int
    room_id: int
    slot_id: int


@dataclass
class Problem:
    slots: Dict[int, SlotInfo] = field(default_factory=dict)
    rooms: Dict[int, RoomInfo] = field(default_factory=dict)
    teachers: Dict[int, TeacherInfo] = field(default_factory=dict)
    courses: Dict[int, CourseInfo] = field(default_factory=dict)
    sections: Dict[int, SectionInfo] = field(default_factory=dict)
    requirements: List[Requirement] = field(default_factory=list)
    # Optional ML planning overlays (empty when ML is disabled or artifacts unavailable)
    ml_planned_students: Dict[Tuple[int, int], int] = field(default_factory=dict)
    ml_teacher_slot_penalties: Dict[Tuple[int, int], float] = field(default_factory=dict)

    def requirement_name(self, req):
        """Human-readable name such as 'CS301 for CSE Sem 3 - A'."""
        return f"{self.courses[req.course_id].code} for {self.sections[req.section_id].label}"


def effective_students(problem, course_id, section_id):
    """
    Use section enrolment as the source of truth, respecting any higher
    course-level override or validated ML planning headcount (never below confirmed).
    """
    section = problem.sections.get(section_id)
    course = problem.courses.get(course_id)
    confirmed = max(section.students if section else 0, course.students if course else 0)
    ml_planned = problem.ml_planned_students.get((course_id, section_id), 0)
    return max(confirmed, ml_planned)


def apply_ml_planning(problem, ml_options=None):
    """
    Optionally overlay validated ML enrolment forecasts (into Requirement.students)
    and ML teacher slot soft preference penalties onto `problem`.

    Returns an audit dictionary recorded inside `Generation.report["ml"]`.
    Never weakens hard constraints; falls back cleanly if ML is disabled or unavailable.
    """
    opts = dict(ml_options or {})
    enr_enabled = bool(opts.get("use_ml_enrollment", False))
    tp_enabled = bool(opts.get("use_ml_teacher_pref", False))
    buffer_pct = float(opts.get("enrollment_buffer_pct", 10.0))
    overrides = opts.get("enrollment_overrides") or {}
    artifacts_dir = opts.get("artifacts_dir")
    manifests_dir = opts.get("manifests_dir")
    uploads_root = opts.get("uploads_root")
    institutional_dir = opts.get("institutional_dir")
    synthetic_dir = opts.get("synthetic_dir")
    ml_mode = str(opts.get("mode", "default")).strip().lower()
    allow_demo = bool(opts.get("allow_demo", True))
    require_real = bool(opts.get("require_institutional_real", not allow_demo))

    audit = {
        "mode": ml_mode,
        "enrollment": {
            "enabled": enr_enabled,
            "ml_used": False,
            "data_provenance": None,
            "model_version": None,
            "buffer_pct": buffer_pct,
            "fallback_reason": "Disabled by admin.",
            "overridden_count": 0,
            "predictions": [],
        },
        "teacher_preference": {
            "enabled": tp_enabled,
            "ml_used": False,
            "data_provenance": None,
            "model_version": None,
            "fallback_reason": "Disabled by admin.",
        },
    }

    if enr_enabled or overrides:
        from ml.services.enrollment import preview_enrollment_forecasts

        res = preview_enrollment_forecasts(
            problem,
            enabled=enr_enabled,
            buffer_pct=buffer_pct,
            overrides=overrides,
            artifacts_dir=artifacts_dir,
            manifests_dir=manifests_dir,
            uploads_root=uploads_root,
            institutional_dir=institutional_dir,
            synthetic_dir=synthetic_dir,
            mode=ml_mode,
            allow_demo=allow_demo,
            require_institutional_real=require_real,
        )
        problem.ml_planned_students = dict(res["planned_map"])
        updated_reqs = []
        for req in problem.requirements:
            planned = effective_students(problem, req.course_id, req.section_id)
            updated_reqs.append(Requirement(req.course_id, req.section_id, req.count, students=planned))
        problem.requirements = updated_reqs
        audit["enrollment"] = {
            "enabled": enr_enabled,
            "ml_used": res["ml_used"],
            "mode": ml_mode,
            "data_provenance": res.get("data_provenance"),
            "synthetic_only": res.get("synthetic_only", False),
            "model_version": res["model_version"],
            "reliability_status": res.get("reliability_status"),
            "granularity": res.get("granularity"),
            "buffer_pct": res["buffer_pct"],
            "fallback_reason": res["fallback_reason"],
            "overridden_count": sum(1 for item in res["items"] if item["overridden"]),
            "predictions": [
                {
                    "course": item["course_code"],
                    "section": item["section_label"],
                    "confirmed": item["confirmed"],
                    "raw_forecast": item["raw_forecast"],
                    "planned": item["planned_students"],
                    "source": item["source"],
                }
                for item in res["items"][:50]
            ],
        }

    if tp_enabled:
        from ml.services.teacher_preference import score_teacher_slots

        tp_res = score_teacher_slots(
            problem,
            enabled=True,
            artifacts_dir=artifacts_dir,
            manifests_dir=manifests_dir,
            uploads_root=uploads_root,
            institutional_dir=institutional_dir,
            synthetic_dir=synthetic_dir,
            mode=ml_mode,
            allow_demo=allow_demo,
            require_institutional_real=require_real,
        )
        problem.ml_teacher_slot_penalties = dict(tp_res["penalties"])
        audit["teacher_preference"] = {
            "enabled": True,
            "ml_used": tp_res["ml_used"],
            "mode": ml_mode,
            "data_provenance": tp_res.get("data_provenance"),
            "synthetic_only": tp_res.get("synthetic_only", False),
            "model_version": tp_res["model_version"],
            "reliability_status": tp_res.get("reliability_status"),
            "teacher_mapping_warning": tp_res.get("teacher_mapping_warning"),
            "fallback_reason": tp_res["fallback_reason"],
            "scored_pairs": len(tp_res["penalties"]),
        }

    return audit


def load_problem():
    """Read the current database and build a Problem."""
    problem = Problem()

    for s in TimeSlot.query.all():
        dur = int((dt.combine(ddate.min, s.end_time) - dt.combine(ddate.min, s.start_time)).total_seconds() // 60)
        if dur <= 0:
            dur = 60
        problem.slots[s.id] = SlotInfo(s.id, s.day, s.slot_index,
                                       f"{s.start_time:%H:%M}", f"{s.end_time:%H:%M}", dur)
    for r in Classroom.query.all():
        problem.rooms[r.id] = RoomInfo(r.id, r.room_number, r.capacity, r.room_type, r.available)
    for t in Teacher.query.all():
        availability = t.get_availability()
        problem.teachers[t.id] = TeacherInfo(
            t.id, t.name,
            None if availability is None else frozenset(availability),
            frozenset(t.get_preferred_slots()),
            t.max_weekly_hours if t.max_weekly_hours is not None else 18)
    for c in Course.query.all():
        problem.courses[c.id] = CourseInfo(c.id, c.code, c.name, c.department_id, c.semester,
                                           c.teacher_id, c.room_type, c.weekly_classes, c.student_count)
    for s in Section.query.all():
        problem.sections[s.id] = SectionInfo(s.id, s.label, s.department_id, s.semester, s.student_count)

    # A course is taught to every section of its department and semester.
    for course in sorted(problem.courses.values(), key=lambda c: c.code):
        for section in sorted(problem.sections.values(), key=lambda s: s.label):
            if section.department_id == course.department_id and section.semester == course.semester:
                req_students = max(section.students, course.students)
                problem.requirements.append(
                    Requirement(course.id, section.id, course.weekly_classes, students=req_students)
                )
    return problem


def slot_sort_key(slot):
    """Order slots Monday to Friday, then by period."""
    day_order = DAYS.index(slot.day) if slot.day in DAYS else len(DAYS)
    return (day_order, slot.index)
