"""Tests for the precheck, the CP-SAT solver and the independent validator."""
from dataclasses import replace

import pytest

from config import TestConfig
from demo_data import load_demo_data
from extensions import db
from models import Classroom, Course, Teacher, TimeSlot
from solver.cp_sat_solver import solve
from solver.precheck import has_errors, run_precheck
from solver.problem import load_problem
from solver.validator import validate
from tests.conftest import _make_app


def codes(issues, severity=None):
    return {i.code for i in issues if severity is None or i.severity == severity}


@pytest.fixture()
def solved(demo_app):
    """(problem, assignments) for the sample college."""
    with demo_app.app_context():
        problem = load_problem()
        result = solve(problem, time_limit=30, seed=42, workers=1)
        assert result.outcome == "solved"
        return problem, result.assignments


# ---------------------------------------------------------------- solver
def test_solver_solves_sample_college(solved):
    problem, assignments = solved
    assert len(assignments) == sum(r.count for r in problem.requirements) == 58
    violations, checks = validate(problem, assignments)
    assert violations == []
    assert all(c["passed"] for c in checks) and len(checks) == 11


def test_same_seed_gives_same_timetable(demo_app):
    with demo_app.app_context():
        problem = load_problem()
        a = solve(problem, seed=7, workers=1).assignments
        b = solve(problem, seed=7, workers=1).assignments
    assert a == b


def test_other_seeds_are_also_valid(demo_app):
    with demo_app.app_context():
        problem = load_problem()
        for seed in (1, 2, 3):
            result = solve(problem, seed=seed, workers=1)
            assert validate(problem, result.assignments)[0] == []


def test_solver_never_uses_disallowed_rooms_or_slots(solved):
    problem, assignments = solved
    for a in assignments:
        course, room = problem.courses[a.course_id], problem.rooms[a.room_id]
        assert room.room_type == course.room_type and room.capacity >= course.students
        teacher = problem.teachers[a.teacher_id]
        assert teacher.availability is None or a.slot_id in teacher.availability


def test_out_of_service_room_is_never_used(demo_app):
    with demo_app.app_context():
        for room in Classroom.query.filter(Classroom.room_number.in_(["LH-101", "LH-102"])):
            room.available = False
        db.session.commit()
        problem = load_problem()
        result = solve(problem, seed=1, workers=1)
        used = {problem.rooms[a.room_id].number for a in result.assignments}
    assert result.outcome == "solved" and not used & {"LH-101", "LH-102"}


# ------------------------------------------------------------ infeasible
def test_solver_finds_core_of_hidden_infeasibility(demo_app):
    """Each teacher has enough slots on their own, but together they overload one section."""
    with demo_app.app_context():
        two = [s.id for s in TimeSlot.query.filter_by(day="Monday").limit(2)]
        Teacher.query.filter_by(name="Ms. Neha Gupta").one().set_availability(two)
        Teacher.query.filter_by(name="Dr. Meena Iyer").one().set_availability(two)
        Course.query.filter_by(code="MA501").one().weekly_classes = 2
        Course.query.filter_by(code="CS502").one().weekly_classes = 1
        Course.query.filter_by(code="CS504").one().weekly_classes = 1
        db.session.commit()
        problem = load_problem()
        assert not has_errors(run_precheck(problem))          # counting checks cannot see it
        result = solve(problem, seed=1, workers=1)
        names = {problem.requirement_name(r) for r in result.core}
        # The core must be a real conflict on its own: solving only those classes is impossible too.
        only_core = replace(problem, requirements=list(result.core))
        alone = solve(only_core, seed=1, workers=1, diagnose=False)
    assert result.outcome == "infeasible" and result.core_found
    assert "MA501 for CSE Sem 5 - A" in names and len(names) >= 2       # a small group, not everything
    assert names <= {"MA501 for CSE Sem 5 - A", "CS502 for CSE Sem 5 - A", "CS504 for CSE Sem 5 - A"}
    assert alone.outcome == "infeasible"


def test_class_with_no_placement_is_reported_as_core(demo_app):
    with demo_app.app_context():
        Course.query.filter_by(code="CS303").one().student_count = 500
        db.session.commit()
        problem = load_problem()
        result = solve(problem, workers=1)
    assert result.outcome == "infeasible"
    assert {problem.courses[r.course_id].code for r in result.core} == {"CS303"}


# -------------------------------------------------------------- precheck
def test_precheck_is_clean_for_sample_college(demo_app):
    with demo_app.app_context():
        assert run_precheck(load_problem()) == []


def test_precheck_reports_both_deliberate_mistakes_with_fixes():
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
        issues = run_precheck(load_problem())
    assert codes(issues, "error") == {"ROOM_TOO_SMALL", "COURSE_EXCEEDS_TEACHER_SLOTS"}
    assert all(i.suggestion for i in issues)
    assert "Ms. Neha Gupta" in next(i for i in issues if i.code == "COURSE_EXCEEDS_TEACHER_SLOTS").message


def test_precheck_empty_database():
    app = _make_app(TestConfig)
    with app.app_context():
        issues = run_precheck(load_problem())
    assert {"NO_COURSES", "NO_SLOTS", "NO_ROOMS", "NO_SECTIONS"} <= codes(issues, "error")


def test_precheck_course_without_teacher(demo_app):
    with demo_app.app_context():
        Course.query.filter_by(code="CS301").one().teacher_id = None
        db.session.commit()
        assert "COURSE_NO_TEACHER" in codes(run_precheck(load_problem()), "error")


def test_precheck_no_room_of_type(demo_app):
    with demo_app.app_context():
        Classroom.query.filter_by(room_type="lab").update({"available": False})
        db.session.commit()
        assert "NO_ROOM_OF_TYPE" in codes(run_precheck(load_problem()), "error")


def test_precheck_teacher_overloaded(demo_app):
    with demo_app.app_context():
        ids = [s.id for s in TimeSlot.query.limit(5)]
        Teacher.query.filter_by(name="Dr. Priya Mehta").one().set_availability(ids)   # 9 classes, 5 slots
        db.session.commit()
        assert "TEACHER_OVERLOADED" in codes(run_precheck(load_problem()), "error")


def test_precheck_teacher_with_no_slots(demo_app):
    with demo_app.app_context():
        teacher = Teacher.query.filter_by(name="Dr. Priya Mehta").one()
        teacher.availability = "[]"
        db.session.commit()
        assert "TEACHER_NO_SLOTS" in codes(run_precheck(load_problem()), "error")


def test_precheck_section_overloaded(demo_app):
    with demo_app.app_context():
        for code in ("CS301", "CS302", "MA301", "CS303"):
            Course.query.filter_by(code=code).one().weekly_classes = 10
        db.session.commit()
        assert "SECTION_OVERLOADED" in codes(run_precheck(load_problem()), "error")


def test_precheck_room_capacity_load(demo_app):
    with demo_app.app_context():
        Classroom.query.filter(Classroom.room_type == "lab", Classroom.room_number != "CLAB-1").update(
            {"available": False}, synchronize_session=False)
        for course in Course.query.filter_by(room_type="lab"):
            course.weekly_classes = 10
        db.session.commit()
        assert "ROOM_CAPACITY_LOAD" in codes(run_precheck(load_problem()), "error")


def test_precheck_warns_about_unmatched_courses_and_sections(demo_app):
    with demo_app.app_context():
        Course.query.filter_by(code="CS301").one().semester = 8      # no section for semester 8
        db.session.commit()
        assert "COURSE_NO_SECTION" in codes(run_precheck(load_problem()), "warning")


# ------------------------------------------------------------- validator
def tamper(solved, change):
    """Apply `change(assignments, problem)` to a copy and return the violated rule numbers."""
    problem, assignments = solved
    bad = list(assignments)
    change(bad, problem)
    violations, checks = validate(problem, bad)
    return {v.rule for v in violations}, checks


def index_of(assignments, predicate, start=0):
    return next(i for i in range(start, len(assignments)) if predicate(assignments[i]))


def test_validator_detects_teacher_clash(solved):
    def change(bad, problem):
        a = bad[0]
        j = index_of(bad, lambda x: x.teacher_id == a.teacher_id and x.slot_id != a.slot_id, 1)
        bad[j] = replace(bad[j], slot_id=a.slot_id)
    rules, _ = tamper(solved, change)
    assert 1 in rules


def test_validator_detects_room_clash(solved):
    def change(bad, problem):
        a = bad[0]
        j = index_of(bad, lambda x: (x.course_id, x.section_id) != (a.course_id, a.section_id)
                     and x.slot_id != a.slot_id and x.room_id != a.room_id, 1)
        bad[j] = replace(bad[j], slot_id=a.slot_id, room_id=a.room_id)
    assert 2 in tamper(solved, change)[0]


def test_validator_detects_course_clash(solved):
    def change(bad, problem):
        a = bad[index_of(bad, lambda x: problem.courses[x.course_id].code == "CS301")]
        j = index_of(bad, lambda x: x.course_id == a.course_id and x.section_id != a.section_id)
        bad[j] = replace(bad[j], slot_id=a.slot_id)
    assert 3 in tamper(solved, change)[0]


def test_validator_detects_capacity(solved):
    def change(bad, problem):
        room_id = bad[0].room_id
        problem.rooms[room_id] = replace(problem.rooms[room_id], capacity=1)
    assert 4 in tamper(solved, change)[0]


def test_validator_detects_wrong_room_type(solved):
    def change(bad, problem):
        i = index_of(bad, lambda x: problem.courses[x.course_id].room_type == "lab")
        lecture_room = next(r.id for r in problem.rooms.values() if r.room_type == "lecture")
        bad[i] = replace(bad[i], room_id=lecture_room)
    assert 5 in tamper(solved, change)[0]


def test_validator_detects_missing_and_extra_classes(solved):
    def missing(bad, problem):
        bad.pop()
    def extra(bad, problem):
        other = index_of(bad, lambda x: x.slot_id != bad[0].slot_id and x.room_id != bad[0].room_id)
        bad.append(replace(bad[0], slot_id=bad[other].slot_id, room_id=bad[other].room_id))
    assert 6 in tamper(solved, missing)[0]
    assert 6 in tamper(solved, extra)[0]


def test_validator_detects_teacher_outside_availability(solved):
    def change(bad, problem):
        i = index_of(bad, lambda x: problem.teachers[x.teacher_id].name == "Ms. Neha Gupta")
        friday = next(s.id for s in problem.slots.values() if s.day == "Friday")
        bad[i] = replace(bad[i], slot_id=friday)
    assert 7 in tamper(solved, change)[0]


def test_validator_detects_section_overlap(solved):
    def change(bad, problem):
        a = bad[0]
        j = index_of(bad, lambda x: x.section_id == a.section_id and x.course_id != a.course_id
                     and x.slot_id != a.slot_id, 1)
        bad[j] = replace(bad[j], slot_id=a.slot_id)
    assert 8 in tamper(solved, change)[0]


def test_validator_detects_duplicates(solved):
    rules, _ = tamper(solved, lambda bad, problem: bad.append(bad[0]))
    assert 9 in rules


def test_validator_detects_invalid_references(solved):
    def bad_teacher(bad, problem):
        bad[0] = replace(bad[0], teacher_id=99999)
    def wrong_teacher(bad, problem):
        other = next(t for t in problem.teachers if t != bad[0].teacher_id)
        bad[0] = replace(bad[0], teacher_id=other)
    def dead_room(bad, problem):
        problem.rooms[bad[0].room_id] = replace(problem.rooms[bad[0].room_id], available=False)
    def no_slot(bad, problem):
        bad[0] = replace(bad[0], slot_id=99999)
    for change in (bad_teacher, wrong_teacher, dead_room, no_slot):
        assert 10 in tamper(solved, change)[0]


def test_validator_reports_which_checks_failed(solved):
    rules, checks = tamper(solved, lambda bad, problem: bad.append(bad[0]))
    failed = {c["rule"] for c in checks if not c["passed"]}
    assert failed == rules and 9 in failed
