"""
Parser for ITC2007 track-3 (curriculum-based course timetabling) instance
files, mapping them onto this project's solver types (``app.solver.types``)
so the existing CP-SAT + SA/Tabu pipeline can run against them unchanged.

Real ITC2007 instance files are available from http://tabu.diegm.uniud.it/ctt/
-- the 21 real instances derived from the University of Udine are split into
Early, Late, and Hidden sets. Download and place them in
benchmark/instances/. These files are not redistributed here. ITC-2019
instances (harder, more realistic -- collected via the UniTime system from
~30 real institutions, notable for combining student sectioning with
time/room assignment) are available from https://www.itc2019.org.

File format (per the official spec)
------------------------------------
::

    Name: ToyExample
    Courses: 4
    Rooms: 2
    Days: 5
    Periods_per_day: 4
    Curricula: 2
    Constraints: 8

    COURSES:
    SceCosC Ocra 3 3 30
    ...

    ROOMS:
    A 32
    ...

    CURRICULA:
    Cur1 3 SceCosC ArcTec TecCos
    ...

    UNAVAILABILITY_CONSTRAINTS:
    TecCos 2 0
    ...

    END.

Course line: ``<CourseID> <Teacher> <#Lectures> <MinWorkingDays> <#Students>``
Room line: ``<RoomID> <Capacity>``
Curriculum line: ``<CurriculumID> <#Courses> <MemberID> ... <MemberID>``
Unavailability line: ``<CourseID> <Day> <Day_Period>`` (0-indexed)

Mapping onto ``TimetableInstance``
-----------------------------------
* **Courses -> SolverSection**: one section per course (this stage does not
  expand a course's ``#Lectures`` field into multiple weekly meetings --
  the existing solver models one meeting per section). ``enrollment_count``
  comes from ITC's ``#Students`` field; ``min_working_days`` (a new,
  additive ``SolverSection`` field -- see ``app/solver/types.py``) comes
  from ITC's ``MinWorkingDays`` field and is read only by
  ``benchmark/solution_validator.py`` when scoring the ITC soft-penalty.
* **Rooms -> SolverRoom**: direct 1:1 mapping; ``capacity`` from ITC's
  ``Capacity`` field.
* **Periods -> SolverTimeSlot**: ITC identifies periods by a single
  ``(day, period-within-day)`` pair, not day/time text. We flatten that
  into a single integer ``slot_id = day * periods_per_day + period`` and
  synthesize an ``(day, start_time, end_time)`` for every slot (one
  synthetic hour-long period starting at 09:00, offset by the
  period-within-day index) purely so the existing gap-hours soft-metric
  machinery (which reads real ``HH:MM:SS`` strings) has something to work
  with -- ITC itself has no real clock times, only abstract periods.
* **Curricula -> co-enrollment groups**: ITC2007's "curriculum conflict"
  hard constraint (no two courses in the same curriculum share a period)
  is exactly the existing solver's "co-enrolled sections never share a
  timeslot" constraint (``app/solver/cp_sat.py::co_enrolled_pairs``), which
  is driven entirely by ``SolverEnrollment`` rows. So each curriculum
  becomes one synthetic "student" (``student_id = "curriculum::<id>"``)
  enrolled in every one of its member courses -- no new solver-side
  constraint code is needed, the existing student-conflict machinery
  already enforces it.
* **Unavailability constraints -> SolverSection.blocked_slot_ids**: ITC's
  unavailability is per *course*, not per teacher, so it cannot be
  represented as ``SolverInstructor.available_slot_ids`` without wrongly
  restricting every other course the same teacher happens to teach. It
  maps cleanly instead onto ``SolverSection.blocked_slot_ids`` -- the
  stage-12 field for "timeslot ids at which this section specifically must
  not be placed" -- which ``app/solver/cp_sat.py`` already excludes from a
  section's domain during pruning. No cp_sat.py changes were needed: this
  vocabulary was already supported by the stage-12 mechanism, just not yet
  wired up to a course-level data source.
"""
from __future__ import annotations

import re

from app.solver.types import (
    NO_INSTRUCTOR,
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)

_HEADER_KEYS = ("Name", "Courses", "Rooms", "Days", "Periods_per_day", "Curricula", "Constraints")

# One synthetic hour-long period per period-within-day, starting at 09:00.
# Purely cosmetic -- ITC has no real clock times, only abstract periods --
# so the gap-hours soft metric has HH:MM:SS strings to read.
_DAY_START_HOUR = 9


def _slot_times(period_within_day: int) -> tuple[str, str]:
    start_h = _DAY_START_HOUR + period_within_day
    end_h = start_h + 1
    return f"{start_h:02d}:00:00", f"{end_h:02d}:00:00"


def _curriculum_student_id(curriculum_id: str) -> str:
    return f"curriculum::{curriculum_id}"


def _parse_header(lines: list[str]) -> dict[str, str]:
    header: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            continue
        if line.strip().startswith(("COURSES:", "ROOMS:", "CURRICULA:", "UNAVAILABILITY_CONSTRAINTS:")):
            break
        m = re.match(r"^\s*([A-Za-z_]+)\s*:\s*(.*)$", line)
        if m and m.group(1) in _HEADER_KEYS:
            header[m.group(1)] = m.group(2).strip()
    return header


def _section_of(lines: list[str], header_name: str) -> list[str]:
    """Return the non-empty lines between ``<header_name>:`` and the next
    ``ALL_CAPS_WITH_UNDERSCORES:`` header (or ``END.``)."""
    start = None
    for i, line in enumerate(lines):
        if line.strip() == f"{header_name}:":
            start = i + 1
            break
    if start is None:
        return []

    out: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if stripped == "END." or re.match(r"^[A-Z_]+:$", stripped):
            break
        if stripped:
            out.append(stripped)
    return out


def parse_itc2007_text(text: str) -> TimetableInstance:
    """
    Parse ITC2007 track-3 instance text (already read into memory -- e.g.
    from a ``StringIO``, a test fixture, or ``parse_itc2007``'s own file
    read) into a ``TimetableInstance``.
    """
    lines = text.splitlines()

    header = _parse_header(lines)
    periods_per_day = int(header.get("Periods_per_day", "0"))

    course_lines = _section_of(lines, "COURSES")
    room_lines = _section_of(lines, "ROOMS")
    curricula_lines = _section_of(lines, "CURRICULA")
    unavailability_lines = _section_of(lines, "UNAVAILABILITY_CONSTRAINTS")

    # ---- courses -> sections (+ implied teacher availability) -----------
    sections: dict[str, SolverSection] = {}
    for line in course_lines:
        parts = line.split()
        if len(parts) < 5:
            continue  # malformed line -- skip rather than crash the harness
        course_id, teacher, _num_lectures, min_working_days, num_students = parts[:5]
        sections[course_id] = SolverSection(
            section_id=course_id,
            course_id=course_id,
            instructor_id=teacher if teacher else NO_INSTRUCTOR,
            enrollment_count=int(num_students),
            requires_equipment=[],
            code=course_id,
            min_working_days=int(min_working_days),
        )

    # Every teacher named on a course line gets a SolverInstructor with
    # full availability (no restriction) -- per-course unavailability is
    # applied to the *section* instead (see module docstring), so no
    # teacher-level restriction is ever needed here.
    all_slot_ids = list(range(int(header.get("Days", "0")) * periods_per_day))
    teacher_ids = sorted({s.instructor_id for s in sections.values() if s.instructor_id != NO_INSTRUCTOR})
    instructors = [
        SolverInstructor(instructor_id=t, available_slot_ids=list(all_slot_ids), name=t)
        for t in teacher_ids
    ]

    # ---- rooms ------------------------------------------------------------
    rooms = []
    for line in room_lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        room_id, capacity = parts[0], parts[1]
        rooms.append(SolverRoom(room_id=room_id, capacity=int(capacity), equipment=[], code=room_id))

    # ---- timeslots ----------------------------------------------------
    days = int(header.get("Days", "0"))
    timeslots = []
    for day in range(days):
        for period in range(periods_per_day):
            slot_id = day * periods_per_day + period
            start, end = _slot_times(period)
            timeslots.append(
                SolverTimeSlot(slot_id=slot_id, day=str(day), start_time=start, end_time=end)
            )

    # ---- curricula -> co-enrollment (synthetic "student" per curriculum) --
    enrollments: list[SolverEnrollment] = []
    for line in curricula_lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        curriculum_id = parts[0]
        # parts[1] is "#Courses"; the rest are member course ids.
        member_ids = parts[2:]
        student_id = _curriculum_student_id(curriculum_id)
        for member_id in member_ids:
            if member_id in sections:
                enrollments.append(SolverEnrollment(student_id=student_id, section_id=member_id))

    # ---- unavailability -> per-section blocked_slot_ids ------------------
    for line in unavailability_lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        course_id, day_str, period_str = parts[0], parts[1], parts[2]
        sec = sections.get(course_id)
        if sec is None:
            continue
        slot_id = int(day_str) * periods_per_day + int(period_str)
        sec.blocked_slot_ids.append(slot_id)

    return TimetableInstance(
        sections=list(sections.values()),
        rooms=rooms,
        instructors=instructors,
        timeslots=timeslots,
        enrollments=enrollments,
    )


def parse_itc2007(filepath: str) -> TimetableInstance:
    """Read and parse one ITC2007 track-3 instance file."""
    with open(filepath, "r", encoding="utf-8") as fh:
        text = fh.read()
    return parse_itc2007_text(text)
