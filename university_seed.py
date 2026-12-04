"""
university_seed.py - realistic sample university for the University Management upgrade.

    load_university_seed()      idempotent: every row is looked up by its natural key
                                (code / email / room number ...) and only created when missing,
                                so running it twice never duplicates anything.

Creates: 6 departments + programs, 30 teachers (5 per department, each with a login account,
employee id, designation, expertise and a unique avatar), 6 x 5 subjects spread over
semesters 3-5, sections, 12 campus buildings with floors and rooms, walkways, Monday-Saturday
time slots, and a few demo student accounts. It does NOT generate the timetable - call
generate_timetable() (seed.py does) so the data in the database is a real solver result.

The coordinates of buildings on the map are positions on a SCHEMATIC plan (arbitrary units),
not GPS. Real latitude/longitude can be typed in by an admin later; none are invented here.
"""
from datetime import time

from extensions import db
from models import (Building, CampusPath, Classroom, Course, Department, Program, Section, Teacher,
                    TeacherExpertise, TimeSlot, User)
from slot_tools import add_slots, build_week_pattern

DEFAULT_TEACHER_PASSWORD = "Teacher@123"
DEFAULT_STUDENT_PASSWORD = "Student@123"
DEFAULT_ADMIN_PASSWORD = "Admin@123"
EMAIL_DOMAIN = "university.edu"

# code, department name, program name, degree, semesters, description
PROGRAMS = [
    ("CSE", "Computer Science and Engineering", "B.Tech Computer Science & Engineering", "B.Tech", 8,
     "Algorithms, systems, data and intelligent software."),
    ("ME", "Mechanical Engineering", "B.Tech Mechanical Engineering", "B.Tech", 8,
     "Design, thermal sciences and manufacturing of machines."),
    ("ECE", "Electronics and Communication Engineering", "B.Tech Electronics & Communication Engineering", "B.Tech", 8,
     "Circuits, signals, communication and embedded systems."),
    ("BT", "Biotechnology", "B.Tech Biotechnology", "B.Tech", 8,
     "Cell and molecular biology with bioprocess engineering."),
    ("PHARM", "Pharmacy", "B.Pharm Pharmacy", "B.Pharm", 8,
     "Pharmaceutical sciences, analysis and clinical pharmacology."),
    ("LAW", "Law", "BA LL.B (Hons.) Integrated Law", "BA LL.B", 10,
     "Integrated arts and law programme with a focus on public and private law."),
]

# dept -> list of (course code, subject name, semester, room type, weekly classes)
SUBJECTS = {
    "CSE": [("CS301", "Data Structures and Algorithms", 3, "lecture", 4), ("CS302", "Database Management Systems", 3, "lecture", 4),
            ("CS401", "Operating Systems", 4, "lecture", 4), ("CS402", "Computer Networks", 4, "lecture", 4),
            ("CS501", "Artificial Intelligence", 5, "lecture", 4)],
    "ME": [("ME301", "Engineering Mechanics", 3, "lecture", 4), ("ME302", "Thermodynamics", 3, "lecture", 4),
           ("ME401", "Fluid Mechanics", 4, "lecture", 4), ("ME402", "Manufacturing Technology", 4, "lab", 4),
           ("ME501", "Machine Design", 5, "lecture", 4)],
    "ECE": [("EC301", "Electronic Devices and Circuits", 3, "lecture", 4), ("EC302", "Digital Electronics", 3, "lecture", 4),
            ("EC401", "Signals and Systems", 4, "lecture", 4), ("EC402", "Communication Systems", 4, "lecture", 4),
            ("EC501", "Microprocessors", 5, "lab", 4)],
    "BT": [("BT301", "Cell Biology", 3, "lecture", 4), ("BT302", "Molecular Biology", 3, "lecture", 4),
           ("BT401", "Biochemistry", 4, "lab", 4), ("BT402", "Genetic Engineering", 4, "lecture", 4),
           ("BT501", "Bioprocess Engineering", 5, "lecture", 4)],
    "PHARM": [("PH301", "Human Anatomy and Physiology", 3, "lecture", 4), ("PH302", "Pharmaceutical Analysis", 3, "lab", 4),
              ("PH401", "Pharmaceutics", 4, "lecture", 4), ("PH402", "Pharmaceutical Chemistry", 4, "lecture", 4),
              ("PH501", "Pharmacology", 5, "lecture", 4)],
    "LAW": [("LW301", "Constitutional Law", 3, "lecture", 4), ("LW302", "Law of Contract", 3, "lecture", 4),
            ("LW401", "Criminal Law", 4, "lecture", 4), ("LW402", "Family Law", 4, "lecture", 4),
            ("LW501", "Legal Methods", 5, "lecture", 4)],
}

# dept -> teachers: (name, gender, designation, subject index taught, second subject index of expertise)
TEACHERS = {
    "CSE": [("Dr. Anita Sharma", "F", "Professor & Head", 1, 0), ("Prof. Rahul Verma", "M", "Professor", 0, 4),
            ("Dr. Meena Iyer", "F", "Associate Professor", 4, 3), ("Mr. Karan Singh", "M", "Assistant Professor", 2, 3),
            ("Dr. Sunil Bhatt", "M", "Associate Professor", 3, 2)],
    "ME": [("Dr. Rajesh Kulkarni", "M", "Professor & Head", 1, 0), ("Prof. Sandeep Yadav", "M", "Professor", 0, 2),
           ("Dr. Neelam Chauhan", "F", "Associate Professor", 2, 1), ("Mr. Tarun Malhotra", "M", "Assistant Professor", 3, 4),
           ("Ms. Pooja Deshmukh", "F", "Assistant Professor", 4, 0)],
    "ECE": [("Dr. Suresh Nair", "M", "Professor & Head", 2, 3), ("Prof. Kavita Joshi", "F", "Professor", 0, 1),
            ("Mr. Vikram Rao", "M", "Assistant Professor", 4, 1), ("Dr. Shalini Menon", "F", "Associate Professor", 3, 2),
            ("Ms. Ritu Agarwal", "F", "Assistant Professor", 1, 0)],
    "BT": [("Dr. Lakshmi Pillai", "F", "Professor & Head", 1, 0), ("Prof. Harish Gowda", "M", "Professor", 0, 3),
           ("Dr. Aparna Reddy", "F", "Associate Professor", 2, 4), ("Mr. Nikhil Bansal", "M", "Assistant Professor", 3, 1),
           ("Dr. Farah Siddiqui", "F", "Associate Professor", 4, 2)],
    "PHARM": [("Dr. Sneha Kapoor", "F", "Professor & Head", 4, 3), ("Prof. Manoj Tripathi", "M", "Professor", 2, 3),
              ("Dr. Ayesha Khan", "F", "Associate Professor", 0, 1), ("Mr. Rohit Saxena", "M", "Assistant Professor", 1, 4),
              ("Ms. Divya Nambiar", "F", "Assistant Professor", 3, 2)],
    "LAW": [("Dr. Arvind Mishra", "M", "Professor & Head", 0, 4), ("Prof. Nandini Rao", "F", "Professor", 1, 3),
            ("Dr. Imran Qureshi", "M", "Associate Professor", 2, 4), ("Ms. Tanvi Oberoi", "F", "Assistant Professor", 3, 1),
            ("Mr. Gaurav Pandey", "M", "Assistant Professor", 4, 0)],
}

# (name, code, kind, dept, floors, plan_x, plan_z, plan_w, plan_d, color, description)
BUILDINGS = [
    ("Main Gate", "GATE", "gate", None, 1, 0, 40, 6, 4, "#f59e0b", "Main entrance and security desk."),
    ("Main Academic Block", "MAB", "academic", None, 4, 0, 14, 26, 14, "#5b8cff", "Shared lecture halls used by every department."),
    ("Administrative Block", "ADM", "admin", None, 3, -34, 22, 18, 12, "#a78bfa", "Registrar, accounts, examination cell and the principal's office."),
    ("Library", "LIB", "library", None, 3, 32, 22, 20, 14, "#34d399", "Central library, reading halls and seminar rooms."),
    ("Computer Science Block", "CSB", "department", "CSE", 3, -40, -6, 20, 14, "#38bdf8", "Department of Computer Science and Engineering."),
    ("Mechanical Block", "MEB", "department", "ME", 3, -40, -28, 20, 14, "#fb923c", "Department of Mechanical Engineering and workshops."),
    ("Electronics Block", "ECB", "department", "ECE", 3, -12, -34, 20, 14, "#facc15", "Department of Electronics and Communication."),
    ("Biotechnology Block", "BTB", "department", "BT", 3, 18, -34, 20, 14, "#4ade80", "Department of Biotechnology."),
    ("Pharmacy Block", "PHB", "department", "PHARM", 3, 44, -20, 20, 14, "#f472b6", "Department of Pharmacy."),
    ("Law Block", "LWB", "department", "LAW", 3, 44, 2, 20, 14, "#c084fc", "School of Law with a moot court."),
    ("Laboratories", "LAB", "lab", None, 2, 8, -10, 22, 12, "#22d3ee", "Central science and computing laboratories."),
    ("Auditorium", "AUD", "auditorium", None, 2, -20, 42, 22, 16, "#fb7185", "Main auditorium for events and convocation."),
    ("Cafeteria", "CAF", "cafeteria", None, 1, 24, 46, 18, 10, "#fbbf24", "Cafeteria and student lounge."),
]

# walkways (building code pairs)
PATHS = [("GATE", "MAB"), ("MAB", "ADM"), ("MAB", "LIB"), ("MAB", "LAB"), ("MAB", "CSB"), ("MAB", "AUD"),
         ("CSB", "MEB"), ("MEB", "ECB"), ("ECB", "LAB"), ("LAB", "BTB"), ("BTB", "PHB"), ("PHB", "LWB"),
         ("LWB", "LIB"), ("LIB", "CAF"), ("AUD", "CAF"), ("ADM", "AUD"), ("CSB", "ADM"), ("LAB", "LIB")]

# building code -> list of (room number, floor, capacity, type)
ROOMS = {
    "MAB": [("LH-101", 0, 80, "lecture"), ("LH-102", 0, 80, "lecture"), ("LH-103", 0, 70, "lecture"),
            ("LH-201", 1, 70, "lecture"), ("LH-202", 1, 60, "lecture"), ("LH-203", 1, 60, "lecture"),
            ("LH-301", 2, 60, "lecture"), ("LH-302", 2, 60, "lecture"), ("LH-401", 3, 50, "lecture")],
    "CSB": [("CS-101", 0, 60, "lecture"), ("CS-102", 0, 60, "lecture"), ("CS-201", 1, 50, "lecture"),
            ("CS-202", 1, 50, "lecture"), ("CSLAB-1", 2, 50, "lab"), ("CSLAB-2", 2, 50, "lab")],
    "MEB": [("ME-101", 0, 60, "lecture"), ("ME-102", 0, 60, "lecture"), ("ME-201", 1, 50, "lecture"),
            ("MWS-1", 0, 50, "lab"), ("MLAB-1", 1, 45, "lab")],
    "ECB": [("EC-101", 0, 60, "lecture"), ("EC-102", 0, 60, "lecture"), ("EC-201", 1, 50, "lecture"),
            ("ELAB-1", 1, 50, "lab"), ("ELAB-2", 2, 50, "lab")],
    "BTB": [("BT-101", 0, 60, "lecture"), ("BT-102", 0, 55, "lecture"), ("BT-201", 1, 50, "lecture"),
            ("BLAB-1", 1, 45, "lab"), ("BLAB-2", 2, 45, "lab")],
    "PHB": [("PH-101", 0, 60, "lecture"), ("PH-102", 0, 55, "lecture"), ("PH-201", 1, 50, "lecture"),
            ("PLAB-1", 1, 45, "lab"), ("PLAB-2", 2, 45, "lab")],
    "LWB": [("LW-101", 0, 70, "lecture"), ("LW-102", 0, 60, "lecture"), ("LW-201", 1, 60, "lecture"),
            ("MOOT-1", 1, 80, "seminar")],
    "LIB": [("SEM-1", 1, 40, "seminar"), ("SEM-2", 1, 40, "seminar"), ("READ-1", 2, 120, "seminar")],
    "ADM": [("BOARD-1", 2, 30, "seminar")],
    "LAB": [("LAB-101", 0, 50, "lab"), ("LAB-102", 0, 50, "lab"), ("LAB-201", 1, 50, "lab"), ("LAB-202", 1, 50, "lab")],
    "AUD": [("AUD-1", 0, 500, "seminar"), ("AUD-ANX", 1, 100, "seminar")],
}

# dept code, semester, section names, students per section
SECTIONS = [
    ("CSE", 3, "AB", 38), ("CSE", 4, "AB", 36), ("CSE", 5, "AB", 34),
    ("ME", 3, "AB", 34), ("ME", 4, "AB", 32), ("ME", 5, "AB", 30),
    ("ECE", 3, "AB", 36), ("ECE", 4, "AB", 34), ("ECE", 5, "AB", 32),
    ("BT", 3, "AB", 30), ("BT", 4, "AB", 28), ("BT", 5, "AB", 26),
    ("PHARM", 3, "AB", 32), ("PHARM", 4, "AB", 30), ("PHARM", 5, "AB", 28),
    ("LAW", 3, "AB", 36), ("LAW", 4, "AB", 34), ("LAW", 5, "AB", 32),
]


def _slug(name):
    cleaned = name.replace("Dr.", "").replace("Prof.", "").replace("Mr.", "").replace("Ms.", "").strip().lower()
    return ".".join(cleaned.replace("-", " ").split())


def _get_or_create(model, defaults=None, **lookup):
    obj = model.query.filter_by(**lookup).first()
    created = False
    if obj is None:
        obj = model(**lookup, **(defaults or {}))
        db.session.add(obj)
        created = True
    return obj, created


def load_university_seed(with_accounts=True):
    """Create the sample university. Returns a dict of how many rows were created."""
    made = {k: 0 for k in ("departments", "programs", "teachers", "courses", "sections", "buildings",
                           "rooms", "paths", "time slots", "accounts")}

    # ---- departments & programs
    depts = {}
    for code, dname, pname, degree, sems, desc in PROGRAMS:
        dept = Department.query.filter_by(code=code).first() or Department.query.filter_by(name=dname).first()
        if dept is None:
            dept = Department(name=dname, code=code)
            db.session.add(dept)
            made["departments"] += 1
        depts[code] = dept
    db.session.flush()
    for code, dname, pname, degree, sems, desc in PROGRAMS:
        prog = Program.query.filter_by(code=f"{degree.replace('.', '').replace(' ', '').upper()}-{code}").first()
        if prog is None:
            db.session.add(Program(code=f"{degree.replace('.', '').replace(' ', '').upper()}-{code}", name=pname,
                                   degree=degree, department_id=depts[code].id, duration_semesters=sems,
                                   description=desc))
            made["programs"] += 1

    # ---- time slots: Monday-Friday 6 periods (lunch after period 4), Saturday 4 periods
    created, _ = add_slots(build_week_pattern(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
                                              time(9, 0), 60, 6, break_after=4, break_minutes=60))
    c2, _ = add_slots(build_week_pattern(["Saturday"], time(9, 0), 60, 4))
    made["time slots"] = created + c2
    db.session.flush()

    # ---- buildings
    buildings = {}
    for name, code, kind, dept, floors, x, z, w, d, color, desc in BUILDINGS:
        b = Building.query.filter_by(code=code).first()
        if b is None:
            b = Building(name=name, code=code, kind=kind, floors=floors, plan_x=x, plan_z=z, plan_w=w, plan_d=d,
                         color=color, description=desc, department_id=depts[dept].id if dept else None)
            db.session.add(b)
            made["buildings"] += 1
        buildings[code] = b
    db.session.flush()
    for a, b in PATHS:
        if not CampusPath.query.filter_by(from_building_id=buildings[a].id, to_building_id=buildings[b].id).first() \
           and not CampusPath.query.filter_by(from_building_id=buildings[b].id, to_building_id=buildings[a].id).first():
            db.session.add(CampusPath(from_building_id=buildings[a].id, to_building_id=buildings[b].id))
            made["paths"] += 1

    # ---- rooms
    for bcode, rooms in ROOMS.items():
        b = buildings[bcode]
        for number, floor, capacity, rtype in rooms:
            room = Classroom.query.filter_by(room_number=number).first()
            if room is None:
                db.session.add(Classroom(room_number=number, building=b.name, building_id=b.id, floor=floor,
                                         capacity=capacity, room_type=rtype))
                made["rooms"] += 1
            elif room.building_id is None:                 # an existing room: just link it to the map
                room.building_id, room.floor, room.building = b.id, floor, b.name
    db.session.flush()

    # ---- teachers, courses, expertise
    courses_by_dept = {}
    for dcode, subjects in SUBJECTS.items():
        for code, name, sem, rtype, weekly in subjects:
            course = Course.query.filter_by(code=code).first()
            if course is None:
                section_students = max(s[3] for s in SECTIONS if s[0] == dcode and s[1] == sem)
                course = Course(code=code, name=name, department_id=depts[dcode].id, semester=sem,
                                room_type=rtype, weekly_classes=weekly, student_count=section_students)
                db.session.add(course)
                made["courses"] += 1
            courses_by_dept.setdefault(dcode, []).append(course)
    db.session.flush()

    employee_no = 1000
    for dcode, rows in TEACHERS.items():
        for idx, (name, gender, designation, subj_i, alt_i) in enumerate(rows):
            employee_no += 1
            email = f"{_slug(name)}@{EMAIL_DOMAIN}"
            teacher = Teacher.query.filter_by(email=email).first() or Teacher.query.filter_by(name=name).first()
            if teacher is None:
                teacher = Teacher(name=name, email=email, department_id=depts[dcode].id)
                db.session.add(teacher)
                made["teachers"] += 1
            teacher.employee_id = teacher.employee_id or f"EMP{employee_no}"
            teacher.designation = teacher.designation or designation
            teacher.gender = teacher.gender or gender
            teacher.phone = teacher.phone or f"+91 98{employee_no:04d}{(employee_no * 7) % 10000:04d}"
            teacher.max_weekly_hours = teacher.max_weekly_hours or 18
            teacher.bio = teacher.bio or f"{designation}, {depts[dcode].name}. Teaches {courses_by_dept[dcode][subj_i].name}."
            db.session.flush()
            main_course = courses_by_dept[dcode][subj_i]
            if main_course.teacher_id is None:
                main_course.teacher_id = teacher.id
            for course in {main_course, courses_by_dept[dcode][alt_i]}:
                _get_or_create(TeacherExpertise, teacher_id=teacher.id, course_id=course.id)
            if with_accounts and teacher.user_id is None:
                user = User.query.filter_by(email=email).first()
                if user is None:
                    user = User(name=name, email=email, role="teacher", department_id=depts[dcode].id,
                                must_change_password=True)
                    user.set_password(DEFAULT_TEACHER_PASSWORD)
                    db.session.add(user)
                    made["accounts"] += 1
                    db.session.flush()
                if user.role == "teacher" and not User.query.join(Teacher, Teacher.user_id == User.id).filter(
                        User.id == user.id).first():
                    teacher.user_id = user.id
    db.session.flush()

    # ---- sections
    for dcode, sem, names, count in SECTIONS:
        for letter in names:
            sec = Section.query.filter_by(department_id=depts[dcode].id, semester=sem, name=letter).first()
            if sec is None:
                db.session.add(Section(name=letter, department_id=depts[dcode].id, semester=sem,
                                       student_count=count))
                made["sections"] += 1
    db.session.flush()

    # ---- demo accounts (admin + one student per program), only when missing
    if with_accounts:
        if not User.query.filter_by(role="admin").first():
            admin = User(name="University Admin", email=f"admin@{EMAIL_DOMAIN}", role="admin",
                         must_change_password=True)
            admin.set_password(DEFAULT_ADMIN_PASSWORD)
            db.session.add(admin)
            made["accounts"] += 1
        for dcode, names in (("CSE", "Aarav Mehta"), ("ME", "Kabir Joshi"), ("ECE", "Ishita Verma"),
                             ("BT", "Meera Nair"), ("PHARM", "Sana Qureshi"), ("LAW", "Riya Kapoor")):
            email = f"{names.split()[0].lower()}.{dcode.lower()}@{EMAIL_DOMAIN}"
            if not User.query.filter_by(email=email).first():
                section = Section.query.filter_by(department_id=depts[dcode].id, semester=3, name="A").first()
                s = User(name=names, email=email, role="student", department_id=depts[dcode].id,
                         semester=3, section_id=section.id if section else None,
                         must_change_password=True)
                s.set_password(DEFAULT_STUDENT_PASSWORD)
                db.session.add(s)
                made["accounts"] += 1

    db.session.commit()
    return made


def generate_timetable(time_limit=60, seed=7, sa_iterations=20000, sa_time_limit=15):
    """Run the real solver (CP-SAT + Simulated Annealing) and return the Generation row."""
    from models import Generation
    from solver.runner import create_generation, run_generation
    gen_id = create_generation()
    run_generation(gen_id, time_limit, seed, sa_iterations, sa_time_limit)
    return db.session.get(Generation, gen_id)
