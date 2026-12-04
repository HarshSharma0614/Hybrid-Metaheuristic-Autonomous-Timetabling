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


def _persistent_root():
    """Return configured Render Persistent Disk mount path (e.g. /var/data), or None locally."""
    raw = (os.environ.get("PERSISTENT_DATA_DIR") or os.environ.get("RENDER_DISK_PATH") or "").strip()
    return Path(raw) if raw else None


def _sqlite_uri_from_path(db_path):
    """Build a valid SQLAlchemy SQLite URI for both Linux (/var/data/database.db) and Windows paths."""
    posix = Path(db_path).as_posix()
    # Absolute POSIX path starts with '/', producing sqlite:////var/data/database.db
    return f"sqlite:///{posix}"


def _resolve_sqlite_database_url():
    """
    Resolve the SQLite database URI with strict priority:
      1. Explicit DATABASE_URL (if provided)
      2. Explicit SQLITE_DB_PATH (e.g. /var/data/database.db)
      3. <PERSISTENT_DATA_DIR>/database.db when persistent disk is mounted
      4. Local project database.db for local development
    """
    raw_url = (os.environ.get("DATABASE_URL") or "").strip()
    if raw_url:
        return raw_url
    explicit_db = (os.environ.get("SQLITE_DB_PATH") or "").strip()
    if explicit_db:
        return _sqlite_uri_from_path(explicit_db)
    proot = _persistent_root()
    if proot is not None:
        return _sqlite_uri_from_path(proot / "database.db")
    return _sqlite_uri_from_path(BASE_DIR / "database.db")


def _storage_path(env_key, persistent_subpath, local_path):
    """Resolve a writable runtime directory: explicit env var > persistent disk > local project dir."""
    explicit = (os.environ.get(env_key) or "").strip()
    if explicit:
        return str(Path(explicit))
    proot = _persistent_root()
    if proot is not None:
        return str(proot / persistent_subpath)
    return str(local_path)


def _engine_options_for(uri):
    """Configure SQLite timeout & thread safety for Gunicorn gthread + background solver."""
    u = str(uri)
    if u.startswith("sqlite:///") and ":memory:" not in u:
        return {"connect_args": {"timeout": 20, "check_same_thread": False}}
    return {}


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

    # Database: SQLite on Render Persistent Disk (/var/data/database.db) or local database.db.
    SQLALCHEMY_DATABASE_URI = _resolve_sqlite_database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options_for(SQLALCHEMY_DATABASE_URI)

    # Session / cookie security
    SESSION_COOKIE_HTTPONLY = True          # JavaScript cannot read the cookie
    SESSION_COOKIE_SAMESITE = "Lax"         # helps against cross-site requests
    SESSION_COOKIE_SECURE = _env_flag("SESSION_COOKIE_SECURE")  # set to 1 when using HTTPS
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # CSRF tokens stay valid as long as the session does
    WTF_CSRF_TIME_LIMIT = None

    # File handling & persistent storage (maps cleanly to /var/data on Render)
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024   # allow up to 25 MB for multi-file ML dataset batches
    ML_MAX_FILE_BYTES = 15 * 1024 * 1024    # per uploaded dataset file limit (15 MB)
    ML_MAX_BATCH_FILES = 10                 # max files in one ML Data Center upload batch
    ML_MAX_ROWS = 250_000                   # max rows per uploaded institutional file
    ML_MAX_COLS = 150                       # max columns per uploaded file
    PERSISTENT_DATA_DIR = str(_persistent_root()) if _persistent_root() else None
    UPLOAD_FOLDER = _storage_path("UPLOAD_FOLDER", "uploads", BASE_DIR / "uploads")
    REPORTS_DIR = _storage_path("REPORTS_DIR", "reports", BASE_DIR / "exports")
    EXPORT_FOLDER = _storage_path("EXPORT_FOLDER", "reports", BASE_DIR / "exports")
    ML_ARTIFACTS_DIR = _storage_path("ML_ARTIFACTS_DIR", Path("ml") / "artifacts", BASE_DIR / "ml" / "artifacts")
    ML_PRIVATE_UPLOADS_DIR = _storage_path("ML_PRIVATE_UPLOADS_DIR", Path("uploads") / "ml_datasets", BASE_DIR / "instance" / "ml_uploads")
    ML_MANIFESTS_DIR = _storage_path("ML_MANIFESTS_DIR", Path("uploads") / "manifests", BASE_DIR / "datasets" / "uploads_manifest")

    # Official timetable generation ML provenance guard:
    # Blocks SYNTHETIC_DATA and PUBLIC_OULAD models from official scheduling;
    # only INSTITUTIONAL_REAL models may influence official production timetables.
    OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL = _env_flag("OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL", "1")

    # Reverse-proxy awareness (Render terminates TLS in front of Gunicorn)
    TRUST_PROXY_HEADERS = _env_flag("TRUST_PROXY_HEADERS", "1" if os.environ.get("RENDER") else "0")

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
    """Hardened settings for production WSGI deployment behind HTTPS (e.g. Render)."""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = _env_flag("SESSION_COOKIE_SECURE", "1")
    PREFERRED_URL_SCHEME = "https"
    TRUST_PROXY_HEADERS = _env_flag("TRUST_PROXY_HEADERS", "1")
    OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL = True


def resolve_config_class():
    """Select ProductionConfig automatically on Render or when APP_ENV/FLASK_ENV=production."""
    env = (os.environ.get("APP_ENV") or os.environ.get("FLASK_ENV") or "").strip().lower()
    if env == "production" or _env_flag("RENDER", "0"):
        return ProductionConfig
    return Config


class TestConfig(Config):
    """Settings used by the automated tests (in-memory database, no CSRF)."""

    TESTING = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    WTF_CSRF_ENABLED = False
    ALLOW_REGISTRATION = False
    SOLVER_SYNC = True         # tests run the solver inline, without a background thread
    TRUST_PROXY_HEADERS = False
    PERSISTENT_DATA_DIR = None
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    REPORTS_DIR = str(BASE_DIR / "exports")
    EXPORT_FOLDER = str(BASE_DIR / "exports")
    ML_ARTIFACTS_DIR = None
    ML_PRIVATE_UPLOADS_DIR = None
    ML_MANIFESTS_DIR = None
