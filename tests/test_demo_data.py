"""
Checks that the sample college is really schedulable, and that the
"infeasible" variant really is not.

The small CP-SAT model below is a compact preview of the Phase 3 solver. It
models the hard constraints: teacher, room and section clashes, room capacity
and type, weekly class counts, and teacher availability.
"""
import pytest

from demo_data import load_demo_data
from models import Classroom, Course, Section, Teacher, TimeSlot
from tests.conftest import _make_app
from config import TestConfig

cp_model = pytest.importorskip("ortools.sat.python.cp_model")


def solve(app):
    """Return the CP-SAT status name for the data currently in the database."""
    with app.app_context():
        slots = TimeSlot.query.all()
        rooms = Classroom.query.filter_by(available=True).all()
        model = cp_model.CpModel()
        by_teacher, by_room, by_section = {}, {}, {}

        for course in Course.query.all():
            teacher = course.teacher
            allowed = teacher.get_availability() if teacher else []
            allowed = {s.id for s in slots} if allowed is None else set(allowed or [])
            for section in Section.query.filter_by(department_id=course.department_id,
                                                   semester=course.semester):
                choices = []
                for room in rooms:
                    if room.room_type != course.room_type or room.capacity < course.student_count:
                        continue
                    for slot in slots:
                        if slot.id not in allowed:
                            continue
                        var = model.NewBoolVar(f"x{course.id}_{section.id}_{room.id}_{slot.id}")
                        choices.append(var)
                        by_teacher.setdefault((teacher.id, slot.id), []).append(var)
                        by_room.setdefault((room.id, slot.id), []).append(var)
                        by_section.setdefault((section.id, slot.id), []).append(var)
                if len(choices) < course.weekly_classes:
                    return "INFEASIBLE"      # not even enough possible placements
                model.Add(sum(choices) == course.weekly_classes)

        for group in (by_teacher, by_room, by_section):
            for variables in group.values():
                model.Add(sum(variables) <= 1)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = 30
        return solver.StatusName(solver.Solve(model))


def test_demo_college_has_the_promised_size(demo_app):
    with demo_app.app_context():
        assert Course.query.count() == 17
        assert Teacher.query.count() == 10
        assert Classroom.query.count() == 10
        assert TimeSlot.query.count() == 30
        assert Section.query.count() == 5


def test_every_demo_course_has_a_teacher(demo_app):
    with demo_app.app_context():
        assert Course.query.filter(Course.teacher_id.is_(None)).count() == 0


def test_demo_data_is_feasible(demo_app):
    assert solve(demo_app) in ("OPTIMAL", "FEASIBLE")


def test_infeasible_variant_is_infeasible():
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
    assert solve(app) == "INFEASIBLE"


def test_loading_demo_data_twice_does_nothing(demo_app):
    with demo_app.app_context():
        assert load_demo_data() is None
        assert Course.query.count() == 17


def test_each_deliberate_mistake_is_infeasible_on_its_own():
    """Fixing either mistake alone must not be enough - both are real problems."""
    from extensions import db

    # Only the teacher-availability mistake left (remove the oversized lab).
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
        db.session.delete(Course.query.filter_by(code="CS590").one())
        db.session.commit()
    assert solve(app) == "INFEASIBLE"

    # Only the oversized-lab mistake left (give Ms. Gupta her week back).
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
        Teacher.query.filter_by(name="Ms. Neha Gupta").one().set_availability(None)
        db.session.commit()
    assert solve(app) == "INFEASIBLE"

    # Fixing both gives a schedulable college again.
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
        db.session.delete(Course.query.filter_by(code="CS590").one())
        Teacher.query.filter_by(name="Ms. Neha Gupta").one().set_availability(None)
        db.session.commit()
    assert solve(app) in ("OPTIMAL", "FEASIBLE")
