"""
Benchmark metrics: turns a solved schedule into a single ``BenchmarkResult``
-- the measured numbers ``run_benchmark.py`` writes into
``benchmark_report.md``.

``hard_violation_count`` and ``soft_penalty`` come from
``solution_validator.validate_itc2007_solution`` (the ITC2007-specific,
independent scorer), NOT from ``app.solver.validator`` /
``app.solver.penalty`` -- those check this project's own native constraint
set, which differs from ITC2007's in one important way (room capacity is a
*hard* constraint for this project's CP-SAT model, but only a *soft* one in
ITC2007), so using them here would silently misreport a real ITC gap.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from app.solver.types import NO_INSTRUCTOR, Assignment, TimetableInstance
from benchmark.solution_validator import validate_itc2007_solution


@dataclass
class BenchmarkResult:
    hard_violation_count: int
    soft_penalty: float
    solve_time_seconds: float
    pct_gap_to_best_known: Optional[float]
    average_student_gap_hours: float
    faculty_preference_satisfaction_rate: float


def _hours(hhmmss: str) -> float:
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return h + m / 60 + s / 3600


def _average_student_gap_hours(assignments: list[Assignment], instance: TimetableInstance) -> float:
    """
    Mean per-student "dead time" (gap-hours) across every student/curriculum
    who has at least one scheduled lecture that day, averaged over the
    number of such students -- not the raw total, so it stays comparable
    across instances of different size. Same gap-hours definition as
    ``app.solver.penalty``'s soft-constraint component: for each day a
    student has 2+ classes, (last class end - first class start) minus the
    sum of their own class durations.
    """
    slot_by_id = {t.slot_id: t for t in instance.timeslots}
    timeslot_of_section = {a.section_id: a.timeslot_id for a in assignments}

    sections_of_student: dict[str, list[str]] = defaultdict(list)
    for e in instance.enrollments:
        sections_of_student[e.student_id].append(e.section_id)

    total_gap = 0.0
    students_with_a_class = 0

    for secs in sections_of_student.values():
        by_day: dict[str, list] = defaultdict(list)
        for sid in secs:
            ts_id = timeslot_of_section.get(sid)
            if ts_id is None:
                continue
            slot = slot_by_id.get(ts_id)
            if slot is None:
                continue
            by_day[slot.day].append(slot)

        if not by_day:
            continue
        students_with_a_class += 1

        for slots in by_day.values():
            if len(slots) < 2:
                continue
            starts = [_hours(s.start_time) for s in slots]
            ends = [_hours(s.end_time) for s in slots]
            span = max(ends) - min(starts)
            actual = sum(e - s for s, e in zip(starts, ends))
            total_gap += max(span - actual, 0.0)

    return total_gap / students_with_a_class if students_with_a_class else 0.0


def _faculty_preference_satisfaction_rate(
    assignments: list[Assignment], instance: TimetableInstance
) -> float:
    """
    Fraction of instructor-bearing assignments placed in that instructor's
    ``preferred_slot_ids``. An assignment only counts toward the
    denominator if its instructor has at least one preferred slot recorded
    (an instructor with no stated preferences has nothing to satisfy or
    miss). 1.0 (fully satisfied) when there is nothing to measure, rather
    than an undefined 0/0.
    """
    sections = {s.section_id: s for s in instance.sections}
    instructors = {i.instructor_id: i for i in instance.instructors}

    total = 0
    satisfied = 0
    for a in assignments:
        sec = sections.get(a.section_id)
        if sec is None or sec.instructor_id == NO_INSTRUCTOR:
            continue
        instr = instructors.get(sec.instructor_id)
        if instr is None or not instr.preferred_slot_ids:
            continue
        total += 1
        if a.timeslot_id in instr.preferred_slot_ids:
            satisfied += 1

    return satisfied / total if total else 1.0


def compute_metrics(
    assignments: list[Assignment],
    instance: TimetableInstance,
    solve_time: float,
    best_known_penalty: Optional[float] = None,
) -> BenchmarkResult:
    """
    Score a finished (or partial/infeasible) schedule against
    ``instance``. ``solve_time`` is the caller's own measured wall time
    (this function does no timing itself, so it can be re-run offline
    against a saved schedule without re-solving).

    ``pct_gap_to_best_known`` is ``None`` when no reference score is
    available; otherwise ``(soft_penalty - best_known_penalty) /
    best_known_penalty * 100``. A ``best_known_penalty`` of 0 also yields
    ``None`` (percentage gap to zero is undefined, not infinite).
    """
    scored = validate_itc2007_solution(assignments, instance)
    soft_penalty = scored["soft_penalty"]

    pct_gap: Optional[float] = None
    if best_known_penalty:
        pct_gap = (soft_penalty - best_known_penalty) / best_known_penalty * 100.0

    return BenchmarkResult(
        hard_violation_count=scored["hard_violations"],
        soft_penalty=soft_penalty,
        solve_time_seconds=solve_time,
        pct_gap_to_best_known=pct_gap,
        average_student_gap_hours=_average_student_gap_hours(assignments, instance),
        faculty_preference_satisfaction_rate=_faculty_preference_satisfaction_rate(
            assignments, instance
        ),
    )
