"""
audit.py - a tiny, append-only "who changed what" log.

Every write the admin pages make (add / edit / delete a teacher, a room, a time
slot, ... plus dragging a class to a new slot on the Timetable preview) calls
`record()` or `record_changes()` below. Rows are never edited or deleted by the
application - the Audit log page is a read-only history.

Two ways to add a row
----------------------
record(action, source, entity_type, label, ...)
    For a single fact: "deleted room LH-101", "moved CS301 to Tuesday P3".

record_changes(source, entity_type, label, before, after, ...)
    For an add/edit form: diffs two {field: human-readable value} dicts and
    writes one row per save, with the changed fields kept in `details` (and,
    when exactly one field changed, mirrored into old_value/new_value too so
    the common case - e.g. "Availability: 40 slots -> 22 slots" - reads
    directly off the list without opening the row).

Both are safe to call outside a request (no signed-in user): the row is then
attributed to "System".
"""
import json

from flask_login import current_user

from extensions import db
from models import AuditLog


def _actor():
    """(id, name, email) for the audit_logs row. Falls back to 'System'."""
    try:
        if current_user and current_user.is_authenticated:
            return current_user.id, current_user.name, current_user.email
    except Exception:
        pass          # no request/app context (a script, a test helper, ...)
    return None, "System", None


def record(action, source, entity_type, label, *, entity_id=None, summary=None,
           field=None, old_value=None, new_value=None, details=None):
    """Write one audit row directly. See the module docstring for the two styles."""
    actor_id, actor_name, actor_email = _actor()
    if summary is None:
        summary = f"{action.capitalize()}d {entity_type.replace('_', ' ')} {label}".replace("deleted", "Deleted")
    db.session.add(AuditLog(
        actor_id=actor_id, actor_name=actor_name, actor_email=actor_email,
        action=action, source=source, entity_type=entity_type, entity_id=entity_id,
        entity_label=label[:200], field=field,
        old_value=None if old_value is None else str(old_value)[:2000],
        new_value=None if new_value is None else str(new_value)[:2000],
        summary=summary[:500],
        details=json.dumps(details, default=str) if details else None,
    ))


def diff(before, after):
    """{field: (old, new)} for every field whose display value actually changed."""
    changed = {}
    for name in after:
        old, new = before.get(name), after.get(name)
        if old != new:
            changed[name] = (old, new)
    return changed


def record_changes(source, entity_type, label, before, after, *, entity_id=None,
                    field_labels=None, extra_summary=None):
    """
    Diff `before` and `after` (both {field: human-readable value}, e.g. from
    Resource.snapshot()) and, if anything changed, add one audit row.
    `field_labels` maps field name -> the label shown on the form, for a
    readable summary; falls back to the raw field name.

    Returns the list of changed field names (empty = nothing recorded).
    """
    changed = diff(before, after)
    if not changed:
        return []
    field_labels = field_labels or {}
    action = "create" if not before else "update"

    if len(changed) == 1:
        (field_name, (old, new)), = changed.items()
        nice = field_labels.get(field_name, field_name)
        summary = f"{'Added' if action == 'create' else 'Updated'} {entity_type.replace('_', ' ')} {label}: {nice}"
        if action == "update":
            summary += f" ({old} \u2192 {new})"
        record(action, source, entity_type, label, entity_id=entity_id, summary=summary,
               field=field_name, old_value=old, new_value=new,
               details={"changed": {field_name: {"old": old, "new": new}}})
    else:
        fields = ", ".join(field_labels.get(f, f) for f in changed)
        summary = f"{'Added' if action == 'create' else 'Updated'} {entity_type.replace('_', ' ')} {label}: {fields}"
        if extra_summary:
            summary += f" ({extra_summary})"
        record(action, source, entity_type, label, entity_id=entity_id, summary=summary,
               details={"changed": {f: {"old": o, "new": n} for f, (o, n) in changed.items()}})
    return list(changed)
