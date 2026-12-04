"""
solver/validator.py - checks a finished timetable against all 10 hard rules.

This is deliberately written separately from the CP-SAT model. The solver says
"I built a valid timetable"; the validator does not believe it and re-checks
every rule from scratch. A timetable is only marked "completed" when this
finds zero violations.
"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

from solver.constraints import HARD_CONSTRAINTS
from solver.problem import effective_students


@dataclass
class Violation:
    rule: int
    message: str

    def to_dict(self):
        return asdict(self)


def validate(problem, assignments):
    """
    Return (violations, checks).
      violations - list of Violation
      checks     - one dict per rule: {"rule", "name", "text", "violations": n, "passed": bool}
    """
    found = []

    def add(rule, message):
        found.append(Violation(rule, message))

    def course_code(a):
        c = problem.courses.get(a.course_id)
        return c.code if c else f"course #{a.course_id}"

    def section_label(a):
        s = problem.sections.get(a.section_id)
        return s.label if s else f"section #{a.section_id}"

    def slot_label(slot_id):
        s = problem.slots.get(slot_id)
        return s.label if s else f"slot #{slot_id}"

    # ---- Rule 10: everything referenced must really exist and be usable ----
    usable = []
    for a in assignments:
        course = problem.courses.get(a.course_id)
        room = problem.rooms.get(a.room_id)
        ok = True
        if course is None or a.section_id not in problem.sections:
            add(10, f"A class refers to a course or section that does not exist ({course_code(a)}).")
            ok = False
        if a.teacher_id not in problem.teachers:
            add(10, f"{course_code(a)} for {section_label(a)} has a teacher that does not exist.")
            ok = False
        elif course is not None and course.teacher_id != a.teacher_id:
            add(10, f"{course_code(a)} for {section_label(a)} is taught by "
                    f"{problem.teachers[a.teacher_id].name}, who is not the course's teacher.")
            ok = False
        if room is None:
            add(10, f"{course_code(a)} for {section_label(a)} uses a room that does not exist.")
            ok = False
        elif not room.available:
            add(10, f"{course_code(a)} for {section_label(a)} uses room {room.number}, which is out of service.")
            ok = False
        if a.slot_id not in problem.slots:
            add(10, f"{course_code(a)} for {section_label(a)} uses a time slot that does not exist.")
            ok = False
        if ok:
            usable.append(a)

    # ---- Rule 9: no duplicates ----
    seen = Counter((a.course_id, a.section_id, a.slot_id) for a in assignments)
    for (course_id, section_id, slot_id), n in seen.items():
        if n > 1:
            code = problem.courses[course_id].code if course_id in problem.courses else course_id
            add(9, f"{code} for section #{section_id} is scheduled {n} times at {slot_label(slot_id)}.")

    # ---- Rules 1, 2, 3, 8: nobody and nothing in two places at once ----
    by_teacher, by_room, by_course, by_section = (defaultdict(list) for _ in range(4))
    for a in usable:
        by_teacher[(a.teacher_id, a.slot_id)].append(a)
        by_room[(a.room_id, a.slot_id)].append(a)
        by_course[(a.course_id, a.slot_id)].append(a)
        by_section[(a.section_id, a.slot_id)].append(a)

    def clashes(groups, rule, describe):
        for (owner, slot_id), items in groups.items():
            distinct = {(x.course_id, x.section_id, x.room_id) for x in items}
            if len(distinct) > 1:
                add(rule, f"{describe(owner)} has {len(distinct)} classes at {slot_label(slot_id)}: "
                          + ", ".join(sorted(f"{course_code(x)} ({section_label(x)})" for x in items)) + ".")

    clashes(by_teacher, 1, lambda i: problem.teachers[i].name)
    clashes(by_room, 2, lambda i: f"Room {problem.rooms[i].number}")
    clashes(by_course, 3, lambda i: f"Course {problem.courses[i].code}")
    clashes(by_section, 8, lambda i: f"Section {problem.sections[i].label}")

    # ---- Rules 4, 5, 7: room and teacher suitability ----
    teacher_minutes = Counter()
    for a in usable:
        course, room, teacher = problem.courses[a.course_id], problem.rooms[a.room_id], problem.teachers[a.teacher_id]
        needed = effective_students(problem, a.course_id, a.section_id)
        if room.capacity < needed:
            add(4, f"{course.code} ({section_label(a)}) needs {needed} seats but room {room.number} has {room.capacity}.")
        if room.room_type != course.room_type:
            add(5, f"{course.code} needs a {course.room_type} room but was given {room.room_type} room {room.number}.")
        if teacher.availability is not None and a.slot_id not in teacher.availability:
            add(7, f"{teacher.name} is not available at {slot_label(a.slot_id)} but teaches {course.code} then.")
        teacher_minutes[a.teacher_id] += problem.slots[a.slot_id].duration_minutes

    # ---- Rule 11: teacher weekly workload cap ----
    for teacher_id, mins in teacher_minutes.items():
        teacher = problem.teachers[teacher_id]
        if teacher.max_weekly_hours is not None and mins > teacher.max_weekly_hours * 60:
            add(11, f"{teacher.name} is scheduled for {mins / 60:.1f}h/week, exceeding their {teacher.max_weekly_hours}h cap.")

    # ---- Rule 6: exactly the required number of classes per (course, section) ----
    counts = Counter((a.course_id, a.section_id) for a in assignments)
    required = {(r.course_id, r.section_id): r.count for r in problem.requirements}
    for key, needed in required.items():
        got = counts.get(key, 0)
        if got != needed:
            add(6, f"{problem.courses[key[0]].code} for {problem.sections[key[1]].label} has {got} "
                   f"class{'es' if got != 1 else ''} a week but needs {needed}.")
    for key, got in counts.items():
        if key not in required:
            code = problem.courses[key[0]].code if key[0] in problem.courses else key[0]
            add(6, f"{code} is scheduled for section #{key[1]}, which does not take this course.")

    per_rule = Counter(v.rule for v in found)
    checks = [{"rule": n, "name": name, "text": text, "violations": per_rule.get(n, 0),
               "passed": per_rule.get(n, 0) == 0} for n, name, text in HARD_CONSTRAINTS]
    return found, checks
