"""
routes/auth.py - login, logout, forgotten password, optional registration and
password change.

Sign-in is by real email + password only (see models/models.py User) - there
are no built-in demo accounts. The very first admin account is created with
`python create_admin.py` (see that file), and an admin creates every other
account from User management afterwards, or turns on self-registration for
students with ALLOW_REGISTRATION=1.

Each signed-in person's login is just their own browser's session cookie, so
any number of admins and students can be signed in at once, from different
browsers or devices, without stepping on each other - nothing here is kept in
a shared/global variable.
"""
from datetime import timedelta

from flask import (Blueprint, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db
from mailer import send_email
from models import User
from models.models import utc_now
from utils import (dashboard_endpoint, is_safe_redirect_target, is_valid_email,
                   normalize_email, password_problems)

auth_bp = Blueprint("auth", __name__)

# Used to burn the same time when an email does not exist, so attackers cannot
# tell "unknown email" from "wrong password" by measuring response speed.
_DUMMY_HASH = generate_password_hash("not-a-real-password")

# Do not send a second reset email for the same account within this window -
# keeps someone from being able to flood an inbox (or an SMTP quota) by
# repeatedly submitting the forgot-password form.
_RESET_RESEND_COOLDOWN = timedelta(minutes=2)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(dashboard_endpoint(current_user)))

    selected_role = request.values.get("role", "student")
    if selected_role not in ("student", "teacher", "admin"):
        selected_role = "student"
    next_url = request.values.get("next", "")
    error = None
    email = ""

    if request.method == "POST":
        email = normalize_email(request.form.get("email"))
        password = request.form.get("password", "")

        if not email or not password:
            error = "Enter both your email and password."
        else:
            user = User.query.filter_by(email=email).first()
            if user is None:
                check_password_hash(_DUMMY_HASH, password)   # keep timing consistent
                password_ok = False
            elif user.is_locked():
                error = ("Too many incorrect attempts. This account is temporarily locked - "
                         "try again in a few minutes, or use \u201cForgot password?\u201d.")
                password_ok = False
            else:
                password_ok = user.check_password(password)

            if error:
                pass
            elif not password_ok:
                error = "Incorrect email or password."
                if user is not None:
                    user.register_failed_login()
                    db.session.commit()
            elif user.role != selected_role:
                error = (f"This is a {user.role} account. "
                         f"Switch to the {user.role.capitalize()} tab to sign in.")
            else:
                user.register_successful_login()
                db.session.commit()
                login_user(user)
                flash(f"Welcome back, {user.name.split()[0]}.", "success")
                if is_safe_redirect_target(next_url):
                    return redirect(next_url)
                return redirect(url_for(dashboard_endpoint(user)))

    status = 401 if error and error.startswith("Incorrect") else (429 if error and "locked" in error else 200)
    return render_template(
        "login.html",
        error=error,
        email=email,
        selected_role=selected_role,
        next_url=next_url,
        allow_registration=current_app.config["ALLOW_REGISTRATION"],
    ), status


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    """Logout is POST-only (with CSRF token) so other sites cannot log you out."""
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """
    Request a password-reset link by email. Always shows the same confirmation
    message whether or not the address has an account, so this page cannot be
    used to check who has an account here (user enumeration).
    """
    if current_user.is_authenticated:
        return redirect(url_for(dashboard_endpoint(current_user)))

    sent = False
    email = ""
    if request.method == "POST":
        email = normalize_email(request.form.get("email"))
        user = User.query.filter_by(email=email).first() if is_valid_email(email) else None
        if user is not None:
            recently_requested = (user.reset_requested_at
                                  and utc_now() - user.reset_requested_at < _RESET_RESEND_COOLDOWN)
            if not recently_requested:
                raw_token = user.generate_reset_token()
                db.session.commit()
                reset_url = url_for("auth.reset_password", token=raw_token, _external=True)
                body = (f"Hi {user.name.split()[0]},\n\n"
                       "Someone (hopefully you) asked to reset the password for your "
                       f"{current_app.config['APP_NAME']} account.\n\n"
                       f"Reset your password: {reset_url}\n\n"
                       f"This link works once and expires in {User.RESET_TOKEN_MINUTES} minutes. "
                       "If you did not request this, you can safely ignore this email - "
                       "your password has not been changed.\n\n"
                       f"- {current_app.config['APP_NAME']}")
                sent_ok = send_email(current_app, user.email, "Reset your password", body)
                if not sent_ok:
                    current_app.logger.warning("forgot-password: could not email %s (is MAIL_SERVER set?)",
                                              user.email)
        sent = True   # same message either way - see docstring

    return render_template("forgot_password.html", sent=sent, email=email)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    """Set a new password from a link emailed by forgot_password(). The token is
    single-use (cleared as soon as it is spent) and expires on its own either way."""
    if current_user.is_authenticated:
        return redirect(url_for(dashboard_endpoint(current_user)))

    user = User.find_by_reset_token(token)
    if user is None:
        return render_template("reset_password.html", invalid=True), 400

    errors = {}
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        problems = password_problems(password)
        if problems:
            errors["password"] = " ".join(problems)
        if password != confirm:
            errors["confirm"] = "The two passwords do not match."

        if not errors:
            user.set_password(password)
            user.clear_reset_token()
            user.session_version += 1          # sign every other open session out
            user.register_successful_login()   # a successful reset also clears any lockout
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Password reset failed")
                errors["password"] = "Could not save the new password. Please try again."
            else:
                flash("Your password has been reset. Sign in with your new password.", "success")
                return redirect(url_for("auth.login", role=user.role))

    return render_template("reset_password.html", invalid=False, errors=errors), (400 if errors else 200)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Student self-registration. Only exists when the admin enables ALLOW_REGISTRATION."""
    if not current_app.config["ALLOW_REGISTRATION"]:
        abort(404)
    if current_user.is_authenticated:
        return redirect(url_for(dashboard_endpoint(current_user)))

    errors = {}
    form = {"name": "", "email": ""}

    if request.method == "POST":
        form["name"] = request.form.get("name", "").strip()
        form["email"] = normalize_email(request.form.get("email"))
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        if len(form["name"]) < 2 or len(form["name"]) > 100:
            errors["name"] = "Enter your full name (2 to 100 characters)."
        if not is_valid_email(form["email"]):
            errors["email"] = "Enter a valid email address."
        elif User.query.filter_by(email=form["email"]).first():
            errors["email"] = "An account with this email already exists."
        problems = password_problems(password)
        if problems:
            errors["password"] = " ".join(problems)
        if password != confirm:
            errors["confirm"] = "The two passwords do not match."

        if not errors:
            user = User(name=form["name"], email=form["email"], role="student")
            user.set_password(password)
            db.session.add(user)
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Registration failed")
                errors["email"] = "Could not create the account. Please try again."
            else:
                flash("Account created. You can sign in now.", "success")
                return redirect(url_for("auth.login", role="student"))

    return render_template("register.html", errors=errors, form=form), (400 if errors else 200)


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    errors = {}
    if request.method == "POST":
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm = request.form.get("confirm", "")

        if not current_user.check_password(current_pw):
            errors["current_password"] = "Your current password is not correct."
        problems = password_problems(new_pw)
        if problems:
            errors["new_password"] = " ".join(problems)
        elif new_pw == current_pw:
            errors["new_password"] = "Choose a password different from the current one."
        if new_pw != confirm:
            errors["confirm"] = "The two passwords do not match."

        if not errors:
            current_user.set_password(new_pw)
            current_user.session_version += 1   # sign every OTHER open session out
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Password change failed")
                flash("Could not save the new password. Please try again.", "danger")
            else:
                login_user(current_user._get_current_object())   # refresh THIS session's cookie to the new version
                flash("Password updated.", "success")
                return redirect(url_for(dashboard_endpoint(current_user)))

    return render_template("change_password.html", errors=errors), (400 if errors else 200)

