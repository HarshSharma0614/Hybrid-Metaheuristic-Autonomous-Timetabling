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
from typing import Dict, FrozenSet, List, Optional

from models import Classroom, Course, Section, Teacher, TimeSlot, DAYS


@dataclass(frozen=True)
class SlotInfo:
    id: int
    day: str
    index: int
    start: str
    end: str

    @property
    def label(self):
        return f"{self.day} {self.start}-{self.end}"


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

    def requirement_name(self, req):
        """Human-readable name such as 'CS301 for CSE Sem 3 - A'."""
        return f"{self.courses[req.course_id].code} for {self.sections[req.section_id].label}"


def load_problem():
    """Read the current database and build a Problem."""
    problem = Problem()

    for s in TimeSlot.query.all():
        problem.slots[s.id] = SlotInfo(s.id, s.day, s.slot_index,
                                       f"{s.start_time:%H:%M}", f"{s.end_time:%H:%M}")
    for r in Classroom.query.all():
        problem.rooms[r.id] = RoomInfo(r.id, r.room_number, r.capacity, r.room_type, r.available)
    for t in Teacher.query.all():
        availability = t.get_availability()
        problem.teachers[t.id] = TeacherInfo(
            t.id, t.name,
            None if availability is None else frozenset(availability),
            frozenset(t.get_preferred_slots()))
    for c in Course.query.all():
        problem.courses[c.id] = CourseInfo(c.id, c.code, c.name, c.department_id, c.semester,
                                           c.teacher_id, c.room_type, c.weekly_classes, c.student_count)
    for s in Section.query.all():
        problem.sections[s.id] = SectionInfo(s.id, s.label, s.department_id, s.semester, s.student_count)

    # A course is taught to every section of its department and semester.
    for course in sorted(problem.courses.values(), key=lambda c: c.code):
        for section in sorted(problem.sections.values(), key=lambda s: s.label):
            if section.department_id == course.department_id and section.semester == course.semester:
                problem.requirements.append(Requirement(course.id, section.id, course.weekly_classes))
    return problem


def slot_sort_key(slot):
    """Order slots Monday to Friday, then by period."""
    day_order = DAYS.index(slot.day) if slot.day in DAYS else len(DAYS)
    return (day_order, slot.index)
