"""
tests/test_edge_cases.py - Phase 6 sweep: unusual or extreme inputs that must never crash
the app, even when they can't produce a timetable. Complements test_solver.py and
test_optimizer.py, which cover the normal-sized sample college.
"""
from datetime import time as dtime

import pytest

from config import TestConfig
from extensions import db
from models import (Classroom, ConstraintSetting, Course, Department, Section, Teacher,
                    TimeSlot)
from solver.objective import KEYS, ensure_default_settings, load_weights
from solver.precheck import has_errors, run_precheck
from solver.problem import load_problem
from solver.simulated_annealing import anneal
from solver.cp_sat_solver import solve
from solver.validator import validate
from tests.conftest import _make_app


def tiny_college(app):
    """One course, one section, one room, one slot: the smallest schedulable college."""
    with app.app_context():
        d = Department(name="X", code="X")
        db.session.add(d)
        db.session.flush()
        t = Teacher(name="T", department=d)
        r = Classroom(room_number="R1", capacity=10, room_type="lecture")
        ts = TimeSlot(day="Monday", slot_index=0, start_time=dtime(9, 0), end_time=dtime(10, 0))
        s = Section(name="A", department=d, semester=1, student_count=5)
        db.session.add_all([t, r, ts, s])
        db.session.flush()
        db.session.add(Course(code="C1", name="C1", department=d, semester=1, teacher=t,
                              room_type="lecture", weekly_classes=1, student_count=5))
        db.session.commit()


def test_completely_empty_database_is_reported_not_crashed(app):
    with app.app_context():
        problem = load_problem()
        assert problem.requirements == []
        issues = run_precheck(problem)
    assert has_errors(issues)
    assert {"NO_COURSES", "NO_SECTIONS", "NO_SLOTS", "NO_ROOMS"} <= {i.code for i in issues}


def test_smallest_possible_schedulable_college(app):
    tiny_college(app)
    with app.app_context():
        problem = load_problem()
        assert not has_errors(run_precheck(problem))
        result = solve(problem, seed=1, workers=1)
        assert result.outcome == "solved" and len(result.assignments) == 1
        assert validate(problem, result.assignments)[0] == []
        annealed = anneal(problem, result.assignments, load_weights(), iterations=200, seed=1)
    assert annealed.assignments == list(result.assignments)          # nothing else to try
    assert annealed.stats["stopped_by"] == "nothing to improve"


def test_annealing_with_every_weight_at_zero_is_a_no_op(generated_app):
    with generated_app.app_context():
        problem = load_problem()
        start = solve(problem, seed=42, workers=1).assignments
        result = anneal(problem, start, {k: 0 for k in KEYS}, iterations=10000, seed=1)
    assert result.assignments == list(start) and result.stats["stopped_by"] == "nothing to improve"


def test_annealing_with_one_weight_at_the_maximum(generated_app):
    with generated_app.app_context():
        problem = load_problem()
        start = solve(problem, seed=42, workers=1).assignments
        weights = {k: 0 for k in KEYS}
        weights["teacher_preference"] = 100
        result = anneal(problem, start, weights, iterations=20000, seed=1)
    assert validate(problem, result.assignments)[0] == []


def test_settings_can_be_enabled_with_zero_weight(app):
    with app.app_context():
        ensure_default_settings()
        for setting in ConstraintSetting.query.all():
            setting.enabled, setting.weight = True, 0
        db.session.commit()
        weights = load_weights()
    assert all(v == 0 for v in weights.values())


def test_every_teacher_unavailable_is_reported_cleanly(demo_app):
    with demo_app.app_context():
        Teacher.query.update({"availability": "[]"})
        db.session.commit()
        issues = run_precheck(load_problem())
    assert has_errors(issues)
    assert {i.code for i in issues} & {"TEACHER_NO_SLOTS"}


def test_no_rooms_in_service_is_reported_cleanly(demo_app):
    with demo_app.app_context():
        Classroom.query.update({"available": False})
        db.session.commit()
        issues = run_precheck(load_problem())
    assert has_errors(issues) and "NO_ROOMS" in {i.code for i in issues}


def test_course_that_needs_more_classes_than_exist_never_crashes(demo_app):
    with demo_app.app_context():
        Course.query.filter_by(code="CS301").one().weekly_classes = 10
        db.session.commit()
        problem = load_problem()
        issues = run_precheck(problem)
        if not has_errors(issues):
            result = solve(problem, seed=1, workers=1)
            assert result.outcome in ("solved", "infeasible")
            if result.outcome == "solved":
                assert validate(problem, result.assignments)[0] == []


def test_dangling_reference_is_caught_not_crashed(generated_app):
    """A timetable entry pointing at a teacher id that no longer exists must fail rule 10, not raise."""
    from solver.problem import Assignment
    with generated_app.app_context():
        problem = load_problem()
        result = solve(problem, seed=1, workers=1)
        broken = list(result.assignments)
        broken[0] = Assignment(broken[0].course_id, broken[0].section_id, 999999,
                               broken[0].room_id, broken[0].slot_id)
        violations, _ = validate(problem, broken)
    assert any(v.rule == 10 for v in violations)


def test_department_with_teachers_but_no_students_of_its_own():
    """The sample college's Applied Mathematics department: teachers, no sections, no courses of its own."""
    app = _make_app(TestConfig)
    from demo_data import load_demo_data
    with app.app_context():
        load_demo_data()
        math = Department.query.filter_by(code="MATH").one()
        assert math.sections == [] and math.courses == []
        assert len(math.teachers) > 0
        problem = load_problem()
        assert not has_errors(run_precheck(problem))


def test_section_with_zero_students():
    """A section with 0 students is valid data (e.g. not yet enrolled) and must not break the solver."""
    app = _make_app(TestConfig)
    with app.app_context():
        d = Department(name="X", code="X")
        db.session.add(d)
        db.session.flush()
        t = Teacher(name="T", department=d)
        r = Classroom(room_number="R1", capacity=10, room_type="lecture")
        ts = TimeSlot(day="Monday", slot_index=0, start_time=dtime(9, 0), end_time=dtime(10, 0))
        s = Section(name="A", department=d, semester=1, student_count=0)
        db.session.add_all([t, r, ts, s])
        db.session.flush()
        db.session.add(Course(code="C1", name="C1", department=d, semester=1, teacher=t,
                              room_type="lecture", weekly_classes=1, student_count=0))
        db.session.commit()
        problem = load_problem()
        result = solve(problem, seed=1, workers=1)
    assert result.outcome == "solved"
