"""
CP-SAT hard-constraint feasibility engine.

Given a TimetableInstance this finds *any* assignment of every section to one
(timeslot, room) pair such that all hard constraints hold, or reports cleanly
that none exists. There is no objective here: soft-penalty minimisation is the
metaheuristic's job (stage 6), which starts from the feasible schedule this
module produces.

Efficiency rule -- domain pruning BEFORE variable creation
----------------------------------------------------------
Illegal (section, timeslot, room) combinations are never turned into
variables:

    valid_rooms(s) = rooms with capacity >= s.enrollment_count AND
                     all of s.requires_equipment present
    valid_slots(s) = timeslots in the section's instructor's
                     available_slot_ids (all timeslots if the section has
                     no instructor)

    x[s, t, r] exists  <=>  t in valid_slots(s)  and  r in valid_rooms(s)

Capacity, equipment and instructor availability are therefore enforced by
construction, not by constraints.

Hard constraints added on top of the pruned domain
--------------------------------------------------
1. Every section is assigned exactly once.
2. An instructor teaches at most one section per timeslot.
3. A room hosts at most one section per timeslot.
4. Two sections that share at least one student never occupy the same
   timeslot.

Contract: ``solve`` never raises for a solver outcome (INFEASIBLE / UNKNOWN /
bad input) and never runs unbounded -- ``max_time_in_seconds`` is always set.
"""
from __future__ import annotations

import itertools
import time
from collections import defaultdict
from typing import Optional

from ortools.sat.python import cp_model

from app.core.logging import log
from app.solver.types import (
    NO_INSTRUCTOR,
    Assignment,
    CPSATResult,
    TimetableInstance,
)

# Type aliases for readability
VarKey = tuple[str, int, str]  # (section_id, timeslot_id, room_id)


class Domains:
    """Pruned per-section domains. Lists keep the instance's own ordering."""

    __slots__ = ("valid_rooms", "valid_slots")

    def __init__(
        self,
        valid_rooms: dict[str, list[str]],
        valid_slots: dict[str, list[int]],
    ) -> None:
        self.valid_rooms = valid_rooms
        self.valid_slots = valid_slots


# ---------------------------------------------------------------------------
# Pre-processing helpers
# ---------------------------------------------------------------------------

def compute_domains(instance: TimetableInstance) -> Domains:
    """Compute valid_rooms(s) and valid_slots(s) for every section."""
    all_slot_ids = [t.slot_id for t in instance.timeslots]
    existing_slot_ids = set(all_slot_ids)
    availability = {
        i.instructor_id: set(i.available_slot_ids) for i in instance.instructors
    }

    valid_rooms: dict[str, list[str]] = {}
    valid_slots: dict[str, list[int]] = {}

    for s in instance.sections:
        needed = set(s.requires_equipment)
        valid_rooms[s.section_id] = [
            r.room_id
            for r in instance.rooms
            if r.capacity >= s.enrollment_count and needed.issubset(r.equipment)
        ]

        if s.instructor_id == NO_INSTRUCTOR:
            valid_slots[s.section_id] = list(all_slot_ids)
        else:
            # An unknown instructor id yields an empty domain (reported as
            # infeasible with an explicit message by solve()).
            allowed = availability.get(s.instructor_id, set())
            valid_slots[s.section_id] = [
                t.slot_id
                for t in instance.timeslots
                if t.slot_id in allowed and t.slot_id in existing_slot_ids
            ]

    return Domains(valid_rooms, valid_slots)


def co_enrolled_pairs(instance: TimetableInstance) -> list[tuple[str, str]]:
    """
    All unordered (section_a, section_b) pairs, a != b, that share at least
    one student. Enrollments pointing at unknown sections are ignored
    (that is a preflight concern, not a solver one). Sorted for a
    deterministic model.
    """
    known = {s.section_id for s in instance.sections}
    sections_of_student: dict[str, set[str]] = defaultdict(set)
    for e in instance.enrollments:
        if e.section_id in known:
            sections_of_student[e.student_id].add(e.section_id)

    pairs: set[tuple[str, str]] = set()
    for secs in sections_of_student.values():
        if len(secs) > 1:
            pairs.update(itertools.combinations(sorted(secs), 2))
    return sorted(pairs)


def _find_duplicates(ids) -> list:
    seen: set = set()
    dup: list = []
    for i in ids:
        if i in seen and i not in dup:
            dup.append(i)
        seen.add(i)
    return dup


def _validate_input(
    instance: TimetableInstance, time_limit: int, num_workers: int
) -> Optional[str]:
    """Return an error message if the call itself is malformed, else None."""
    if time_limit is None or time_limit <= 0:
        return f"time_limit must be a positive number of seconds (got {time_limit!r})"
    if num_workers is None or num_workers < 0:
        return f"num_workers must be >= 0 (got {num_workers!r}); 0 lets CP-SAT decide"
    for label, ids in (
        ("section", [s.section_id for s in instance.sections]),
        ("room", [r.room_id for r in instance.rooms]),
        ("timeslot", [t.slot_id for t in instance.timeslots]),
        ("instructor", [i.instructor_id for i in instance.instructors]),
    ):
        dups = _find_duplicates(ids)
        if dups:
            return f"duplicate {label} id(s) in instance: {dups[:5]}"
    return None


def _room_blocked_slots(instance: TimetableInstance) -> dict[str, set[int]]:
    """room_id -> set of timeslot ids that room is unavailable at.

    Populated by ``reoptimize.build_disruption_instance`` (stage 12) to mark
    a room "pre-occupied" by a fixed assignment during a disruption
    re-solve. Every room's blocked set is empty ([]) unless something
    explicitly set it, so this is a no-op for every pre-stage-12 instance.
    """
    return {r.room_id: set(r.blocked_slot_ids) for r in instance.rooms}


def _has_legal_combo(
    s, domains: Domains, blocked_by_room: dict[str, set[int]]
) -> bool:
    """Whether section ``s`` has at least one (timeslot, room) pair that is
    both in its pruned domain AND not blocked for that room at that slot."""
    slots = [t for t in domains.valid_slots[s.section_id] if t not in set(s.blocked_slot_ids)]
    rooms = domains.valid_rooms[s.section_id]
    if not slots or not rooms:
        return False
    for r in rooms:
        blocked = blocked_by_room.get(r)
        if not blocked:
            return True  # this room is never blocked -> any valid slot works
        if any(t not in blocked for t in slots):
            return True
    return False


def _empty_domain_report(
    instance: TimetableInstance,
    domains: Domains,
    blocked_by_room: Optional[dict[str, set[int]]] = None,
) -> list[str]:
    """One human-readable line per section that has no legal (slot, room)."""
    known_instructors = {i.instructor_id for i in instance.instructors}
    blocked_by_room = blocked_by_room or {}
    lines: list[str] = []
    for s in instance.sections:
        no_rooms = not domains.valid_rooms[s.section_id]
        no_slots = not domains.valid_slots[s.section_id]
        if no_rooms:
            lines.append(
                f"Section {s.section_id}: no room has capacity >= "
                f"{s.enrollment_count} with equipment {sorted(s.requires_equipment)}"
            )
        if no_slots:
            if s.instructor_id != NO_INSTRUCTOR and s.instructor_id not in known_instructors:
                lines.append(
                    f"Section {s.section_id}: instructor '{s.instructor_id}' "
                    "does not exist in the instance"
                )
            else:
                lines.append(
                    f"Section {s.section_id}: instructor '{s.instructor_id}' has "
                    "no available timeslot that exists in the instance"
                )
        elif not no_rooms and not _has_legal_combo(s, domains, blocked_by_room):
            # Individually each of valid_rooms/valid_slots is non-empty, but
            # every (timeslot, room) combination they form is blocked --
            # e.g. every room with capacity/equipment for this section is
            # already occupied (by a fixed assignment) at every slot the
            # instructor is available.
            lines.append(
                f"Section {s.section_id}: every room otherwise able to host it is "
                "already occupied (by a fixed assignment) at every timeslot its "
                "instructor is available"
            )
    return lines


# ---------------------------------------------------------------------------
# Model construction
# ---------------------------------------------------------------------------

def build_model(
    instance: TimetableInstance, domains: Optional[Domains] = None
) -> tuple[cp_model.CpModel, dict[VarKey, cp_model.IntVar]]:
    """
    Build the CP-SAT model. Returns (model, x) where x maps
    (section_id, slot_id, room_id) -> BoolVar and contains ONLY legal
    combinations.

    Precondition: every section has a non-empty domain (solve() checks this
    first; an empty domain would make ``AddExactlyOne([])`` trivially
    infeasible).
    """
    if domains is None:
        domains = compute_domains(instance)

    blocked_by_room = _room_blocked_slots(instance)

    model = cp_model.CpModel()
    x: dict[VarKey, cp_model.IntVar] = {}

    # Indexes filled while creating variables, so constraints 2-4 only ever
    # touch variables that exist (no scan of the full s x t x r product).
    vars_of_section: dict[str, list] = {}
    vars_by_instructor_slot: dict[tuple[str, int], list] = defaultdict(list)
    vars_by_room_slot: dict[tuple[str, int], list] = defaultdict(list)
    vars_by_section_slot: dict[tuple[str, int], list] = defaultdict(list)

    for s in instance.sections:
        sid = s.section_id
        section_vars: list = []
        section_blocked_slots = set(s.blocked_slot_ids)
        for t in domains.valid_slots[sid]:
            if t in section_blocked_slots:
                # This specific section must not be placed at t (stage 12
                # disruption re-solve: t is already occupied -- for one of
                # this section's own co-enrolled students -- by a fixed
                # assignment elsewhere).
                continue
            for r in domains.valid_rooms[sid]:
                if t in blocked_by_room.get(r, ()):
                    # r is pre-occupied at t by a fixed assignment (stage 12
                    # disruption re-solve) -- never a legal combo, so don't
                    # even create the variable.
                    continue
                v = model.NewBoolVar(f"x[{sid},{t},{r}]")
                x[(sid, t, r)] = v
                section_vars.append(v)
                vars_by_room_slot[(r, t)].append(v)
                vars_by_section_slot[(sid, t)].append(v)
                if s.instructor_id != NO_INSTRUCTOR:
                    vars_by_instructor_slot[(s.instructor_id, t)].append(v)
        vars_of_section[sid] = section_vars

    # Hard constraint 1 -- exactly one assignment per section.
    for s in instance.sections:
        model.AddExactlyOne(vars_of_section[s.section_id])

    # Hard constraint 2 -- no instructor double-booked.
    for group in vars_by_instructor_slot.values():
        if len(group) > 1:
            model.AddAtMostOne(group)

    # Hard constraint 3 -- no room double-booked.
    for group in vars_by_room_slot.values():
        if len(group) > 1:
            model.AddAtMostOne(group)

    # Hard constraint 4 -- co-enrolled sections never share a timeslot.
    for a, b in co_enrolled_pairs(instance):
        shared_slots = set(domains.valid_slots[a]) & set(domains.valid_slots[b])
        for t in sorted(shared_slots):
            va = vars_by_section_slot.get((a, t))
            vb = vars_by_section_slot.get((b, t))
            if va and vb:
                model.Add(cp_model.LinearExpr.Sum(va + vb) <= 1)

    return model, x


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def solve(instance: TimetableInstance, time_limit: int, num_workers: int) -> CPSATResult:
    """
    Find a hard-constraint-feasible timetable.

    Args:
        instance: the problem.
        time_limit: wall-clock cap in seconds for the CP-SAT search. Always
            applied, so the call cannot hang.
        num_workers: CP-SAT search workers (0 = let CP-SAT choose).

    Returns:
        CPSATResult. ``feasible`` is True only for CP-SAT status
        FEASIBLE/OPTIMAL. Otherwise ``feasible`` is False, ``assignments``
        is ``[]`` and ``message`` explains why. Never raises.
        ``solve_time_seconds`` is the wall time of the whole call
        (pruning + model build + search).
    """
    start = time.perf_counter()

    def _fail(status: str, message: str) -> CPSATResult:
        return CPSATResult(
            feasible=False,
            assignments=[],
            solve_time_seconds=time.perf_counter() - start,
            status=status,
            message=message,
        )

    try:
        bad_input = _validate_input(instance, time_limit, num_workers)
        if bad_input:
            return _fail("INVALID_INPUT", bad_input)

        domains = compute_domains(instance)
        blocked_by_room = _room_blocked_slots(instance)

        # A section with an empty domain can never be scheduled. Say so
        # precisely instead of handing CP-SAT an empty AddExactlyOne and
        # returning an unexplained INFEASIBLE.
        report = _empty_domain_report(instance, domains, blocked_by_room)
        if report:
            return _fail(
                "INFEASIBLE",
                "Infeasible before search: "
                f"{len(report)} problem(s) leave a section with no legal "
                "(timeslot, room). " + "; ".join(report[:10]),
            )

        model, x = build_model(instance, domains)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = float(time_limit)  # NEVER omit — live-demo hang prevention
        solver.parameters.num_search_workers = num_workers

        status = solver.Solve(model)
        status_name = solver.StatusName(status)

        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            chosen: dict[str, Assignment] = {}
            for (sid, t, r), var in x.items():
                if solver.BooleanValue(var):
                    chosen[sid] = Assignment(section_id=sid, timeslot_id=t, room_id=r)
            # Stable output order: same as the instance's section order.
            assignments = [
                chosen[s.section_id] for s in instance.sections if s.section_id in chosen
            ]
            return CPSATResult(
                feasible=True,
                assignments=assignments,
                solve_time_seconds=time.perf_counter() - start,
                status=status_name,
                message="",
            )

        if status == cp_model.INFEASIBLE:
            return _fail(
                status_name,
                "CP-SAT proved that no timetable satisfies all hard constraints "
                "(each section individually has legal options, but they cannot "
                "all be satisfied together: check instructor availability, room "
                "supply per timeslot, and co-enrolled sections).",
            )
        if status == cp_model.MODEL_INVALID:
            return _fail(status_name, f"CP-SAT rejected the model: {model.Validate()}")

        # UNKNOWN: time limit hit before a solution or an infeasibility proof.
        return _fail(
            status_name,
            f"No solution found and infeasibility not proven within the "
            f"{time_limit}s time limit; increase time_limit or simplify the instance.",
        )

    except Exception as exc:  # noqa: BLE001 - service boundary: never raise
        log.error("solver.cp_sat.error", error=str(exc), error_type=type(exc).__name__)
        return _fail("ERROR", f"Unexpected solver error: {type(exc).__name__}: {exc}")
