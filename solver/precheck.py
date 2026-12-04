"""
solver/precheck.py - "Input validation": fast checks that run BEFORE the solver.

Many timetables are impossible for simple reasons that can be found by counting
(a teacher has more classes than free slots, no room is big enough, ...). Those
are reported here in plain language, each with a suggested fix, so the admin
does not have to wait for the solver to say "infeasible".

If any issue has severity "error" the solver is not started.
"""
from collections import defaultdict
from dataclasses import asdict, dataclass

from solver.constraints import eligible_rooms, eligible_slots
from solver.problem import effective_students


@dataclass
class Issue:
    severity: str          # "error" blocks generation, "warning" does not
    code: str
    message: str
    suggestion: str = ""

    def to_dict(self):
        return asdict(self)


def run_precheck(problem):
    """Return a list of Issue objects (errors first)."""
    issues = []

    def error(code, message, suggestion=""):
        issues.append(Issue("error", code, message, suggestion))

    def warning(code, message, suggestion=""):
        issues.append(Issue("warning", code, message, suggestion))

    in_service = [r for r in problem.rooms.values() if r.available]
    slot_count = len(problem.slots)

    # ---- Is there anything to schedule with? ----
    if not problem.courses:
        error("NO_COURSES", "There are no courses.", "Add courses under Courses.")
    if not problem.sections:
        error("NO_SECTIONS", "There are no student sections.", "Add sections under Sections.")
    if not problem.slots:
        error("NO_SLOTS", "There are no time slots.", "Use 'Add a whole week' under Time slots.")
    if not in_service:
        error("NO_ROOMS", "There are no classrooms in service.",
              "Add classrooms, or mark existing ones as in service.")
    if issues:
        return issues                  # the checks below would only repeat the same problem

    # How many sections each course is taught to.
    sections_of_course = defaultdict(list)
    courses_of_section = defaultdict(list)
    for req in problem.requirements:
        sections_of_course[req.course_id].append(req.section_id)
        courses_of_section[req.section_id].append(req.course_id)

    # ---- Courses and sections that do not match up ----
    for course in sorted(problem.courses.values(), key=lambda c: c.code):
        if course.id not in sections_of_course:
            warning("COURSE_NO_SECTION",
                    f"{course.code} has no section in its department and semester {course.semester}, "
                    "so it will not be scheduled.",
                    "Add a section for that department and semester, or correct the course's semester.")
    for section in sorted(problem.sections.values(), key=lambda s: s.label):
        if section.id not in courses_of_section:
            warning("SECTION_NO_COURSE", f"Section {section.label} has no courses, so it stays empty.",
                    "Add courses for that department and semester.")

    scheduled = [problem.courses[i] for i in sorted(sections_of_course, key=lambda i: problem.courses[i].code)]

    # ---- Per-course checks: teacher, room, availability ----
    flagged_teachers = set()
    teacher_load = defaultdict(int)
    min_slot_minutes = min((s.duration_minutes for s in problem.slots.values()), default=60)
    for course in scheduled:
        sessions = course.weekly_classes * len(sections_of_course[course.id])
        teacher = problem.teachers.get(course.teacher_id)

        if teacher is None:
            error("COURSE_NO_TEACHER", f"{course.code} ({course.name}) has no teacher.",
                  f"Open {course.code} under Courses and choose a teacher.")
        else:
            teacher_load[teacher.id] += sessions
            free = eligible_slots(problem, course)
            if not free:
                if teacher.id not in flagged_teachers:
                    flagged_teachers.add(teacher.id)
                    error("TEACHER_NO_SLOTS", f"{teacher.name} has no available slot at all.",
                          f"Edit {teacher.name} under Teachers and tick some available slots.")
            elif course.weekly_classes > len(free):
                flagged_teachers.add(teacher.id)
                error("COURSE_EXCEEDS_TEACHER_SLOTS",
                      f"{course.code} needs {course.weekly_classes} classes a week for each section, but "
                      f"{teacher.name} is available in only {len(free)} slot{'s' if len(free) != 1 else ''}.",
                      f"Make {teacher.name} available in more slots, give {course.code} to another teacher, "
                      f"or reduce its classes per week.")

        max_needed = max(effective_students(problem, course.id, sid) for sid in sections_of_course[course.id])
        if not eligible_rooms(problem, course, max_needed):
            same_type = [r for r in in_service if r.room_type == course.room_type]
            if not same_type:
                error("NO_ROOM_OF_TYPE",
                      f"{course.code} needs a {course.room_type} room, but no {course.room_type} room is in service.",
                      f"Add a {course.room_type} room, or change the room type of {course.code}.")
            else:
                biggest = max(r.capacity for r in same_type)
                error("ROOM_TOO_SMALL",
                      f"{course.code} needs a {course.room_type} room with at least {max_needed} seats, "
                      f"but the largest has {biggest}.",
                      f"Add a bigger {course.room_type} room, lower section student counts, "
                      "or split the class into smaller sections.")

    # ---- Teacher workload versus free slots & weekly cap ----
    for teacher_id, load in sorted(teacher_load.items()):
        teacher = problem.teachers[teacher_id]
        free = slot_count if teacher.availability is None else len(
            [i for i in teacher.availability if i in problem.slots])
        if teacher_id not in flagged_teachers and load > free:
            error("TEACHER_OVERLOADED",
                  f"{teacher.name} is assigned {load} classes a week but is available in only {free} slots.",
                  f"Give some of {teacher.name}'s courses to another teacher, or increase their availability.")
        if teacher.max_weekly_hours is not None and load * min_slot_minutes > teacher.max_weekly_hours * 60:
            est_hours = round(load * min_slot_minutes / 60, 1)
            error("TEACHER_MAX_HOURS_EXCEEDED",
                  f"{teacher.name} is assigned {est_hours:g}h/week ({load} classes), exceeding their "
                  f"{teacher.max_weekly_hours}h weekly limit.",
                  f"Reassign some of {teacher.name}'s courses or increase their max weekly hours.")

    # ---- Section workload versus total slots ----
    for section_id, course_ids in courses_of_section.items():
        load = sum(problem.courses[i].weekly_classes for i in course_ids)
        if load > slot_count:
            section = problem.sections[section_id]
            error("SECTION_OVERLOADED",
                  f"Section {section.label} has {load} classes a week but there are only {slot_count} time slots.",
                  "Reduce the classes per week of its courses, or add more time slots.")

    # ---- Room capacity in aggregate: can the rooms of each type host all the classes? ----
    by_type = defaultdict(list)          # room type -> [(students, sessions)]
    for req in problem.requirements:
        course = problem.courses[req.course_id]
        needed = req.students if req.students > 0 else effective_students(problem, req.course_id, req.section_id)
        if eligible_rooms(problem, course, needed):
            by_type[course.room_type].append((needed, req.count))
    for room_type, entries in sorted(by_type.items()):
        reported = False
        for threshold in sorted({students for students, _ in entries}, reverse=True):
            needed = sum(n for students, n in entries if students >= threshold)
            rooms = [r for r in in_service if r.room_type == room_type and r.capacity >= threshold]
            supply = len(rooms) * slot_count
            if needed > supply and not reported:
                reported = True
                error("ROOM_CAPACITY_LOAD",
                      f"{needed} {room_type} classes a week need a room with at least {threshold} seats, but "
                      f"only {len(rooms)} such room{'s' if len(rooms) != 1 else ''} "
                      f"({supply} room-slots a week) exist.",
                      f"Add {room_type} rooms with {threshold}+ seats, add time slots, or reduce classes per week.")
        total_needed = sum(n for _, n in entries)
        total_supply = len([r for r in in_service if r.room_type == room_type]) * slot_count
        if not reported and total_supply and total_needed / total_supply > 0.85:
            warning("ROOMS_NEARLY_FULL",
                    f"{room_type.capitalize()} rooms would be {round(100 * total_needed / total_supply)}% full. "
                    "The solver may need longer.",
                    f"Consider adding a {room_type} room.")

    issues.sort(key=lambda i: 0 if i.severity == "error" else 1)
    return issues


def has_errors(issues):
    return any(i.severity == "error" for i in issues)
