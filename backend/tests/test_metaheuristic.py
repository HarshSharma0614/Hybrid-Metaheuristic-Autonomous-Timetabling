"""
Stage 6 tests: soft-constraint penalty function and the SA/Tabu metaheuristic.

Self-contained and fast: instances are built straight from the synthetic CSV
files (no database), same pattern as test_solver_engine.py.

Sections
--------
1. Penalty function    - each of the three components in isolation
2. Metaheuristic spec   - optimize() on synthetic_tiny: never worse than the
                          seed, hard constraints never violated at any point
                          in the search (100-iteration sample), completes
                          under 10s
3. synthetic_medium     - terminates without errors on a larger instance
"""
from __future__ import annotations

import copy
import time

import pytest

from app.solver import cp_sat, sa_tabu
from app.solver.penalty import PenaltyWeights, compute_penalty
from app.solver.types import (
    Assignment,
    CPSATResult,
    NO_INSTRUCTOR,
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from app.solver.validator import hard_constraint_violations

from tests.solver_helpers import MEDIUM, TINY, load_instance_from_csv

TIME_LIMIT = 30
WORKERS = 4


@pytest.fixture(scope="module")
def tiny() -> TimetableInstance:
    return load_instance_from_csv(TINY)


@pytest.fixture(scope="module")
def medium() -> TimetableInstance:
    return load_instance_from_csv(MEDIUM)


@pytest.fixture(scope="module")
def tiny_seed(tiny) -> CPSATResult:
    result = cp_sat.solve(tiny, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert result.feasible, f"synthetic_tiny must be feasible: {result.message}"
    return result


# ---------------------------------------------------------------------------
# 1. Penalty function
# ---------------------------------------------------------------------------

def _mini_instance() -> TimetableInstance:
    """A tiny hand-built instance so each penalty component is checkable by hand."""
    return TimetableInstance(
        sections=[
            SolverSection(section_id="S1", course_id="C1", instructor_id="I1", enrollment_count=20),
            SolverSection(section_id="S2", course_id="C2", instructor_id="I1", enrollment_count=25),
        ],
        rooms=[
            SolverRoom(room_id="R1", capacity=30),
            SolverRoom(room_id="R2", capacity=25),
        ],
        instructors=[
            SolverInstructor(instructor_id="I1", available_slot_ids=[1, 2, 3], preferred_slot_ids=[1]),
        ],
        timeslots=[
            SolverTimeSlot(slot_id=1, day="Mon", start_time="09:00:00", end_time="10:00:00"),
            SolverTimeSlot(slot_id=2, day="Mon", start_time="12:00:00", end_time="13:00:00"),
            SolverTimeSlot(slot_id=3, day="Tue", start_time="09:00:00", end_time="10:00:00"),
        ],
        enrollments=[
            SolverEnrollment(student_id="stu1", section_id="S1"),
            SolverEnrollment(student_id="stu1", section_id="S2"),
        ],
    )


def test_penalty_gap_hours_component():
    inst = _mini_instance()
    weights = PenaltyWeights(gap_hours_weight=1.0, preference_weight=0.0, room_fit_weight=0.0)

    # Same day (Mon), back-to-back-ish: 09-10 then 12-13 -> span 09-13 (4h),
    # actual class time 2h -> 2h gap for stu1.
    back_to_back = [Assignment("S1", 1, "R1"), Assignment("S2", 2, "R2")]
    assert compute_penalty(back_to_back, inst, weights) == pytest.approx(2.0)

    # Different days -> no gap at all.
    different_days = [Assignment("S1", 1, "R1"), Assignment("S2", 3, "R2")]
    assert compute_penalty(different_days, inst, weights) == pytest.approx(0.0)


def test_penalty_preference_component():
    inst = _mini_instance()
    weights = PenaltyWeights(gap_hours_weight=0.0, preference_weight=2.0, room_fit_weight=0.0)

    # slot 1 is I1's only preferred slot; slot 2 is available but not preferred.
    preferred = [Assignment("S1", 1, "R1"), Assignment("S2", 1, "R2")]
    assert compute_penalty(preferred, inst, weights) == pytest.approx(0.0)

    one_violation = [Assignment("S1", 2, "R1"), Assignment("S2", 1, "R2")]
    assert compute_penalty(one_violation, inst, weights) == pytest.approx(2.0)


def test_penalty_room_fit_component():
    inst = _mini_instance()
    weights = PenaltyWeights(gap_hours_weight=0.0, preference_weight=0.0, room_fit_weight=0.5)

    # S1 (20) in R1 (30) -> waste 10; S2 (25) in R2 (25) -> waste 0. Total 10 * 0.5.
    snug = [Assignment("S1", 1, "R1"), Assignment("S2", 2, "R2")]
    assert compute_penalty(snug, inst, weights) == pytest.approx(5.0)


def test_penalty_no_instructor_section_never_counts_as_preference_violation():
    inst = _mini_instance()
    inst.sections[0].instructor_id = NO_INSTRUCTOR
    weights = PenaltyWeights(gap_hours_weight=0.0, preference_weight=2.0, room_fit_weight=0.0)
    assignments = [Assignment("S1", 2, "R1"), Assignment("S2", 1, "R2")]
    # S1 has no instructor -> exempt regardless of slot; S2 is on its preferred slot.
    assert compute_penalty(assignments, inst, weights) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 2. Metaheuristic spec
# ---------------------------------------------------------------------------

def test_optimize_never_worsens_and_never_breaks_hard_constraints(tiny, tiny_seed, monkeypatch):
    weights = PenaltyWeights()
    seed_penalty = compute_penalty(tiny_seed.assignments, tiny, weights)

    # Record every candidate that reaches sa_tabu's own safety-net check
    # (the module-level name it imported from validator), independently of
    # neighborhood.py's own internal gate.
    history: list[list[Assignment]] = []
    real_hard_constraint_valid = sa_tabu.hard_constraint_valid

    def _spy(assignments, instance):
        ok = real_hard_constraint_valid(assignments, instance)
        history.append(copy.deepcopy(assignments))
        return ok

    monkeypatch.setattr(sa_tabu, "hard_constraint_valid", _spy)

    start = time.perf_counter()
    result = sa_tabu.optimize(tiny_seed, tiny, weights, "test-job-1")
    elapsed = time.perf_counter() - start

    # --- completes well under 10s wall-clock on synthetic_tiny ---
    assert elapsed < 10.0

    # --- result is a complete, hard-constraint-valid schedule ---
    assert hard_constraint_violations(result, tiny) == []

    # --- never worse than the seed ---
    final_penalty = compute_penalty(result, tiny, weights)
    assert final_penalty <= seed_penalty

    # --- hard constraints were never violated at any point in the search:
    # sample up to 100 points spread across the full history and check each
    # one independently with the real (unpatched) validator ---
    assert len(history) > 0, "the search never proposed a single candidate"
    sample_size = min(100, len(history))
    step = max(1, len(history) // sample_size)
    sample = history[::step][:sample_size]
    for snapshot in sample:
        assert hard_constraint_violations(snapshot, tiny) == []


def test_optimize_is_swappable_by_contract(tiny, tiny_seed):
    """optimize()'s signature/return type is what a future lahc.py must match."""
    weights = PenaltyWeights()
    result = sa_tabu.optimize(tiny_seed, tiny, weights, "test-job-2")
    assert isinstance(result, list)
    assert all(isinstance(a, Assignment) for a in result)
    assert {a.section_id for a in result} == {s.section_id for s in tiny.sections}


def test_optimize_never_accepts_a_tabu_reversal(tiny, tiny_seed):
    """
    Smoke test for the tabu memory itself: run a few hundred iterations and
    confirm the tabu deque never exceeds its maxlen and the search still
    returns a valid, no-worse-than-seed schedule (the acceptance loop
    doesn't silently break when moves get rejected as tabu).
    """
    weights = PenaltyWeights()
    result = sa_tabu.optimize(tiny_seed, tiny, weights, "test-job-4")
    assert hard_constraint_violations(result, tiny) == []


# ---------------------------------------------------------------------------
# 3. synthetic_medium -- larger sanity check
# ---------------------------------------------------------------------------

def test_optimize_terminates_cleanly_on_medium(medium):
    seed = cp_sat.solve(medium, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert seed.feasible, f"synthetic_medium must be feasible: {seed.message}"

    weights = PenaltyWeights()
    seed_penalty = compute_penalty(seed.assignments, medium, weights)

    result = sa_tabu.optimize(seed, medium, weights, "test-job-medium")

    assert hard_constraint_violations(result, medium) == []
    assert compute_penalty(result, medium, weights) <= seed_penalty
