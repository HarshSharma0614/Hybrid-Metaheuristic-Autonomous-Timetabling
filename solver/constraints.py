"""
solver/constraints.py - the hard rules, written down once.

HARD_CONSTRAINTS is the list shown to the admin and used by the validator.
The two `eligible_*` functions apply rules 4, 5, 7 and 10 up front, so the
CP-SAT model only ever creates variables for placements that are allowed.
"""

# (number, short name, plain-language rule)
HARD_CONSTRAINTS = [
    (1, "Teacher clash", "A teacher cannot teach two classes at the same time."),
    (2, "Room clash", "A classroom cannot host two classes at the same time."),
    (3, "Course clash", "A course cannot have two classes at the same time."),
    (4, "Room capacity", "The room must have enough seats for the students."),
    (5, "Room type", "The room type must match what the course needs (lecture, lab, ...)."),
    (6, "Weekly classes", "Every course gets exactly its required classes per week, for every section."),
    (7, "Teacher availability", "A teacher is never scheduled outside their available slots."),
    (8, "Section overlap", "A student section cannot have two classes at the same time."),
    (9, "No duplicates", "The same class is never scheduled twice."),
    (10, "Valid data", "Every class has a real teacher (the course's teacher), an in-service room and a real slot."),
    (11, "Teacher workload", "A teacher's scheduled weekly hours must not exceed their maximum weekly hours."),
]


def eligible_rooms(problem, course, students=None):
    """Rooms that are in service, of the right type and big enough for this class."""
    needed = course.students if students is None else students
    return [r for r in problem.rooms.values()
            if r.available and r.room_type == course.room_type and r.capacity >= needed]


def eligible_slots(problem, course):
    """Slots in which the course's teacher is available."""
    teacher = problem.teachers.get(course.teacher_id)
    if teacher is None:
        return []
    if teacher.availability is None:
        return list(problem.slots.values())
    return [problem.slots[i] for i in teacher.availability if i in problem.slots]
