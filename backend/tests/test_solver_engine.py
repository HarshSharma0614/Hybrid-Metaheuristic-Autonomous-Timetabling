"""
Stage 5 tests: CP-SAT solver, independent validator, neighborhood operators.

Self-contained and fast: instances are built straight from the synthetic CSV
files (no database). The DB->solver bridge is tested separately in
test_instance_builder.py.

Sections
--------
1. Spec acceptance   - solve() on synthetic_tiny
2. Infeasible inputs - clean return, never a hang or an exception
3. Domain pruning    - illegal (s, t, r) combinations never become variables
4. Validator         - each violation type is really detected (negative tests)
5. Brute-force check - solver vs. exhaustive search on small random instances
6. Neighborhood      - swap_timeslots / move_section / swap_rooms
7. synthetic_medium  - larger sanity/scale check
"""
from __future__ import annotations

import copy
import itertools
import random
import time
from collections import Counter

import pytest

from app.solver import cp_sat
from app.solver.cp_sat import build_model, co_enrolled_pairs, solve
from app.solver.neighborhood import move_section, swap_rooms, swap_timeslots
from app.solver.types import (
    Assignment,
    CPSATResult,
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from app.solver.validator import hard_constraint_valid, hard_constraint_violations

from tests.solver_helpers import MEDIUM, TINY, load_instance_from_csv

TIME_LIMIT = 30
WORKERS = 4


# ---------------------------------------------------------------------------
# Fixtures / small builders
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def tiny() -> TimetableInstance:
    return load_instance_from_csv(TINY)


@pytest.fixture(scope="module")
def medium() -> TimetableInstance:
    return load_instance_from_csv(MEDIUM)


@pytest.fixture(scope="module")
def tiny_result(tiny) -> CPSATResult:
    return solve(tiny, time_limit=TIME_LIMIT, num_workers=WORKERS)


@pytest.fixture(scope="module")
def medium_result(medium) -> CPSATResult:
    return solve(medium, time_limit=TIME_LIMIT, num_workers=WORKERS)


def mini(sections, rooms, instructors, n_slots, enrollments=()) -> TimetableInstance:
    """
    Compact hand-built instance.
      sections:    (id, instructor_id, enrollment_count, [equipment])
      rooms:       (id, capacity, [equipment])
      instructors: {instructor_id: [available slot ids]}
      enrollments: (student_id, section_id)
    Timeslots are 1..n_slots.
    """
    return TimetableInstance(
        sections=[SolverSection(i, f"c-{i}", ins, n, list(eq)) for i, ins, n, eq in sections],
        rooms=[SolverRoom(i, cap, list(eq)) for i, cap, eq in rooms],
        instructors=[SolverInstructor(i, list(sl)) for i, sl in instructors.items()],
        timeslots=[SolverTimeSlot(t, "Mon", f"{7 + t:02d}:00:00", f"{8 + t:02d}:00:00") for t in range(1, n_slots + 1)],
        enrollments=[SolverEnrollment(st, se) for st, se in enrollments],
    )


def tags(violations: list[str]) -> set[str]:
    return {v.split(":", 1)[0] for v in violations}


# ===========================================================================
# 1. Spec acceptance: synthetic_tiny
# ===========================================================================

def test_tiny_solves_feasibly_and_fast(tiny, tiny_result):
    assert tiny_result.feasible is True
    assert tiny_result.status in ("FEASIBLE", "OPTIMAL")
    assert tiny_result.message == ""
    assert tiny_result.solve_time_seconds < 10
    assert len(tiny_result.assignments) == len(tiny.sections)


def test_tiny_every_section_exactly_once(tiny, tiny_result):
    counts = Counter(a.section_id for a in tiny_result.assignments)
    assert set(counts) == {s.section_id for s in tiny.sections}
    assert all(n == 1 for n in counts.values())


def test_tiny_no_instructor_or_room_double_booking(tiny, tiny_result):
    """Checked directly here, not via the validator, so this test stands alone."""
    instructor_of = {s.section_id: s.instructor_id for s in tiny.sections}
    by_instructor_slot = Counter(
        (instructor_of[a.section_id], a.timeslot_id) for a in tiny_result.assignments
    )
    by_room_slot = Counter((a.room_id, a.timeslot_id) for a in tiny_result.assignments)
    assert max(by_instructor_slot.values()) == 1, by_instructor_slot
    assert max(by_room_slot.values()) == 1, by_room_slot


def test_tiny_co_enrolled_sections_never_overlap(tiny, tiny_result):
    pairs = co_enrolled_pairs(tiny)
    assert pairs, "synthetic_tiny is expected to contain co-enrolled sections"
    slot_of = {a.section_id: a.timeslot_id for a in tiny_result.assignments}
    for a, b in pairs:
        assert slot_of[a] != slot_of[b], f"{a} and {b} share a student but overlap"


def test_tiny_validator_reports_no_violations(tiny, tiny_result):
    assert hard_constraint_violations(tiny_result.assignments, tiny) == []
    assert hard_constraint_valid(tiny_result.assignments, tiny) is True


def test_solve_does_not_mutate_instance(tiny):
    before = copy.deepcopy(tiny)
    solve(tiny, time_limit=TIME_LIMIT, num_workers=1)
    assert tiny == before


# ===========================================================================
# 2. Infeasible / malformed inputs: clean return, no hang, no exception
# ===========================================================================

def test_infeasible_equipment_no_room_has(tiny):
    """Spec case: one section requires equipment that no room provides."""
    inst = copy.deepcopy(tiny)
    inst.sections[0].requires_equipment = ["quantum-flux-capacitor"]

    t0 = time.perf_counter()
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    wall = time.perf_counter() - t0

    assert res.feasible is False
    assert res.assignments == []
    assert res.status == "INFEASIBLE"
    assert inst.sections[0].section_id in res.message
    assert "quantum-flux-capacitor" in res.message
    assert wall < 5, "infeasible input must return promptly, not run to the time limit"


def test_infeasible_capacity_exceeds_every_room(tiny):
    inst = copy.deepcopy(tiny)
    inst.sections[0].enrollment_count = 10_000
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is False and res.assignments == []
    assert res.status == "INFEASIBLE"


def test_infeasible_proven_by_cpsat_itself_instructor_clash():
    """Every section has legal options individually, but the instructor has
    only one slot for two sections: CP-SAT has to prove infeasibility."""
    inst = mini(
        sections=[("a", "p", 5, []), ("b", "p", 5, [])],
        rooms=[("R1", 10, []), ("R2", 10, [])],
        instructors={"p": [1]},
        n_slots=3,
    )
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is False and res.assignments == []
    assert res.status == "INFEASIBLE"
    assert "CP-SAT proved" in res.message


def test_infeasible_room_supply():
    inst = mini(
        sections=[("a", "p1", 5, []), ("b", "p2", 5, [])],
        rooms=[("R1", 10, [])],
        instructors={"p1": [1], "p2": [1]},
        n_slots=1,
    )
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is False and res.status == "INFEASIBLE"


def test_infeasible_co_enrolled_with_single_slot():
    inst = mini(
        sections=[("a", "p1", 5, []), ("b", "p2", 5, [])],
        rooms=[("R1", 10, []), ("R2", 10, [])],
        instructors={"p1": [1], "p2": [1]},
        n_slots=1,
        enrollments=[("stu", "a"), ("stu", "b")],
    )
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is False and res.status == "INFEASIBLE"
    # ...and is feasible again once the students no longer overlap:
    inst.enrollments = [SolverEnrollment("stu", "a"), SolverEnrollment("stu2", "b")]
    assert solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS).feasible is True


def test_infeasible_unknown_instructor_reports_it():
    inst = mini(
        sections=[("a", "ghost", 5, [])],
        rooms=[("R1", 10, [])],
        instructors={"p": [1]},
        n_slots=1,
    )
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is False
    assert "ghost" in res.message


def test_section_without_instructor_can_use_any_slot():
    inst = mini(
        sections=[("a", "", 5, [])],
        rooms=[("R1", 10, [])],
        instructors={},
        n_slots=2,
    )
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert res.feasible is True
    assert hard_constraint_valid(res.assignments, inst)


def test_empty_instance_is_trivially_feasible():
    res = solve(TimetableInstance(), time_limit=TIME_LIMIT, num_workers=1)
    assert res.feasible is True and res.assignments == []


@pytest.mark.parametrize(
    "time_limit,workers",
    [(0, 4), (-5, 4), (10, -1)],
)
def test_invalid_call_arguments_return_cleanly(tiny, time_limit, workers):
    res = solve(tiny, time_limit=time_limit, num_workers=workers)
    assert res.feasible is False
    assert res.status == "INVALID_INPUT"
    assert res.assignments == []


def test_duplicate_ids_return_cleanly(tiny):
    inst = copy.deepcopy(tiny)
    inst.rooms.append(copy.deepcopy(inst.rooms[0]))
    res = solve(inst, time_limit=TIME_LIMIT, num_workers=1)
    assert res.feasible is False and res.status == "INVALID_INPUT"
    assert "duplicate room" in res.message


class _SpySolver(cp_sat.cp_model.CpSolver):
    """Real solver that records the parameters solve() configured."""

    last_params = None

    def Solve(self, model, *a, **kw):
        type(self).last_params = (
            self.parameters.max_time_in_seconds,
            self.parameters.num_search_workers,
        )
        return super().Solve(model, *a, **kw)


def test_time_limit_and_workers_are_always_configured(tiny, monkeypatch):
    """The 'never omit max_time_in_seconds' rule: verify what CP-SAT is given."""
    monkeypatch.setattr(cp_sat.cp_model, "CpSolver", _SpySolver)
    solve(tiny, time_limit=7, num_workers=3)
    assert _SpySolver.last_params == (7.0, 3)


def test_unknown_status_is_reported_not_raised(tiny, monkeypatch):
    """Time limit hit with no answer (status UNKNOWN) -> clean infeasible result."""

    class _Timeout(cp_sat.cp_model.CpSolver):
        def Solve(self, model, *a, **kw):
            return cp_sat.cp_model.UNKNOWN

    monkeypatch.setattr(cp_sat.cp_model, "CpSolver", _Timeout)
    res = solve(tiny, time_limit=2, num_workers=1)
    assert res.feasible is False and res.assignments == []
    assert res.status == "UNKNOWN"
    assert "2s time limit" in res.message


def test_unexpected_internal_error_is_contained(tiny, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cp_sat, "build_model", boom)
    res = solve(tiny, time_limit=2, num_workers=1)
    assert res.feasible is False and res.status == "ERROR"
    assert "kaboom" in res.message


# ===========================================================================
# 3. Domain pruning: illegal combinations never become variables
# ===========================================================================

@pytest.mark.parametrize("which", ["tiny", "medium"])
def test_variables_exist_only_for_legal_combinations(which, request):
    inst = request.getfixturevalue(which)
    _model, x = build_model(inst)

    sections = {s.section_id: s for s in inst.sections}
    rooms = {r.room_id: r for r in inst.rooms}
    avail = {i.instructor_id: set(i.available_slot_ids) for i in inst.instructors}

    # Every variable is legal (re-derived here, not via compute_domains)...
    for (sid, t, rid) in x:
        s, r = sections[sid], rooms[rid]
        assert r.capacity >= s.enrollment_count
        assert set(s.requires_equipment) <= set(r.equipment)
        assert t in avail[s.instructor_id]

    # ...and every legal combination has a variable (nothing over-pruned).
    expected = {
        (s.section_id, t.slot_id, r.room_id)
        for s in inst.sections
        for t in inst.timeslots
        for r in inst.rooms
        if r.capacity >= s.enrollment_count
        and set(s.requires_equipment) <= set(r.equipment)
        and t.slot_id in avail[s.instructor_id]
    }
    assert set(x) == expected
    assert len(x) < len(inst.sections) * len(inst.timeslots) * len(inst.rooms)


def test_specific_illegal_combinations_have_no_variable(tiny):
    _model, x = build_model(tiny)
    lab_section = next(s for s in tiny.sections if s.requires_equipment)
    lab_room = next(r for r in tiny.rooms if "lab" in r.equipment)
    plain_room = next(r for r in tiny.rooms if "lab" not in r.equipment)
    assert not any(k[0] == lab_section.section_id and k[2] == plain_room.room_id for k in x)
    assert any(k[0] == lab_section.section_id and k[2] == lab_room.room_id for k in x)

    # Instructor with restricted availability never gets an unavailable slot.
    carol = next(i for i in tiny.instructors if len(i.available_slot_ids) < len(tiny.timeslots))
    banned = {t.slot_id for t in tiny.timeslots} - set(carol.available_slot_ids)
    carol_sections = {s.section_id for s in tiny.sections if s.instructor_id == carol.instructor_id}
    assert not any(k[0] in carol_sections and k[1] in banned for k in x)


def test_co_enrolled_pairs_helper():
    inst = mini(
        sections=[("a", "p", 1, []), ("b", "p", 1, []), ("c", "p", 1, [])],
        rooms=[("R", 5, [])],
        instructors={"p": [1]},
        n_slots=1,
        enrollments=[
            ("s1", "a"), ("s1", "b"), ("s1", "b"),  # duplicate row must not matter
            ("s2", "b"), ("s2", "c"),
            ("s3", "ghost"), ("s3", "a"),           # unknown section is ignored
        ],
    )
    assert co_enrolled_pairs(inst) == [("a", "b"), ("b", "c")]


# ===========================================================================
# 4. Validator: every violation type is actually detected
# ===========================================================================

def _validator_world():
    inst = mini(
        sections=[
            ("s1", "p1", 20, []),
            ("s2", "p3", 5, []),
            ("s3", "p1", 20, ["lab"]),
            ("s4", "p2", 20, []),
        ],
        rooms=[("A", 30, []), ("B", 10, []), ("C", 30, []), ("LAB", 30, ["lab"])],
        instructors={"p1": [1, 2, 3], "p2": [1, 2], "p3": [1, 2, 3]},
        n_slots=3,
        enrollments=[("stu", "s1"), ("stu", "s2")],  # s1/s2 co-enrolled
    )
    good = [
        Assignment("s1", 1, "A"),
        Assignment("s2", 2, "A"),
        Assignment("s3", 2, "LAB"),
        Assignment("s4", 1, "LAB"),
    ]
    return inst, good


def _replace(good, section_id, slot=None, room=None):
    out = []
    for a in good:
        if a.section_id == section_id:
            a = Assignment(a.section_id, slot if slot is not None else a.timeslot_id, room or a.room_id)
        out.append(a)
    return out


def test_validator_accepts_the_known_good_assignment():
    inst, good = _validator_world()
    assert hard_constraint_violations(good, inst) == []
    assert hard_constraint_valid(good, inst) is True


@pytest.mark.parametrize(
    "expected_tag,mutate",
    [
        ("UNASSIGNED", lambda g: [a for a in g if a.section_id != "s4"]),
        ("DUPLICATE_ASSIGNMENT", lambda g: g + [Assignment("s4", 2, "C")]),
        ("UNKNOWN_SECTION", lambda g: g + [Assignment("ghost", 1, "C")]),
        ("UNKNOWN_ROOM", lambda g: _replace(g, "s2", room="NOPE")),
        ("UNKNOWN_TIMESLOT", lambda g: _replace(g, "s2", slot=99)),
        ("CAPACITY", lambda g: _replace(g, "s1", room="B")),
        ("EQUIPMENT", lambda g: _replace(g, "s3", slot=3, room="A")),
        ("INSTRUCTOR_UNAVAILABLE", lambda g: _replace(g, "s4", slot=3, room="LAB")),
        ("INSTRUCTOR_CONFLICT", lambda g: _replace(g, "s1", slot=2, room="C")),
        ("ROOM_CONFLICT", lambda g: _replace(g, "s4", slot=2, room="LAB")),
        ("STUDENT_CONFLICT", lambda g: _replace(g, "s2", slot=1, room="B")),
    ],
)
def test_validator_detects_each_violation_type(expected_tag, mutate):
    inst, good = _validator_world()
    bad = mutate(good)
    violations = hard_constraint_violations(bad, inst)
    assert expected_tag in tags(violations), violations
    assert hard_constraint_valid(bad, inst) is False


def test_validator_isolated_violations_are_exact():
    """Where a mutation can trigger one rule only, no other rule fires."""
    inst, good = _validator_world()
    assert tags(hard_constraint_violations(_replace(good, "s1", room="B"), inst)) == {"CAPACITY"}
    assert tags(hard_constraint_violations(_replace(good, "s3", slot=3, room="A"), inst)) == {"EQUIPMENT"}
    assert tags(hard_constraint_violations(_replace(good, "s4", slot=3, room="LAB"), inst)) == {"INSTRUCTOR_UNAVAILABLE"}
    assert tags(hard_constraint_violations(_replace(good, "s2", slot=1, room="B"), inst)) == {"STUDENT_CONFLICT"}


def test_validator_does_not_import_the_solver():
    """Independence guard: validator must not import cp_sat (checked via AST)."""
    import ast

    import app.solver.validator as v

    with open(v.__file__) as fh:
        tree = ast.parse(fh.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(f"{node.module}.{a.name}" for a in node.names)
    assert not any("cp_sat" in name for name in imported), imported
    assert not hasattr(v, "co_enrolled_pairs") and not hasattr(v, "compute_domains")


# ===========================================================================
# 5. Brute-force cross-check on small random instances
# ===========================================================================

def _random_instance(rng: random.Random) -> TimetableInstance:
    n_slots = rng.randint(2, 3)
    rooms = [
        (f"R{i}", rng.choice([15, 20, 30]), ["lab"] if rng.random() < 0.5 else [])
        for i in range(rng.randint(1, 3))
    ]
    instructors = {
        f"p{i}": rng.sample(range(1, n_slots + 1), rng.randint(1, n_slots))
        for i in range(rng.randint(1, 3))
    }
    sections = [
        (f"s{i}", rng.choice(list(instructors)), rng.choice([5, 10, 15, 25]),
         ["lab"] if rng.random() < 0.2 else [])
        for i in range(rng.randint(2, 4))
    ]
    enrollments = [
        (f"stu{k}", sec[0])
        for k in range(rng.randint(0, 3))
        for sec in rng.sample(sections, rng.randint(1, 2))
    ]
    return mini(sections, rooms, instructors, n_slots, enrollments)


def _brute_force_feasible(inst: TimetableInstance) -> bool:
    """Exhaustively try EVERY (slot, room) per section -- including combinations
    the solver prunes -- and ask the independent validator."""
    options = [
        [(t.slot_id, r.room_id) for t in inst.timeslots for r in inst.rooms]
        for _ in inst.sections
    ]
    for combo in itertools.product(*options):
        candidate = [
            Assignment(s.section_id, t, r) for s, (t, r) in zip(inst.sections, combo)
        ]
        if hard_constraint_valid(candidate, inst):
            return True
    return False


def test_solver_agrees_with_exhaustive_search_on_random_instances():
    rng = random.Random(20240605)
    feasible_seen = infeasible_seen = 0
    for _ in range(150):
        inst = _random_instance(rng)
        res = solve(inst, time_limit=TIME_LIMIT, num_workers=1)
        expected = _brute_force_feasible(inst)
        assert res.feasible == expected, (
            f"solver said feasible={res.feasible} ({res.status}) but exhaustive "
            f"search says {expected} for {inst}"
        )
        if res.feasible:
            feasible_seen += 1
            assert hard_constraint_valid(res.assignments, inst)
        else:
            infeasible_seen += 1
    # The check is only meaningful if it exercised both outcomes.
    assert feasible_seen >= 20 and infeasible_seen >= 20, (feasible_seen, infeasible_seen)


# ===========================================================================
# 6. Neighborhood operators
# ===========================================================================

def _snapshot(assignments):
    return [(a.section_id, a.timeslot_id, a.room_id) for a in assignments]


def _roomy():
    """Two independent sections, generous rooms: most moves are legal."""
    inst = mini(
        sections=[("a", "i1", 10, []), ("b", "i2", 10, [])],
        rooms=[("R1", 30, []), ("R2", 30, [])],
        instructors={"i1": [1, 2], "i2": [1, 2]},
        n_slots=2,
    )
    return inst


def test_swap_timeslots_valid_swap():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 2, "R2")]
    out = swap_timeslots(good, "a", "b", inst)
    assert out is not None
    assert _snapshot(out) == [("a", 2, "R1"), ("b", 1, "R2")]
    assert hard_constraint_valid(out, inst)


def test_swap_timeslots_rejects_invalid_and_degenerate():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 2, "R2")]

    # Instructor i1 only available in slot 1: swap would put 'a' in slot 2.
    restricted = _roomy()
    restricted.instructors[0].available_slot_ids = [1]
    assert swap_timeslots(good, "a", "b", restricted) is None

    assert swap_timeslots(good, "a", "a", inst) is None          # same section
    assert swap_timeslots(good, "a", "nope", inst) is None       # unknown section
    same_slot = [Assignment("a", 1, "R1"), Assignment("b", 1, "R2")]
    assert swap_timeslots(same_slot, "a", "b", inst) is None     # no-op


def test_swap_timeslots_rejects_room_conflict_after_swap():
    """Swapping timeslots keeps each section's room, so a swap can collide
    with a third section already using that room at the new time."""
    inst = mini(
        sections=[("a", "i1", 5, []), ("b", "i2", 5, []), ("c", "i3", 5, [])],
        rooms=[("R1", 30, []), ("R2", 30, [])],
        instructors={"i1": [1, 2], "i2": [1, 2], "i3": [1, 2]},
        n_slots=2,
    )
    start = [Assignment("a", 1, "R1"), Assignment("b", 2, "R1"), Assignment("c", 1, "R2")]
    assert hard_constraint_valid(start, inst)

    # a<->b: a moves to slot 2 in R1 (b vacates it), b to slot 1 in R1 (a vacates it): fine.
    assert swap_timeslots(start, "a", "b", inst) is not None
    # b<->c: b would land in slot 1 in R1, where a still sits: room conflict.
    assert swap_timeslots(start, "b", "c", inst) is None


def test_move_section_valid_and_invalid():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 1, "R2")]

    out = move_section(good, "a", 2, "R2", inst)
    assert out is not None and _snapshot(out) == [("a", 2, "R2"), ("b", 1, "R2")]

    assert move_section(good, "a", 1, "R2", inst) is None        # room conflict with b
    assert move_section(good, "a", 1, "R1", inst) is None        # unchanged -> no move
    assert move_section(good, "a", 2, "NOPE", inst) is None      # unknown room
    assert move_section(good, "a", 99, "R1", inst) is None       # unknown timeslot
    assert move_section(good, "zzz", 2, "R1", inst) is None      # unknown section


def test_move_section_respects_capacity_equipment_and_availability():
    inst = mini(
        sections=[("a", "i1", 20, ["lab"])],
        rooms=[("SMALL", 5, ["lab"]), ("BIG", 40, []), ("LAB", 40, ["lab"])],
        instructors={"i1": [1, 2]},
        n_slots=3,
    )
    good = [Assignment("a", 1, "LAB")]
    assert move_section(good, "a", 2, "SMALL", inst) is None     # capacity
    assert move_section(good, "a", 2, "BIG", inst) is None       # equipment
    assert move_section(good, "a", 3, "LAB", inst) is None       # instructor unavailable
    assert move_section(good, "a", 2, "LAB", inst) is not None


def test_swap_rooms_valid_swap():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 1, "R2")]
    out = swap_rooms(good, "a", "b", inst)
    assert out is not None and _snapshot(out) == [("a", 1, "R2"), ("b", 1, "R1")]


def test_swap_rooms_rejects_unfit_rooms_and_degenerate():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 1, "R2")]

    # capacity: a (20 students) would land in a 10-seat room
    small = _roomy()
    small.sections[0].enrollment_count = 20
    small.rooms[1].capacity = 10
    assert swap_rooms(good, "a", "b", small) is None

    # equipment: a needs lab, only R1 has it
    equip = _roomy()
    equip.sections[0].requires_equipment = ["lab"]
    equip.rooms[0].equipment = ["lab"]
    assert swap_rooms(good, "a", "b", equip) is None

    # different timeslots -> not swappable
    apart = [Assignment("a", 1, "R1"), Assignment("b", 2, "R2")]
    assert swap_rooms(apart, "a", "b", inst) is None
    assert swap_rooms(good, "a", "a", inst) is None
    assert swap_rooms(good, "a", "nope", inst) is None


def test_operators_do_not_mutate_input_or_alias_results():
    inst = _roomy()
    good = [Assignment("a", 1, "R1"), Assignment("b", 1, "R2")]
    before = _snapshot(good)
    original_objects = list(good)

    out = swap_rooms(good, "a", "b", inst)
    assert _snapshot(good) == before
    assert good == original_objects and all(x is y for x, y in zip(good, original_objects))
    # New list AND new Assignment objects: mutating the result can't touch the input.
    assert out is not good
    assert all(o is not g for o in out for g in good)
    out[0].room_id = "MUTATED"
    assert _snapshot(good) == before


def test_operators_validate_the_whole_schedule_not_just_the_moved_sections():
    """From an invalid start, a move is returned only if it leaves NO violation."""
    inst = mini(
        sections=[("a", "i1", 10, []), ("b", "i2", 10, []), ("c", "i3", 40, [])],
        rooms=[("R1", 30, []), ("R2", 30, [])],
        instructors={"i1": [1, 2], "i2": [1, 2], "i3": [1, 2]},
        n_slots=2,
    )
    # Two independent violations: a/b share R1 in slot 1, and c (40) exceeds R2 (30).
    broken = [Assignment("a", 1, "R1"), Assignment("b", 1, "R1"), Assignment("c", 2, "R2")]
    assert tags(hard_constraint_violations(broken, inst)) == {"ROOM_CONFLICT", "CAPACITY"}

    # Moving 'a' fixes the room conflict but c's capacity violation remains.
    assert move_section(broken, "a", 2, "R1", inst) is None
    assert swap_timeslots(broken, "a", "c", inst) is None
    assert swap_rooms(broken, "a", "b", inst) is None  # same room already: no-op

    # If only ONE violation exists, a move that repairs it is legitimately returned.
    inst.sections[2].enrollment_count = 10
    only_conflict = [Assignment("a", 1, "R1"), Assignment("b", 1, "R1"), Assignment("c", 2, "R2")]
    repaired = move_section(only_conflict, "a", 2, "R1", inst)
    assert repaired is not None and hard_constraint_valid(repaired, inst)


def _sweep_all_operators(inst, base, rng, n_moves):
    """Apply many operators to a known-good schedule. Assert the invariant
    (result is None or valid) on every call; return accepted counts."""
    assert hard_constraint_valid(base, inst)
    ids = [a.section_id for a in base]
    slot_ids = [t.slot_id for t in inst.timeslots]
    room_ids = [r.room_id for r in inst.rooms]
    accepted = Counter()
    snapshot = _snapshot(base)

    for _ in range(n_moves):
        s1, s2 = rng.sample(ids, 2)
        for name, out in (
            ("swap_timeslots", swap_timeslots(base, s1, s2, inst)),
            ("swap_rooms", swap_rooms(base, s1, s2, inst)),
            ("move_section", move_section(base, s1, rng.choice(slot_ids), rng.choice(room_ids), inst)),
        ):
            if out is not None:
                assert hard_constraint_valid(out, inst), f"{name} returned an invalid schedule"
                assert hard_constraint_violations(out, inst) == []
                assert len(out) == len(base)
                accepted[name] += 1
    assert _snapshot(base) == snapshot, "an operator mutated its input"
    return accepted


def test_neighborhood_never_returns_invalid_on_tiny(tiny, tiny_result):
    accepted = _sweep_all_operators(tiny, tiny_result.assignments, random.Random(1), 300)
    assert accepted["move_section"] > 0  # sweep is non-vacuous


def test_neighborhood_never_returns_invalid_on_medium(medium, medium_result):
    rng = random.Random(2)
    accepted = _sweep_all_operators(medium, medium_result.assignments, rng, 400)
    # Each operator must have produced at least one accepted move, otherwise
    # this sweep proved nothing about that operator.
    assert accepted["swap_timeslots"] > 0
    assert accepted["swap_rooms"] > 0
    assert accepted["move_section"] > 0


def test_accepted_moves_can_be_chained(medium, medium_result):
    """Walk 60 accepted moves; the schedule must stay valid the whole way."""
    rng = random.Random(3)
    current = medium_result.assignments
    ids = [a.section_id for a in current]
    slot_ids = [t.slot_id for t in medium.timeslots]
    room_ids = [r.room_id for r in medium.rooms]
    steps = attempts = 0
    while steps < 60 and attempts < 5000:
        attempts += 1
        s1, s2 = rng.sample(ids, 2)
        nxt = rng.choice(
            [
                lambda: swap_timeslots(current, s1, s2, medium),
                lambda: swap_rooms(current, s1, s2, medium),
                lambda: move_section(current, s1, rng.choice(slot_ids), rng.choice(room_ids), medium),
            ]
        )()
        if nxt is not None:
            current, steps = nxt, steps + 1
            assert hard_constraint_valid(current, medium)
    assert steps == 60, f"only {steps} accepted moves in {attempts} attempts"


# ===========================================================================
# 7. synthetic_medium: larger sanity / scale check
# ===========================================================================

def test_medium_solves_feasibly_with_zero_violations(medium, medium_result):
    assert medium_result.feasible is True
    assert medium_result.status in ("FEASIBLE", "OPTIMAL")
    assert medium_result.solve_time_seconds < 120
    assert len(medium_result.assignments) == len(medium.sections)
    assert hard_constraint_violations(medium_result.assignments, medium) == []
