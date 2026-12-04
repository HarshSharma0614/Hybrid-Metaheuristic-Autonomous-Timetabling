"""
solver/room_affinity.py - an optional last step that puts classes into their OWN
department's building whenever a suitable room is free there.

CP-SAT only knows "a room of the right type with enough seats", so the raw result can send a
Law class to the Pharmacy block. This step re-assigns rooms slot by slot with a small
assignment (Hungarian) algorithm. It never changes a day, time, teacher or section, only
which room a class is in, and a room is only ever swapped for another room that is
in service, has the right type and enough seats and is free in that slot - so every hard
rule still holds (the validator runs again afterwards anyway).

It does nothing when no classroom is linked to a campus building (e.g. the old sample college).
"""
from collections import defaultdict

from models import Building, Classroom
from solver.problem import Assignment, effective_students

BIG = 10 ** 6


def room_homes():
    """{room_id: department_id or 0} - 0 means 'shared / central building'. None if unused."""
    rooms = Classroom.query.filter(Classroom.building_id.isnot(None)).all()
    if not rooms:
        return None
    buildings = {b.id: b for b in Building.query.all()}
    homes = {}
    for r in Classroom.query.all():
        b = buildings.get(r.building_id)
        if b is None:
            homes[r.id] = -1
        elif b.department_id:
            homes[r.id] = b.department_id
        elif b.kind in ("academic", "lab"):
            homes[r.id] = 0
        else:
            homes[r.id] = -1
    return homes


def _hungarian(cost):
    """Minimum-cost assignment of every row to a distinct column (rows <= columns)."""
    n, m = len(cost), len(cost[0])
    u, v, p, way = [0] * (n + 1), [0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], float("inf"), 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    result = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            result[p[j] - 1] = j - 1
    return result


def tidy_rooms(problem, assignments, homes):
    """Return a new list of Assignments with rooms swapped towards each class's home building."""
    if not homes:
        return assignments
    by_slot = defaultdict(list)
    for a in assignments:
        by_slot[a.slot_id].append(a)
    rooms = [r for r in problem.rooms.values() if r.available]
    out = []
    for slot_id, group in by_slot.items():
        # Rooms any class in this slot may use: every in-service room (free ones + the ones they hold).
        cols = rooms
        if len(group) > len(cols):
            out.extend(group)
            continue
        cost = []
        for a in group:
            course = problem.courses[a.course_id]
            needed = effective_students(problem, a.course_id, a.section_id)
            row = []
            for room in cols:
                if room.room_type != course.room_type or room.capacity < needed:
                    row.append(BIG)
                    continue
                home = homes.get(room.id, -1)
                score = 0 if home == course.department_id else (1 if home == 0 else 3)
                row.append(score * 100 + (room.capacity - needed) / 100.0)
            cost.append(row)
        choice = _hungarian(cost)
        if any(cost[i][c] >= BIG for i, c in enumerate(choice)):
            out.extend(group)                       # no valid re-assignment: keep the solver's rooms
            continue
        for a, c in zip(group, choice):
            out.append(Assignment(a.course_id, a.section_id, a.teacher_id, cols[c].id, a.slot_id))
    return out
