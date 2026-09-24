"""
Stage 13 tests -- the ITC2007 benchmark harness: the instance loader, the
independent ITC-specific validator/scorer, and the metrics wrapper.

Self-contained, like test_solver_engine.py: no database, no Celery, no
Redis. Instances here are either hand-crafted directly (matching the
ITC2007 track-3 constraint shape) or parsed from a small synthetic
ITC2007-format string written inline (the official ToyExample from the
ITC2007 spec).
"""
from __future__ import annotations

import io

import pytest

from app.solver.cp_sat import co_enrolled_pairs
from app.solver.types import (
    NO_INSTRUCTOR,
    Assignment,
    SolverEnrollment,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from benchmark import itc_loader
from benchmark.metrics import compute_metrics
from benchmark.solution_validator import validate_itc2007_solution

# ---------------------------------------------------------------------------
# 1. itc_loader.parse_itc2007_text -- the official ITC2007 ToyExample,
#    written inline (as if read from a StringIO) rather than a real file.
# ---------------------------------------------------------------------------

_TOY_EXAMPLE = """\
Name: ToyExample
Courses: 4
Rooms: 2
Days: 5
Periods_per_day: 4
Curricula: 2
Constraints: 8

COURSES:
SceCosC Ocra 3 3 30
ArcTec Indaco 3 2 42
TecCos Rosa 5 4 40
Geotec Scarlatti 5 4 18

ROOMS:
A 32
B 50

CURRICULA:
Cur1 3 SceCosC ArcTec TecCos
Cur2 2 TecCos Geotec

UNAVAILABILITY_CONSTRAINTS:
TecCos 2 0
TecCos 2 1
TecCos 3 2
TecCos 3 3
ArcTec 4 0
ArcTec 4 1
ArcTec 4 2
ArcTec 4 3

END.
"""


def test_parse_itc2007_text_section_count_and_co_enrollment():
    text = io.StringIO(_TOY_EXAMPLE).getvalue()
    instance = itc_loader.parse_itc2007_text(text)

    # One SolverSection per COURSES line.
    assert len(instance.sections) == 4
    assert {s.section_id for s in instance.sections} == {
        "SceCosC", "ArcTec", "TecCos", "Geotec",
    }

    # Curricula -> co-enrollment: Cur1 {SceCosC, ArcTec, TecCos} and Cur2
    # {TecCos, Geotec} each become one synthetic "student" enrolled in all
    # their member courses.
    pairs = co_enrolled_pairs(instance)
    expected = {
        tuple(sorted(("ArcTec", "SceCosC"))),
        tuple(sorted(("ArcTec", "TecCos"))),
        tuple(sorted(("SceCosC", "TecCos"))),
        tuple(sorted(("Geotec", "TecCos"))),
    }
    assert set(pairs) == expected

    # Unavailability constraints -> SolverSection.blocked_slot_ids.
    sections = {s.section_id: s for s in instance.sections}
    # TecCos 2 0 -> day 2, period 0, periods_per_day=4 -> slot_id 8.
    assert 8 in sections["TecCos"].blocked_slot_ids
    # ArcTec 4 3 -> day 4, period 3 -> slot_id 19.
    assert 19 in sections["ArcTec"].blocked_slot_ids

    # Courses -> teacher availability: every course's Teacher becomes a
    # SolverInstructor with full availability (per-course restriction is on
    # the section, not the teacher -- see itc_loader.py docstring).
    instructor_ids = {i.instructor_id for i in instance.instructors}
    assert instructor_ids == {"Ocra", "Indaco", "Rosa", "Scarlatti"}


def test_parse_itc2007_room_capacities():
    instance = itc_loader.parse_itc2007_text(_TOY_EXAMPLE)
    rooms = {r.room_id: r for r in instance.rooms}
    assert rooms["A"].capacity == 32
    assert rooms["B"].capacity == 50


# ---------------------------------------------------------------------------
# Small hand-crafted instances for the validator -- ITC2007 track-3 shape,
# no downloaded file needed.
# ---------------------------------------------------------------------------

def _two_section_instance() -> TimetableInstance:
    return TimetableInstance(
        sections=[
            SolverSection(
                section_id="A", course_id="A", instructor_id=NO_INSTRUCTOR,
                enrollment_count=20,
            ),
            SolverSection(
                section_id="B", course_id="B", instructor_id=NO_INSTRUCTOR,
                enrollment_count=20,
            ),
        ],
        rooms=[
            SolverRoom(room_id="R1", capacity=30),
            SolverRoom(room_id="R2", capacity=30),
        ],
        instructors=[],
        timeslots=[
            SolverTimeSlot(slot_id=0, day="0", start_time="09:00:00", end_time="10:00:00"),
            SolverTimeSlot(slot_id=1, day="0", start_time="10:00:00", end_time="11:00:00"),
        ],
        enrollments=[
            # Both courses are members of the same curriculum ("cur1").
            SolverEnrollment(student_id="curriculum::cur1", section_id="A"),
            SolverEnrollment(student_id="curriculum::cur1", section_id="B"),
        ],
    )


def test_validate_itc2007_solution_catches_curriculum_conflict():
    instance = _two_section_instance()
    # Both sections of the same curriculum placed in the same period ->
    # CURRICULUM_CONFLICT, a hard violation.
    broken = [
        Assignment(section_id="A", timeslot_id=0, room_id="R1"),
        Assignment(section_id="B", timeslot_id=0, room_id="R2"),
    ]
    result = validate_itc2007_solution(broken, instance)
    assert result["hard_violations"] > 0
    assert any("CURRICULUM_CONFLICT" in line for line in result["violation_details"])


def test_validate_itc2007_solution_accepts_good_schedule():
    instance = _two_section_instance()
    good = [
        Assignment(section_id="A", timeslot_id=0, room_id="R1"),
        Assignment(section_id="B", timeslot_id=1, room_id="R2"),
    ]
    result = validate_itc2007_solution(good, instance)
    assert result["hard_violations"] == 0
    assert result["violation_details"] == []


# ---------------------------------------------------------------------------
# 3. compute_metrics -- pct_gap_to_best_known
# ---------------------------------------------------------------------------

def test_compute_metrics_pct_gap_to_best_known():
    # Two sections, each over its room's capacity by 600 students -> ITC
    # room-capacity-excess soft penalty of 1 * 600 per section = 1200
    # total (no curricula, no min_working_days -> nothing else contributes).
    instance = TimetableInstance(
        sections=[
            SolverSection(
                section_id="A", course_id="A", instructor_id=NO_INSTRUCTOR,
                enrollment_count=700,
            ),
            SolverSection(
                section_id="B", course_id="B", instructor_id=NO_INSTRUCTOR,
                enrollment_count=700,
            ),
        ],
        rooms=[
            SolverRoom(room_id="R1", capacity=100),
            SolverRoom(room_id="R2", capacity=100),
        ],
        instructors=[],
        timeslots=[
            SolverTimeSlot(slot_id=0, day="0", start_time="09:00:00", end_time="10:00:00"),
            SolverTimeSlot(slot_id=1, day="0", start_time="10:00:00", end_time="11:00:00"),
        ],
        enrollments=[],
    )
    assignments = [
        Assignment(section_id="A", timeslot_id=0, room_id="R1"),
        Assignment(section_id="B", timeslot_id=1, room_id="R2"),
    ]

    result = compute_metrics(assignments, instance, solve_time=1.23, best_known_penalty=1000)

    assert result.hard_violation_count == 0
    assert result.soft_penalty == pytest.approx(1200.0)
    assert result.pct_gap_to_best_known == pytest.approx(20.0)
    assert result.solve_time_seconds == pytest.approx(1.23)


def test_compute_metrics_no_best_known_is_none():
    instance = _two_section_instance()
    assignments = [
        Assignment(section_id="A", timeslot_id=0, room_id="R1"),
        Assignment(section_id="B", timeslot_id=1, room_id="R2"),
    ]
    result = compute_metrics(assignments, instance, solve_time=0.5)
    assert result.pct_gap_to_best_known is None
