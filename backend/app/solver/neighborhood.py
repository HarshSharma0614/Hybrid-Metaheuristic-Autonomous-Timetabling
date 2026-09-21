"""
Feasibility-preserving move operators for the stage-6 metaheuristic.

Contract shared by all three operators
--------------------------------------
* Input assignments are never mutated (neither the list nor the Assignment
  objects in it); a proposed move is built on fresh copies.
* The result is either a NEW list that passes ``hard_constraint_valid`` or
  ``None``. An invalid assignment list is never returned; every candidate
  goes through the single ``_accept`` gate below.
* ``None`` also means "no move": unknown section ids, or a move that would
  not change anything.
* The gate validates the WHOLE resulting schedule, not just the sections that
  moved. So from an already-invalid starting list a move is returned only if
  the result is fully valid, i.e. it happens to repair every violation.
* Rejected moves are not errors -- a metaheuristic expects most of them.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Optional

from app.solver.types import Assignment, SolverRoom, SolverSection, TimetableInstance
from app.solver.validator import hard_constraint_valid


def _copy(assignments: list[Assignment]) -> list[Assignment]:
    """Independent copy: new list AND new Assignment objects."""
    return [replace(a) for a in assignments]


def _position(assignments: list[Assignment], section_id: str) -> Optional[int]:
    for idx, a in enumerate(assignments):
        if a.section_id == section_id:
            return idx
    return None


def _accept(
    candidate: list[Assignment], instance: TimetableInstance
) -> Optional[list[Assignment]]:
    """The one gate every operator returns through."""
    return candidate if hard_constraint_valid(candidate, instance) else None


def _room_fits(section: SolverSection, room: SolverRoom) -> bool:
    return room.capacity >= section.enrollment_count and set(
        section.requires_equipment
    ).issubset(room.equipment)


def swap_timeslots(
    assignments: list[Assignment], s1_id: str, s2_id: str, instance: TimetableInstance
) -> Optional[list[Assignment]]:
    """
    Swap the timeslots of two sections; each keeps its own room.

    None if either section is unassigned/unknown, the ids are equal, the two
    already share a timeslot (nothing to swap), or the result violates any
    hard constraint (e.g. a room already used at the new time, instructor
    unavailable, a shared student).
    """
    if s1_id == s2_id:
        return None
    i1, i2 = _position(assignments, s1_id), _position(assignments, s2_id)
    if i1 is None or i2 is None:
        return None
    if assignments[i1].timeslot_id == assignments[i2].timeslot_id:
        return None

    new = _copy(assignments)
    new[i1].timeslot_id, new[i2].timeslot_id = (
        assignments[i2].timeslot_id,
        assignments[i1].timeslot_id,
    )
    return _accept(new, instance)


def move_section(
    assignments: list[Assignment],
    s_id: str,
    new_timeslot_id: int,
    new_room_id: str,
    instance: TimetableInstance,
) -> Optional[list[Assignment]]:
    """
    Move one section to (new_timeslot_id, new_room_id).

    None if the section is unassigned/unknown, the target equals its current
    placement, or the move violates any hard constraint (including an unknown
    timeslot or room id).
    """
    idx = _position(assignments, s_id)
    if idx is None:
        return None
    cur = assignments[idx]
    if cur.timeslot_id == new_timeslot_id and cur.room_id == new_room_id:
        return None

    new = _copy(assignments)
    new[idx].timeslot_id = new_timeslot_id
    new[idx].room_id = new_room_id
    return _accept(new, instance)


def swap_rooms(
    assignments: list[Assignment], s1_id: str, s2_id: str, instance: TimetableInstance
) -> Optional[list[Assignment]]:
    """
    Swap the rooms of two sections that share a timeslot.

    Valid only if each section's new room satisfies its capacity and
    equipment needs. None if the sections are unknown/equal, sit in different
    timeslots, already share a room, or the swap is otherwise invalid.
    """
    if s1_id == s2_id:
        return None
    i1, i2 = _position(assignments, s1_id), _position(assignments, s2_id)
    if i1 is None or i2 is None:
        return None
    a1, a2 = assignments[i1], assignments[i2]
    if a1.timeslot_id != a2.timeslot_id or a1.room_id == a2.room_id:
        return None

    # Cheap early exit on the swapped-in room's fit; the validator below is
    # still the authority on the final list.
    sections = {s.section_id: s for s in instance.sections}
    rooms = {r.room_id: r for r in instance.rooms}
    sec1, sec2 = sections.get(s1_id), sections.get(s2_id)
    room1, room2 = rooms.get(a1.room_id), rooms.get(a2.room_id)
    if None in (sec1, sec2, room1, room2):
        return None
    if not (_room_fits(sec1, room2) and _room_fits(sec2, room1)):
        return None

    new = _copy(assignments)
    new[i1].room_id, new[i2].room_id = a2.room_id, a1.room_id
    return _accept(new, instance)
