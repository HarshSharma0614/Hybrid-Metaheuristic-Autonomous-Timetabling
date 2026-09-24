"""
config.py - all application settings live here.

Nothing secret is written in this file. The SECRET_KEY is either read from an
environment variable or generated once and stored in instance/secret_key.txt
(that folder is ignored by git).
"""
import os
import secrets
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _env_flag(name, default="0"):
    """Read an environment variable such as ALLOW_REGISTRATION=1 as True/False."""
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _load_secret_key():
    """Return a stable secret key without hard-coding one in the source code."""
    from_env = os.environ.get("SECRET_KEY")
    if from_env:
        return from_env

    instance_dir = BASE_DIR / "instance"
    instance_dir.mkdir(exist_ok=True)
    key_file = instance_dir / "secret_key.txt"
    if key_file.exists():
        return key_file.read_text().strip()

    new_key = secrets.token_hex(32)
    key_file.write_text(new_key)
    return new_key


class Config:
    """Default settings used when you run `python app.py`."""

    SECRET_KEY = _load_secret_key()

    # Database: a single SQLite file in the project folder.
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or (
        "sqlite:///" + str(BASE_DIR / "database.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Session / cookie security
    SESSION_COOKIE_HTTPONLY = True          # JavaScript cannot read the cookie
    SESSION_COOKIE_SAMESITE = "Lax"         # helps against cross-site requests
    SESSION_COOKIE_SECURE = _env_flag("SESSION_COOKIE_SECURE")  # set to 1 when using HTTPS
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # CSRF tokens stay valid as long as the session does
    WTF_CSRF_TIME_LIMIT = None

    # File handling
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024    # reject uploads above 5 MB
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    EXPORT_FOLDER = str(BASE_DIR / "exports")

    # Feature switches (all controlled by environment variables)
    ALLOW_REGISTRATION = _env_flag("ALLOW_REGISTRATION", "0")
    SHOW_DEMO_CREDENTIALS = _env_flag("SHOW_DEMO_CREDENTIALS", "1")
    DEBUG = _env_flag("FLASK_DEBUG", "1")

    # Solver settings
    SOLVER_SYNC = False        # False = run in a background thread so the page can show progress
    # 0 = automatic: one thread (repeatable results) unless the college is huge
    SOLVER_WORKERS = int(os.environ.get("SOLVER_WORKERS", "0"))
    SOLVER_DEFAULT_TIME_LIMIT = 30
    SOLVER_MAX_TIME_LIMIT = 300

    APP_NAME = "Timetable AI"
    APP_SUBTITLE = "Intelligent University Scheduling & Optimization Platform"

    # Email reminders (optional). Unset MAIL_SERVER = email sending is disabled
    # and reminders.py quietly skips it; browser reminders still work either way.
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USE_TLS = _env_flag("MAIL_USE_TLS", "1")
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_FROM = os.environ.get("MAIL_FROM", "") or os.environ.get("MAIL_USERNAME", "")


class TestConfig(Config):
    """Settings used by the automated tests (in-memory database, no CSRF)."""

    TESTING = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    ALLOW_REGISTRATION = False
    SHOW_DEMO_CREDENTIALS = True
    SOLVER_SYNC = True         # tests run the solver inline, without a background thread
