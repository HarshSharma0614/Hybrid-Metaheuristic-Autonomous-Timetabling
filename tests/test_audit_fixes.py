"""Tests for all A-to-Z audit fixes and production-readiness improvements."""
import os
import sqlite3
import tempfile
from datetime import time as dtime

from config import Config, ProductionConfig, TestConfig
from extensions import db
from import_data import KINDS, run_import
from models import Classroom, Course, Department, Generation, Section, Teacher, TimeSlot, User
from solver.cp_sat_solver import solve
from solver.precheck import run_precheck
from solver.problem import Assignment, load_problem
from solver.runner import latest_published, revalidate, transition_generation
from solver.validator import validate
from tests.conftest import _make_app, login, run_generation_now
from utils import local_now, local_today


def test_debug_defaults_to_false_and_production_config():
    assert Config.DEBUG is False or os.environ.get("FLASK_DEBUG") in ("1", "true", "yes", "on")
    assert ProductionConfig.DEBUG is False
    assert ProductionConfig.TESTING is False
    assert ProductionConfig.PREFERRED_URL_SCHEME == "https"


def test_security_headers_present(client):
    resp = client.get("/")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert "geolocation=()" in resp.headers.get("Permissions-Policy", "")


def test_default_password_banner_and_clear_on_change(app):
    client = app.test_client()
    with app.app_context():
        u = User.query.filter_by(email="student@test.com").one()
        u.must_change_password = True
        db.session.commit()
    login(client, "student@test.com", "StudentPass1", "student")
    dash = client.get("/student/dashboard")
    assert b"You are using a demo password." in dash.data

    res = client.post("/change-password", data={
        "current_password": "StudentPass1",
        "new_password": "NewStrong99",
        "confirm": "NewStrong99",
    }, follow_redirects=True)
    assert res.status_code == 200
    assert b"You are using a demo password." not in res.data
    with app.app_context():
        assert User.query.filter_by(email="student@test.com").one().must_change_password is False


def test_inactive_account_cannot_sign_in(app):
    client = app.test_client()
    with app.app_context():
        u = User.query.filter_by(email="student@test.com").one()
        u.account_active = False
        db.session.commit()
    login(client, "student@test.com", "StudentPass1", "student")
    assert client.get("/student/dashboard").status_code == 302


def test_registration_assigns_section_and_roll_number():
    class RegConfig(TestConfig):
        ALLOW_REGISTRATION = True

    app = _make_app(RegConfig)
    with app.app_context():
        d = Department(name="Computer Science", code="CSE")
        db.session.add(d)
        db.session.flush()
        sec = Section(name="A", department_id=d.id, semester=3, student_count=40)
        db.session.add(sec)
        db.session.commit()
        dept_id, sec_id = d.id, sec.id

    client = app.test_client()
    resp = client.post("/register", data={
        "name": "Priya Sen",
        "email": "priya@uni.edu",
        "roll_number": "2026CSE042",
        "department_id": str(dept_id),
        "semester": "3",
        "section_id": str(sec_id),
        "password": "Password1",
        "confirm": "Password1",
    })
    assert resp.status_code == 302
    with app.app_context():
        u = User.query.filter_by(email="priya@uni.edu").one()
        assert u.roll_number == "2026CSE042"
        assert u.department_id == dept_id
        assert u.semester == 3
        assert u.section_id == sec_id


def test_teacher_max_weekly_hours_enforced_in_precheck_solver_and_validator(app):
    with app.app_context():
        d = Department(name="Math", code="MA")
        db.session.add(d)
        db.session.flush()
        t = Teacher(name="Prof Cap", email="cap@uni.edu", department_id=d.id, max_weekly_hours=2)
        db.session.add(t)
        db.session.flush()
        for i in range(4):
            db.session.add(TimeSlot(day="Monday", slot_index=i, start_time=dtime(9 + i, 0), end_time=dtime(10 + i, 0)))
        db.session.add(Classroom(room_number="M101", capacity=60, room_type="lecture", available=True))
        db.session.add(Section(name="A", department_id=d.id, semester=1, student_count=30))
        c = Course(name="Algebra", code="MA101", department_id=d.id, semester=1,
                   teacher_id=t.id, room_type="lecture", weekly_classes=3, student_count=30)
        db.session.add(c)
        db.session.commit()

        problem = load_problem()
        issues = run_precheck(problem)
        assert any(i.code == "TEACHER_MAX_HOURS_EXCEEDED" for i in issues)

        result = solve(problem, workers=1)
        assert result.outcome == "infeasible"

        # Validator also catches rule 11 directly
        slot_ids = sorted(problem.slots.keys())
        room_id = next(iter(problem.rooms.keys()))
        sec_id = next(iter(problem.sections.keys()))
        fake = [Assignment(c.id, sec_id, t.id, room_id, sid) for sid in slot_ids[:3]]
        violations, _ = validate(problem, fake)
        assert any(v.rule == 11 for v in violations)


def test_section_student_count_overrides_smaller_course_count(app):
    with app.app_context():
        d = Department(name="Physics", code="PH")
        db.session.add(d)
        db.session.flush()
        t = Teacher(name="Prof Phy", email="phy@uni.edu", department_id=d.id, max_weekly_hours=18)
        db.session.add(t)
        db.session.flush()
        db.session.add(TimeSlot(day="Monday", slot_index=0, start_time=dtime(9, 0), end_time=dtime(10, 0)))
        db.session.add(Classroom(room_number="P10", capacity=40, room_type="lecture", available=True))
        db.session.add(Section(name="A", department_id=d.id, semester=1, student_count=75))
        db.session.add(Course(name="Mechanics", code="PH101", department_id=d.id, semester=1,
                              teacher_id=t.id, room_type="lecture", weekly_classes=1, student_count=30))
        db.session.commit()

        issues = run_precheck(load_problem())
        assert any(i.code == "ROOM_TOO_SMALL" and "75 seats" in i.message for i in issues)


def test_lifecycle_draft_approve_publish_rollback_and_stale(generated_app, generated_admin):
    with generated_app.app_context():
        first = latest_published()
        assert first is not None and first.is_published is True and first.lifecycle_state == "published"
        first_id = first.id

    # Second generation stays Draft and does not replace the live published timetable
    second_id = run_generation_now(generated_app, sa_iterations=0)
    with generated_app.app_context():
        second = db.session.get(Generation, second_id)
        assert second.is_published is False
        assert second.lifecycle_state == "draft"
        assert latest_published().id == first_id

    # Transition second: review -> approve -> publish
    generated_admin.post(f"/admin/generations/{second_id}/lifecycle", data={"action": "submit_review"})
    generated_admin.post(f"/admin/generations/{second_id}/lifecycle", data={"action": "approve"})
    generated_admin.post(f"/admin/generations/{second_id}/lifecycle", data={"action": "publish"})

    with generated_app.app_context():
        assert latest_published().id == second_id
        assert db.session.get(Generation, first_id).lifecycle_state == "archived"
        assert db.session.get(Generation, first_id).is_published is False

    # Rollback to first
    generated_admin.post(f"/admin/generations/{first_id}/lifecycle", data={"action": "rollback"})
    with generated_app.app_context():
        assert latest_published().id == first_id

    # Editing master data marks timetables stale; revalidate clears it
    with generated_app.app_context():
        dept = Department.query.first()
        dept_id = dept.id
    generated_admin.post(f"/admin/departments/{dept_id}/edit", data={"name": "Updated Dept Name", "code": dept.code})
    with generated_app.app_context():
        assert db.session.get(Generation, first_id).is_stale is True
        violations = revalidate(db.session.get(Generation, first_id))
        assert violations == []
        assert db.session.get(Generation, first_id).is_stale is False


def test_student_bulk_import(demo_app):
    with demo_app.app_context():
        rows = [{
            "name": "Bulk Student",
            "email": "bulk.student@uni.edu",
            "roll_number": "2026CS99",
            "department": "CSE",
            "semester": "3",
            "section": "A",
            "password": "Password1",
        }]
        results = run_import(KINDS["students"], rows, mode="skip", commit=True)
        assert results[0].action == "create"
        u = User.query.filter_by(email="bulk.student@uni.edu").one()
        assert u.roll_number == "2026CS99"
        assert u.section is not None


def test_timezone_and_ai_transparency(generated_app):
    with generated_app.app_context():
        assert local_now("Asia/Kolkata").date() == local_today("Asia/Kolkata")
        from ai_assistant import answer
        res = answer("Which day is the most overloaded?")
        assert res["source"] == "data"
        assert "provider_fallback" in res


def test_backup_download_creates_valid_sqlite(admin_client):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        class FileDbConfig(TestConfig):
            SQLALCHEMY_DATABASE_URI = "sqlite:///" + path.replace("\\", "/")

        file_app = _make_app(FileDbConfig)
        client = file_app.test_client()
        login(client, "admin@test.com", "AdminPass1", "admin")
        resp = client.get("/admin/backup/download")
        assert resp.status_code == 200
        assert resp.data[:15] == b"SQLite format 3"
        resp.close()
        with file_app.app_context():
            db.session.remove()
            db.engine.dispose()
    finally:
        if os.path.exists(path):
            os.remove(path)
