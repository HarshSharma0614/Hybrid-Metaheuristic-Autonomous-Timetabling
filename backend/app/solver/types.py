"""
Plain-Python dataclasses used throughout the solver layer.

These are deliberately NOT ORM models and know nothing about SQLAlchemy,
FastAPI or Celery. Every identifier is a plain ``str`` (UUIDs are stringified
by ``instance_builder``) except time-slot ids, which are ``int`` because the
``timeslots`` table uses an integer primary key.

Conventions
-----------
* ``SolverSection.instructor_id == ""`` means "no instructor assigned". Such a
  section is not subject to instructor availability or instructor-conflict
  constraints (the ORM column is nullable, so the bridge has to map ``None``
  to something; the type stays ``str`` as specified).
* ``SolverTimeSlot`` times are ``"HH:MM:SS"`` strings.
* ``code`` / ``name`` on sections, rooms and instructors are DISPLAY-ONLY
  labels (course code, room code, instructor name). The solver never reads
  them; ``solver/explainer.py`` uses them so plain-language output can say
  "CSC101" / "LAB01" / "Prof. Alice Smith" instead of a bare UUID. They
  default to "" and every consumer falls back to the id, so instances built
  by hand (tests, older job snapshots) keep working unchanged.
* ``Assignment`` is a normal (mutable) dataclass. The neighborhood operators
  never mutate one in place; they build fresh copies.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Sentinel for a section with no instructor (see module docstring).
NO_INSTRUCTOR = ""


@dataclass
class SolverSection:
    section_id: str
    course_id: str
    instructor_id: str
    enrollment_count: int
    requires_equipment: list[str] = field(default_factory=list)
    code: str = ""  # display-only: the course code, e.g. "CSC101"
    # Timeslot ids at which THIS section specifically must not be placed
    # (stage 12: warm-start re-optimization uses this to keep a disrupted
    # section out of a timeslot already occupied -- for one of its own
    # co-enrolled students -- by an unrelated fixed/unchanged assignment
    # that a reduced disruption instance otherwise has no way to know
    # about). Empty by default -- every prior instance keeps working
    # unchanged.
    blocked_slot_ids: list[int] = field(default_factory=list)
    # Stage 13: ITC2007 track-3's per-course "MinWorkingDays" soft
    # constraint -- the minimum number of distinct days this course's
    # lecture(s) should be spread across. Only
    # benchmark/solution_validator.py reads this (to compute the ITC
    # soft-penalty score); the CP-SAT/SA-Tabu pipeline itself never
    # enforces it. Defaults to 0 ("no minimum"), so every instance built
    # before stage 13 keeps working unchanged.
    min_working_days: int = 0


@dataclass
class SolverRoom:
    room_id: str
    capacity: int
    equipment: list[str] = field(default_factory=list)
    code: str = ""  # display-only: the room code, e.g. "LAB01"
    # Timeslot ids at which this room is NOT available for a new
    # assignment (stage 12: warm-start re-optimization uses this to mark a
    # room "pre-occupied" by a fixed/unchanged assignment during a
    # disruption re-solve). Empty by default -- every prior instance
    # (built by instance_builder, solver_helpers, or hand-written tests)
    # keeps working unchanged.
    blocked_slot_ids: list[int] = field(default_factory=list)


@dataclass
class SolverInstructor:
    instructor_id: str
    available_slot_ids: list[int] = field(default_factory=list)
    # Soft preference used only by the stage-6 metaheuristic's penalty
    # function (penalty.py). Never enforced as a hard constraint: a
    # preferred slot that is NOT in available_slot_ids has no effect, and a
    # slot in available_slot_ids but absent here is merely "acceptable, not
    # preferred" -- it is never grounds for CP-SAT infeasibility.
    preferred_slot_ids: list[int] = field(default_factory=list)
    name: str = ""  # display-only: e.g. "Prof. Alice Smith"


@dataclass
class SolverTimeSlot:
    slot_id: int
    day: str
    start_time: str
    end_time: str


@dataclass
class SolverEnrollment:
    student_id: str
    section_id: str


@dataclass
class Assignment:
    section_id: str
    timeslot_id: int
    room_id: str


@dataclass
class CPSATResult:
    feasible: bool
    assignments: list[Assignment]
    solve_time_seconds: float
    status: str
    # Human-readable explanation. Always populated when feasible is False;
    # empty on success. (Additive field; the five above are the contract.)
    message: str = ""


@dataclass
class TimetableInstance:
    sections: list[SolverSection] = field(default_factory=list)
    rooms: list[SolverRoom] = field(default_factory=list)
    instructors: list[SolverInstructor] = field(default_factory=list)
    timeslots: list[SolverTimeSlot] = field(default_factory=list)
    enrollments: list[SolverEnrollment] = field(default_factory=list)
