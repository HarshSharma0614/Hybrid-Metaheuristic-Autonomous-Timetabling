"""Tests for the admin data-management pages and student profile/catalogue."""
import json

import pytest

from extensions import db
from models import (Classroom, Course, Department, Section, Teacher, TimeSlot, User)
from tests.conftest import login

ADMIN_PAGES = [
    "/admin/departments", "/admin/departments/new", "/admin/courses", "/admin/courses/new",
    "/admin/teachers", "/admin/teachers/new", "/admin/classrooms", "/admin/classrooms/new",
    "/admin/timeslots", "/admin/timeslots/new", "/admin/timeslots/bulk",
    "/admin/sections", "/admin/sections/new", "/admin/users", "/admin/users/new",
]


def add_dept(client, name="Computer Science", code="CSE"):
    return client.post("/admin/departments/new", data={"name": name, "code": code})


# ---------- Access control ----------
@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_admin_pages_open_for_admin(admin_client, url):
    assert admin_client.get(url).status_code == 200


@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_admin_pages_forbidden_for_students(student_client, url):
    assert student_client.get(url).status_code == 403


@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_admin_pages_redirect_anonymous(client, url):
    assert client.get(url).status_code == 302


def test_student_cannot_write_scheduling_data(student_client, app):
    assert add_dept(student_client).status_code == 403
    with app.app_context():
        assert Department.query.count() == 0


# ---------- Departments ----------
def test_create_department(admin_client, app):
    response = add_dept(admin_client, "Computer Science", "cse")
    assert response.status_code == 302
    with app.app_context():
        assert Department.query.one().code == "CSE"      # stored upper-case


def test_duplicate_department_code_rejected(admin_client):
    add_dept(admin_client)
    response = add_dept(admin_client, "Another Name", "CSE")
    assert response.status_code == 400
    assert b"already used" in response.data


def test_invalid_department_code_rejected(admin_client):
    response = add_dept(admin_client, "Bad", "C S")
    assert response.status_code == 400
    assert b"no spaces" in response.data


def test_cannot_delete_department_in_use(demo_admin, demo_app):
    with demo_app.app_context():
        cse = Department.query.filter_by(code="CSE").one()
        cse_id = cse.id
    response = demo_admin.post(f"/admin/departments/{cse_id}/delete", follow_redirects=True)
    assert b"Cannot delete" in response.data
    with demo_app.app_context():
        assert db.session.get(Department, cse_id) is not None


def test_delete_unused_department(admin_client, app):
    add_dept(admin_client)
    with app.app_context():
        dept_id = Department.query.one().id
    admin_client.post(f"/admin/departments/{dept_id}/delete")
    with app.app_context():
        assert Department.query.count() == 0


def test_edit_department(admin_client, app):
    add_dept(admin_client)
    with app.app_context():
        dept_id = Department.query.one().id
    admin_client.post(f"/admin/departments/{dept_id}/edit", data={"name": "CS Renamed", "code": "CSE"})
    with app.app_context():
        assert Department.query.one().name == "CS Renamed"


def test_edit_missing_department_is_404(admin_client):
    assert admin_client.get("/admin/departments/999/edit").status_code == 404


# ---------- Classrooms ----------
def test_classroom_validation(admin_client):
    response = admin_client.post("/admin/classrooms/new", data={
        "room_number": "R1", "building": "Main", "capacity": "0", "room_type": "lecture"})
    assert response.status_code == 400
    assert b"at least 1" in response.data


def test_create_classroom_and_duplicate(admin_client, app):
    data = {"room_number": "LH-1", "building": "Main", "capacity": "60", "room_type": "lecture", "available": "1"}
    assert admin_client.post("/admin/classrooms/new", data=data).status_code == 302
    assert admin_client.post("/admin/classrooms/new", data=data).status_code == 400
    with app.app_context():
        assert Classroom.query.one().available is True


# ---------- Time slots ----------
def test_bulk_create_week(admin_client, app):
    response = admin_client.post("/admin/timeslots/bulk", data={
        "days": ["Monday", "Tuesday"], "first_start": "09:00", "period_minutes": "60",
        "periods": "6", "break_after": "4", "break_minutes": "60"})
    assert response.status_code == 302
    with app.app_context():
        assert TimeSlot.query.count() == 12
        fifth = TimeSlot.query.filter_by(day="Monday", slot_index=4).one()
        assert f"{fifth.start_time:%H:%M}" == "14:00"      # lunch break applied


def test_bulk_create_is_repeatable(admin_client, app):
    data = {"days": ["Monday"], "first_start": "09:00", "period_minutes": "60",
            "periods": "3", "break_after": "0", "break_minutes": "0"}
    admin_client.post("/admin/timeslots/bulk", data=data)
    admin_client.post("/admin/timeslots/bulk", data=data)
    with app.app_context():
        assert TimeSlot.query.count() == 3


def test_bulk_rejects_past_midnight(admin_client):
    response = admin_client.post("/admin/timeslots/bulk", data={
        "days": ["Monday"], "first_start": "20:00", "period_minutes": "120",
        "periods": "6", "break_after": "0", "break_minutes": "0"})
    assert response.status_code == 400
    assert b"past midnight" in response.data


def test_overlapping_slot_rejected(admin_client):
    admin_client.post("/admin/timeslots/new", data={
        "day": "Monday", "slot_index": "0", "start_time": "09:00", "end_time": "10:00"})
    response = admin_client.post("/admin/timeslots/new", data={
        "day": "Monday", "slot_index": "1", "start_time": "09:30", "end_time": "10:30"})
    assert response.status_code == 400
    assert b"overlaps" in response.data


def test_slot_end_before_start_rejected(admin_client):
    response = admin_client.post("/admin/timeslots/new", data={
        "day": "Monday", "slot_index": "0", "start_time": "10:00", "end_time": "09:00"})
    assert response.status_code == 400
    assert b"after the start" in response.data


def test_deleting_slot_removes_it_from_teacher_availability(demo_admin, demo_app):
    with demo_app.app_context():
        teacher = Teacher.query.filter_by(name="Ms. Neha Gupta").one()
        slot_id = teacher.get_availability()[0]
        teacher_id = teacher.id
    demo_admin.post(f"/admin/timeslots/{slot_id}/delete")
    with demo_app.app_context():
        assert slot_id not in db.session.get(Teacher, teacher_id).get_availability()


# ---------- Teachers ----------
def teacher_form(dept_id, slot_ids, **extra):
    data = {"name": "Dr. Test", "email": "test@college.com", "department_id": str(dept_id),
            "availability": [str(i) for i in slot_ids], "preferred": []}
    data.update(extra)
    return data


def test_teacher_all_slots_ticked_means_unrestricted(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
        all_ids = [s.id for s in TimeSlot.query.all()]
    assert demo_admin.post("/admin/teachers/new", data=teacher_form(dept_id, all_ids)).status_code == 302
    with demo_app.app_context():
        assert Teacher.query.filter_by(email="test@college.com").one().get_availability() is None


def test_teacher_partial_availability_saved(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
        ids = [s.id for s in TimeSlot.query.limit(5)]
    demo_admin.post("/admin/teachers/new", data=teacher_form(dept_id, ids, preferred=[str(ids[0])]))
    with demo_app.app_context():
        teacher = Teacher.query.filter_by(email="test@college.com").one()
        assert teacher.get_availability() == sorted(ids)
        assert teacher.get_preferred_slots() == [ids[0]]


def test_teacher_needs_at_least_one_slot(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    response = demo_admin.post("/admin/teachers/new", data=teacher_form(dept_id, []))
    assert response.status_code == 400
    assert b"at least one slot" in response.data


def test_preferred_must_be_available(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
        ids = [s.id for s in TimeSlot.query.limit(5)]
        outside = TimeSlot.query.offset(10).first().id
    response = demo_admin.post("/admin/teachers/new",
                               data=teacher_form(dept_id, ids, preferred=[str(outside)]))
    assert response.status_code == 400
    assert b"must also be available" in response.data


def test_cannot_delete_teacher_with_courses(demo_admin, demo_app):
    with demo_app.app_context():
        teacher_id = Teacher.query.filter_by(name="Dr. Priya Mehta").one().id
    response = demo_admin.post(f"/admin/teachers/{teacher_id}/delete", follow_redirects=True)
    assert b"Cannot delete" in response.data


# ---------- Courses ----------
def course_form(dept_id, **extra):
    data = {"code": "tst101", "name": "Testing", "department_id": str(dept_id), "semester": "3",
            "teacher_id": "", "room_type": "lecture", "weekly_classes": "3", "student_count": "40"}
    data.update(extra)
    return data


def test_create_course_normalises_code(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    assert demo_admin.post("/admin/courses/new", data=course_form(dept_id)).status_code == 302
    with demo_app.app_context():
        assert Course.query.filter_by(code="TST101").count() == 1


def test_course_without_teacher_warns(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    response = demo_admin.post("/admin/courses/new", data=course_form(dept_id), follow_redirects=True)
    assert b"has no teacher yet" in response.data


def test_course_too_big_for_any_room_warns(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    response = demo_admin.post("/admin/courses/new",
                               data=course_form(dept_id, room_type="lab", student_count="200"),
                               follow_redirects=True)
    assert b"No lab room can seat 200" in response.data


@pytest.mark.parametrize("field,value,message", [
    ("weekly_classes", "0", b"at least 1"),
    ("weekly_classes", "11", b"at most 10"),
    ("weekly_classes", "abc", b"whole number"),
    ("semester", "0", b"at least 1"),
    ("student_count", "-5", b"at least 0"),
    ("room_type", "spaceship", b"valid room type"),
    ("code", "BAD CODE", b"no spaces"),
])
def test_course_validation(demo_admin, demo_app, field, value, message):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    response = demo_admin.post("/admin/courses/new", data=course_form(dept_id, **{field: value}))
    assert response.status_code == 400
    assert message in response.data


def test_duplicate_course_code_rejected(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.first().id
    response = demo_admin.post("/admin/courses/new", data=course_form(dept_id, code="cs301"))
    assert response.status_code == 400
    assert b"already uses this code" in response.data


def test_course_list_search_and_filter(demo_admin):
    assert b"Data Structures Lab" in demo_admin.get("/admin/courses?q=lab").data
    body = demo_admin.get("/admin/courses?q=zzzz").data
    assert b"No matches" in body


# ---------- Sections and users ----------
def test_section_unique_per_department_and_semester(demo_admin, demo_app):
    with demo_app.app_context():
        dept_id = Department.query.filter_by(code="CSE").one().id
    data = {"name": "A", "department_id": str(dept_id), "semester": "3", "student_count": "30"}
    response = demo_admin.post("/admin/sections/new", data=data)
    assert response.status_code == 400
    assert b"already has a section" in response.data


def test_admin_creates_student_with_consistent_section(demo_admin, demo_app):
    with demo_app.app_context():
        section = Section.query.first()
        data = {"name": "New Student", "email": "new@test.com", "role": "student",
                "department_id": str(section.department_id), "semester": str(section.semester),
                "section_id": str(section.id), "password": "Passw0rd1"}
    assert demo_admin.post("/admin/users/new", data=data).status_code == 302


def test_section_must_match_department(demo_admin, demo_app):
    with demo_app.app_context():
        section = Section.query.filter_by(semester=3).first()
        other = Department.query.filter(Department.id != section.department_id).first()
        data = {"name": "Mismatch", "email": "mm@test.com", "role": "student",
                "department_id": str(other.id), "semester": str(section.semester),
                "section_id": str(section.id), "password": "Passw0rd1"}
    response = demo_admin.post("/admin/users/new", data=data)
    assert response.status_code == 400
    assert b"different department or semester" in response.data


def test_user_password_rules_and_duplicates(admin_client):
    weak = admin_client.post("/admin/users/new", data={
        "name": "X Y", "email": "x@test.com", "role": "student", "password": "short"})
    assert weak.status_code == 400
    dup = admin_client.post("/admin/users/new", data={
        "name": "X Y", "email": "student@test.com", "role": "student", "password": "Passw0rd1"})
    assert dup.status_code == 400
    assert b"already uses this email" in dup.data


def test_admin_cannot_delete_or_demote_self(admin_client, app):
    with app.app_context():
        admin_id = User.query.filter_by(email="admin@test.com").one().id
    response = admin_client.post(f"/admin/users/{admin_id}/delete", follow_redirects=True)
    assert b"cannot delete your own account" in response.data
    demote = admin_client.post(f"/admin/users/{admin_id}/edit", data={
        "name": "Test Admin", "email": "admin@test.com", "role": "student"})
    assert demote.status_code == 400
    assert b"cannot remove your own administrator role" in demote.data


def test_admin_can_reset_a_students_password(admin_client, client, app):
    with app.app_context():
        student_id = User.query.filter_by(email="student@test.com").one().id
    admin_client.post(f"/admin/users/{student_id}/edit", data={
        "name": "Test Student", "email": "student@test.com", "role": "student", "password": "Reset1234"})
    other = app.test_client()
    assert login(other, "student@test.com", "Reset1234", "student").status_code == 302


# ---------- Student pages ----------
def test_student_updates_own_profile(demo_app):
    client = demo_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    with demo_app.app_context():
        section = Section.query.filter_by(semester=5).first()
        data = {"department_id": str(section.department_id), "semester": "5", "section_id": str(section.id)}
        student_id = User.query.filter_by(email="student@test.com").one().id
    assert client.post("/student/profile", data=data).status_code == 302
    with demo_app.app_context():
        assert db.session.get(User, student_id).section_id == section.id


def test_student_profile_rejects_mismatched_section(demo_app):
    client = demo_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    with demo_app.app_context():
        section = Section.query.filter_by(semester=5).first()
        data = {"department_id": str(section.department_id), "semester": "3", "section_id": str(section.id)}
    response = client.post("/student/profile", data=data)
    assert response.status_code == 400
    assert b"different department or semester" in response.data


def test_student_cannot_change_role_through_profile(demo_app):
    client = demo_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    client.post("/student/profile", data={"role": "admin"})
    with demo_app.app_context():
        assert User.query.filter_by(email="student@test.com").one().role == "student"
    assert client.get("/admin/dashboard").status_code == 403


def test_student_course_search_shows_teacher(demo_app):
    client = demo_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    body = client.get("/student/courses?q=discrete").data
    assert b"Discrete Mathematics" in body
    assert b"priya.mehta@college.com" in body
    assert b"Operating Systems" not in body


def test_student_catalogue_defaults_to_own_semester(demo_app):
    client = demo_app.test_client()
    login(client, "student@test.com", "StudentPass1", "student")
    with demo_app.app_context():
        section = Section.query.filter_by(department_id=Department.query.filter_by(code="CSE").one().id,
                                          semester=3).first()
        student = User.query.filter_by(email="student@test.com").one()
        student.department_id, student.semester = section.department_id, 3
        db.session.commit()
    body = client.get("/student/courses").data
    assert b"Data Structures" in body and b"Operating Systems" not in body


# ---------- Dashboard ----------
def test_dashboard_shows_real_counts(demo_admin):
    body = demo_admin.get("/admin/dashboard").data
    assert b'data-count="17"' in body      # courses
    assert b'data-count="30"' in body      # time slots
