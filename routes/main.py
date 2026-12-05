"""routes/main.py - public pages and production health check."""
from flask import Blueprint, Response, abort, current_app, jsonify, render_template
from sqlalchemy import text

from calendar_feed import build_ics, verify_feed_token
from extensions import db
from ml.config import MODEL_KEYS, resolve_artifacts_root
from models import Section, TimetableEntry, User
from solver.runner import latest_published

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    return render_template("index.html")


@main_bp.route("/health")
@main_bp.route("/healthz")
def health():
    """Lightweight Render health-check endpoint (never exposes secrets or PII)."""
    db_ok = True
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    art_dir = resolve_artifacts_root(artifacts_dir=current_app.config.get("ML_ARTIFACTS_DIR"))
    artifacts_present = sum(
        1 for key in MODEL_KEYS
        if (art_dir / key / "metadata.json").exists() and (art_dir / key / "model.joblib").exists()
    )
    storage_mode = (
        "ephemeral"
        if current_app.config.get("DEMO_MODE") and not current_app.config.get("PERSISTENT_DATA_DIR")
        else ("persistent" if current_app.config.get("PERSISTENT_DATA_DIR") else "local")
    )
    payload = {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "error",
        "database_backend": "sqlite",
        "demo_mode": bool(current_app.config.get("DEMO_MODE", False)),
        "ml_artifacts_present": artifacts_present,
        "ml_models_total": len(MODEL_KEYS),
        "storage": storage_mode,
    }
    return jsonify(payload), (200 if db_ok else 503)


@main_bp.route("/calendar/<token>.ics")
def calendar_feed(token):
    """Public, token-authenticated .ics feed for calendar apps to subscribe to
    (Google Calendar, Apple Calendar, Outlook all poll a URL like this on their
    own schedule, so this route can't require a login session). The token
    encodes one student's id and is signed with the app's SECRET_KEY - see
    calendar_feed.feed_token/verify_feed_token."""
    user_id = verify_feed_token(current_app, token)
    if user_id is None:
        abort(404)
    user = db.session.get(User, user_id)
    if user is None or user.role != "student" or not user.section_id:
        abort(404)
    latest = latest_published()
    entries = []
    if latest is not None:
        entries = TimetableEntry.query.filter_by(generation_id=latest.id,
                                                  section_id=user.section_id).all()
    section = db.session.get(Section, user.section_id)
    ics = build_ics(entries, f"{section.label} timetable" if section else "My timetable")
    return Response(ics, mimetype="text/calendar")
