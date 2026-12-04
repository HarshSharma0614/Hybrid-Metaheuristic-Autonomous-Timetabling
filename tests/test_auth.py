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


def test_two_admins_and_two_students_can_be_signed_in_at_once(app):
    """Session cookies are per-browser and nothing here is shared/global state, so any
    number of people can be signed in independently at the same time."""
    with app.app_context():
        admin2 = User(name="Second Admin", email="admin2@test.com", role="admin")
        admin2.set_password("AdminPass1")
        student2 = User(name="Second Student", email="student2@test.com", role="student")
        student2.set_password("StudentPass1")
        db.session.add_all([admin2, student2])
        db.session.commit()

    clients = [app.test_client() for _ in range(4)]
    login(clients[0], "admin@test.com", "AdminPass1", "admin")
    login(clients[1], "admin2@test.com", "AdminPass1", "admin")
    login(clients[2], "student@test.com", "StudentPass1", "student")
    login(clients[3], "student2@test.com", "StudentPass1", "student")

    assert b"Welcome back, Test" in clients[0].get("/admin/dashboard").data
    assert b"Welcome back, Second" in clients[1].get("/admin/dashboard").data
    assert clients[2].get("/student/dashboard").status_code == 200
    assert clients[3].get("/student/dashboard").status_code == 200
    # Logging one out does not touch the others.
    clients[0].post("/logout")
    assert clients[0].get("/admin/dashboard").status_code == 302
    assert clients[1].get("/admin/dashboard").status_code == 200
    assert clients[2].get("/student/dashboard").status_code == 200
    assert clients[3].get("/student/dashboard").status_code == 200


# ---------- No built-in demo accounts ----------
def test_no_demo_accounts_config_or_page_content(app, client):
    assert "SHOW_DEMO_CREDENTIALS" not in app.config
    body = client.get("/login").get_data(as_text=True)
    assert "Demo accounts" not in body
    assert "demo-box" not in body
    assert "admin@college.com" not in body and "student@college.com" not in body
    assert "Admin@123" not in body and "Student@123" not in body


def test_published_demo_credentials_do_not_work(client):
    """admin@college.com / Admin@123 used to be a real, published account. It must not exist."""
    response = login(client, "admin@college.com", "Admin@123", "admin")
    assert response.status_code == 401


# ---------- Account lockout ----------
def test_account_locks_after_repeated_wrong_passwords(app, client):
    for _ in range(User.LOCKOUT_THRESHOLD):
        login(client, "admin@test.com", "wrong-password", "admin")
    response = login(client, "admin@test.com", "AdminPass1", "admin")   # correct password, but locked
    assert response.status_code == 429
    assert b"temporarily locked" in response.data
    with app.app_context():
        user = User.query.filter_by(email="admin@test.com").first()
        assert user.is_locked()


def test_successful_login_resets_the_failed_counter(app, client):
    login(client, "admin@test.com", "wrong-password", "admin")
    login(client, "admin@test.com", "wrong-password", "admin")
    login(client, "admin@test.com", "AdminPass1", "admin")
    with app.app_context():
        user = User.query.filter_by(email="admin@test.com").first()
        assert user.failed_login_attempts == 0
        assert user.locked_until is None


# ---------- Forgot / reset password ----------
def test_forgot_password_always_shows_the_same_message(client):
    """Whether or not the address has an account, the response must look identical -
    otherwise the form could be used to find out who has an account here."""
    known = client.post("/forgot-password", data={"email": "admin@test.com"}).get_data(as_text=True)
    unknown = client.post("/forgot-password", data={"email": "nobody-here@test.com"}).get_data(as_text=True)
    assert "we've emailed a link" in known
    assert "we've emailed a link" in unknown


def test_forgot_password_sets_a_hashed_single_use_token(app, client):
    client.post("/forgot-password", data={"email": "admin@test.com"})
    with app.app_context():
        user = User.query.filter_by(email="admin@test.com").first()
        assert user.reset_token_hash is not None
        assert user.reset_token_expires_at is not None


def test_forgot_password_throttles_repeated_requests(app, client):
    client.post("/forgot-password", data={"email": "admin@test.com"})
    with app.app_context():
        first_hash = User.query.filter_by(email="admin@test.com").first().reset_token_hash
    client.post("/forgot-password", data={"email": "admin@test.com"})   # too soon - ignored
    with app.app_context():
        second_hash = User.query.filter_by(email="admin@test.com").first().reset_token_hash
    assert first_hash == second_hash


def _get_reset_token(app, email="admin@test.com"):
    """Generate a token the same way forgot_password() does, without needing SMTP configured."""
    with app.app_context():
        user = User.query.filter_by(email=email).first()
        token = user.generate_reset_token()
        db.session.commit()
        return token


def test_reset_password_with_a_valid_token_works(app):
    client = app.test_client()
    token = _get_reset_token(app)
    response = client.post(f"/reset-password/{token}", data={"password": "BrandNew99", "confirm": "BrandNew99"})
    assert response.status_code == 302
    assert login(client, "admin@test.com", "BrandNew99", "admin").status_code == 302
    client.post("/logout")
    assert login(client, "admin@test.com", "AdminPass1", "admin").status_code == 401


def test_reset_token_is_single_use(app):
    client = app.test_client()
    token = _get_reset_token(app)
    client.post(f"/reset-password/{token}", data={"password": "BrandNew99", "confirm": "BrandNew99"})
    second = client.post(f"/reset-password/{token}", data={"password": "AnotherOne1", "confirm": "AnotherOne1"})
    assert second.status_code == 400
    assert b"no longer works" in second.data


def test_reset_password_rejects_unknown_or_garbage_token(client):
    response = client.get("/reset-password/not-a-real-token")
    assert response.status_code == 400
    assert b"no longer works" in response.data


def test_reset_password_rejects_expired_token(app):
    client = app.test_client()
    with app.app_context():
        from datetime import timedelta
        user = User.query.filter_by(email="admin@test.com").first()
        token = user.generate_reset_token()
        user.reset_token_expires_at = user.reset_token_expires_at - timedelta(hours=1)
        db.session.commit()
    response = client.get(f"/reset-password/{token}")
    assert response.status_code == 400


def test_reset_password_enforces_password_rules(app):
    client = app.test_client()
    token = _get_reset_token(app)
    response = client.post(f"/reset-password/{token}", data={"password": "short", "confirm": "short"})
    assert response.status_code == 400
    assert b"at least 8 characters" in response.data


def test_resetting_password_signs_out_other_sessions(app):
    other = app.test_client()
    login(other, "admin@test.com", "AdminPass1", "admin")
    assert other.get("/admin/dashboard").status_code == 200

    resetter = app.test_client()
    token = _get_reset_token(app)
    resetter.post(f"/reset-password/{token}", data={"password": "BrandNew99", "confirm": "BrandNew99"})

    assert other.get("/admin/dashboard").status_code == 302   # signed out by the reset


def test_reset_password_page_is_unreachable_while_signed_in(admin_client, app):
    token = _get_reset_token(app)
    response = admin_client.get(f"/reset-password/{token}")
    assert response.status_code == 302
    client_a, client_b = app.test_client(), app.test_client()
    login(client_a, "student@test.com", "StudentPass1", "student")
    login(client_b, "student@test.com", "StudentPass1", "student")
    assert client_a.get("/student/dashboard").status_code == 200
    assert client_b.get("/student/dashboard").status_code == 200

    client_a.post("/change-password", data={
        "current_password": "StudentPass1", "new_password": "BrandNew99", "confirm": "BrandNew99"})

    # The session that made the change is still signed in...
    assert client_a.get("/student/dashboard").status_code == 200
    # ...but the other, now-stale session is not.
    assert client_b.get("/student/dashboard").status_code == 302
