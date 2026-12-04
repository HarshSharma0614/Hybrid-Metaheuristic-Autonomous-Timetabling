"""
utils.py - small helper functions shared by several route files.
"""
import re
from urllib.parse import urljoin, urlparse

from flask import request

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(value):
    """Trim spaces and lower-case an email so 'A@x.com ' equals 'a@x.com'."""
    return (value or "").strip().lower()


def is_valid_email(email):
    return bool(EMAIL_PATTERN.match(email)) and len(email) <= 120


def password_problems(password):
    """Return a list of human-friendly problems (empty list means the password is fine)."""
    problems = []
    if len(password) < 8:
        problems.append("Use at least 8 characters.")
    if not re.search(r"[A-Za-z]", password):
        problems.append("Include at least one letter.")
    if not re.search(r"\d", password):
        problems.append("Include at least one number.")
    return problems


def is_safe_redirect_target(target):
    """
    Only allow redirects to pages on this same website.
    This stops attackers using /login?next=https://evil.site.
    """
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return False
    host = urlparse(request.host_url)
    joined = urlparse(urljoin(request.host_url, target))
    return joined.scheme in ("http", "https") and joined.netloc == host.netloc


def dashboard_endpoint(user):
    """Which dashboard should this user land on after logging in?"""
    return {"admin": "admin.dashboard", "teacher": "teacher.dashboard"}.get(user.role, "student.dashboard")
