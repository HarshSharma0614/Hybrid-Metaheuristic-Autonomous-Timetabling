"""
Simulated Annealing with Tabu memory.

Starts from a CP-SAT feasible seed (``cp_sat.solve``'s ``CPSATResult``) and
searches for a lower-``compute_penalty`` schedule using the three
feasibility-preserving move operators in ``neighborhood.py``. Never produces
an infeasible schedule: every operator's own gate (``validator
.hard_constraint_valid``) already refuses invalid candidates, and this module
re-checks the same gate as a second, independent safety net immediately
before a candidate can be accepted.

Swappable-optimizer note (see stage 15 README)
-----------------------------------------------
``optimize()``'s signature and return type (``list[Assignment]``) are the
stable contract a future alternative optimizer must match -- e.g. a
Late Acceptance Hill Climbing variant (``lahc.py``) with a single
``history_length`` parameter and no cooling schedule. Nothing outside this
module should depend on SA/Tabu-specific internals (temperature, the tabu
deque, etc.), only on that signature.

Tabu memory
-----------
``tabu_list`` is a ``deque(maxlen=20)`` of ``(section_id, timeslot_id,
room_id)`` triples: the position a section held immediately *before* the
most recently accepted moves. A proposed move is tabu -- and skipped -- if
it would place any section back into one of those remembered triples, since
that is exactly what "undo the last accepted move" looks like for each of
the three operators. This is a short-term memory only: with ``maxlen=20`` it
naturally forgets, so it steers the search away from immediate cycling
without ever becoming a permanent restriction.
"""
from __future__ import annotations

import math
import random
from collections import deque
from typing import Optional

from app.core.config import settings
from app.core.logging import log
from app.solver.neighborhood import move_section, swap_rooms, swap_timeslots
from app.solver.penalty import PenaltyWeights, compute_penalty
from app.solver.types import Assignment, CPSATResult, TimetableInstance
from app.solver.validator import hard_constraint_valid

MoveKey = tuple[str, int, str]  # (section_id, timeslot_id, room_id)
_MOVE_TYPES = ("swap_timeslots", "move_section", "swap_rooms")
_MAX_RETRIES_PER_ITERATION = 5
_PROGRESS_EVERY = 500


def _position(assignments: list[Assignment], section_id: str) -> Optional[int]:
    for idx, a in enumerate(assignments):
        if a.section_id == section_id:
            return idx
    return None


def _is_tabu(proposed: list[MoveKey], tabu_list: deque) -> bool:
    return any(p in tabu_list for p in proposed)


def _propose_move(
    move_type: str,
    current: list[Assignment],
    section_ids: list[str],
    timeslot_ids: list[int],
    room_ids: list[str],
    tabu_list: deque,
    instance: TimetableInstance,
) -> Optional[tuple[list[Assignment], list[MoveKey]]]:
    """
    Try once to build one candidate of the given move type.

    Returns (candidate_assignments, old_positions_to_tabu) on success, or
    None if the randomly chosen move is a no-op, tabu, or hard-infeasible
    (the caller retries with a fresh random choice).
    """
    if move_type == "swap_timeslots":
        if len(section_ids) < 2:
            return None
        s1, s2 = random.sample(section_ids, 2)
        i1, i2 = _position(current, s1), _position(current, s2)
        if i1 is None or i2 is None:
            return None
        a1, a2 = current[i1], current[i2]
        proposed = [(s1, a2.timeslot_id, a1.room_id), (s2, a1.timeslot_id, a2.room_id)]
        if _is_tabu(proposed, tabu_list):
            return None
        result = swap_timeslots(current, s1, s2, instance)
        if result is None:
            return None
        old_positions = [(s1, a1.timeslot_id, a1.room_id), (s2, a2.timeslot_id, a2.room_id)]
        return result, old_positions

    if move_type == "move_section":
        if not section_ids or not timeslot_ids or not room_ids:
            return None
        s = random.choice(section_ids)
        idx = _position(current, s)
        if idx is None:
            return None
        a = current[idx]
        new_ts = random.choice(timeslot_ids)
        new_room = random.choice(room_ids)
        if _is_tabu([(s, new_ts, new_room)], tabu_list):
            return None
        result = move_section(current, s, new_ts, new_room, instance)
        if result is None:
            return None
        old_positions = [(s, a.timeslot_id, a.room_id)]
        return result, old_positions

    # swap_rooms
    if len(section_ids) < 2:
        return None
    s1, s2 = random.sample(section_ids, 2)
    i1, i2 = _position(current, s1), _position(current, s2)
    if i1 is None or i2 is None:
        return None
    a1, a2 = current[i1], current[i2]
    proposed = [(s1, a1.timeslot_id, a2.room_id), (s2, a2.timeslot_id, a1.room_id)]
    if _is_tabu(proposed, tabu_list):
        return None
    result = swap_rooms(current, s1, s2, instance)
    if result is None:
        return None
    old_positions = [(s1, a1.timeslot_id, a1.room_id), (s2, a2.timeslot_id, a2.room_id)]
    return result, old_positions


def optimize(
    seed: CPSATResult,
    instance: TimetableInstance,
    weights: PenaltyWeights,
    job_id: str = "",
    progress_callback=None,   # Optional[Callable[[int], None]]
) -> list[Assignment]:
    """
    SA/Tabu search for a lower-penalty schedule than ``seed``.

    Never returns a hard-constraint-invalid schedule and never returns
    something worse than the seed (``best`` only ever improves).
    """
    current = seed.assignments[:]
    current_penalty = compute_penalty(current, instance, weights)
    initial_penalty = current_penalty

    best = seed.assignments[:]
    best_penalty = current_penalty

    tabu_list: deque = deque(maxlen=20)

    temp = settings.SA_INITIAL_TEMP
    cooling_rate = settings.SA_COOLING_RATE
    max_iter = settings.SA_MAX_ITERATIONS

    section_ids = [s.section_id for s in instance.sections]
    timeslot_ids = [t.slot_id for t in instance.timeslots]
    room_ids = [r.room_id for r in instance.rooms]

    iteration = 0
    while temp >= 0.01 and iteration < max_iter:
        iteration += 1

        proposal = None
        for _ in range(_MAX_RETRIES_PER_ITERATION):
            move_type = random.choice(_MOVE_TYPES)
            proposal = _propose_move(
                move_type, current, section_ids, timeslot_ids, room_ids, tabu_list, instance
            )
            if proposal is not None:
                break

        if proposal is not None:
            candidate, old_positions = proposal

            # CRITICAL safety net: never accept a candidate that fails the
            # independent validator, even though the operator already
            # checked this itself.
            if hard_constraint_valid(candidate, instance):
                candidate_penalty = compute_penalty(candidate, instance, weights)
                delta = candidate_penalty - current_penalty
                accept = delta < 0 or random.random() < math.exp(-delta / temp)

                if accept:
                    for old_pos in old_positions:
                        tabu_list.append(old_pos)
                    current = candidate
                    current_penalty = candidate_penalty
                    if candidate_penalty < best_penalty:
                        best = candidate
                        best_penalty = candidate_penalty

        if progress_callback is not None and iteration % 2000 == 0 and max_iter > 0:
            # Map SA progress 0→max_iter to 50→95 percent range.
            # CP-SAT already brought us to 50%; the last 5% is reserved
            # for the commit step after optimize() returns.
            pct = 50 + int((iteration / max_iter) * 45)
            try:
                progress_callback(pct)
            except Exception:
                pass  # progress reporting must never kill the solve

        temp *= cooling_rate

    log.info(
        "solver.sa_tabu.done",
        job_id=job_id,
        initial_penalty=initial_penalty,
        final_penalty=best_penalty,
        iterations=iteration,
    )

    return best
