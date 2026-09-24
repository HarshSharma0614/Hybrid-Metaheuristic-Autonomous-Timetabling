"""
Independent ITC2007 track-3 solution validator and soft-penalty scorer.

Deliberately shares NO code with ``app.solver.cp_sat`` or
``app.solver.validator`` -- it is written from first principles against the
ITC2007 track-3 spec so it can catch a bug in either of those (a wrong
domain-pruning rule, a missed constraint) rather than trusting them. This
mirrors the existing ``app.solver.validator`` module's own stated purpose,
just against the ITC constraint set instead of this project's native one.

ITC2007 track-3 hard constraints (all re-checked here from scratch):
  * Teacher conflict -- a teacher (course's instructor) must not have two
    lectures in the same period.
  * Curriculum conflict -- a curriculum must not have two lectures in the
    same period. In this project's mapping (see ``itc_loader.py``) a
    curriculum is encoded as a synthetic "student" enrolled in every one of
    its member courses, so this is re-derived from ``instance.enrollments``.
  * Room occupancy -- two lectures must not be in the same room in the
    same period.
  * Unavailable period -- a course must not be scheduled into one of its
    own ``blocked_slot_ids`` (how ``itc_loader.py`` represents ITC's
    per-course unavailability constraints).

Plus basic solution-completeness sanity checks (every course scheduled
exactly once, into a room/period/course that actually exists in the
instance) that ITC's own spec takes for granted but a buggy solver could
still violate.

ITC2007 track-3 soft constraints (used for ``soft_penalty``, official
weights):
  * Room capacity excess (weight 1 per excess student).
  * Minimum working days shortfall (weight 5 per day short of
    ``SolverSection.min_working_days``).
  * Curriculum compactness / isolated lectures (weight 2 per lecture with
    no same-curriculum lecture in the immediately adjacent period on the
    same day). ITC2007's spec defines a single compactness constraint here;
    "consecutive lectures penalty" and "isolated lectures" in the stage
    brief are the same constraint described two ways, so both are covered
    by this one calculation rather than double-counted.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from app.solver.types import NO_INSTRUCTOR, Assignment, TimetableInstance

_ROOM_CAPACITY_WEIGHT = 1.0
_MIN_WORKING_DAYS_WEIGHT = 5.0
_ISOLATED_LECTURE_WEIGHT = 2.0


# ---------------------------------------------------------------------------
# Hard constraints
# ---------------------------------------------------------------------------

def _hard_violations(assignments: list[Assignment], instance: TimetableInstance) -> list[str]:
    out: list[str] = []

    sections = {s.section_id: s for s in instance.sections}
    room_ids = {r.room_id for r in instance.rooms}
    slot_ids = {t.slot_id for t in instance.timeslots}

    # ---- completeness / sanity -----------------------------------------
    times_scheduled = Counter(a.section_id for a in assignments)
    for sid in sections:
        n = times_scheduled.get(sid, 0)
        if n == 0:
            out.append(f"UNASSIGNED: course {sid} has no scheduled lecture")
        elif n > 1:
            out.append(f"DUPLICATE_ASSIGNMENT: course {sid} is scheduled {n} times")
    for a in assignments:
        if a.section_id not in sections:
            out.append(f"UNKNOWN_COURSE: assignment refers to course {a.section_id}, not in instance")
        if a.room_id not in room_ids:
            out.append(f"UNKNOWN_ROOM: course {a.section_id} placed in room {a.room_id}, not in instance")
        if a.timeslot_id not in slot_ids:
            out.append(f"UNKNOWN_PERIOD: course {a.section_id} placed in period {a.timeslot_id}, not in instance")

    # ---- teacher conflict ------------------------------------------------
    by_teacher_period: dict[tuple[str, int], set[str]] = defaultdict(set)
    for a in assignments:
        sec = sections.get(a.section_id)
        if sec is not None and sec.instructor_id != NO_INSTRUCTOR:
            by_teacher_period[(sec.instructor_id, a.timeslot_id)].add(a.section_id)
    for (teacher, period), secs in sorted(by_teacher_period.items()):
        if len(secs) > 1:
            out.append(
                f"TEACHER_CONFLICT: teacher {teacher} teaches {sorted(secs)} "
                f"simultaneously in period {period}"
            )

    # ---- curriculum conflict ---------------------------------------------
    # Each curriculum is a synthetic "student" enrolled in all its member
    # courses (see itc_loader.py); re-derive conflicts student-first,
    # independent of how app.solver.validator does the analogous check.
    sections_of_curriculum: dict[str, set[str]] = defaultdict(set)
    for e in instance.enrollments:
        if e.section_id in sections:
            sections_of_curriculum[e.student_id].add(e.section_id)

    period_of_section: dict[str, int] = {a.section_id: a.timeslot_id for a in assignments}
    for curriculum, secs in sorted(sections_of_curriculum.items()):
        by_period: dict[int, list[str]] = defaultdict(list)
        for sid in sorted(secs):
            period = period_of_section.get(sid)
            if period is not None:
                by_period[period].append(sid)
        for period, together in sorted(by_period.items()):
            if len(together) > 1:
                out.append(
                    f"CURRICULUM_CONFLICT: curriculum {curriculum} has lectures "
                    f"{sorted(together)} simultaneously in period {period}"
                )

    # ---- room occupancy ----------------------------------------------------
    by_room_period: dict[tuple[str, int], set[str]] = defaultdict(set)
    for a in assignments:
        by_room_period[(a.room_id, a.timeslot_id)].add(a.section_id)
    for (room, period), secs in sorted(by_room_period.items()):
        if len(secs) > 1:
            out.append(
                f"ROOM_OCCUPANCY: room {room} hosts {sorted(secs)} "
                f"simultaneously in period {period}"
            )

    # ---- unavailable period -----------------------------------------------
    for a in assignments:
        sec = sections.get(a.section_id)
        if sec is not None and a.timeslot_id in sec.blocked_slot_ids:
            out.append(
                f"UNAVAILABLE_PERIOD: course {a.section_id} is scheduled in "
                f"period {a.timeslot_id}, which is marked unavailable for it"
            )

    return out


# ---------------------------------------------------------------------------
# Soft constraints
# ---------------------------------------------------------------------------

def _room_capacity_excess_penalty(assignments: list[Assignment], instance: TimetableInstance) -> float:
    sections = {s.section_id: s for s in instance.sections}
    rooms = {r.room_id: r for r in instance.rooms}
    penalty = 0.0
    for a in assignments:
        sec = sections.get(a.section_id)
        room = rooms.get(a.room_id)
        if sec is None or room is None:
            continue
        excess = sec.enrollment_count - room.capacity
        if excess > 0:
            penalty += _ROOM_CAPACITY_WEIGHT * excess
    return penalty


def _min_working_days_penalty(assignments: list[Assignment], instance: TimetableInstance) -> float:
    slot_by_id = {t.slot_id: t for t in instance.timeslots}
    days_used: dict[str, set[str]] = defaultdict(set)
    for a in assignments:
        slot = slot_by_id.get(a.timeslot_id)
        if slot is not None:
            days_used[a.section_id].add(slot.day)

    penalty = 0.0
    for sec in instance.sections:
        used = len(days_used.get(sec.section_id, ()))
        shortfall = max(sec.min_working_days - used, 0)
        penalty += _MIN_WORKING_DAYS_WEIGHT * shortfall
    return penalty


def _isolated_lecture_penalty(assignments: list[Assignment], instance: TimetableInstance) -> float:
    # Two periods are "adjacent" if they are consecutive entries (by
    # slot_id) among the periods of the same day.
    by_day: dict[str, list[int]] = defaultdict(list)
    for t in sorted(instance.timeslots, key=lambda t: t.slot_id):
        by_day[t.day].append(t.slot_id)

    adjacent_periods: set[frozenset[int]] = set()
    for ordered in by_day.values():
        for i in range(len(ordered) - 1):
            adjacent_periods.add(frozenset((ordered[i], ordered[i + 1])))

    sections_of_curriculum: dict[str, set[str]] = defaultdict(set)
    for e in instance.enrollments:
        sections_of_curriculum[e.student_id].add(e.section_id)

    period_of_section: dict[str, int] = {a.section_id: a.timeslot_id for a in assignments}

    penalty = 0.0
    for secs in sections_of_curriculum.values():
        periods = [period_of_section[sid] for sid in secs if sid in period_of_section]
        period_set = set(periods)
        for p in periods:
            has_neighbor = any(
                frozenset((p, other)) in adjacent_periods for other in period_set if other != p
            )
            if not has_neighbor:
                penalty += _ISOLATED_LECTURE_WEIGHT
    return penalty


def _soft_penalty(assignments: list[Assignment], instance: TimetableInstance) -> float:
    return (
        _room_capacity_excess_penalty(assignments, instance)
        + _min_working_days_penalty(assignments, instance)
        + _isolated_lecture_penalty(assignments, instance)
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def validate_itc2007_solution(assignments: list[Assignment], instance: TimetableInstance) -> dict:
    """
    Re-check ``assignments`` against ``instance`` from first principles,
    against the ITC2007 track-3 constraint set specifically (distinct from
    this project's own native hard-constraint set in
    ``app.solver.validator``).

    Returns::

        {
            "hard_violations": int,
            "violation_details": list[str],
            "soft_penalty": float,
        }

    ``hard_violations`` is 0 iff the schedule is ITC2007-hard-feasible.
    ``soft_penalty`` is always computed, even when hard violations exist,
    so a caller can see both numbers at once.
    """
    violation_details = _hard_violations(assignments, instance)
    soft_penalty = _soft_penalty(assignments, instance)
    return {
        "hard_violations": len(violation_details),
        "violation_details": violation_details,
        "soft_penalty": soft_penalty,
    }
