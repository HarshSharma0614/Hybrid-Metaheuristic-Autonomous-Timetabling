"""
Independent hard-constraint validator.

Written from first principles and intentionally sharing NO code with
``cp_sat.py`` (it does not import it). Its job is to catch bugs in the solver
itself -- a wrong domain-pruning rule, a missed constraint, a bad index --
and to gate every move made by the neighborhood operators.

Where it deliberately differs from the solver's formulation:
  * co-enrollment is checked student-first ("does any one student have two
    sections in the same timeslot?"), not as precomputed section pairs;
  * capacity, equipment and instructor availability are re-checked on the
    finished assignment, whereas the solver enforces them purely by pruning
    variable domains.

Every violation string starts with an UPPER_SNAKE category tag so callers
and tests can filter on it:

    UNASSIGNED, DUPLICATE_ASSIGNMENT, UNKNOWN_SECTION, UNKNOWN_ROOM,
    UNKNOWN_TIMESLOT, CAPACITY, EQUIPMENT, INSTRUCTOR_UNAVAILABLE,
    INSTRUCTOR_CONFLICT, ROOM_CONFLICT, STUDENT_CONFLICT
"""
from __future__ import annotations

from collections import Counter, defaultdict

from app.solver.types import NO_INSTRUCTOR, Assignment, TimetableInstance


def hard_constraint_violations(
    assignments: list[Assignment], instance: TimetableInstance
) -> list[str]:
    """Return one human-readable line per violated hard constraint ([] = valid)."""
    out: list[str] = []

    sections = {s.section_id: s for s in instance.sections}
    rooms = {r.room_id: r for r in instance.rooms}
    slot_ids = {t.slot_id for t in instance.timeslots}
    instructor_avail = {i.instructor_id: set(i.available_slot_ids) for i in instance.instructors}

    # ---- 1. every section assigned exactly once ------------------------
    times_assigned = Counter(a.section_id for a in assignments)
    for sid in sections:
        n = times_assigned.get(sid, 0)
        if n == 0:
            out.append(f"UNASSIGNED: section {sid} has no assignment")
        elif n > 1:
            out.append(f"DUPLICATE_ASSIGNMENT: section {sid} is assigned {n} times")
    for sid in times_assigned:
        if sid not in sections:
            out.append(f"UNKNOWN_SECTION: assignment refers to section {sid}, not in instance")

    # ---- per-assignment checks -----------------------------------------
    for a in assignments:
        sec = sections.get(a.section_id)
        room = rooms.get(a.room_id)
        slot_ok = a.timeslot_id in slot_ids

        if room is None:
            out.append(f"UNKNOWN_ROOM: section {a.section_id} placed in room {a.room_id}, not in instance")
        if not slot_ok:
            out.append(f"UNKNOWN_TIMESLOT: section {a.section_id} placed in timeslot {a.timeslot_id}, not in instance")
        if sec is None:
            continue  # already reported as UNKNOWN_SECTION

        if room is not None:
            if room.capacity < sec.enrollment_count:
                out.append(
                    f"CAPACITY: section {sec.section_id} has {sec.enrollment_count} "
                    f"students but room {room.room_id} seats {room.capacity}"
                )
            missing = sorted(set(sec.requires_equipment) - set(room.equipment))
            if missing:
                out.append(
                    f"EQUIPMENT: section {sec.section_id} needs {missing} "
                    f"which room {room.room_id} lacks"
                )

        if sec.instructor_id != NO_INSTRUCTOR:
            avail = instructor_avail.get(sec.instructor_id)
            if avail is None:
                out.append(
                    f"INSTRUCTOR_UNAVAILABLE: section {sec.section_id} names instructor "
                    f"{sec.instructor_id}, who is not in the instance"
                )
            elif a.timeslot_id not in avail:
                out.append(
                    f"INSTRUCTOR_UNAVAILABLE: instructor {sec.instructor_id} is not "
                    f"available in timeslot {a.timeslot_id} (section {sec.section_id})"
                )

    # ---- 2. instructor never in two places at once ---------------------
    by_instructor_slot: dict[tuple[str, int], set[str]] = defaultdict(set)
    for a in assignments:
        sec = sections.get(a.section_id)
        if sec is not None and sec.instructor_id != NO_INSTRUCTOR:
            by_instructor_slot[(sec.instructor_id, a.timeslot_id)].add(a.section_id)
    for (inst, slot), secs in sorted(by_instructor_slot.items()):
        if len(secs) > 1:
            out.append(
                f"INSTRUCTOR_CONFLICT: instructor {inst} teaches {sorted(secs)} "
                f"simultaneously in timeslot {slot}"
            )

    # ---- 3. room never hosting two sections at once --------------------
    by_room_slot: dict[tuple[str, int], set[str]] = defaultdict(set)
    for a in assignments:
        by_room_slot[(a.room_id, a.timeslot_id)].add(a.section_id)
    for (room_id, slot), secs in sorted(by_room_slot.items()):
        if len(secs) > 1:
            out.append(
                f"ROOM_CONFLICT: room {room_id} hosts {sorted(secs)} "
                f"simultaneously in timeslot {slot}"
            )

    # ---- 4. no student in two sections at the same time ----------------
    # Student-first: for each student, bucket their sections by the
    # timeslot(s) they were assigned; a bucket with 2+ sections is a clash.
    slots_of_section: dict[str, set[int]] = defaultdict(set)
    for a in assignments:
        slots_of_section[a.section_id].add(a.timeslot_id)

    sections_of_student: dict[str, set[str]] = defaultdict(set)
    for e in instance.enrollments:
        if e.section_id in sections:
            sections_of_student[e.student_id].add(e.section_id)

    clashes: dict[tuple[str, str, int], list[str]] = defaultdict(list)
    for student, secs in sections_of_student.items():
        bucket: dict[int, list[str]] = defaultdict(list)
        for sid in sorted(secs):
            for slot in slots_of_section.get(sid, ()):
                bucket[slot].append(sid)
        for slot, together in bucket.items():
            for i in range(len(together)):
                for j in range(i + 1, len(together)):
                    clashes[(together[i], together[j], slot)].append(student)
    for (sa, sb, slot), students in sorted(clashes.items()):
        students.sort()
        extra = f" (+{len(students) - 1} more)" if len(students) > 1 else ""
        out.append(
            f"STUDENT_CONFLICT: sections {sa} and {sb} share student "
            f"{students[0]}{extra} but are both in timeslot {slot}"
        )

    return out


def hard_constraint_valid(
    assignments: list[Assignment], instance: TimetableInstance
) -> bool:
    """True only if ``hard_constraint_violations`` finds nothing."""
    return len(hard_constraint_violations(assignments, instance)) == 0
