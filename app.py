"""
app.py - creates and starts the Flask application.

Run it with:   python app.py
Then open:     http://127.0.0.1:5000
"""
import os

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError

from config import Config
from extensions import csrf, db, login_manager
from models.migrate import upgrade_schema
from solver.runner import fail_interrupted_runs


def create_app(config_object=Config):
    """Application factory: builds a fresh, fully configured app."""
    app = Flask(__name__)
    app.config.from_object(config_object)

    # Make sure the folders we write to exist.
    for folder in (app.config["UPLOAD_FOLDER"], app.config["EXPORT_FOLDER"]):
        os.makedirs(folder, exist_ok=True)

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

    @login_manager.user_loader
    def load_user(user_id):
        """Flask-Login calls this on every request to find the logged-in user."""
        return db.session.get(User, int(user_id))

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(student_bp, url_prefix="/student")

    register_error_handlers(app)
    register_hooks(app)
    register_cli(app)

    # Create any missing tables, then add any columns a newer version needs.
    # Both are safe to run every time the app starts.
    with app.app_context():
        db.create_all()
        upgrade_schema(db)
        fail_interrupted_runs()

    return app


def register_hooks(app):
    @app.context_processor
    def inject_globals():
        """Variables available in every template."""
        return {"app_name": app.config["APP_NAME"], "app_subtitle": app.config.get("APP_SUBTITLE", "")}

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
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
        return show_error(413, "File too large", "Uploads can be at most 5 MB.")

    @app.errorhandler(500)
    def server_error(_error):
        db.session.rollback()   # never leave a broken database session behind
        return show_error(500, "Something went wrong on our side",
                          "The error was not your fault. Try again, and check the terminal for details.")


if __name__ == "__main__":
    flask_app = create_app()
    # 127.0.0.1 = only your own computer can open the site.
    flask_app.run(host="127.0.0.1", port=5000, debug=flask_app.config["DEBUG"])
