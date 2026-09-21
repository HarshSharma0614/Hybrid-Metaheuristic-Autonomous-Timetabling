"""
Plain-language explanations for the timetable.

Two entry points, both pure functions over the solver dataclasses (no DB, no
ORM, no CP-SAT model is built or solved here):

``explain_assignment``
    "Why is this section in this (timeslot, room)?"  It re-derives the
    candidate set the CP-SAT engine works from -- the same pruning rule as
    ``cp_sat.compute_domains`` (room capacity + required equipment,
    instructor availability), re-implemented here from the instance so this
    module shares no code with the engine -- and explains, using the actual
    room / instructor / section names, why the chosen pair is a valid
    candidate and why other options were excluded.

``explain_rejection``
    "What would break if a human forced this override?"  It applies the
    proposed assignment to a copy of the current schedule, runs
    ``validator.hard_constraint_violations`` on the result, and rewrites each
    *new* violation as a sentence.

Two honest limits worth knowing
-------------------------------
* Whether a *room* was free at some other timeslot, or whether an
  *instructor* was busy then, depends on the rest of the schedule, which a
  single ``Assignment`` does not carry. ``explain_assignment`` therefore takes
  an optional ``schedule`` argument (the full assignment list). With it, the
  explanation can say "no fitting room was free at Tuesday 10:00"; without
  it, it sticks to what the instance alone proves and says so.
* Every name shown comes from the instance (``SolverSection.code``,
  ``SolverRoom.code``, ``SolverInstructor.name``); when a label is missing the
  raw id is shown instead. Nothing here is a canned template that ignores the
  data -- change the instance and the text changes.
"""
from __future__ import annotations

import ast
import re
from collections import defaultdict
from typing import Optional

from app.solver.types import NO_INSTRUCTOR, Assignment, SolverRoom, SolverSection, TimetableInstance
from app.solver.validator import hard_constraint_violations

# How many entity names to spell out before collapsing to "and N more".
_MAX_LISTED = 4


# ---------------------------------------------------------------------------
# Labelling helpers
# ---------------------------------------------------------------------------

def _join(items: list[str], conj: str = "and") -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} {conj} {items[1]}"
    return ", ".join(items[:-1]) + f", {conj} {items[-1]}"


def _capped(items: list[str], limit: int = _MAX_LISTED) -> str:
    if len(items) <= limit:
        return _join(items)
    return _join(items[:limit] + [f"{len(items) - limit} more"])


def _plural(n: int, one: str, many: Optional[str] = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


class _Labels:
    """Index of the instance plus consistent human-readable labels."""

    def __init__(self, instance: TimetableInstance) -> None:
        self.instance = instance
        self.sections = {s.section_id: s for s in instance.sections}
        self.rooms = {r.room_id: r for r in instance.rooms}
        self.instructors = {i.instructor_id: i for i in instance.instructors}
        self.slots = {t.slot_id: t for t in instance.timeslots}

    def section(self, section_id: str) -> str:
        sec = self.sections.get(section_id)
        if sec is not None and sec.code:
            return f"{sec.code} (section {section_id})"
        return f"section {section_id}"

    def section_short(self, section_id: str) -> str:
        """Code only (falls back to the full label when there is no code).
        Used for repeat / secondary mentions inside one explanation; the
        subject section is always introduced with its full label."""
        sec = self.sections.get(section_id)
        if sec is not None and sec.code:
            return sec.code
        return self.section(section_id)

    def room(self, room_id: str) -> str:
        room = self.rooms.get(room_id)
        if room is not None and room.code:
            return room.code
        return f"room {room_id}"

    def instructor(self, instructor_id: str) -> str:
        instr = self.instructors.get(instructor_id)
        if instr is not None and instr.name:
            return instr.name
        return f"instructor {instructor_id}"

    def slot(self, slot_id: int) -> str:
        t = self.slots.get(slot_id)
        if t is None:
            return f"timeslot {slot_id}"
        return f"{t.day} {t.start_time[:5]}-{t.end_time[:5]}"

    def co_enrolled(self) -> dict[str, set[str]]:
        """section_id -> other section_ids sharing at least one student."""
        by_student: dict[str, set[str]] = defaultdict(set)
        for e in self.instance.enrollments:
            if e.section_id in self.sections:
                by_student[e.student_id].add(e.section_id)
        out: dict[str, set[str]] = defaultdict(set)
        for secs in by_student.values():
            for s in secs:
                out[s] |= secs - {s}
        return out


def _room_exclusion_reason(sec: SolverSection, room: SolverRoom) -> Optional[str]:
    """Why ``room`` cannot host ``sec`` (None if it can)."""
    reasons = []
    if room.capacity < sec.enrollment_count:
        reasons.append(f"seats only {room.capacity} for {sec.enrollment_count} students")
    missing = sorted(set(sec.requires_equipment) - set(room.equipment))
    if missing:
        reasons.append(f"lacks required equipment {_join(missing)}")
    return " and ".join(reasons) if reasons else None


# ---------------------------------------------------------------------------
# explain_assignment
# ---------------------------------------------------------------------------

def explain_assignment(
    assignment: Assignment,
    instance: TimetableInstance,
    schedule: Optional[list[Assignment]] = None,
) -> str:
    """
    Explain, in plain English and with the instance's real names, why
    ``assignment`` is (or is not) a valid placement for its section.

    Args:
        assignment: the (section, timeslot, room) to explain.
        instance: the problem data.
        schedule: OPTIONAL full assignment list this assignment belongs to.
            Needed to say anything about other timeslots being blocked by
            occupied rooms, busy instructors or student clashes; without it
            the explanation covers only instance-level facts.
    """
    lab = _Labels(instance)
    sec = lab.sections.get(assignment.section_id)
    if sec is None:
        return (
            f"Section {assignment.section_id} is not part of this timetable "
            "instance, so there is nothing to explain."
        )

    others = [a for a in (schedule or []) if a.section_id != sec.section_id]
    have_schedule = schedule is not None
    co = lab.co_enrolled().get(sec.section_id, set())

    # ---- the candidate set the CP-SAT engine would have considered -------
    valid_rooms = [r for r in instance.rooms if _room_exclusion_reason(sec, r) is None]
    excluded_rooms = [(r, _room_exclusion_reason(sec, r)) for r in instance.rooms]
    excluded_rooms = [(r, why) for r, why in excluded_rooms if why]

    if sec.instructor_id == NO_INSTRUCTOR:
        valid_slot_ids = [t.slot_id for t in instance.timeslots]
        instr = None
    else:
        instr = lab.instructors.get(sec.instructor_id)
        avail = set(instr.available_slot_ids) if instr else set()
        valid_slot_ids = [t.slot_id for t in instance.timeslots if t.slot_id in avail]

    chosen_room = lab.rooms.get(assignment.room_id)
    where = f"{lab.room(assignment.room_id)} at {lab.slot(assignment.timeslot_id)}"

    # ---- is the placement itself legitimate? ------------------------------
    problems: list[str] = []
    if chosen_room is None:
        problems.append(f"room {assignment.room_id} does not exist in the instance")
    else:
        why = _room_exclusion_reason(sec, chosen_room)
        if why:
            problems.append(f"{lab.room(chosen_room.room_id)} {why}")
    if assignment.timeslot_id not in lab.slots:
        problems.append(f"timeslot {assignment.timeslot_id} does not exist in the instance")
    elif sec.instructor_id != NO_INSTRUCTOR and assignment.timeslot_id not in valid_slot_ids:
        problems.append(f"{lab.instructor(sec.instructor_id)} is not available then")
    for a in others:
        if a.timeslot_id != assignment.timeslot_id:
            continue
        other = lab.sections.get(a.section_id)
        if a.room_id == assignment.room_id:
            problems.append(
                f"{lab.room(a.room_id)} is also assigned to {lab.section_short(a.section_id)}"
            )
        if other is not None and sec.instructor_id != NO_INSTRUCTOR and other.instructor_id == sec.instructor_id:
            problems.append(
                f"{lab.instructor(sec.instructor_id)} is also teaching {lab.section_short(a.section_id)}"
            )
        if a.section_id in co:
            problems.append(
                f"{lab.section_short(a.section_id)} shares students with it and meets at the same time"
            )

    if problems:
        return (
            f"{lab.section(sec.section_id)} is currently placed in {where}, but that "
            f"placement is NOT among the valid candidates: {'; '.join(problems)}. "
            "The CP-SAT engine would not have produced it, so it most likely came from a "
            f"manual override. {_alternatives_summary(sec, lab, valid_rooms, valid_slot_ids, others, co, have_schedule, assignment)}"
        )

    # ---- reasons this pair is a valid candidate ----------------------------
    reasons: list[str] = []

    # (1) room
    room = chosen_room
    assert room is not None  # problems == [] guarantees the room exists
    needs = sorted(sec.requires_equipment)
    room_bits = [f"{lab.room(room.room_id)} seats {room.capacity}, enough for its {sec.enrollment_count} students"]
    if needs:
        room_bits.append(f"it provides the required equipment ({_join(needs)})")
    binding = []
    lacking_equipment = [r for r, _ in excluded_rooms if set(needs) - set(r.equipment)]
    too_small = [r for r, _ in excluded_rooms if r.capacity < sec.enrollment_count]
    if len(valid_rooms) == 1:
        binding.append("it is the only room in the instance that fits")
    else:
        binding.append(
            f"it is one of {len(valid_rooms)} rooms that fit "
            f"({_capped([lab.room(r.room_id) for r in valid_rooms])})"
        )
    if lacking_equipment:
        binding.append(
            f"{_capped([lab.room(r.room_id) for r in lacking_equipment])} "
            f"{'was' if len(lacking_equipment) == 1 else 'were'} excluded because "
            f"{'it lacks' if len(lacking_equipment) == 1 else 'they lack'} the required equipment ({_join(needs)})"
        )
    if too_small:
        binding.append(
            f"{_capped([lab.room(r.room_id) + f' ({r.capacity} seats)' for r in too_small])} "
            f"{'was' if len(too_small) == 1 else 'were'} excluded for capacity "
            f"(need {sec.enrollment_count})"
        )
    text = "; ".join(room_bits) + "; " + "; ".join(binding)
    if have_schedule:
        text += f"; no other section uses {lab.room(room.room_id)} at {lab.slot(assignment.timeslot_id)}"
    reasons.append(text)

    # (2) instructor
    if sec.instructor_id == NO_INSTRUCTOR:
        reasons.append(
            "it has no instructor assigned, so instructor "
            "availability does not restrict its timeslot"
        )
    else:
        name = lab.instructor(sec.instructor_id)
        text = (
            f"{name}'s availability includes {lab.slot(assignment.timeslot_id)} "
            f"({_plural(len(valid_slot_ids), 'timeslot')} available out of {len(instance.timeslots)})"
        )
        if have_schedule:
            text += f", and {name} teaches no other section then"
        reasons.append(text)

    # (3) co-enrolled sections
    if not co:
        reasons.append("no other section shares a student with it, so there is no student clash to avoid")
    else:
        names = [lab.section_short(s) for s in sorted(co)]
        if have_schedule:
            slot_of = {a.section_id: a.timeslot_id for a in others}
            detail = [
                f"{lab.section_short(s)} at {lab.slot(slot_of[s])}" if s in slot_of else lab.section_short(s)
                for s in sorted(co)
            ]
            reasons.append(
                f"no co-enrolled section conflicts at {lab.slot(assignment.timeslot_id)}: the "
                f"{_plural(len(co), 'section')} sharing students with it "
                f"({_capped(detail)}) {'meets' if len(co) == 1 else 'all meet'} at {'another time' if len(co) == 1 else 'other times'}"
            )
        else:
            reasons.append(
                f"the {_plural(len(co), 'section')} sharing students with it "
                f"({_capped(names)}) must not meet at {lab.slot(assignment.timeslot_id)}; "
                "the engine forbids that pairing"
            )

    numbered = "; ".join(f"({i}) {r}" for i, r in enumerate(reasons, 1))
    out = f"{lab.section(sec.section_id)} was assigned {where} because: {numbered}."
    alt = _alternatives_summary(sec, lab, valid_rooms, valid_slot_ids, others, co, have_schedule, assignment)
    return f"{out} {alt}".strip()


def _alternatives_summary(
    sec: SolverSection,
    lab: _Labels,
    valid_rooms: list[SolverRoom],
    valid_slot_ids: list[int],
    others: list[Assignment],
    co: set[str],
    have_schedule: bool,
    assignment: Assignment,
) -> str:
    """What happened to the other timeslots / rooms."""
    parts: list[str] = []
    all_slot_ids = [t.slot_id for t in lab.instance.timeslots]

    if not valid_rooms:
        return "No room in the instance fits this section at all."

    # Slots removed by instructor availability alone.
    unavailable = [t for t in all_slot_ids if t not in set(valid_slot_ids)]
    if unavailable and sec.instructor_id != NO_INSTRUCTOR:
        parts.append(
            f"{_plural(len(unavailable), 'timeslot')} "
            f"({_capped([lab.slot(t) for t in unavailable])}) "
            f"{'was' if len(unavailable) == 1 else 'were'} excluded because "
            f"{lab.instructor(sec.instructor_id)} is unavailable"
        )

    other_slots = [t for t in valid_slot_ids if t != assignment.timeslot_id]
    if not other_slots:
        parts.append("no other timeslot was available to this section")
    elif not have_schedule:
        parts.append(
            f"{_plural(len(other_slots), 'other timeslot')} "
            f"({_capped([lab.slot(t) for t in other_slots])}) "
            f"{'is' if len(other_slots) == 1 else 'are'} also within the instructor's availability; "
            "whether a room was free at each depends on the rest of the schedule, "
            "which was not supplied"
        )
    else:
        by_slot: dict[int, list[Assignment]] = defaultdict(list)
        for a in others:
            by_slot[a.timeslot_id].append(a)
        sections = lab.sections

        instructor_busy: list[tuple[int, str]] = []
        student_clash: list[tuple[int, str]] = []
        no_room: list[int] = []
        still_open: list[int] = []
        for t in other_slots:
            here = by_slot.get(t, [])
            busy = [
                a.section_id for a in here
                if sec.instructor_id != NO_INSTRUCTOR
                and sections.get(a.section_id) is not None
                and sections[a.section_id].instructor_id == sec.instructor_id
            ]
            clash = [a.section_id for a in here if a.section_id in co]
            taken = {a.room_id for a in here}
            free = [r for r in valid_rooms if r.room_id not in taken]
            if busy:
                instructor_busy.append((t, busy[0]))
            elif clash:
                student_clash.append((t, clash[0]))
            elif not free:
                no_room.append(t)
            else:
                still_open.append(t)

        if no_room:
            fitting = _capped([lab.room(r.room_id) for r in valid_rooms])
            parts.append(
                f"{_plural(len(no_room), 'other timeslot')} "
                f"({_capped([lab.slot(t) for t in no_room])}) "
                f"{'was' if len(no_room) == 1 else 'were'} valid for the instructor but had no "
                f"fitting room available (every room that fits - {fitting} - was already in use)"
            )
        if instructor_busy:
            parts.append(
                f"{_plural(len(instructor_busy), 'timeslot')} "
                f"{'was' if len(instructor_busy) == 1 else 'were'} ruled out because "
                f"{lab.instructor(sec.instructor_id)} already teaches another section then "
                f"(e.g. {lab.section_short(instructor_busy[0][1])} at {lab.slot(instructor_busy[0][0])})"
            )
        if student_clash:
            parts.append(
                f"{_plural(len(student_clash), 'timeslot')} "
                f"{'was' if len(student_clash) == 1 else 'were'} ruled out by a student clash "
                f"(e.g. {lab.section_short(student_clash[0][1])} at {lab.slot(student_clash[0][0])} "
                "shares students with this section)"
            )
        if still_open:
            parts.append(
                f"{_plural(len(still_open), 'other timeslot')} "
                f"({_capped([lab.slot(t) for t in still_open])}) "
                f"{'also satisfies' if len(still_open) == 1 else 'also satisfy'} every hard "
                "constraint with a free fitting room, so the choice among them is a soft-preference "
                f"one" + _soft_note(sec, lab, assignment)
            )
    return (". ".join(p[0].upper() + p[1:] for p in parts) + ".") if parts else ""


def _soft_note(sec: SolverSection, lab: _Labels, assignment: Assignment) -> str:
    """Facts about the chosen pair relevant to the soft objectives."""
    bits = []
    instr = lab.instructors.get(sec.instructor_id)
    if instr is not None and instr.preferred_slot_ids:
        if assignment.timeslot_id in instr.preferred_slot_ids:
            bits.append(f"{lab.slot(assignment.timeslot_id)} is one of {lab.instructor(sec.instructor_id)}'s preferred slots")
        else:
            bits.append(f"{lab.slot(assignment.timeslot_id)} is available but not preferred by {lab.instructor(sec.instructor_id)}")
    room = lab.rooms.get(assignment.room_id)
    if room is not None:
        bits.append(f"the room wastes {room.capacity - sec.enrollment_count} seats")
    return f" ({'; '.join(bits)})" if bits else ""


# ---------------------------------------------------------------------------
# explain_rejection
# ---------------------------------------------------------------------------

def explain_rejection(
    proposed: Assignment,
    current_assignments: list[Assignment],
    instance: TimetableInstance,
) -> list[str]:
    """
    Plain-language list of the hard constraints a proposed override would
    break. ``[]`` means the override can be applied cleanly.

    ``proposed`` replaces the current assignment of ``proposed.section_id``
    (or is added, if that section is not yet assigned). The modified list is
    checked with ``validator.hard_constraint_violations``; violations that
    ALREADY exist in ``current_assignments`` and are unchanged by the
    override are not blamed on it, so an override is judged only on what it
    itself causes.
    """
    modified = [a for a in current_assignments if a.section_id != proposed.section_id]
    modified.append(proposed)

    before = hard_constraint_violations(current_assignments, instance)
    after = hard_constraint_violations(modified, instance)

    # Multiset difference: keep each violation that is new (or more frequent).
    remaining = defaultdict(int)
    for v in before:
        remaining[v] += 1
    caused: list[str] = []
    for v in after:
        if remaining[v] > 0:
            remaining[v] -= 1
        else:
            caused.append(v)

    lab = _Labels(instance)
    slot_of = {a.section_id: a.timeslot_id for a in modified}
    return [_humanize(v, lab, slot_of, proposed.section_id) for v in caused]


_ID = r"(\S+)"
_RULES: list[tuple[str, re.Pattern]] = [
    ("INSTRUCTOR_CONFLICT", re.compile(rf"^INSTRUCTOR_CONFLICT: instructor {_ID} teaches (\[.*\]) simultaneously in timeslot (-?\d+)$")),
    ("ROOM_CONFLICT", re.compile(rf"^ROOM_CONFLICT: room {_ID} hosts (\[.*\]) simultaneously in timeslot (-?\d+)$")),
    ("STUDENT_CONFLICT", re.compile(rf"^STUDENT_CONFLICT: sections {_ID} and {_ID} share student {_ID}(?: \(\+(\d+) more\))? but are both in timeslot (-?\d+)$")),
    ("CAPACITY", re.compile(rf"^CAPACITY: section {_ID} has (\d+) students but room {_ID} seats (\d+)$")),
    ("EQUIPMENT", re.compile(rf"^EQUIPMENT: section {_ID} needs (\[.*\]) which room {_ID} lacks$")),
    ("INSTRUCTOR_UNAVAILABLE", re.compile(rf"^INSTRUCTOR_UNAVAILABLE: instructor {_ID} is not available in timeslot (-?\d+) \(section {_ID}\)$")),
    ("INSTRUCTOR_UNKNOWN", re.compile(rf"^INSTRUCTOR_UNAVAILABLE: section {_ID} names instructor {_ID}, who is not in the instance$")),
    ("UNKNOWN_ROOM", re.compile(rf"^UNKNOWN_ROOM: section {_ID} placed in room {_ID}, not in instance$")),
    ("UNKNOWN_TIMESLOT", re.compile(rf"^UNKNOWN_TIMESLOT: section {_ID} placed in timeslot (-?\d+), not in instance$")),
    ("UNKNOWN_SECTION", re.compile(rf"^UNKNOWN_SECTION: assignment refers to section {_ID}, not in instance$")),
    ("UNASSIGNED", re.compile(rf"^UNASSIGNED: section {_ID} has no assignment$")),
    ("DUPLICATE_ASSIGNMENT", re.compile(rf"^DUPLICATE_ASSIGNMENT: section {_ID} is assigned (\d+) times$")),
]


def _humanize(raw: str, lab: _Labels, slot_of: dict[str, int], focus: str) -> str:
    """Rewrite one validator line as a sentence; fall back to the raw line
    (never drop a violation) if its format is not recognised."""
    for tag, pattern in _RULES:
        m = pattern.match(raw)
        if not m:
            continue
        g = m.groups()

        if tag == "INSTRUCTOR_CONFLICT":
            instructor, secs, slot = g[0], ast.literal_eval(g[1]), int(g[2])
            rivals = [s for s in secs if s != focus]
            if focus in secs and rivals:
                return (
                    f"This would double-book {lab.instructor(instructor)}, who already teaches "
                    f"{_join([lab.section(s) for s in rivals])} at {lab.slot(slot)}."
                )
            return (
                f"{lab.instructor(instructor)} would teach {_join([lab.section(s) for s in secs])} "
                f"at the same time ({lab.slot(slot)})."
            )
        if tag == "ROOM_CONFLICT":
            room, secs, slot = g[0], ast.literal_eval(g[1]), int(g[2])
            rivals = [s for s in secs if s != focus]
            if focus in secs and rivals:
                return (
                    f"{lab.room(room)} is already assigned to "
                    f"{_join([lab.section(s) for s in rivals])} at {lab.slot(slot)}."
                )
            return (
                f"{lab.room(room)} would host {_join([lab.section(s) for s in secs])} "
                f"at the same time ({lab.slot(slot)})."
            )
        if tag == "STUDENT_CONFLICT":
            a, b, student, extra, slot = g[0], g[1], g[2], g[3], int(g[4])
            who = f"student {student}" + (f" and {extra} more" if extra else "")
            return (
                f"{lab.section(a)} and {lab.section(b)} share {who} but would both meet at "
                f"{lab.slot(slot)}, so they could not attend both."
            )
        if tag == "CAPACITY":
            sid, n, room, cap = g[0], g[1], g[2], g[3]
            return f"{lab.room(room)} seats only {cap}, but {lab.section(sid)} has {n} enrolled students."
        if tag == "EQUIPMENT":
            sid, needs, room = g[0], ast.literal_eval(g[1]), g[2]
            return f"{lab.section(sid)} needs {_join(needs)} equipment, which {lab.room(room)} does not have."
        if tag == "INSTRUCTOR_UNAVAILABLE":
            instructor, slot, sid = g[0], int(g[1]), g[2]
            return (
                f"{lab.instructor(instructor)} is not available at {lab.slot(slot)}, "
                f"so cannot teach {lab.section(sid)} then."
            )
        if tag == "INSTRUCTOR_UNKNOWN":
            return f"{lab.section(g[0])} names instructor {g[1]}, who does not exist in the instance."
        if tag == "UNKNOWN_ROOM":
            return f"Room {g[1]} does not exist, so {lab.section(g[0])} cannot be placed there."
        if tag == "UNKNOWN_TIMESLOT":
            return f"Timeslot {g[1]} does not exist, so {lab.section(g[0])} cannot be placed there."
        if tag == "UNKNOWN_SECTION":
            return f"Section {g[0]} is not part of this timetable."
        if tag == "UNASSIGNED":
            return f"{lab.section(g[0])} would be left without a timeslot and room."
        if tag == "DUPLICATE_ASSIGNMENT":
            return f"{lab.section(g[0])} would be assigned {g[1]} times instead of once."
    return raw
