"""Tests for the soft-constraint objective, Simulated Annealing, room assignment and Constraint Settings."""
import random
import time
from dataclasses import replace

import pytest

from config import TestConfig
from extensions import db
from models import ConstraintSetting, Generation
from solver import runner
from solver.constraints import eligible_rooms, eligible_slots
from solver.cp_sat_solver import assign_rooms, solve
from solver.objective import (DEFAULT_WEIGHTS, KEYS, SOFT_CONSTRAINTS, ensure_default_settings,
                              evaluate, load_weights)
from solver.problem import (Assignment, CourseInfo, Problem, Requirement, RoomInfo, SectionInfo,
                            SlotInfo, TeacherInfo, effective_students, load_problem)
from solver.simulated_annealing import anneal
from solver.validator import validate
from tests.conftest import _make_app, login, run_generation_now

ONES = {key: 1 for key in KEYS}


def only(key, weight=1):
    """Weights where just one soft constraint is on."""
    return {k: (weight if k == key else 0) for k in KEYS}


def tiny_problem(preferred=frozenset()):
    """2 days x 4 periods. Slot id = day*4 + period + 1. Teachers 1 and 2."""
    p = Problem()
    for d, day in enumerate(["Monday", "Tuesday"]):
        for k in range(4):
            p.slots[d * 4 + k + 1] = SlotInfo(d * 4 + k + 1, day, k, f"{9 + k}:00", f"{10 + k}:00")
    p.teachers[1] = TeacherInfo(1, "T1", None, frozenset(preferred))
    p.teachers[2] = TeacherInfo(2, "T2", None, frozenset())
    return p


def slot(day, period):                                    # helper for readability
    return day * 4 + period + 1


def A(course, section, teacher, room, s):
    return Assignment(course, section, teacher, room, s)


# ------------------------------------------------------------- objective
def test_teacher_preference_penalty():
    p = tiny_problem(preferred={slot(0, 0)})
    assert evaluate(p, [A(1, 1, 1, 1, slot(0, 1))], ONES).raw["teacher_preference"] == 1
    assert evaluate(p, [A(1, 1, 1, 1, slot(0, 0))], ONES).raw["teacher_preference"] == 0
    assert evaluate(p, [A(1, 1, 2, 1, slot(0, 1))], ONES).raw["teacher_preference"] == 0   # no preferences set


def test_student_gap_penalty():
    p = tiny_problem()
    far = [A(1, 1, 1, 1, slot(0, 0)), A(2, 1, 2, 1, slot(0, 3))]
    close = [A(1, 1, 1, 1, slot(0, 1)), A(2, 1, 2, 1, slot(0, 2))]
    other_day = [A(1, 1, 1, 1, slot(0, 0)), A(2, 1, 2, 1, slot(1, 3))]
    assert evaluate(p, far, ONES).raw["student_gaps"] == 2
    assert evaluate(p, close, ONES).raw["student_gaps"] == 0
    assert evaluate(p, other_day, ONES).raw["student_gaps"] == 0


def test_teacher_idle_penalty():
    p = tiny_problem()
    idle = [A(1, 1, 1, 1, slot(0, 0)), A(2, 2, 1, 2, slot(0, 2))]
    assert evaluate(p, idle, ONES).raw["teacher_idle"] == 1


def test_early_late_penalty():
    p = tiny_problem()
    for period, expected in [(0, 1), (1, 0), (2, 0), (3, 1)]:
        assert evaluate(p, [A(1, 1, 1, 1, slot(0, period))], ONES).raw["early_late"] == expected


def test_room_change_penalty():
    p = tiny_problem()
    changes = [A(1, 1, 1, 1, slot(0, 1)), A(2, 1, 2, 2, slot(0, 2))]
    same = [A(1, 1, 1, 1, slot(0, 1)), A(2, 1, 2, 1, slot(0, 2))]
    assert evaluate(p, changes, ONES).raw["room_changes"] == 1
    assert evaluate(p, same, ONES).raw["room_changes"] == 0


def test_weekly_spread_penalty():
    p = tiny_problem()
    same_day = [A(1, 1, 1, 1, slot(0, 1)), A(1, 1, 1, 1, slot(0, 2))]
    different = [A(1, 1, 1, 1, slot(0, 1)), A(1, 1, 1, 1, slot(1, 1))]
    assert evaluate(p, same_day, ONES).raw["weekly_spread"] == 1
    assert evaluate(p, different, ONES).raw["weekly_spread"] == 0


def test_balanced_days_penalty():
    p = tiny_problem()
    lopsided = [A(c, 1, 1, 1, slot(0, c - 1)) for c in (1, 2, 3, 4)]                 # 4 on Monday, 0 on Tuesday
    even = [A(c, 1, 1, 1, slot(c // 3, (c - 1) % 2 + 1)) for c in (1, 2, 3, 4)]      # 2 and 2
    assert evaluate(p, lopsided, ONES).raw["balanced_days"] == 8
    assert evaluate(p, even, ONES).raw["balanced_days"] == 0


def test_weights_multiply_and_zero_switches_off():
    p = tiny_problem(preferred={slot(0, 0)})
    plan = [A(1, 1, 1, 1, slot(0, 1)), A(2, 1, 2, 1, slot(0, 3))]      # 1 preference miss, 1 gap, 1 late
    score = evaluate(p, plan, {**ONES, "teacher_preference": 10, "student_gaps": 0})
    assert score.raw["student_gaps"] == 1 and score.weighted["student_gaps"] == 0
    assert score.weighted["teacher_preference"] == 10
    assert score.total == sum(score.weighted.values())
    assert evaluate(p, plan, {k: 0 for k in KEYS}).total == 0


# ------------------------------------------------------ settings storage
def test_default_settings_are_created_and_loaded(app):
    with app.app_context():
        ConstraintSetting.query.delete()
        db.session.commit()
        assert ensure_default_settings() == len(SOFT_CONSTRAINTS)
        assert ensure_default_settings() == 0                      # second call adds nothing
        assert load_weights() == DEFAULT_WEIGHTS


def test_disabled_constraint_loads_as_zero(app):
    with app.app_context():
        load_weights()
        ConstraintSetting.query.filter_by(name="Student gaps").one().enabled = False
        ConstraintSetting.query.filter_by(name="Room changes").one().weight = 9
        db.session.commit()
        weights = load_weights()
    assert weights["student_gaps"] == 0 and weights["room_changes"] == 9


# ----------------------------------------------------------- annealing
@pytest.fixture()
def start(demo_app):
    """(problem, CP-SAT assignments, default weights) for the sample college."""
    with demo_app.app_context():
        problem = load_problem()
        return problem, solve(problem, seed=42, workers=1).assignments, dict(DEFAULT_WEIGHTS)


def test_annealing_improves_the_score_and_keeps_hard_rules(start):
    problem, initial, weights = start
    result = anneal(problem, initial, weights, iterations=20000, seed=42)
    assert result.final_cost < result.initial_cost * 0.5             # a big improvement on this data
    assert validate(problem, result.assignments)[0] == []
    assert result.stats["accepted"] > 0 and result.stats["improved"] > 0


def test_tracked_cost_matches_a_fresh_evaluation(start):
    """The fast incremental scoring must agree exactly with scoring from scratch."""
    problem, initial, weights = start
    result = anneal(problem, initial, weights, iterations=15000, seed=3)
    assert result.final_cost == pytest.approx(evaluate(problem, result.assignments, weights).total)
    assert result.initial_cost == pytest.approx(evaluate(problem, initial, weights).total)


def test_annealing_never_breaks_a_hard_rule_at_any_step(start):
    problem, initial, weights = start
    anneal(problem, initial, weights, iterations=2500, seed=11, paranoid=True)   # asserts inside


def test_annealing_is_repeatable_for_a_seed(start):
    problem, initial, weights = start
    a = anneal(problem, initial, weights, iterations=4000, seed=9)
    b = anneal(problem, initial, weights, iterations=4000, seed=9)
    assert a.assignments == b.assignments and a.stats["accepted"] == b.stats["accepted"]


def test_annealing_result_is_never_worse_than_the_start(start):
    problem, initial, weights = start
    for seed in (1, 2, 3):
        result = anneal(problem, initial, weights, iterations=300, seed=seed)
        assert result.final_cost <= result.initial_cost


def test_time_limit_stops_the_search(start):
    problem, initial, weights = start
    began = time.perf_counter()
    result = anneal(problem, initial, weights, iterations=50_000_000, time_limit=0.4, seed=1)
    assert time.perf_counter() - began < 3
    assert result.stats["stopped_by"] == "time limit"
    assert validate(problem, result.assignments)[0] == []


def test_nothing_to_optimise_when_all_weights_are_zero(start):
    problem, initial, _ = start
    result = anneal(problem, initial, {k: 0 for k in KEYS}, iterations=5000, seed=1)
    assert result.assignments == list(initial) and result.stats["stopped_by"] == "nothing to improve"


@pytest.mark.parametrize("key", KEYS)
def test_each_soft_constraint_can_be_optimised_on_its_own(start, key):
    problem, initial, _ = start
    weights = only(key)
    before = evaluate(problem, initial, weights).raw[key]
    result = anneal(problem, initial, weights, iterations=15000, seed=5)
    after = evaluate(problem, result.assignments, weights).raw[key]
    assert after <= before
    assert validate(problem, result.assignments)[0] == []


def test_higher_weight_gets_more_attention(start):
    problem, initial, _ = start
    weights = {**{k: 1 for k in KEYS}, "teacher_preference": 50}
    result = anneal(problem, initial, weights, iterations=20000, seed=5)
    score = evaluate(problem, result.assignments, weights)
    assert score.raw["teacher_preference"] == 0


def test_single_class_is_left_alone(start):
    problem, initial, weights = start
    result = anneal(problem, initial[:1], weights, iterations=100, seed=1)
    assert result.assignments == list(initial[:1])


# ------------------------------------------- room assignment and CP-SAT model
def test_assign_rooms_gives_biggest_need_the_biggest_room():
    p = Problem()
    p.slots[1] = SlotInfo(1, "Monday", 0, "09:00", "10:00")
    p.rooms = {1: RoomInfo(1, "Small", 30, "lecture", True), 2: RoomInfo(2, "Big", 80, "lecture", True)}
    p.sections = {1: SectionInfo(1, "S1", 1, 1, 60), 2: SectionInfo(2, "S2", 1, 1, 20)}
    p.teachers = {1: TeacherInfo(1, "T1", None, frozenset()), 2: TeacherInfo(2, "T2", None, frozenset())}
    p.courses = {1: CourseInfo(1, "BIG", "Big", 1, 1, 1, "lecture", 1, 60),
                 2: CourseInfo(2, "SML", "Small", 1, 1, 2, "lecture", 1, 20)}
    chosen = [(Requirement(2, 2, 1), 1), (Requirement(1, 1, 1), 1)]
    rooms = {a.course_id: a.room_id for a in assign_rooms(p, chosen)}
    assert rooms == {1: 2, 2: 1}


def test_assign_rooms_fails_cleanly_when_rooms_run_out():
    p = Problem()
    p.slots[1] = SlotInfo(1, "Monday", 0, "09:00", "10:00")
    p.rooms = {1: RoomInfo(1, "R", 50, "lecture", True)}
    p.sections = {1: SectionInfo(1, "S1", 1, 1, 10), 2: SectionInfo(2, "S2", 1, 1, 10)}
    p.teachers = {1: TeacherInfo(1, "T1", None, frozenset())}
    p.courses = {1: CourseInfo(1, "C1", "C", 1, 1, 1, "lecture", 1, 10)}
    assert assign_rooms(p, [(Requirement(1, 1, 1), 1), (Requirement(1, 2, 1), 1)]) is None


def random_problem(rnd):
    p = Problem()
    n_days, n_periods = rnd.choice([2, 3]), rnd.choice([2, 3])
    sid = 0
    for d in range(n_days):
        for k in range(n_periods):
            sid += 1
            p.slots[sid] = SlotInfo(sid, ["Monday", "Tuesday", "Wednesday"][d], k, f"{9 + k}:00", f"{10 + k}:00")
    for r in range(1, rnd.randint(1, 3) + 1):
        p.rooms[r] = RoomInfo(r, f"R{r}", rnd.choice([20, 30, 40]), rnd.choice(["lecture", "lecture", "lab"]), True)
    for t in range(1, rnd.randint(1, 3) + 1):
        avail = None if rnd.random() < 0.5 else frozenset(rnd.sample(list(p.slots), rnd.randint(1, len(p.slots))))
        p.teachers[t] = TeacherInfo(t, f"T{t}", avail, frozenset())
    for s in range(1, rnd.randint(1, 2) + 1):
        p.sections[s] = SectionInfo(s, f"S{s}", 1, 1, 30)
    for c in range(1, rnd.randint(2, 5) + 1):
        p.courses[c] = CourseInfo(c, f"C{c}", f"Course {c}", 1, 1, rnd.randint(1, len(p.teachers)),
                                  rnd.choice(["lecture", "lecture", "lab"]), rnd.randint(1, 3),
                                  rnd.choice([10, 25, 35]))
        for s in p.sections:
            p.requirements.append(Requirement(c, s, p.courses[c].weekly_classes))
    return p


def reference_is_feasible(problem):
    """The Phase 3 model: one variable per (class, room, slot). Slow but obviously right."""
    from ortools.sat.python import cp_model
    model = cp_model.CpModel()
    groups = {}
    for req in problem.requirements:
        course = problem.courses[req.course_id]
        variables = []
        for room in eligible_rooms(problem, course, effective_students(problem, req.course_id, req.section_id)):
            for slot in eligible_slots(problem, course):
                var = model.new_bool_var("x")
                variables.append(var)
                for key in (("t", course.teacher_id, slot.id), ("r", room.id, slot.id),
                            ("c", course.id, slot.id), ("s", req.section_id, slot.id)):
                    groups.setdefault(key, []).append(var)
        if not variables:
            return False
        model.add(sum(variables) == req.count)
    for variables in groups.values():
        model.add(sum(variables) <= 1)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    return solver.solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_new_model_agrees_with_the_simple_model_on_random_problems():
    """
    The fast model only decides WHEN classes happen and hands out rooms afterwards.
    On 150 random small problems it must give exactly the same yes/no answer as the
    plain model, and every timetable it returns must pass the validator.
    """
    rnd = random.Random(2024)
    outcomes = set()
    for _ in range(150):
        problem = random_problem(rnd)
        expected = reference_is_feasible(problem)
        result = solve(problem, seed=1, workers=1, diagnose=False)
        outcomes.add(expected)
        assert (result.outcome == "solved") == expected
        if expected:
            assert validate(problem, result.assignments)[0] == []
    assert outcomes == {True, False}                               # the test really covered both answers


def test_solver_scales_to_a_big_college():
    """A regression guard for the speed-up: about 600 classes must solve in seconds, not minutes."""
    rnd = random.Random(1)
    p = Problem()
    sid = 0
    for day in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]:
        for k in range(8):
            sid += 1
            p.slots[sid] = SlotInfo(sid, day, k, f"{9 + k}:00", f"{10 + k}:00")
    for r in range(1, 32):
        p.rooms[r] = RoomInfo(r, f"R{r}", 50 if r > 25 else rnd.choice([40, 60, 80]), "lab" if r > 25 else "lecture", True)
    for t in range(1, 61):
        p.teachers[t] = TeacherInfo(t, f"T{t}", None if rnd.random() < 0.5 else
                                    frozenset(rnd.sample(list(p.slots), 24)), frozenset())
    cid = 0
    for s in range(1, 31):
        p.sections[s] = SectionInfo(s, f"S{s}", s, 1, 35)
        for k in range(7):
            cid += 1
            lab = k % 5 == 4
            p.courses[cid] = CourseInfo(cid, f"C{cid}", "x", s, 1, rnd.randint(1, 60),
                                        "lab" if lab else "lecture", 2 if lab else 3, 35)
            p.requirements.append(Requirement(cid, s, p.courses[cid].weekly_classes))
    began = time.perf_counter()
    result = solve(p, time_limit=60, seed=1, workers=1, diagnose=False)
    assert result.outcome == "solved" and time.perf_counter() - began < 30
    assert validate(p, result.assignments)[0] == []
    assert len(result.assignments) == 600


# ------------------------------------------------------------ the runner
def test_completed_run_stores_before_and_after_scores(generated_app):
    with generated_app.app_context():
        gen = db.session.get(Generation, 1)
        soft = gen.get_report()["soft"]
        assert soft["optimizer"]["enabled"] and soft["after"]["total"] < soft["before"]["total"]
        assert gen.soft_constraint_score == pytest.approx(soft["after"]["total"])
        assert "lower" in gen.message
        # The stored score equals a fresh evaluation of the saved entries.
        from models import TimetableEntry
        problem = load_problem()
        saved = [Assignment(e.course_id, e.section_id, e.teacher_id, e.classroom_id, e.timeslot_id)
                 for e in TimetableEntry.query.filter_by(generation_id=1)]
        assert evaluate(problem, saved, soft["weights"]).total == pytest.approx(gen.soft_constraint_score)


def test_run_without_optimisation_is_still_scored(demo_app):
    gen_id = run_generation_now(demo_app, sa_iterations=0)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        soft = gen.get_report()["soft"]
        assert gen.status == "completed" and soft["optimizer"]["enabled"] is False
        assert soft["before"]["total"] == soft["after"]["total"] == pytest.approx(gen.soft_constraint_score)
        assert "Not optimised" in gen.message


def test_optimisation_beats_no_optimisation(demo_app):
    plain = run_generation_now(demo_app, sa_iterations=0)
    better = run_generation_now(demo_app, sa_iterations=8000)
    with demo_app.app_context():
        assert db.session.get(Generation, better).soft_constraint_score < db.session.get(Generation, plain).soft_constraint_score


def test_optimiser_result_that_breaks_a_rule_is_discarded(demo_app, monkeypatch):
    real = runner.anneal

    def sabotage(problem, assignments, *args, **kwargs):
        result = real(problem, assignments, *args, **kwargs)
        broken = list(result.assignments)
        broken[1] = replace(broken[1], slot_id=broken[0].slot_id, teacher_id=broken[0].teacher_id)
        result.assignments = broken
        return result
    monkeypatch.setattr(runner, "anneal", sabotage)
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        report = gen.get_report()
        assert gen.status == "completed" and gen.hard_constraint_violations == 0   # fell back to CP-SAT
        assert report["soft"]["optimizer"]["rejected"] is True
        assert report["soft"]["after"]["total"] == report["soft"]["before"]["total"]


def test_changing_weights_changes_the_result(demo_app):
    with demo_app.app_context():
        load_weights()
        for setting in ConstraintSetting.query.all():
            setting.enabled = setting.name == "Student gaps"
        db.session.commit()
    gen_id = run_generation_now(demo_app, sa_iterations=8000)
    with demo_app.app_context():
        soft = db.session.get(Generation, gen_id).get_report()["soft"]
        assert [k for k, w in soft["weights"].items() if w] == ["student_gaps"]
        assert soft["after"]["total"] == soft["after"]["weighted"]["student_gaps"]


# ------------------------------------------------ Constraint Settings page
def test_settings_page_access(app):
    admin, student, anonymous = app.test_client(), app.test_client(), app.test_client()
    login(admin, "admin@test.com", "AdminPass1", "admin")
    login(student, "student@test.com", "StudentPass1", "student")
    assert admin.get("/admin/constraints").status_code == 200
    assert student.get("/admin/constraints").status_code == 403
    assert anonymous.get("/admin/constraints").status_code == 302


def test_settings_page_lists_soft_and_hard_constraints(admin_client):
    body = admin_client.get("/admin/constraints").data
    for _, name, _, _ in SOFT_CONSTRAINTS:
        assert name.encode() in body
    assert b"Hard constraints" in body and b"Teacher clash" in body


def form_for(**overrides):
    data = {}
    for key, _, _, weight in SOFT_CONSTRAINTS:
        data[f"enabled_{key}"] = "1"
        data[f"weight_{key}"] = str(weight)
    data.update({k: v for k, v in overrides.items() if v is not None})
    for k, v in overrides.items():
        if v is None:
            data.pop(k, None)
    return data


def test_settings_can_be_saved(admin_client, app):
    response = admin_client.post("/admin/constraints", data=form_for(
        weight_student_gaps="20", enabled_room_changes=None))
    assert response.status_code == 302
    with app.app_context():
        weights = load_weights()
    assert weights["student_gaps"] == 20 and weights["room_changes"] == 0


@pytest.mark.parametrize("value,message", [("-1", b"at least 0"), ("101", b"at most 100"), ("abc", b"whole number"), ("", b"required")])
def test_invalid_weights_are_rejected_and_nothing_is_saved(admin_client, app, value, message):
    response = admin_client.post("/admin/constraints", data=form_for(weight_student_gaps=value, weight_balanced_days="99"))
    assert response.status_code == 400 and message in response.data
    with app.app_context():
        assert load_weights()["balanced_days"] == DEFAULT_WEIGHTS["balanced_days"]


def test_settings_can_be_reset(admin_client, app):
    admin_client.post("/admin/constraints", data=form_for(weight_student_gaps="50"))
    admin_client.post("/admin/constraints/reset")
    with app.app_context():
        assert load_weights() == DEFAULT_WEIGHTS


def test_students_cannot_change_settings(student_client, app):
    assert student_client.post("/admin/constraints", data=form_for(weight_student_gaps="99")).status_code == 403
    assert student_client.post("/admin/constraints/reset").status_code == 403


# ----------------------------------------------- Generate page (optimiser)
def test_generate_form_accepts_optimiser_settings(demo_admin, demo_app):
    response = demo_admin.post("/admin/generate", data={
        "time_limit": "30", "seed": "3", "optimize": "1", "sa_iterations": "3000", "sa_time_limit": "10"})
    assert response.status_code == 302
    with demo_app.app_context():
        settings = db.session.get(Generation, 1).get_report()["settings"]
        assert settings["sa_iterations"] == 3000 and settings["seed"] == 3


def test_generate_form_can_skip_optimisation(demo_admin, demo_app):
    demo_admin.post("/admin/generate", data={"time_limit": "30", "seed": "3"})
    with demo_app.app_context():
        assert db.session.get(Generation, 1).get_report()["soft"]["optimizer"]["enabled"] is False


@pytest.mark.parametrize("field,value,message", [
    ("sa_iterations", "10", b"at least 1000"), ("sa_iterations", "abc", b"whole number"),
    ("sa_time_limit", "1", b"at least 5"),
])
def test_optimiser_settings_are_validated(demo_admin, demo_app, field, value, message):
    data = {"time_limit": "30", "seed": "3", "optimize": "1", "sa_iterations": "5000", "sa_time_limit": "10"}
    data[field] = value
    response = demo_admin.post("/admin/generate", data=data)
    assert response.status_code == 400 and message in response.data
    with demo_app.app_context():
        assert Generation.query.count() == 0


def test_result_page_shows_score_table_and_chart(generated_admin):
    body = generated_admin.get("/admin/generations/1").data
    assert b"Timetable quality" in body and b"Student gaps" in body and b"trace-chart" in body
    assert b"Soft penalty" in generated_admin.get("/admin/generations").data


def test_dashboard_shows_soft_penalty(generated_admin):
    body = generated_admin.get("/admin/dashboard").data
    assert b"Soft penalty" in body
