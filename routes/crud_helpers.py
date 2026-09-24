"""
routes/crud_helpers.py - small validation helpers for the admin forms.

Every function reads one value from the submitted form. If the value is bad it
stores a friendly message in the `errors` dictionary (keyed by field name) and
returns None, so a form can report ALL of its problems at once.
"""
from datetime import datetime

from extensions import db


def as_int(value):
    """Convert text to int, or None if it is empty or not a number."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def clean_text(form, name, label, errors, *, required=True, max_len=100):
    value = (form.get(name) or "").strip()
    if not value:
        if required:
            errors[name] = f"{label} is required."
        return None
    if len(value) > max_len:
        errors[name] = f"{label} can be at most {max_len} characters."
        return None
    return value


def clean_int(form, name, label, errors, *, minimum=None, maximum=None, required=True):
    raw = (form.get(name) or "").strip()
    if raw == "":
        if required:
            errors[name] = f"{label} is required."
        return None
    number = as_int(raw)
    if number is None:
        errors[name] = f"{label} must be a whole number."
        return None
    if minimum is not None and number < minimum:
        errors[name] = f"{label} must be at least {minimum}."
        return None
    if maximum is not None and number > maximum:
        errors[name] = f"{label} can be at most {maximum}."
        return None
    return number


def clean_choice(form, name, label, errors, choices, *, required=True):
    """The value must be one of `choices` (a list of strings)."""
    value = (form.get(name) or "").strip()
    if not value:
        if required:
            errors[name] = f"Choose a {label.lower()}."
        return None
    if value not in choices:
        errors[name] = f"Choose a valid {label.lower()}."
        return None
    return value


def clean_fk(form, name, label, errors, model, *, required=True):
    """The value must be the id of an existing row of `model`. Returns the id."""
    number = as_int(form.get(name))
    if number is None:
        if required:
            errors[name] = f"Choose a {label.lower()}."
        return None
    if db.session.get(model, number) is None:
        errors[name] = f"That {label.lower()} no longer exists. Reload the page."
        return None
    return number


def clean_time(form, name, label, errors):
    raw = (form.get(name) or "").strip()
    if not raw:
        errors[name] = f"{label} is required."
        return None
    for pattern in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, pattern).time()
        except ValueError:
            continue
    errors[name] = f"{label} must be a time such as 09:00."
    return None


def is_taken(model, column, value, current=None):
    """True if another row (not `current`) already has this value (case-insensitive)."""
    from sqlalchemy import func
    query = model.query.filter(func.lower(column) == str(value).lower())
    if current is not None:
        query = query.filter(model.id != current.id)
    return query.first() is not None
