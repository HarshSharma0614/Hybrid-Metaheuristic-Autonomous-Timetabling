"""
routes/auth.py - login, logout, optional registration and password change.
"""
from flask import (Blueprint, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db
from models import User
from utils import (DEMO_ACCOUNTS, dashboard_endpoint, is_safe_redirect_target,
                   is_valid_email, normalize_email, password_problems)

auth_bp = Blueprint("auth", __name__)

# Used to burn the same time when an email does not exist, so attackers cannot
# tell "unknown email" from "wrong password" by measuring response speed.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(dashboard_endpoint(current_user)))

    selected_role = request.values.get("role", "student")
    if selected_role not in ("student", "admin"):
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
                check_password_hash(_DUMMY_HASH, password)
                password_ok = False
            else:
                password_ok = user.check_password(password)

            if not password_ok:
                error = "Incorrect email or password."
            elif user.role != selected_role:
                error = (f"This is a {user.role} account. "
                         f"Switch to the {user.role.capitalize()} tab to sign in.")
            else:
                login_user(user)
                flash(f"Welcome back, {user.name.split()[0]}.", "success")
                if is_safe_redirect_target(next_url):
                    return redirect(next_url)
                return redirect(url_for(dashboard_endpoint(user)))

    status = 401 if error and error.startswith("Incorrect") else 200
    return render_template(
        "login.html",
        error=error,
        email=email,
        selected_role=selected_role,
        next_url=next_url,
        show_demo=current_app.config["SHOW_DEMO_CREDENTIALS"],
        demo_accounts=DEMO_ACCOUNTS,
        allow_registration=current_app.config["ALLOW_REGISTRATION"],
    ), status


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    """Logout is POST-only (with CSRF token) so other sites cannot log you out."""
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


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
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Password change failed")
                flash("Could not save the new password. Please try again.", "danger")
            else:
                flash("Password updated.", "success")
                return redirect(url_for(dashboard_endpoint(current_user)))

    return render_template("change_password.html", errors=errors), (400 if errors else 200)
