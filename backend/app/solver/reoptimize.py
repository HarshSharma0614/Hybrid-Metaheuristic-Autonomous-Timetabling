"""
Warm-start re-optimization (stage 12).

When a disruption occurs (an instructor becomes unavailable, a room goes
out of service, ...) we do not want to re-solve the whole timetable from
scratch -- every section that isn't touched by the disruption should keep
its exact existing assignment. ``build_disruption_instance`` builds a
CP-SAT instance containing ONLY the disrupted sections, with the rooms and
instructors' timeslots that are already spoken for by the untouched
("fixed") assignments marked unavailable, so ``cp_sat.solve()`` can never
double-book something the fixed schedule already occupies.

How "blocking" is represented
------------------------------
No new machinery is added to CP-SAT itself. Both mechanisms it needs
already exist on the plain dataclasses in ``solver/types.py``:

* A room is blocked at a timeslot by adding that timeslot id to
  ``SolverRoom.blocked_slot_ids`` (stage 12 field; ``cp_sat.build_model``
  refuses to create a variable for a (section, blocked-timeslot, room)
  combination).
* An instructor is blocked at a timeslot simply by removing that timeslot
  id from ``SolverInstructor.available_slot_ids`` -- exactly the same
  mechanism that already prunes CP-SAT's domain for ordinary instructor
  availability.

This keeps ``cp_sat.solve()`` completely unaware that a re-solve is even
happening: it is handed an ordinary (smaller) ``TimetableInstance`` and
behaves exactly as it always has.
"""
from __future__ import annotations

import dataclasses
from collections import defaultdict

from app.solver.types import NO_INSTRUCTOR, Assignment, TimetableInstance


def build_disruption_instance(
    base_assignments: list[Assignment],
    disrupted_section_ids: list[str],
    instance: TimetableInstance,
) -> tuple[TimetableInstance, list[Assignment]]:
    """
    Split ``base_assignments`` into fixed (untouched) and disrupted, and
    build a reduced ``TimetableInstance`` containing only the disrupted
    sections -- with every room/timeslot pair and every instructor/timeslot
    pair already used by a fixed assignment marked unavailable.

    Returns:
        (reduced_instance, fixed_assignments) -- ``reduced_instance`` has
        only the disrupted sections (all other rooms/timeslots/instructors
        carried over unchanged, aside from the blocking above);
        ``fixed_assignments`` is every base assignment NOT in
        ``disrupted_section_ids``, to be combined with the new solve's
        output by the caller.
    """
    disrupted_ids = set(disrupted_section_ids)

    fixed_assignments = [a for a in base_assignments if a.section_id not in disrupted_ids]

    sections_by_id = {s.section_id: s for s in instance.sections}
    disrupted_sections = [
        sections_by_id[sid] for sid in disrupted_section_ids if sid in sections_by_id
    ]
    disrupted_section_id_set = {s.section_id for s in disrupted_sections}

    instructor_of_section = {s.section_id: s.instructor_id for s in instance.sections}

    # For every fixed assignment: its room is pre-occupied at its timeslot,
    # and (if the section has an instructor) so is that instructor.
    blocked_room_slots: dict[str, set[int]] = defaultdict(set)
    blocked_instructor_slots: dict[str, set[int]] = defaultdict(set)
    for a in fixed_assignments:
        blocked_room_slots[a.room_id].add(a.timeslot_id)
        instr = instructor_of_section.get(a.section_id, NO_INSTRUCTOR)
        if instr != NO_INSTRUCTOR:
            blocked_instructor_slots[instr].add(a.timeslot_id)

    # A disrupted section must also avoid any timeslot at which a fixed
    # assignment already occupies one of ITS OWN co-enrolled students --
    # the reduced instance below only carries the disrupted sections, so
    # co_enrolled_pairs() inside cp_sat has no way to see that conflict on
    # its own (the fixed section isn't "known" to the reduced instance).
    fixed_slot_by_section: dict[str, int] = {a.section_id: a.timeslot_id for a in fixed_assignments}
    sections_of_student: dict[str, set[str]] = defaultdict(set)
    for e in instance.enrollments:
        sections_of_student[e.student_id].add(e.section_id)

    blocked_section_slots: dict[str, set[int]] = defaultdict(set)
    for secs in sections_of_student.values():
        fixed_here = [s for s in secs if s in fixed_slot_by_section]
        disrupted_here = [s for s in secs if s in disrupted_section_id_set]
        if not fixed_here or not disrupted_here:
            continue
        for fixed_sid in fixed_here:
            t = fixed_slot_by_section[fixed_sid]
            for disrupted_sid in disrupted_here:
                blocked_section_slots[disrupted_sid].add(t)

    new_rooms = [
        dataclasses.replace(
            r,
            blocked_slot_ids=sorted(
                set(r.blocked_slot_ids) | blocked_room_slots.get(r.room_id, set())
            ),
        )
        for r in instance.rooms
    ]

    new_instructors = [
        dataclasses.replace(
            i,
            available_slot_ids=sorted(
                set(i.available_slot_ids) - blocked_instructor_slots.get(i.instructor_id, set())
            ),
        )
        for i in instance.instructors
    ]

    disrupted_sections = [
        dataclasses.replace(
            s,
            blocked_slot_ids=sorted(
                set(s.blocked_slot_ids) | blocked_section_slots.get(s.section_id, set())
            ),
        )
        for s in disrupted_sections
    ]

    reduced = TimetableInstance(
        sections=disrupted_sections,
        rooms=new_rooms,
        instructors=new_instructors,
        timeslots=instance.timeslots,
        enrollments=instance.enrollments,
    )

    return reduced, fixed_assignments
