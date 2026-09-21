"""
Soft-constraint penalty function.

Everything here is deliberately cheap and side-effect free: ``compute_penalty``
is called once per candidate in the SA/Tabu inner loop (``sa_tabu.py``), so it
has to run thousands of times per second on tiny/medium instances without
becoming the bottleneck. It never mutates its inputs and never touches the
database, Redis or Celery.

Lower is always better; a penalty of 0.0 means no soft-constraint violation
at all. Nothing here affects feasibility -- that is entirely the job of
``validator.hard_constraint_valid``, which the metaheuristic gates every
accepted move on.

Components
----------
(a) Student gap-hours: for each student and each day they have class, the
    "dead time" between their first and last class that day, i.e.
    (last class end - first class start) - sum(their own class durations).
    A student with 0 or 1 class on a day contributes nothing.
(b) Faculty preference violations: one point per assignment whose timeslot
    is in the instructor's ``available_slot_ids`` (so it's a legal
    placement) but not in ``preferred_slot_ids`` (so it's a soft miss, not a
    hard violation -- an instructor with no available_slot_ids match would
    already have failed CP-SAT).
(c) Room-fit waste: sum of unused seats (room.capacity - section's
    enrollment_count) over every assignment. Can't be negative for a
    hard-constraint-valid schedule (capacity is enforced), but nothing here
    assumes that -- it just sums whatever it is given.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from app.solver.types import NO_INSTRUCTOR, Assignment, TimetableInstance


@dataclass
class PenaltyWeights:
    gap_hours_weight: float = 1.0
    preference_weight: float = 2.0
    room_fit_weight: float = 0.5


def _hours(hhmmss: str) -> float:
    """``"HH:MM:SS"`` -> hours as a float (e.g. ``"09:30:00"`` -> 9.5)."""
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return h + m / 60 + s / 3600


def _student_gap_hours(assignments: list[Assignment], instance: TimetableInstance) -> float:
    slot_by_id = {t.slot_id: t for t in instance.timeslots}
    timeslot_of_section = {a.section_id: a.timeslot_id for a in assignments}

    sections_of_student: dict[str, list[str]] = defaultdict(list)
    for e in instance.enrollments:
        sections_of_student[e.student_id].append(e.section_id)

    total_gap = 0.0
    for secs in sections_of_student.values():
        by_day: dict[str, list] = defaultdict(list)
        for sid in secs:
            ts_id = timeslot_of_section.get(sid)
            if ts_id is None:
                continue  # section not (yet) assigned -- nothing to penalize here
            slot = slot_by_id.get(ts_id)
            if slot is None:
                continue  # unknown timeslot id -- a hard-constraint concern, not ours
            by_day[slot.day].append(slot)

        for slots in by_day.values():
            if len(slots) < 2:
                continue  # a single class (or none) has no gap by definition
            starts = [_hours(s.start_time) for s in slots]
            ends = [_hours(s.end_time) for s in slots]
            span = max(ends) - min(starts)
            actual = sum(e - s for s, e in zip(starts, ends))
            total_gap += max(span - actual, 0.0)

    return total_gap


def _preference_violations(assignments: list[Assignment], instance: TimetableInstance) -> int:
    sections = {s.section_id: s for s in instance.sections}
    instructors = {i.instructor_id: i for i in instance.instructors}

    count = 0
    for a in assignments:
        sec = sections.get(a.section_id)
        if sec is None or sec.instructor_id == NO_INSTRUCTOR:
            continue
        instr = instructors.get(sec.instructor_id)
        if instr is None:
            continue
        if a.timeslot_id in instr.available_slot_ids and a.timeslot_id not in instr.preferred_slot_ids:
            count += 1
    return count


def _room_fit_waste(assignments: list[Assignment], instance: TimetableInstance) -> float:
    sections = {s.section_id: s for s in instance.sections}
    rooms = {r.room_id: r for r in instance.rooms}

    waste = 0.0
    for a in assignments:
        sec = sections.get(a.section_id)
        room = rooms.get(a.room_id)
        if sec is None or room is None:
            continue
        waste += room.capacity - sec.enrollment_count
    return waste


def compute_penalty(
    assignments: list[Assignment], instance: TimetableInstance, weights: PenaltyWeights
) -> float:
    """Total weighted soft-constraint penalty for one complete assignment list."""
    gap_hours = _student_gap_hours(assignments, instance)
    preference_violations = _preference_violations(assignments, instance)
    room_fit_waste = _room_fit_waste(assignments, instance)

    return (
        weights.gap_hours_weight * gap_hours
        + weights.preference_weight * preference_violations
        + weights.room_fit_weight * room_fit_waste
    )
