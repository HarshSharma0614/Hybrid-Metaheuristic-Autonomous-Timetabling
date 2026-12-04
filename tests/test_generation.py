"""Tests for the generation pipeline, the Generate/History pages and related behaviour."""
import pytest
from sqlalchemy import inspect, text

from config import TestConfig
from demo_data import load_demo_data
from extensions import db
from models import (Classroom, Course, Generation, Section, Teacher, TimeSlot,
                    TimetableEntry, User)
from models.migrate import upgrade_schema
from solver import runner
from solver.cp_sat_solver import SolveResult
from solver.problem import Assignment
from solver.runner import fail_interrupted_runs, latest_published
from tests.conftest import _make_app, login, run_generation_now


# ------------------------------------------------------------- pipeline
def test_generation_completes_and_saves_entries(generated_app):
    with generated_app.app_context():
        gen = db.session.get(Generation, 1)
        assert gen.status == "completed" and gen.hard_constraint_violations == 0
        assert gen.runtime_seconds is not None and gen.stage is None
        assert TimetableEntry.query.filter_by(generation_id=1).count() == 58
        report = gen.get_report()
        assert all(c["passed"] for c in report["validation"]["checks"])
        assert report["settings"] == {"time_limit": 30, "seed": 42, "sa_iterations": 2000, "sa_time_limit": 10}
        assert latest_published().id == 1


def test_saved_entries_match_courses_and_teachers(generated_app):
    with generated_app.app_context():
        for entry in TimetableEntry.query.all():
            assert entry.teacher_id == entry.course.teacher_id
            assert entry.classroom.room_type == entry.course.room_type
            assert entry.classroom.capacity >= entry.course.student_count


def test_impossible_data_is_recorded_and_saves_nothing():
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
    gen_id = run_generation_now(app)
    with app.app_context():
        gen = db.session.get(Generation, gen_id)
        assert gen.status == "infeasible"
        assert TimetableEntry.query.count() == 0
        codes = {i["code"] for i in gen.get_report()["precheck"] if i["severity"] == "error"}
        assert codes == {"ROOM_TOO_SMALL", "COURSE_EXCEEDS_TEACHER_SLOTS"}
        assert latest_published() is None


def test_solver_infeasibility_is_saved_with_core(demo_app):
    with demo_app.app_context():
        two = [s.id for s in TimeSlot.query.filter_by(day="Monday").limit(2)]
        Teacher.query.filter_by(name="Ms. Neha Gupta").one().set_availability(two)
        Teacher.query.filter_by(name="Dr. Meena Iyer").one().set_availability(two)
        Course.query.filter_by(code="MA501").one().weekly_classes = 2
        Course.query.filter_by(code="CS502").one().weekly_classes = 1
        Course.query.filter_by(code="CS504").one().weekly_classes = 1
        db.session.commit()
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        report = gen.get_report()
        assert gen.status == "infeasible" and report["core_found"]
        courses = {c["course"] for c in report["core"]}
        assert "MA501" in courses and len(courses) >= 2 and courses <= {"MA501", "CS502", "CS504"}
        assert TimetableEntry.query.count() == 0


def test_timeout_is_reported_as_failed(demo_app, monkeypatch):
    monkeypatch.setattr(runner, "solve", lambda *a, **k: SolveResult("timeout", message="No timetable was found within 5 seconds."))
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        assert gen.status == "failed" and gen.get_report()["reason"] == "timeout"
        assert TimetableEntry.query.count() == 0


def test_invalid_solver_output_is_rejected(demo_app, monkeypatch):
    """If the solver ever returned a bad timetable the validator must stop it being saved."""
    def bad_solve(problem, **kwargs):
        req = problem.requirements[0]
        course = problem.courses[req.course_id]
        slot, room = next(iter(problem.slots)), next(iter(problem.rooms))
        return SolveResult("solved", assignments=[Assignment(req.course_id, req.section_id,
                                                             course.teacher_id, room, slot)])
    monkeypatch.setattr(runner, "solve", bad_solve)
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        assert gen.status == "failed" and gen.hard_constraint_violations > 0
        assert gen.get_report()["reason"] == "validation"
        assert TimetableEntry.query.count() == 0
        assert latest_published() is None


def test_unexpected_error_never_leaves_run_stuck(demo_app, monkeypatch):
    def boom():
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(runner, "load_problem", boom)
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        assert gen.status == "failed" and "disk on fire" in gen.message


def test_choose_workers(demo_app):
    from solver.problem import load_problem
    with demo_app.app_context():
        problem = load_problem()
    assert runner.choose_workers(problem, 0) == 1          # small college: repeatable
    assert runner.choose_workers(problem, 3) == 3          # explicit setting wins


def test_interrupted_runs_are_failed_on_startup(demo_app):
    with demo_app.app_context():
        db.session.add(Generation(status="running", stage="solving"))
        db.session.commit()
        fail_interrupted_runs()
        gen = Generation.query.one()
        assert gen.status == "failed" and "restarted" in gen.message


def test_regenerating_keeps_history_and_latest_wins(generated_app):
    run_generation_now(generated_app, seed=5)
    with generated_app.app_context():
        assert Generation.query.count() == 2
        assert latest_published().id == 1
        assert db.session.get(Generation, 2).lifecycle_state == "draft"


# ----------------------------------------------------- re-validation
def test_revalidate_detects_data_changed_after_generation(generated_admin, generated_app):
    with generated_app.app_context():
        used_room = TimetableEntry.query.first().classroom_id
        db.session.get(Classroom, used_room).available = False
        db.session.commit()
    response = generated_admin.post("/admin/generations/1/validate", follow_redirects=True)
    assert b"no longer satisfies" in response.data
    with generated_app.app_context():
        assert db.session.get(Generation, 1).hard_constraint_violations > 0
        assert latest_published() is None                    # hidden from students


def test_revalidate_passes_when_data_unchanged(generated_admin):
    response = generated_admin.post("/admin/generations/1/validate", follow_redirects=True)
    assert b"still passes" in response.data


# --------------------------------------------------------- web pages
GENERATION_URLS = ["/admin/generate", "/admin/generations", "/admin/generations/1",
                   "/admin/generations/1/status"]


@pytest.mark.parametrize("url", GENERATION_URLS)
def test_generation_pages_open_for_admin(generated_admin, url):
    assert generated_admin.get(url).status_code == 200


@pytest.mark.parametrize("url", GENERATION_URLS)
def test_generation_pages_forbidden_for_students(generated_app, url):
    client = generated_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    assert client.get(url).status_code == 403


@pytest.mark.parametrize("url", GENERATION_URLS)
def test_generation_pages_redirect_anonymous(generated_app, url):
    assert generated_app.test_client().get(url).status_code == 302


def test_students_cannot_start_or_delete_runs(generated_app):
    client = generated_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    assert client.post("/admin/generate", data={"time_limit": "30", "seed": "1"}).status_code == 403
    assert client.post("/admin/generations/1/delete").status_code == 403
    with generated_app.app_context():
        assert Generation.query.count() == 1


def test_generate_page_starts_a_run(demo_admin, demo_app):
    response = demo_admin.post("/admin/generate", data={"time_limit": "30", "seed": "42"})
    assert response.status_code == 302 and response.headers["Location"].endswith("/admin/generations/1")
    with demo_app.app_context():
        assert db.session.get(Generation, 1).status == "completed"
    page = demo_admin.get("/admin/generations/1")
    assert b"Constraint verification" in page.data and b"Passed" in page.data


@pytest.mark.parametrize("limit,seed,message", [
    ("1", "42", b"at least 5"), ("9999", "42", b"at most"), ("abc", "42", b"whole number"),
    ("30", "-3", b"at least 0"),
])
def test_generate_form_validation(demo_admin, demo_app, limit, seed, message):
    response = demo_admin.post("/admin/generate", data={"time_limit": limit, "seed": seed})
    assert response.status_code == 400 and message in response.data
    with demo_app.app_context():
        assert Generation.query.count() == 0


def test_generate_is_blocked_for_impossible_data():
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
    client = app.test_client()
    login(client, "admin@test.com", "AdminPass1", "admin")
    page = client.get("/admin/generate")
    assert b"ROOM" not in page.data and b"largest has 50" in page.data      # plain-language message
    assert b"Ms. Neha Gupta" in page.data and b"disabled" in page.data
    response = client.post("/admin/generate", data={"time_limit": "30", "seed": "1"})
    assert response.status_code == 400
    with app.app_context():
        assert Generation.query.count() == 0


def test_second_run_is_refused_while_one_is_running(demo_admin, demo_app):
    with demo_app.app_context():
        db.session.add(Generation(status="running", stage="solving"))
        db.session.commit()
    response = demo_admin.post("/admin/generate", data={"time_limit": "30", "seed": "1"})
    assert response.status_code == 302 and "/admin/generations/1" in response.headers["Location"]
    with demo_app.app_context():
        assert Generation.query.count() == 1
    page = demo_admin.get("/admin/generations/1")
    assert b"Building your timetable" in page.data and b"Simulated Annealing optimisation" in page.data


def test_status_endpoint_reports_progress(demo_admin, demo_app):
    with demo_app.app_context():
        db.session.add(Generation(status="running", stage="solving"))
        db.session.commit()
    data = demo_admin.get("/admin/generations/1/status").get_json()
    assert data["status"] == "running" and data["stage"] == "solving" and data["done"] is False


def test_missing_generation_is_404(admin_client):
    assert admin_client.get("/admin/generations/999").status_code == 404
    assert admin_client.get("/admin/generations/999/status").status_code == 404


def test_delete_run_removes_its_entries(generated_admin, generated_app):
    generated_admin.post("/admin/generations/1/delete")
    with generated_app.app_context():
        assert Generation.query.count() == 0 and TimetableEntry.query.count() == 0


def test_cannot_delete_running_run(demo_admin, demo_app):
    with demo_app.app_context():
        db.session.add(Generation(status="running", stage="solving"))
        db.session.commit()
    demo_admin.post("/admin/generations/1/delete")
    with demo_app.app_context():
        assert Generation.query.count() == 1


def test_results_can_be_filtered_by_section(generated_admin, generated_app):
    with generated_app.app_context():
        section = Section.query.filter_by(semester=5).first()
        sid, label = section.id, section.label
    body = generated_admin.get(f"/admin/generations/1?section={sid}").data
    rows = body.split(b"<tbody>")[-1]              # the classes table (the filter list is above it)
    assert label.encode() in rows and b"CSE Sem 3 - A" not in rows


def test_failed_and_infeasible_pages_render(demo_app, monkeypatch):
    client = demo_app.test_client()
    login(client, "admin@test.com", "AdminPass1", "admin")
    monkeypatch.setattr(runner, "solve", lambda *a, **k: SolveResult("timeout", message="No timetable was found within 5 seconds."))
    run_generation_now(demo_app)
    page = client.get("/admin/generations/1")
    assert b"did not finish" in page.data and b"Raise the time limit" in page.data
    assert b"Failed" in client.get("/admin/generations").data


# -------------------------------------------------------- dashboards
def test_dashboard_shows_latest_run_result(generated_admin):
    body = generated_admin.get("/admin/dashboard").data
    assert b'data-count="58"' in body                       # timetable entries
    assert b"In the latest run" in body


def test_dashboard_shows_infeasible_status():
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data(infeasible=True)
        db.session.add(Generation(status="infeasible", message="x"))
        db.session.commit()
    client = app.test_client()
    login(client, "admin@test.com", "AdminPass1", "admin")
    assert b"Infeasible" in client.get("/admin/dashboard").data


def test_student_sees_own_classes(generated_app):
    with generated_app.app_context():
        section = Section.query.filter_by(semester=3, name="A").first()
        student = User.query.filter_by(email="student@test.com").one()
        student.department_id, student.semester, student.section_id = (
            section.department_id, 3, section.id)
        db.session.commit()
    client = generated_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    body = client.get("/student/dashboard").data
    assert b"Your classes this week" in body and b"CS301" in body and b"EC301" not in body


def test_student_without_section_is_told_what_to_do(generated_app):
    client = generated_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    assert b"Choose your department, semester and section" in client.get("/student/dashboard").data


# --------------------------------------------------- schema upgrade
def test_schema_upgrade_adds_missing_columns(app):
    """An old database (Phase 1/2) has no stage/report columns; startup adds them."""
    with app.app_context():
        db.session.execute(text("DROP TABLE timetable_entries"))
        db.session.execute(text("DROP TABLE generations"))
        db.session.execute(text(
            "CREATE TABLE generations (id INTEGER PRIMARY KEY, status VARCHAR(20) NOT NULL, "
            "hard_constraint_violations INTEGER NOT NULL, soft_constraint_score FLOAT, "
            "generated_at DATETIME NOT NULL, runtime_seconds FLOAT, message TEXT)"))
        db.session.commit()
        before = {c["name"] for c in inspect(db.engine).get_columns("generations")}
        assert "report" not in before
        changed = upgrade_schema(db)
        after = {c["name"] for c in inspect(db.engine).get_columns("generations")}
        assert {"stage", "report"} <= after and {"generations.stage", "generations.report"} <= set(changed)
        assert upgrade_schema(db) == []                      # running it again changes nothing
