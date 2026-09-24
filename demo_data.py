"""
demo_data.py - a realistic sample college used for demonstrations and tests.

load_demo_data()                   a dataset the solver CAN schedule
load_demo_data(infeasible=True)    the same college with two deliberate mistakes
                                   that make a valid timetable impossible

The college:
  * 3 departments. Mathematics (MATH) has teachers but no students of its own:
    its teachers teach the maths courses of CSE and ECE, just like a real college.
  * 5 student sections, 17 courses, 10 teachers, 10 rooms.
  * 30 time slots: Monday to Friday, 6 periods a day, lunch after period 4.
  * Some teachers are only available on some days, and some have preferred slots.
"""
from datetime import time

from extensions import db
from models import (Classroom, Course, Department, Section, Teacher, TimeSlot, User)
from slot_tools import add_slots, build_week_pattern

DAYS5 = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]

DEPARTMENTS = [
    ("Computer Science and Engineering", "CSE"),
    ("Electronics and Communication Engineering", "ECE"),
    ("Applied Mathematics", "MATH"),
]

# name, email, department, available(day, period) -> bool, preferred(day, period) -> bool
TEACHERS = [
    ("Dr. Anita Sharma", "anita.sharma@college.com", "CSE", lambda d, p: not (d == "Friday" and p >= 4), lambda d, p: p <= 2),
    ("Prof. Rahul Verma", "rahul.verma@college.com", "CSE", None, lambda d, p: p in (1, 2, 3)),
    ("Dr. Meena Iyer", "meena.iyer@college.com", "CSE", lambda d, p: d != "Wednesday", lambda d, p: p >= 3),
    ("Mr. Karan Singh", "karan.singh@college.com", "CSE", None, None),
    ("Dr. Suresh Nair", "suresh.nair@college.com", "ECE", None, lambda d, p: p <= 3),
    ("Prof. Kavita Joshi", "kavita.joshi@college.com", "ECE", lambda d, p: d != "Friday", None),
    ("Mr. Vikram Rao", "vikram.rao@college.com", "ECE", lambda d, p: d != "Friday", lambda d, p: p in (0, 1)),
    ("Dr. Priya Mehta", "priya.mehta@college.com", "MATH", None, lambda d, p: p <= 2),
    ("Prof. Arjun Das", "arjun.das@college.com", "MATH", lambda d, p: d in ("Tuesday", "Wednesday", "Thursday"), None),
    ("Ms. Neha Gupta", "neha.gupta@college.com", "MATH", lambda d, p: d in ("Monday", "Tuesday", "Wednesday"), lambda d, p: p in (1, 2)),
]

# room number, building, seats, type
ROOMS = [
    ("LH-101", "Main Block", 80, "lecture"), ("LH-102", "Main Block", 70, "lecture"),
    ("LH-201", "Main Block", 60, "lecture"), ("LH-202", "Main Block", 60, "lecture"),
    ("R-301", "Annexe", 50, "lecture"), ("R-302", "Annexe", 50, "lecture"),
    ("CLAB-1", "Tech Block", 50, "lab"), ("CLAB-2", "Tech Block", 50, "lab"),
    ("ELAB-1", "Tech Block", 45, "lab"), ("ELAB-2", "Tech Block", 45, "lab"),
]

# department, semester, section name, number of students
SECTIONS = [
    ("CSE", 3, "A", 45), ("CSE", 3, "B", 40), ("CSE", 5, "A", 38),
    ("ECE", 3, "A", 42), ("ECE", 5, "A", 40),
]

# code, name, department, semester, teacher email, room type, classes per week, students
COURSES = [
    ("CS301", "Data Structures", "CSE", 3, "rahul.verma@college.com", "lecture", 3, 45),
    ("CS302", "Database Systems", "CSE", 3, "anita.sharma@college.com", "lecture", 3, 45),
    ("CS303", "Data Structures Lab", "CSE", 3, "karan.singh@college.com", "lab", 2, 45),
    ("MA301", "Discrete Mathematics", "CSE", 3, "priya.mehta@college.com", "lecture", 3, 45),
    ("CS501", "Operating Systems", "CSE", 5, "anita.sharma@college.com", "lecture", 3, 38),
    ("CS502", "Computer Networks", "CSE", 5, "meena.iyer@college.com", "lecture", 3, 38),
    ("CS503", "Computer Networks Lab", "CSE", 5, "karan.singh@college.com", "lab", 2, 38),
    ("CS504", "Machine Learning", "CSE", 5, "meena.iyer@college.com", "lecture", 3, 38),
    ("MA501", "Probability and Statistics", "CSE", 5, "neha.gupta@college.com", "lecture", 3, 38),
    ("EC301", "Signals and Systems", "ECE", 3, "suresh.nair@college.com", "lecture", 3, 42),
    ("EC302", "Analog Circuits", "ECE", 3, "kavita.joshi@college.com", "lecture", 3, 42),
    ("EC303", "Analog Circuits Lab", "ECE", 3, "vikram.rao@college.com", "lab", 2, 42),
    ("MA302", "Engineering Mathematics III", "ECE", 3, "priya.mehta@college.com", "lecture", 3, 42),
    ("EC501", "Digital Signal Processing", "ECE", 5, "suresh.nair@college.com", "lecture", 3, 40),
    ("EC502", "Microprocessors", "ECE", 5, "kavita.joshi@college.com", "lecture", 3, 40),
    ("EC503", "Microprocessors Lab", "ECE", 5, "vikram.rao@college.com", "lab", 2, 40),
    ("MA502", "Numerical Methods", "ECE", 5, "arjun.das@college.com", "lecture", 3, 40),
]


def load_demo_data(infeasible=False):
    """Fill an EMPTY database. Returns a dict of counts, or None if data already exists."""
    if Department.query.count() > 0:
        return None

    depts = {}
    for name, code in DEPARTMENTS:
        depts[code] = Department(name=name, code=code)
        db.session.add(depts[code])

    # Monday-Friday, 6 periods of 60 minutes from 09:00, a 60 minute lunch after period 4.
    add_slots(build_week_pattern(DAYS5, time(9, 0), 60, 6, break_after=4, break_minutes=60))
    db.session.flush()
    slots = TimeSlot.query.all()

    def slot_ids(rule):
        return [s.id for s in slots if rule(s.day, s.slot_index)]

    teachers = {}
    for name, email, dept, available, preferred in TEACHERS:
        teacher = Teacher(name=name, email=email, department=depts[dept])
        # Availability None = free all week. Otherwise store the list of allowed slot ids.
        teacher.set_availability(slot_ids(available) if available else None)
        teacher.set_preferred_slots(slot_ids(preferred) if preferred else [])
        teachers[email] = teacher
        db.session.add(teacher)

    for number, building, seats, room_type in ROOMS:
        db.session.add(Classroom(room_number=number, building=building, capacity=seats, room_type=room_type))

    sections = {}
    for dept, semester, name, count in SECTIONS:
        sections[(dept, semester, name)] = Section(name=name, department=depts[dept],
                                                   semester=semester, student_count=count)
        db.session.add(sections[(dept, semester, name)])

    for code, name, dept, semester, teacher_email, room_type, weekly, students in COURSES:
        db.session.add(Course(code=code, name=name, department=depts[dept], semester=semester,
                              teacher=teachers[teacher_email], room_type=room_type,
                              weekly_classes=weekly, student_count=students))

    if infeasible:
        # Mistake 1: MA501 needs 3 classes a week, but Ms. Gupta is now free for only 2 slots.
        first_two = sorted(s.id for s in slots if s.day == "Monday" and s.slot_index in (0, 1))
        teachers["neha.gupta@college.com"].set_availability(first_two)
        # Mistake 2: a lab for 120 students, but the largest lab has only 50 seats.
        db.session.add(Course(code="CS590", name="Advanced Graphics Lab", department=depts["CSE"],
                              semester=5, teacher=teachers["karan.singh@college.com"],
                              room_type="lab", weekly_classes=2, student_count=120))

    # Put the demo student into CSE semester 3, section A (if that account exists).
    student = User.query.filter_by(email="student@college.com").first()
    if student:
        student.department = depts["CSE"]
        student.semester = 3
        student.section = sections[("CSE", 3, "A")]

    db.session.commit()
    return {
        "departments": Department.query.count(), "teachers": Teacher.query.count(),
        "rooms": Classroom.query.count(), "sections": Section.query.count(),
        "courses": Course.query.count(), "time slots": TimeSlot.query.count(),
    }
