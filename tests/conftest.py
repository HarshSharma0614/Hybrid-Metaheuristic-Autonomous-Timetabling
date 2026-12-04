"""Shared test setup: every test gets a brand-new in-memory database."""
import os
import sys

import pytest

# Let tests import app.py, models, etc. from the project root.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app          # noqa: E402
from config import TestConfig       # noqa: E402
from extensions import db           # noqa: E402
from models import User             # noqa: E402


class CsrfTestConfig(TestConfig):
    WTF_CSRF_ENABLED = True


class RegistrationTestConfig(TestConfig):
    ALLOW_REGISTRATION = True


def _make_app(config):
    app = create_app(config)
    with app.app_context():
        db.drop_all()
        db.create_all()
        admin = User(name="Test Admin", email="admin@test.com", role="admin")
        admin.set_password("AdminPass1")
        student = User(name="Test Student", email="student@test.com", role="student")
        student.set_password("StudentPass1")
        db.session.add_all([admin, student])
        db.session.commit()
    return app


@pytest.fixture()
def app():
    return _make_app(TestConfig)


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def csrf_client():
    return _make_app(CsrfTestConfig).test_client()


@pytest.fixture()
def registration_client():
    return _make_app(RegistrationTestConfig).test_client()


def login(client, email, password, role):
    return client.post("/login", data={"email": email, "password": password, "role": role})


@pytest.fixture()
def admin_client(client):
    login(client, "admin@test.com", "AdminPass1", "admin")
    return client


@pytest.fixture()
def student_client(client):
    login(client, "student@test.com", "StudentPass1", "student")
    return client


@pytest.fixture()
def demo_app():
    """An app whose database already contains the sample college."""
    from demo_data import load_demo_data
    app = _make_app(TestConfig)
    with app.app_context():
        load_demo_data()
    return app


@pytest.fixture()
def demo_admin(demo_app):
    client = demo_app.test_client()
    login(client, "admin@test.com", "AdminPass1", "admin")
    return client


def run_generation_now(app, time_limit=30, seed=42, sa_iterations=2000, sa_time_limit=10):
    """Run the whole generation pipeline inline and return the Generation id."""
    from solver.runner import create_generation, run_generation
    with app.app_context():
        gen_id = create_generation()
        run_generation(gen_id, time_limit, seed, sa_iterations, sa_time_limit)
    return gen_id


@pytest.fixture()
def generated_app(demo_app):
    """The sample college plus one completed timetable (run #1)."""
    run_generation_now(demo_app)
    return demo_app


@pytest.fixture()
def generated_admin(generated_app):
    client = generated_app.test_client()
    login(client, "admin@test.com", "AdminPass1", "admin")
    return client
