"""Tests for login, logout, role-based access, registration and password change."""
from extensions import db
from models import User
from tests.conftest import login


# ---------- Public pages ----------
def test_landing_page_loads(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Zero conflicts." in response.data


def test_unknown_page_returns_friendly_404(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert b"Page not found" in response.data


# ---------- Login ----------
def test_admin_login_redirects_to_admin_dashboard(client):
    response = login(client, "admin@test.com", "AdminPass1", "admin")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/dashboard")


def test_student_login_redirects_to_student_dashboard(client):
    response = login(client, "student@test.com", "StudentPass1", "student")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/student/dashboard")


def test_email_is_case_insensitive(client):
    response = login(client, "  ADMIN@Test.com ", "AdminPass1", "admin")
    assert response.status_code == 302


def test_wrong_password_is_rejected(client):
    response = login(client, "admin@test.com", "wrong", "admin")
    assert response.status_code == 401
    assert b"Incorrect email or password" in response.data


def test_unknown_email_gives_same_message(client):
    response = login(client, "nobody@test.com", "whatever1", "student")
    assert response.status_code == 401
    assert b"Incorrect email or password" in response.data


def test_empty_form_is_rejected(client):
    response = login(client, "", "", "student")
    assert b"Enter both your email and password" in response.data


def test_student_cannot_use_admin_tab(client):
    response = login(client, "student@test.com", "StudentPass1", "admin")
    assert response.status_code == 200
    assert b"This is a student account" in response.data
    assert client.get("/student/dashboard").status_code == 302  # still not logged in


def test_password_is_stored_hashed(app):
    with app.app_context():
        user = User.query.filter_by(email="admin@test.com").first()
        assert user.password_hash != "AdminPass1"
        assert "AdminPass1" not in user.password_hash
        assert user.check_password("AdminPass1")


def test_open_redirect_is_blocked(client):
    response = client.post("/login", data={
        "email": "admin@test.com", "password": "AdminPass1", "role": "admin",
        "next": "https://evil.example.com",
    })
    assert response.headers["Location"].endswith("/admin/dashboard")


def test_safe_next_url_is_followed(client):
    response = client.post("/login", data={
        "email": "admin@test.com", "password": "AdminPass1", "role": "admin",
        "next": "/admin/dashboard",
    })
    assert response.headers["Location"].endswith("/admin/dashboard")


# ---------- Role-based access control ----------
def test_anonymous_user_is_sent_to_login(client):
    response = client.get("/admin/dashboard")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_admin_can_open_admin_dashboard(admin_client):
    response = admin_client.get("/admin/dashboard")
    assert response.status_code == 200
    assert b"Welcome back, Test" in response.data


def test_student_cannot_open_admin_dashboard(student_client):
    assert student_client.get("/admin/dashboard").status_code == 403


def test_admin_cannot_open_student_dashboard(admin_client):
    assert admin_client.get("/student/dashboard").status_code == 403


def test_student_can_open_student_dashboard(student_client):
    response = student_client.get("/student/dashboard")
    assert response.status_code == 200
    assert b"Hello, Test" in response.data


def test_dashboard_counts_come_from_database(admin_client):
    # Two seeded users exist in the fixture, one of them a student.
    response = admin_client.get("/admin/dashboard")
    assert b'data-count="1"' in response.data           # one student
    assert b"No run yet" in response.data               # no timetable generated


# ---------- Logout ----------
def test_logout_requires_post(admin_client):
    assert admin_client.get("/logout").status_code == 405


def test_logout_ends_session(admin_client):
    response = admin_client.post("/logout")
    assert response.status_code == 302
    assert admin_client.get("/admin/dashboard").status_code == 302


# ---------- CSRF ----------
def test_login_without_csrf_token_is_rejected(csrf_client):
    response = csrf_client.post("/login", data={
        "email": "admin@test.com", "password": "AdminPass1", "role": "admin"})
    assert response.status_code == 302              # bounced back with a message
    assert csrf_client.get("/admin/dashboard").status_code == 302   # and not logged in


# ---------- Registration ----------
def test_registration_is_disabled_by_default(client):
    assert client.get("/register").status_code == 404


def test_registration_creates_student(registration_client):
    response = registration_client.post("/register", data={
        "name": "New Person", "email": "New@Test.com",
        "password": "GoodPass1", "confirm": "GoodPass1"})
    assert response.status_code == 302
    login_response = login(registration_client, "new@test.com", "GoodPass1", "student")
    assert login_response.status_code == 302


def test_registration_rejects_duplicate_email(registration_client):
    response = registration_client.post("/register", data={
        "name": "Copy Cat", "email": "student@test.com",
        "password": "GoodPass1", "confirm": "GoodPass1"})
    assert response.status_code == 400
    assert b"already exists" in response.data


def test_registration_rejects_weak_password(registration_client):
    response = registration_client.post("/register", data={
        "name": "Weak Pass", "email": "weak@test.com",
        "password": "short", "confirm": "short"})
    assert response.status_code == 400
    assert b"at least 8 characters" in response.data


def test_registration_can_never_create_admin(registration_client):
    registration_client.post("/register", data={
        "name": "Sneaky", "email": "sneaky@test.com", "role": "admin",
        "password": "GoodPass1", "confirm": "GoodPass1"})
    with registration_client.application.app_context():
        assert User.query.filter_by(email="sneaky@test.com").first().role == "student"


# ---------- Change password ----------
def test_change_password_success(student_client, client):
    response = student_client.post("/change-password", data={
        "current_password": "StudentPass1",
        "new_password": "BrandNew99", "confirm": "BrandNew99"})
    assert response.status_code == 302
    student_client.post("/logout")
    assert login(client, "student@test.com", "StudentPass1", "student").status_code == 401
    assert login(client, "student@test.com", "BrandNew99", "student").status_code == 302


def test_change_password_needs_correct_current_password(student_client):
    response = student_client.post("/change-password", data={
        "current_password": "wrong", "new_password": "BrandNew99", "confirm": "BrandNew99"})
    assert response.status_code == 400
    assert b"current password is not correct" in response.data


def test_demo_password_warning_is_shown(app, client):
    with app.app_context():
        demo = User(name="Demo Admin", email="admin@college.com", role="admin")
        demo.set_password("Admin@123")
        db.session.add(demo)
        db.session.commit()
    login(client, "admin@college.com", "Admin@123", "admin")
    assert b"You are using a demo password" in client.get("/admin/dashboard").data
