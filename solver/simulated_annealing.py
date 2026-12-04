"""
solver/simulated_annealing.py - Phase 2 of optimisation: make a valid timetable better.

The idea, in plain words
------------------------
Start from the valid timetable CP-SAT found. Repeat many times:

  1. Propose a small change (a "neighbour"):
       * move one class to a different free slot,
       * swap the time slots of two classes, or
       * move one class to a different free room.
  2. Work out how the score changes (delta = new score - old score).
  3. If the timetable got better (delta <= 0), keep the change.
     If it got worse, keep it anyway with probability exp(-delta / T).
  4. Slowly lower the "temperature" T.

At high T the search wanders freely and can escape a poor arrangement. As T
falls it becomes pickier and settles into a good one, like metal cooling slowly.
We always remember the best timetable seen, and return that one.

Hard rules are never broken
---------------------------
A proposed change is only considered if it keeps the teacher, room, section and
course free at the new time, the room big enough and of the right type, and the
teacher available. So every timetable the search visits already obeys the hard
rules; the runner also re-validates the final result independently.

Speed
-----
Only the parts of the timetable that a change touches are re-scored (the
affected section-days, teacher-days and so on), never the whole timetable.
"""
import math
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from solver.constraints import eligible_rooms, eligible_slots
from solver.objective import (balance_penalty, evaluate, gap_penalty, room_change_penalty,
                              slot_facts, spread_penalty, teacher_slot_penalty)
from solver.problem import Assignment, effective_students


@dataclass
class AnnealResult:
    assignments: list
    initial_cost: float
    final_cost: float
    stats: dict = field(default_factory=dict)
    trace: list = field(default_factory=list)      # [(iteration, current cost, best cost)]


class _Schedule:
    """A timetable that can be changed quickly, with all the look-up tables kept up to date."""

    def __init__(self, problem, assignments, weights, facts):
        self.problem, self.weights, self.facts = problem, weights, facts
        n = len(assignments)
        self.course = [a.course_id for a in assignments]
        self.section = [a.section_id for a in assignments]
        self.teacher = [a.teacher_id for a in assignments]
        self.room = [a.room_id for a in assignments]
        self.slot = [a.slot_id for a in assignments]

        # What each class is allowed to use (rules 4, 5 and 7 are decided here).
        cache = {}
        self.allowed_slots, self.allowed_rooms = [], []
        self.teacher_minutes = Counter()
        for i in range(n):
            course = problem.courses[self.course[i]]
            needed = effective_students(problem, self.course[i], self.section[i])
            key = (course.id, needed)
            if key not in cache:
                cache[key] = ([s.id for s in eligible_slots(problem, course)],
                              [r.id for r in eligible_rooms(problem, course, needed)])
            self.allowed_slots.append(cache[key][0])
            self.allowed_rooms.append(cache[key][1])
            self.teacher_minutes[self.teacher[i]] += problem.slots[self.slot[i]].duration_minutes

        self.teacher_at, self.room_at, self.section_at, self.course_at = {}, {}, {}, {}
        self.section_day = defaultdict(set)          # (section, day) -> class numbers
        self.teacher_day = defaultdict(set)          # (teacher, day) -> class numbers
        self.section_counts = defaultdict(Counter)   # section -> {day: number of classes}
        self.course_counts = defaultdict(Counter)    # (course, section) -> {day: number of classes}
        for i in range(n):
            self._add(i)

    # ---- keeping the tables up to date
    def _add(self, i):
        slot, day = self.slot[i], self.facts.day[self.slot[i]]
        self.teacher_at[(self.teacher[i], slot)] = i
        self.room_at[(self.room[i], slot)] = i
        self.section_at[(self.section[i], slot)] = i
        self.course_at[(self.course[i], slot)] = i
        self.section_day[(self.section[i], day)].add(i)
        self.teacher_day[(self.teacher[i], day)].add(i)
        self.section_counts[self.section[i]][day] += 1
        self.course_counts[(self.course[i], self.section[i])][day] += 1

    def _remove(self, i):
        slot, day = self.slot[i], self.facts.day[self.slot[i]]
        del self.teacher_at[(self.teacher[i], slot)]
        del self.room_at[(self.room[i], slot)]
        del self.section_at[(self.section[i], slot)]
        del self.course_at[(self.course[i], slot)]
        self.section_day[(self.section[i], day)].discard(i)
        self.teacher_day[(self.teacher[i], day)].discard(i)
        self.section_counts[self.section[i]][day] -= 1
        self.course_counts[(self.course[i], self.section[i])][day] -= 1

    def apply(self, moves):
        """Make the moves [(class, room, slot)]. Returns what is needed to undo them."""
        undo = [(i, self.room[i], self.slot[i]) for i, _, _ in moves]
        for i, _, _ in moves:
            self.teacher_minutes[self.teacher[i]] -= self.problem.slots[self.slot[i]].duration_minutes
            self._remove(i)
        for i, room, slot in moves:
            self.room[i], self.slot[i] = room, slot
            self.teacher_minutes[self.teacher[i]] += self.problem.slots[slot].duration_minutes
            self._add(i)
        return undo

    # ---- scoring
    def _keys(self, moves):
        """Everything whose penalty can change if these moves happen (old AND new places)."""
        classes, section_days, teacher_days, sections, course_pairs = set(), set(), set(), set(), set()
        for i, _, new_slot in moves:
            classes.add(i)
            for slot in (self.slot[i], new_slot):
                day = self.facts.day[slot]
                section_days.add((self.section[i], day))
                teacher_days.add((self.teacher[i], day))
            sections.add(self.section[i])
            course_pairs.add((self.course[i], self.section[i]))
        return classes, section_days, teacher_days, sections, course_pairs

    def partial_cost(self, keys):
        """Weighted penalty of just the parts named in `keys`."""
        classes, section_days, teacher_days, sections, course_pairs = keys
        w, facts, total = self.weights, self.facts, 0.0

        if w["teacher_preference"] or w["early_late"]:
            for i in classes:
                if w["teacher_preference"]:
                    total += w["teacher_preference"] * teacher_slot_penalty(self.problem, self.teacher[i], self.slot[i])
                if self.slot[i] in facts.edge:
                    total += w["early_late"]
        if w["student_gaps"] or w["room_changes"]:
            for key in section_days:
                members = self.section_day[key]
                if w["student_gaps"]:
                    total += w["student_gaps"] * gap_penalty([facts.index[self.slot[j]] for j in members])
                if w["room_changes"]:
                    total += w["room_changes"] * room_change_penalty(
                        [(facts.index[self.slot[j]], self.room[j]) for j in members])
        if w["teacher_idle"]:
            for key in teacher_days:
                total += w["teacher_idle"] * gap_penalty(
                    [facts.index[self.slot[j]] for j in self.teacher_day[key]])
        if w["balanced_days"]:
            for section in sections:
                total += w["balanced_days"] * balance_penalty(
                    {d: c for d, c in self.section_counts[section].items() if c}, facts.days)
        if w["weekly_spread"]:
            for pair in course_pairs:
                total += w["weekly_spread"] * spread_penalty(self.course_counts[pair])
        return total

    def full_cost(self):
        return evaluate(self.problem, self.assignments(), self.weights, self.facts).total

    def assignments(self):
        return [Assignment(self.course[i], self.section[i], self.teacher[i], self.room[i], self.slot[i])
                for i in range(len(self.slot))]

    # ---- proposing changes
    def _room_for(self, i, slot, leaving, rnd):
        """A room that class i can use at `slot`: its current room if free, else any free suitable one."""
        def free(room):
            occupant = self.room_at.get((room, slot))
            return occupant is None or occupant in leaving
        if self.room[i] in self.allowed_rooms[i] and free(self.room[i]):
            return self.room[i]
        options = [r for r in self.allowed_rooms[i] if free(r)]
        return rnd.choice(options) if options else None

    def _slot_ok(self, i, slot, leaving):
        """Are the teacher, section and course all free at `slot` (ignoring classes that are moving away)?"""
        for table, owner in ((self.teacher_at, self.teacher[i]), (self.section_at, self.section[i]),
                             (self.course_at, self.course[i])):
            occupant = table.get((owner, slot))
            if occupant is not None and occupant not in leaving:
                return False
        return True

    def _workload_ok(self, moves):
        """Ensure no teacher exceeds max_weekly_hours if slot durations differ."""
        deltas = Counter()
        for i, _, new_slot in moves:
            old_dur = self.problem.slots[self.slot[i]].duration_minutes
            new_dur = self.problem.slots[new_slot].duration_minutes
            if old_dur != new_dur:
                deltas[self.teacher[i]] += new_dur - old_dur
        for tid, delta in deltas.items():
            if delta > 0:
                t = self.problem.teachers.get(tid)
                if t and t.max_weekly_hours is not None:
                    if self.teacher_minutes[tid] + delta > t.max_weekly_hours * 60:
                        return False
        return True

    def propose(self, rnd):
        """Pick a random change that keeps every hard rule. Returns [(class, room, slot)] or None."""
        n = len(self.slot)
        kind = rnd.random()
        i = rnd.randrange(n)

        if kind < 0.45:                                    # move one class to another slot
            if not self.allowed_slots[i]:
                return None
            slot = rnd.choice(self.allowed_slots[i])
            if slot == self.slot[i] or not self._slot_ok(i, slot, {i}):
                return None
            room = self._room_for(i, slot, {i}, rnd)
            if room is None:
                return None
            moves = [(i, room, slot)]
            return moves if self._workload_ok(moves) else None

        if kind < 0.85:                                    # swap the slots of two classes
            j = rnd.randrange(n)
            si, sj = self.slot[i], self.slot[j]
            if i == j or si == sj or sj not in self.allowed_slots[i] or si not in self.allowed_slots[j]:
                return None
            leaving = {i, j}
            if not (self._slot_ok(i, sj, leaving) and self._slot_ok(j, si, leaving)):
                return None
            room_i, room_j = self._room_for(i, sj, leaving, rnd), self._room_for(j, si, leaving, rnd)
            if room_i is None or room_j is None:
                return None
            moves = [(i, room_i, sj), (j, room_j, si)]
            return moves if self._workload_ok(moves) else None

        options = [r for r in self.allowed_rooms[i]                 # move one class to another room
                   if r != self.room[i] and (r, self.slot[i]) not in self.room_at]
        return [(i, rnd.choice(options), self.slot[i])] if options else None


def anneal(problem, assignments, weights, iterations=50000, time_limit=30.0, seed=42, paranoid=False):
    """
    Improve a valid timetable. Returns an AnnealResult with the best timetable found.

    iterations  how many changes to try at most
    time_limit  seconds the search may run at most
    seed        random seed (same seed + same iterations = same result, unless the time limit stops it)
    paranoid    if True, re-validate the FULL timetable after every accepted change (slow; used in tests)
    """
    started = time.perf_counter()
    facts = slot_facts(problem)
    assignments = list(assignments)
    schedule = _Schedule(problem, assignments, weights, facts)
    rnd = random.Random(seed)

    initial = schedule.full_cost()
    stats = {"iterations": 0, "accepted": 0, "improved": 0, "invalid": 0, "seed": seed,
             "iteration_limit": iterations, "time_limit": time_limit, "stopped_by": "iterations"}

    can_move = len(assignments) > 1 and any(weights.values())
    if not can_move or initial == 0:
        stats["stopped_by"] = "nothing to improve"
        stats["seconds"] = round(time.perf_counter() - started, 3)
        return AnnealResult(assignments, initial, initial, stats, [(0, initial, initial)])

    # ---- Choose the starting temperature: about half of the worsening moves get accepted.
    worse = []
    for _ in range(400):
        moves = schedule.propose(rnd)
        if not moves:
            continue
        keys = schedule._keys(moves)
        before = schedule.partial_cost(keys)
        undo = schedule.apply(moves)
        delta = schedule.partial_cost(keys) - before
        schedule.apply(undo)
        if delta > 0:
            worse.append(delta)
    t_start = (sum(worse) / len(worse)) / math.log(2) if worse else 1.0
    t_end = t_start / 500.0
    cooling = t_end / t_start

    current = best = initial
    best_room, best_slot = schedule.room[:], schedule.slot[:]
    trace = [(0, initial, initial)]
    trace_every = max(1, iterations // 80)

    temperature = t_start
    for step in range(iterations):
        # Every 64 steps: check the clock and cool down. Progress is whichever runs out
        # first, iterations or time, so the cooling always finishes.
        if step % 64 == 0:
            time_fraction = (time.perf_counter() - started) / time_limit
            if time_fraction >= 1.0:
                stats["stopped_by"] = "time limit"
                break
            temperature = t_start * cooling ** max(step / iterations, time_fraction)

        stats["iterations"] = step + 1
        moves = schedule.propose(rnd)
        if moves is None:
            stats["invalid"] += 1
        else:
            keys = schedule._keys(moves)
            before = schedule.partial_cost(keys)
            undo = schedule.apply(moves)
            delta = schedule.partial_cost(keys) - before

            if delta <= 0 or rnd.random() < math.exp(-delta / temperature):
                stats["accepted"] += 1
                current += delta
                if paranoid:
                    from solver.validator import validate
                    problems, _ = validate(problem, schedule.assignments())
                    assert not problems, f"the search broke a hard rule: {problems[0].message}"
                if current < best - 1e-9:
                    best = current
                    best_room, best_slot = schedule.room[:], schedule.slot[:]
                    stats["improved"] += 1
            else:
                schedule.apply(undo)

        if step % trace_every == 0:
            trace.append((step, round(current, 3), round(best, 3)))
        if best <= 1e-9:
            stats["stopped_by"] = "perfect score"
            break

    # ---- Rebuild the best timetable that was seen and score it from scratch.
    schedule.apply([(i, best_room[i], best_slot[i]) for i in range(len(best_slot))])
    final_assignments = schedule.assignments()
    final = schedule.full_cost()
    trace.append((stats["iterations"], round(final, 3), round(final, 3)))
    stats.update(t_start=round(t_start, 3), t_end=round(t_end, 4),
                 seconds=round(time.perf_counter() - started, 3))
    return AnnealResult(final_assignments, initial, final, stats, trace)
