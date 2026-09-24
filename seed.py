"""
seed.py - puts starting data into the database.

    python seed.py                 demo accounts + settings + a sample college
    python seed.py --accounts-only demo accounts + settings, but no sample college
    python seed.py --infeasible    RESETS the database and loads a sample college that
                                   cannot be scheduled (to demonstrate error reporting)
    python seed.py --reset         DELETES everything first, then seeds again

Options can be combined, for example:  python seed.py --reset --accounts-only

WARNING: the demo passwords are public (they are in the README). They are for
local testing only. Change them (or delete these accounts) before real use.
"""
import sys

from app import create_app
from demo_data import load_demo_data
from extensions import db
from models import User
from solver.objective import SOFT_CONSTRAINTS, ensure_default_settings
from utils import DEMO_ACCOUNTS

def seed_users():
    accounts = [
        ("Admin User", "admin@college.com", "admin"),
        ("Demo Student", "student@college.com", "student"),
    ]
    for name, email, role in accounts:
        if User.query.filter_by(email=email).first():
            print(f"  = {email} already exists, skipped")
            continue
        user = User(name=name, email=email, role=role)
        user.set_password(DEMO_ACCOUNTS[email])
        db.session.add(user)
        print(f"  + created {role} account {email}")
    db.session.commit()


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
        seed_users()
        seed_constraint_settings()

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

    print("\nDone. DEMO credentials (local testing only - change before real use):")
    for email, password in DEMO_ACCOUNTS.items():
        print(f"  {email}  /  {password}")


if __name__ == "__main__":
    main()
