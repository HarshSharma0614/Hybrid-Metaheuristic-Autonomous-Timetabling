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


def _load_dotenv(env_path=BASE_DIR / ".env"):
    """Load KEY=VALUE pairs from local .env (if present) without overwriting real env vars."""
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_dotenv()


def _env_flag(name, default="0"):
    """Read an environment variable such as ALLOW_REGISTRATION=1 as True/False."""
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _load_secret_key():
    """
    Read SECRET_KEY from the environment (recommended for all deployments).
    Never writes secrets to disk automatically so `instance/secret_key.txt`
    cannot be accidentally bundled into a distributable archive.
    """
    from_env = (os.environ.get("SECRET_KEY") or "").strip()
    if from_env:
        return from_env
    # Ephemeral per-process random key for local development / tests when SECRET_KEY is unset
    return secrets.token_hex(32)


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
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024   # allow up to 25 MB for multi-file ML dataset batches
    ML_MAX_FILE_BYTES = 15 * 1024 * 1024    # per uploaded dataset file limit (15 MB)
    ML_MAX_BATCH_FILES = 10                 # max files in one ML Data Center upload batch
    ML_MAX_ROWS = 250_000                   # max rows per uploaded institutional file
    ML_MAX_COLS = 150                       # max columns per uploaded file
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    EXPORT_FOLDER = str(BASE_DIR / "exports")

    # Feature switches (all controlled by environment variables)
    ALLOW_REGISTRATION = _env_flag("ALLOW_REGISTRATION", "0")
    DEBUG = _env_flag("FLASK_DEBUG", "0")
    TIMEZONE = os.environ.get("APP_TIMEZONE", "Asia/Kolkata")
    FORCE_DEFAULT_PASSWORD_CHANGE = _env_flag("FORCE_DEFAULT_PASSWORD_CHANGE", "0")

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


class ProductionConfig(Config):
    """Hardened settings for production WSGI deployment behind HTTPS."""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = _env_flag("SESSION_COOKIE_SECURE", "1")
    PREFERRED_URL_SCHEME = "https"


class TestConfig(Config):
    """Settings used by the automated tests (in-memory database, no CSRF)."""

    TESTING = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    ALLOW_REGISTRATION = False
    SOLVER_SYNC = True         # tests run the solver inline, without a background thread
