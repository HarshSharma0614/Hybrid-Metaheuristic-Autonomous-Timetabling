"""
routes/admin_users.py - user management (add, edit, delete admin and student accounts).
"""
from flask_login import current_user

from extensions import db
from models import MAX_SEMESTER, Department, Section, Teacher, User
from routes.admin import admin_bp
from routes.admin_data import department_options
from routes.crud import Resource, field, option, register_resource
from routes.crud_helpers import (as_int, clean_choice, clean_fk, clean_int, clean_text,
                                 is_taken)
from utils import is_valid_email, normalize_email, password_problems


class UserResource(Resource):
    key, singular, plural, icon = "users", "user", "users", "user-cog"
    model = User
    headers = ["Name", "Email", "Role", "Department", "Semester", "Section", "Created"]
    intro = ("Create accounts for administrators and students. Students see their own timetable; "
             "only administrators can change data.")

    def query(self, filters):
        query = User.query.order_by(User.role, User.name)
        if filters.get("role") in ("admin", "teacher", "student"):
            query = query.filter_by(role=filters["role"])
        dept = as_int(filters.get("department"))
        return query.filter_by(department_id=dept) if dept else query

    def filter_fields(self):
        return [{"name": "role", "label": "All roles",
                 "options": [option("admin", "Administrators"), option("teacher", "Teachers"), option("student", "Students")]},
                {"name": "department", "label": "All departments", "options": department_options()}]

    def row(self, u):
        role = {"text": u.role.capitalize(), "tone": "ok" if u.role == "admin" else "muted"}
        if not u.account_active:
            role = {"text": f"{u.role.capitalize()} (inactive)", "tone": "warn"}
        return [u.name + (" (you)" if u.id == current_user.id else ""), u.email, role,
                u.department.code if u.department else "-", u.semester or "-",
                u.section.name if u.section else "-", f"{u.created_at:%d %b %Y}"]

    def label_of(self, u):
        return u.email

    def form_fields(self, obj):
        sections = [option(s.id, s.label, dept=s.department_id, sem=s.semester)
                    for s in Section.query.order_by(Section.department_id, Section.semester, Section.name)]
        password_hint = ("Leave empty to keep the current password. "
                         if obj else "") + "At least 8 characters with a letter and a number."
        return [
            field("name", "Full name", autocomplete="off"),
            field("email", "Email", "email", autocomplete="off"),
            field("role", "Role", "select",
                  options=[option("student", "Student"), option("teacher", "Teacher"), option("admin", "Administrator")]),
            field("department_id", "Department (students)", "select", required=False,
                  options=department_options(), blank="Not set"),
            field("semester", "Semester (students)", "select", required=False,
                  options=[option(n, f"Semester {n}") for n in range(1, MAX_SEMESTER + 1)],
                  blank="Not set"),
            field("section_id", "Section (students)", "select", required=False, options=sections,
                  blank="Not set", hint="Only sections of the chosen department and semester are shown."),
            field("roll_number", "Roll / Enrolment no. (students)", required=False),
            field("account_active", "Account active", "checkbox", required=False),
            field("password", "Password" if obj is None else "New password", "password",
                  required=obj is None, hint=password_hint, autocomplete="new-password"),
        ]

    def initial(self, u):
        if u is None:
            return {"role": "student", "account_active": True}
        return {"name": u.name, "email": u.email, "role": u.role,
                "department_id": u.department_id or "", "semester": u.semester or "",
                "section_id": u.section_id or "", "roll_number": u.roll_number or "",
                "account_active": bool(u.account_active)}

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Full name", errors)
        email = normalize_email(form.get("email"))
        if not is_valid_email(email):
            errors["email"] = "Enter a valid email address."
        elif is_taken(User, User.email, email, obj):
            errors["email"] = "Another account already uses this email."
        role = clean_choice(form, "role", "Role", errors, ["admin", "teacher", "student"])

        dept = clean_fk(form, "department_id", "Department", errors, Department, required=False)
        semester = clean_int(form, "semester", "Semester", errors, minimum=1,
                             maximum=MAX_SEMESTER, required=False)
        section = clean_fk(form, "section_id", "Section", errors, Section, required=False)
        roll_number = clean_text(form, "roll_number", "Roll number", errors, required=False, max_len=40) or None
        raw_active = form.get("account_active")
        account_active = True if (obj is None and raw_active is None) else str(raw_active).lower() in ("1", "true", "yes", "on")

        if role in ("admin", "teacher"):
            if role == "admin":
                dept = None
            semester = section = roll_number = None          # admins/teachers do not belong to a student section
        elif role == "student" and section and not errors:
            chosen = db.session.get(Section, section)
            if dept is None or semester is None:
                errors["section_id"] = "Choose the department and semester first."
            elif chosen.department_id != dept or chosen.semester != semester:
                errors["section_id"] = "That section belongs to a different department or semester."

        if role == "teacher" and not errors and obj is None and not Teacher.query.filter_by(email=email).first():
            errors["role"] = "Add the teacher under Teachers first (same email), then create the login here - or use Faculty > Create login."
        if obj is not None and obj.id == current_user.id and role and role != "admin":
            errors["role"] = "You cannot remove your own administrator role."

        if obj is not None and obj.id == current_user.id and not account_active:
            errors["account_active"] = "You cannot deactivate your own account while signed in."

        password = form.get("password", "")
        if obj is None or password:
            problems = password_problems(password)
            if problems:
                errors["password"] = " ".join(problems)
        return {"name": name, "email": email, "role": role, "department_id": dept,
                "semester": semester, "section_id": section, "roll_number": roll_number,
                "account_active": account_active, "password": password}, errors

    def apply(self, u, values):
        for column in ("name", "email", "role", "department_id", "semester", "section_id", "roll_number", "account_active"):
            setattr(u, column, values[column])
        if values["password"]:
            u.set_password(values["password"])
        if values["role"] == "teacher" and u.teacher_profile is None:
            t = Teacher.query.filter_by(email=values["email"]).first()
            if t is not None and t.user_id is None:
                if u.id is None:
                    db.session.add(u)
                    db.session.flush()
                t.user_id = u.id

    def delete_blockers(self, u):
        if u.id == current_user.id:
            return ["You cannot delete your own account while signed in."]
        return []


register_resource(admin_bp, UserResource())
