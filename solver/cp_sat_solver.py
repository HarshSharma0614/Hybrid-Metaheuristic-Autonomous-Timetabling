"""
solver/cp_sat_solver.py - Phase 1 of optimisation: find ANY timetable that obeys the hard rules.

How the model works (in plain words)
------------------------------------
For every class that must happen (a course taught to a section) we create one
yes/no variable for every time slot in which the teacher is available:

        y[course, section, slot]   =   1 means "this class is held in that slot"

Rooms are handled without creating room variables at all. Inside one room type
(lecture, lab, ...) the rooms an eligible class may use are "all rooms with at
least as many seats as it needs", a nested family. For nested families a simple
counting rule is exactly equivalent to "every class can be given its own room":

    in every slot, for every seat threshold k, the number of classes that need
    at least k seats is at most the number of rooms that have at least k seats.

So the model only decides WHEN classes happen; afterwards `assign_rooms` hands
out rooms (biggest need gets biggest room), which always succeeds. This makes the
model roughly ten times smaller and removes the huge symmetry between identical
rooms, which is what made big colleges slow.

Constraints
  * exactly `weekly_classes` variables are 1 for each (course, section)   (rule 6)
  * at most one variable is 1 for each (teacher, slot)                     (rule 1)
  * at most one variable is 1 for each (course, slot)                      (rule 3)
  * at most one variable is 1 for each (section, slot)                     (rules 8, 9)
  * the room counting rule above                                           (rules 2, 4, 5)
  * teacher availability (rule 7) is applied while creating variables

If CP-SAT proves there is no solution, we solve once more with "assumptions"
to ask it WHICH classes cannot be scheduled together (an "unsat core").
"""
import time
from dataclasses import dataclass, field
from typing import List

from ortools.sat.python import cp_model

from solver.constraints import eligible_rooms, eligible_slots
from solver.problem import Assignment, Requirement, effective_students


@dataclass
class SolveResult:
    outcome: str                       # "solved" | "infeasible" | "timeout" | "error"
    assignments: List[Assignment] = field(default_factory=list)
    core: List[Requirement] = field(default_factory=list)   # classes that cannot fit together
    core_found: bool = False
    stats: dict = field(default_factory=dict)
    message: str = ""


def _build_model(problem, use_assumptions):
    """
    Create the CP-SAT model. Returns (model, placements, literals, empty).

    placements  list of (Requirement, slot id, variable)
    literals    variable index -> (enforcement literal, Requirement); only when use_assumptions is True
    empty       requirements that have no allowed placement at all
    """
    model = cp_model.CpModel()
    placements = []
    by_teacher, by_course, by_section, by_room_pool = {}, {}, {}, {}
    teacher_load_vars = {}
    literals, empty = {}, []

    for req in problem.requirements:
        course = problem.courses[req.course_id]
        req_students = req.students if req.students > 0 else effective_students(problem, req.course_id, req.section_id)
        slots = eligible_slots(problem, course)
        if not slots or not eligible_rooms(problem, course, req_students):
            empty.append(req)
            continue
        variables = []
        for slot in slots:
            var = model.new_bool_var(f"y_{req.course_id}_{req.section_id}_{slot.id}")
            placements.append((req, slot.id, var))
            variables.append(var)
            by_teacher.setdefault((course.teacher_id, slot.id), []).append(var)
            by_course.setdefault((course.id, slot.id), []).append(var)
            by_section.setdefault((req.section_id, slot.id), []).append(var)
            by_room_pool.setdefault((course.room_type, slot.id), []).append((req_students, var))
            if course.teacher_id is not None:
                teacher_load_vars.setdefault(course.teacher_id, []).append((slot.duration_minutes, var))

        constraint = model.add(sum(variables) == req.count)
        if use_assumptions:
            literal = model.new_bool_var(f"active_{req.course_id}_{req.section_id}")
            constraint.only_enforce_if(literal)
            literals[literal.index] = (literal, req)

    for group in (by_teacher, by_course, by_section):
        for variables in group.values():
            if len(variables) > 1:
                model.add(sum(variables) <= 1)

    for teacher_id, load_items in teacher_load_vars.items():
        teacher = problem.teachers.get(teacher_id)
        if teacher is not None and teacher.max_weekly_hours is not None:
            max_minutes = int(round(teacher.max_weekly_hours * 60))
            model.add(sum(mins * var for mins, var in load_items) <= max_minutes)

    # Room supply: in each slot, for each seat threshold, classes needing that many seats
    # must not outnumber the rooms that have that many seats.
    seats_by_type = {}
    for room in problem.rooms.values():
        if room.available:
            seats_by_type.setdefault(room.room_type, []).append(room.capacity)
    for (room_type, _slot), needs in by_room_pool.items():
        seats = seats_by_type.get(room_type, [])
        for threshold in {students for students, _ in needs}:
            supply = sum(1 for capacity in seats if capacity >= threshold)
            demand = [var for students, var in needs if students >= threshold]
            if len(demand) > supply:
                model.add(sum(demand) <= supply)

    return model, placements, literals, empty


def assign_rooms(problem, chosen):
    """
    Give every chosen class a room. `chosen` is a list of (Requirement, slot id).

    In each slot and room type, the class that needs the most seats gets the biggest room,
    the next biggest need gets the next biggest room, and so on. When the counting rule in
    the model holds, this always works. Returns a list of Assignment, or None if it fails.
    """
    groups = {}
    for req, slot_id in chosen:
        course = problem.courses[req.course_id]
        groups.setdefault((course.room_type, slot_id), []).append((req, course))

    result = []
    for (room_type, slot_id), items in sorted(groups.items()):
        rooms = sorted((r for r in problem.rooms.values() if r.available and r.room_type == room_type),
                       key=lambda r: (-r.capacity, r.number))
        items.sort(key=lambda rc: (-(rc[0].students if rc[0].students > 0 else effective_students(problem, rc[0].course_id, rc[0].section_id)), rc[1].code, rc[0].section_id))
        if len(items) > len(rooms):
            return None
        for (req, course), room in zip(items, rooms):
            needed = req.students if req.students > 0 else effective_students(problem, req.course_id, req.section_id)
            if room.capacity < needed:
                return None
            result.append(Assignment(req.course_id, req.section_id, course.teacher_id, room.id, slot_id))
    return result


def solve(problem, time_limit=30, seed=42, workers=1, diagnose=True):
    """
    Try to build a hard-constraint-satisfying timetable.

    time_limit  seconds the solver may think
    seed        random seed; with workers=1 the same seed gives the same timetable
    """
    started = time.perf_counter()
    stats = {"time_limit": time_limit, "seed": seed, "workers": workers}

    if not problem.requirements:
        return SolveResult("error", stats=stats, message="There are no classes to schedule.")

    model, placements, _, empty = _build_model(problem, use_assumptions=False)
    stats["variables"] = len(placements)
    stats["classes_to_place"] = sum(r.count for r in problem.requirements)

    if empty:
        # Some class has no allowed placement at all: provably impossible.
        result = SolveResult("infeasible", core=empty, core_found=True, stats=stats,
                             message="Some classes have no allowed room and time combination.")
        stats["wall_time"] = round(time.perf_counter() - started, 3)
        return result

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.random_seed = int(seed)
    solver.parameters.num_workers = int(workers)
    status = solver.solve(model)
    stats["solver_status"] = solver.status_name(status)
    stats["conflicts"] = solver.num_conflicts
    stats["wall_time"] = round(time.perf_counter() - started, 3)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        chosen = [(req, slot_id) for req, slot_id, var in placements if solver.boolean_value(var)]
        assignments = assign_rooms(problem, chosen)
        if assignments is None:            # should be impossible; never hand back a broken timetable
            return SolveResult("error", stats=stats, message="Could not assign rooms to the solver's schedule.")
        return SolveResult("solved", assignments=assignments, stats=stats)

    if status == cp_model.INFEASIBLE:
        result = SolveResult("infeasible", stats=stats,
                             message="CP-SAT proved that no timetable can satisfy every hard rule.")
        if diagnose:
            result.core, result.core_found = _find_core(problem, min(20, max(5, time_limit)))
            stats["wall_time"] = round(time.perf_counter() - started, 3)
        return result

    if status == cp_model.UNKNOWN:
        return SolveResult("timeout", stats=stats,
                           message=f"No timetable was found within {time_limit} seconds.")
    return SolveResult("error", stats=stats, message=f"The solver stopped with status {stats['solver_status']}.")


def _find_core(problem, time_limit):
    """
    Ask CP-SAT which classes cannot be scheduled together.
    Returns (list of Requirement, found?). The list is a small set of classes that
    is already impossible on its own, which is where the admin should look first.
    """
    model, _, literals, _ = _build_model(problem, use_assumptions=True)
    model.add_assumptions([lit for lit, _ in literals.values()])
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    if status != cp_model.INFEASIBLE:
        return [], False
    core = [literals[i][1] for i in solver.sufficient_assumptions_for_infeasibility() if i in literals]
    return core, bool(core)
