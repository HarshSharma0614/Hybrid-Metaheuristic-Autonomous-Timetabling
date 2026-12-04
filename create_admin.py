"""
create_admin.py - create an admin account without ever publishing a password.

Interactive (recommended - the password is typed hidden and never shown on screen,
in a log, or in your shell history):

    python create_admin.py

Non-interactive, for scripted setups (Docker entrypoints, CI, ...) - read the
password from an environment variable rather than a command-line argument, so
it never ends up in `ps` output or shell history either:

    ADMIN_NAME="Jane Doe" ADMIN_EMAIL="jane@college.edu" ADMIN_PASSWORD="..." \\
        python create_admin.py --non-interactive

You can create more admin (or student) accounts later from **User management**
inside the app while signed in as an admin - this script is only for the very
first account, since nobody can sign in yet to create one through the app.
"""
import argparse
import getpass
import os
import sys

from app import create_app
from extensions import db
from models import User
from utils import is_valid_email, normalize_email, password_problems


def _prompt_name():
    while True:
        name = input("Full name: ").strip()
        if 2 <= len(name) <= 100:
            return name
        print("  Enter a name between 2 and 100 characters.")


def _prompt_email():
    while True:
        email = normalize_email(input("Email: "))
        if is_valid_email(email):
            return email
        print("  Enter a valid email address.")


def _prompt_password():
    while True:
        password = getpass.getpass("Password (hidden): ")
        problems = password_problems(password)
        if problems:
            print("  " + " ".join(problems))
            continue
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("  The two passwords do not match.")
            continue
        return password


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--non-interactive", action="store_true",
                       help="Read ADMIN_NAME / ADMIN_EMAIL / ADMIN_PASSWORD from the environment "
                            "instead of prompting. All three are required.")
    args = parser.parse_args()

    if args.non_interactive:
        name = os.environ.get("ADMIN_NAME", "").strip()
        email = normalize_email(os.environ.get("ADMIN_EMAIL", ""))
        password = os.environ.get("ADMIN_PASSWORD", "")
        problems = []
        if not (2 <= len(name) <= 100):
            problems.append("ADMIN_NAME must be 2-100 characters.")
        if not is_valid_email(email):
            problems.append("ADMIN_EMAIL is missing or not a valid email address.")
        problems += password_problems(password)
        if problems:
            print("Cannot create the account:")
            for p in problems:
                print(f"  - {p}")
            sys.exit(1)
    else:
        print("Create the first admin account.\n")
        name = _prompt_name()
        email = _prompt_email()
        password = _prompt_password()

    app = create_app()
    with app.app_context():
        if User.query.filter_by(email=email).first():
            print(f"\nAn account with {email} already exists. Nothing created. "
                 "Use 'Change password' or 'Forgot password?' on the sign-in page instead.")
            sys.exit(1)

        user = User(name=name, email=email, role="admin")
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

    print(f"\nDone. Admin account created for {email}. Sign in at /login (Admin tab).")


if __name__ == "__main__":
    main()
