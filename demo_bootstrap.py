"""
demo_bootstrap.py - Safe, idempotent ephemeral demo database bootstrapper for
Render Free Web Service (no persistent disk, no hardcoded passwords).

Guarantees:
- Never copies a private local database or real user data.
- Seeds only sanitized sample university data (`university_seed.load_university_seed(with_accounts=False)`).
- Idempotent: repeated startups never duplicate rows.
- Never hardcodes any password: demo accounts are created strictly from
  environment variables (`DEMO_ADMIN_EMAIL` + `DEMO_ADMIN_PASSWORD`, plus
  optional `DEMO_TEACHER_PASSWORD` and `DEMO_STUDENT_PASSWORD`), or via the
  one-time `/setup-admin` route when zero admins exist.
- Runs a fast, bounded, single-worker CP-SAT solve on an empty DB so dashboards
  and timetables display real 0-violation solver output immediately after boot.
"""
import gc
import logging
import os

from extensions import db
from models import Department, Generation, Section, Teacher, User
from solver.objective import ensure_default_settings
from university_seed import load_university_seed
from utils import is_valid_email, normalize_email

log = logging.getLogger(__name__)


def _ensure_env_demo_accounts():
    """Create sanitized demo accounts strictly from environment variables (never hardcoded)."""
    created = []

    # 1. Demo Admin from DEMO_ADMIN_EMAIL + DEMO_ADMIN_PASSWORD
    admin_email = normalize_email(os.environ.get("DEMO_ADMIN_EMAIL") or "")
    admin_pwd = (os.environ.get("DEMO_ADMIN_PASSWORD") or "").strip()
    if admin_email and admin_pwd and is_valid_email(admin_email) and len(admin_pwd) >= 8:
        existing = User.query.filter_by(email=admin_email).first()
        if existing is None:
            admin = User(
                name=os.environ.get("DEMO_ADMIN_NAME", "Demo Admin").strip() or "Demo Admin",
                email=admin_email,
                role="admin",
                must_change_password=False,
            )
            admin.set_password(admin_pwd)
            db.session.add(admin)
            created.append("admin")

    # 2. Optional Demo Teacher from DEMO_TEACHER_PASSWORD
    tch_pwd = (os.environ.get("DEMO_TEACHER_PASSWORD") or "").strip()
    if tch_pwd and len(tch_pwd) >= 8:
        tch_email = normalize_email(os.environ.get("DEMO_TEACHER_EMAIL") or "teacher.demo@university.edu")
        if is_valid_email(tch_email) and User.query.filter_by(email=tch_email).first() is None:
            first_teacher = Teacher.query.order_by(Teacher.id).first()
            dept_id = first_teacher.department_id if first_teacher else None
            t_user = User(
                name=first_teacher.name if first_teacher else "Demo Teacher",
                email=tch_email,
                role="teacher",
                department_id=dept_id,
                must_change_password=False,
            )
            t_user.set_password(tch_pwd)
            db.session.add(t_user)
            db.session.flush()
            if first_teacher and first_teacher.user_id is None:
                first_teacher.user_id = t_user.id
            created.append("teacher")

    # 3. Optional Demo Student from DEMO_STUDENT_PASSWORD
    stu_pwd = (os.environ.get("DEMO_STUDENT_PASSWORD") or "").strip()
    if stu_pwd and len(stu_pwd) >= 8:
        stu_email = normalize_email(os.environ.get("DEMO_STUDENT_EMAIL") or "student.demo@university.edu")
        if is_valid_email(stu_email) and User.query.filter_by(email=stu_email).first() is None:
            first_sec = Section.query.order_by(Section.id).first()
            s_user = User(
                name="Demo Student",
                email=stu_email,
                role="student",
                department_id=first_sec.department_id if first_sec else None,
                semester=first_sec.semester if first_sec else 3,
                section_id=first_sec.id if first_sec else None,
                must_change_password=False,
            )
            s_user.set_password(stu_pwd)
            db.session.add(s_user)
            created.append("student")

    if created:
        db.session.commit()
    return created


def bootstrap_demo_database(generate_initial_timetable: bool = True) -> dict:
    """
    Idempotently bootstrap an empty ephemeral SQLite demo database.
    Must be called inside a Flask application context.
    """
    result = {"seeded_university": False, "accounts_created": [], "generated_timetable": False}

    ensure_default_settings()

    if Department.query.count() == 0:
        load_university_seed(with_accounts=False)
        result["seeded_university"] = True
        log.info("demo_bootstrap: seeded sanitized demo university master data.")

    result["accounts_created"] = _ensure_env_demo_accounts()
    if result["accounts_created"]:
        log.info("demo_bootstrap: created env-configured demo account(s): %s", ", ".join(result["accounts_created"]))

    if generate_initial_timetable and Generation.query.filter_by(status="completed").first() is None:
        try:
            from solver.runner import create_generation, run_generation

            gen_id = create_generation()
            # Fast, bounded, single-worker solve suitable for Render Free 0.1 CPU / 512 MB RAM
            run_generation(
                gen_id,
                time_limit=10,
                seed=7,
                sa_iterations=1500,
                sa_time_limit=2,
                ml_options={"use_ml_enrollment": False, "use_ml_teacher_pref": False},
            )
            gen = db.session.get(Generation, gen_id)
            if gen and gen.status == "completed":
                result["generated_timetable"] = True
                log.info("demo_bootstrap: generated initial demo timetable #%s (%s)", gen.id, gen.message)
        except (MemoryError, Exception) as exc:
            db.session.rollback()
            log.warning("demo_bootstrap: skipped initial timetable solve safely (%s)", exc)
        finally:
            gc.collect()

    return result
