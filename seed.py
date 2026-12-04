"""
seed.py - puts starting data into the database.

    python seed.py                 the University Management sample data (6 programs, 30 teachers,
                                   campus buildings, rooms, demo accounts) + a generated timetable
    python seed.py --no-timetable  same, but skip running the solver
    python seed.py --demo          the original small 3-department sample college instead
    python seed.py --accounts-only default soft-constraint weights only, no sample college
    python seed.py --infeasible    RESETS the database and loads a sample college that
                                   cannot be scheduled (to demonstrate error reporting)
    python seed.py --reset         DELETES everything first, then seeds again

Options can be combined, for example:  python seed.py --reset --accounts-only

The default seed DOES create demo accounts (admin, teachers, students) with the passwords
listed in README.md - change them before real use. --accounts-only / --demo create no accounts.
Running the seed twice never duplicates rows.
"""
import sys

from app import create_app
from demo_data import load_demo_data
from university_seed import generate_timetable, load_university_seed
from extensions import db
from solver.objective import SOFT_CONSTRAINTS, ensure_default_settings


def seed_constraint_settings():
    added = ensure_default_settings()
    print(f"  + {added} soft-constraint settings added ({len(SOFT_CONSTRAINTS) - added} already existed)")


def main():
    args = sys.argv[1:]
    infeasible = "--infeasible" in args
    app = create_app()
    with app.app_context():
        if "--reset" in args or infeasible:
            print("Resetting database...")
            db.drop_all()
            db.create_all()

        print("Seeding data...")
        seed_constraint_settings()

        if "--accounts-only" not in args and "--demo" not in args and not infeasible:
            summary = load_university_seed()
            print("  + university: " + ", ".join(f"{n} {k}" for k, n in summary.items()))
            from models import Generation
            if "--no-timetable" not in args and not Generation.query.filter_by(status="completed").first():
                print("  Generating the timetable with CP-SAT + Simulated Annealing (about a minute)...")
                gen = generate_timetable()
                print(f"  + timetable: {gen.status} - {gen.message}")
            print("\nDone. Demo logins (change these before real use):")
            print("  Admin    admin@university.edu          Admin@123")
            print("  Teacher  anita.sharma@university.edu   Teacher@123   (every teacher: firstname.lastname@university.edu)")
            print("  Student  aarav.cse@university.edu      Student@123")
            return
        if "--accounts-only" not in args:
            summary = load_demo_data(infeasible=infeasible)
            if summary is None:
                print("  = sample college skipped (the database already has departments; use --reset to replace it)")
            else:
                kind = "INFEASIBLE sample college" if infeasible else "sample college"
                print(f"  + {kind}: " + ", ".join(f"{n} {k}" for k, n in summary.items()))
                if infeasible:
                    print("    Deliberate mistakes: (1) Ms. Neha Gupta is free for only 2 slots but MA501 needs 3 classes;")
                    print("                         (2) course CS590 needs a lab for 120 students; the largest lab has 50 seats.")

    print("\nDone. No accounts were created (there are no built-in demo logins).")
    print("Run 'python create_admin.py' to create your first admin account, then sign in.")


if __name__ == "__main__":
    main()
