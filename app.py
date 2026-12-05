"""
app.py - creates and starts the Flask application.

Run it with:   python app.py
Then open:     http://127.0.0.1:5000
"""
import os
import sys

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, resolve_config_class
from extensions import csrf, db, login_manager
from models.migrate import upgrade_schema
from solver.runner import fail_interrupted_runs


def create_app(config_object=None):
    """Application factory: builds a fresh, fully configured app."""
    app = Flask(__name__)
    cfg = config_object if config_object is not None else resolve_config_class()
    app.config.from_object(cfg)

    if app.config.get("TRUST_PROXY_HEADERS"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    if not app.config.get("TESTING") and not (os.environ.get("SECRET_KEY") or "").strip():
        if os.environ.get("RENDER") or (os.environ.get("APP_ENV") or "").lower() == "production":
            app.logger.critical(
                "SECRET_KEY environment variable is not set in production! "
                "Set a strong SECRET_KEY in Render Environment settings."
            )

    # Make sure the SQLite parent directory and all writable runtime folders exist
    # (local folders in development, or mounted /var/data subpaths on Render).
    db_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
    if db_uri.startswith("sqlite:///") and ":memory:" not in db_uri:
        db_file_path = db_uri[len("sqlite:///"):]
        db_parent = os.path.dirname(db_file_path)
        if db_parent:
            os.makedirs(db_parent, exist_ok=True)

    for folder_key in (
        "UPLOAD_FOLDER",
        "REPORTS_DIR",
        "EXPORT_FOLDER",
        "ML_PRIVATE_UPLOADS_DIR",
        "ML_MANIFESTS_DIR",
    ):
        folder = app.config.get(folder_key)
        if folder:
            os.makedirs(folder, exist_ok=True)
    # Only create ML_ARTIFACTS_DIR if not in read-only ephemeral demo mode
    art_dir = app.config.get("ML_ARTIFACTS_DIR")
    if art_dir and not app.config.get("DEMO_MODE"):
        os.makedirs(art_dir, exist_ok=True)

    # Connect the extensions to this app.
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "warning"
    login_manager.session_protection = "strong"

    # Import here (not at the top) so models and routes can use `db` safely.
    from models import User
    from routes.admin import admin_bp
    from routes.auth import auth_bp
    from routes.main import main_bp
    from routes.student import student_bp
    from routes.teacher import teacher_bp
    from routes.media import media_bp, teacher_avatar_url
    from routes.notify import notify_bp
    from routes.campus import campus_bp

    @login_manager.user_loader
    def load_user(user_id):
        """
        Flask-Login calls this on every request to find the logged-in user.
        User.get_id() returns "<id>:<session_version>"; a mismatched version
        (set by a password change or reset) signs that session out. A plain
        numeric id with no ":" - from a session cookie issued before this
        check existed - is treated as version 0, so upgrading does not force
        everyone to sign in again.
        """
        raw_id, _, version = str(user_id).partition(":")
        try:
            user = db.session.get(User, int(raw_id))
        except (TypeError, ValueError):
            return None
        if user is None or str(user.session_version) != (version or "0"):
            return None
        return user

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(student_bp, url_prefix="/student")
    app.register_blueprint(teacher_bp, url_prefix="/teacher")
    app.register_blueprint(media_bp)
    app.register_blueprint(notify_bp)
    app.register_blueprint(campus_bp)
    app.jinja_env.globals["teacher_avatar_url"] = teacher_avatar_url

    register_error_handlers(app)
    register_hooks(app)
    register_cli(app)

    # Create any missing tables, then add any columns a newer version needs.
    # Both are safe to run every time the app starts.
    with app.app_context():
        db.create_all()
        upgrade_schema(db)
        fail_interrupted_runs()
        if app.config.get("DEMO_MODE") and app.config.get("DEMO_AUTO_BOOTSTRAP") and not app.config.get("TESTING"):
            from demo_bootstrap import bootstrap_demo_database

            bootstrap_demo_database(generate_initial_timetable=True)

    return app


def register_hooks(app):
    @app.context_processor
    def inject_globals():
        """Variables available in every template."""
        data = {
            "app_name": app.config["APP_NAME"],
            "app_subtitle": app.config.get("APP_SUBTITLE", ""),
            "demo_mode": bool(app.config.get("DEMO_MODE", False)),
            "ml_demo_mode_enabled": bool(app.config.get("ML_DEMO_MODE_ENABLED", False)),
        }
        if current_user.is_authenticated:
            from notifications import unread_count
            data["unread_notifications"] = unread_count(current_user.id)
            data["default_password"] = bool(getattr(current_user, "must_change_password", False))
        else:
            data["default_password"] = False
        return data

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if request.is_secure or app.config.get("SESSION_COOKIE_SECURE"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        # Stop the browser showing a cached dashboard after logout (Back button).
        if request.endpoint != "static" and current_user.is_authenticated:
            response.headers["Cache-Control"] = "no-store"
        return response


def register_cli(app):
    @app.cli.command("send-reminders")
    def send_reminders_command():
        """Email every student whose next class is due within their own
        reminder window. Run this on a schedule (cron, a hosting platform's
        scheduled-task feature, ...) every few minutes - it is safe to call
        often, since each class occurrence is only ever emailed once."""
        from reminders import send_due_reminders
        with app.app_context():
            count = send_due_reminders(app)
        print(f"Sent {count} class reminder email(s).")


def register_error_handlers(app):
    def show_error(code, title, message):
        return render_template("errors/error.html", code=code, title=title, message=message), code

    @app.errorhandler(400)
    def bad_request(_error):
        return show_error(400, "That request could not be processed",
                          "Something in the request was invalid. Go back and try again.")

    @app.errorhandler(CSRFError)
    def csrf_failed(_error):
        # Usually means the form page was open for a long time or cookies are blocked.
        flash("Your form expired. Please try again.", "warning")
        return redirect(request.referrer or url_for("main.index"))

    @app.errorhandler(403)
    def forbidden(_error):
        return show_error(403, "You don't have access to this page",
                          "This area is only available to a different type of account.")

    @app.errorhandler(404)
    def not_found(_error):
        return show_error(404, "Page not found",
                          "The page you are looking for does not exist or was moved.")

    @app.errorhandler(413)
    def too_large(_error):
        if request.path.startswith("/admin/import"):
            limit_mb = 5
        else:
            limit_mb = max(1, round(app.config.get("MAX_CONTENT_LENGTH", 25 * 1024 * 1024) / (1024 * 1024)))
        return show_error(413, "File too large", f"Uploads on this page can be at most {limit_mb} MB.")

    @app.errorhandler(500)
    def server_error(error):
        db.session.rollback()   # never leave a broken database session behind
        orig = getattr(error, "original_exception", error)
        app.logger.exception("Unhandled 500 on %s %s: %s", request.method, request.path, orig)
        return show_error(500, "Something went wrong on our side",
                          "The error was not your fault. Try again, and check the terminal for details.")


_wsgi_app = None


def __getattr__(name):
    """Lazily expose `app` for `gunicorn app:app` without duplicating `wsgi:app` at import time."""
    global _wsgi_app
    if name == "app":
        if _wsgi_app is None:
            _wsgi_app = create_app()
        return _wsgi_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "127.0.0.1")
    flask_app = create_app()
    flask_app.run(host=host, port=port, debug=flask_app.config["DEBUG"])
