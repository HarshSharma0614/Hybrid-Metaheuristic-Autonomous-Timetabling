"""
routes/admin_audit.py - the read-only Audit log page.

    /admin/audit    who changed what and when, newest first, with filters

Nothing here writes to the database - see audit.py for how rows get created.
"""
from flask import render_template, request

from models import AuditLog
from routes.admin import admin_bp
from routes.crud_helpers import as_int

PAGE_SIZE = 50

ENTITY_LABELS = {
    "departments": "Departments", "teachers": "Teachers", "classrooms": "Classrooms",
    "timeslots": "Time slots", "sections": "Sections", "courses": "Courses",
    "users": "Users", "timetable_entry": "Timetable (drag and drop)",
}
ACTION_LABELS = {"create": "Created", "update": "Updated", "delete": "Deleted", "move": "Moved"}
SOURCE_LABELS = {"form": "Admin form", "import": "CSV/Excel import", "cascade": "Automatic",
                 "timetable": "Timetable drag and drop"}


@admin_bp.route("/audit")
def audit_log():
    query = AuditLog.query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())

    entity_type = request.args.get("entity_type", "")
    if entity_type:
        query = query.filter_by(entity_type=entity_type)
    action = request.args.get("action", "")
    if action in ACTION_LABELS:
        query = query.filter_by(action=action)
    source = request.args.get("source", "")
    if source in SOURCE_LABELS:
        query = query.filter_by(source=source)
    q = request.args.get("q", "").strip()
    if q:
        needle = f"%{q}%"
        query = query.filter(
            AuditLog.summary.ilike(needle) | AuditLog.entity_label.ilike(needle)
            | AuditLog.actor_name.ilike(needle))

    total = query.count()
    page = max(1, as_int(request.args.get("page")) or 1)
    rows = query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE).all()

    known_types = [t for t, in AuditLog.query.with_entities(AuditLog.entity_type).distinct()]
    entity_options = sorted(((t, ENTITY_LABELS.get(t, t.replace("_", " ").capitalize()))
                             for t in known_types), key=lambda x: x[1])

    return render_template(
        "admin/audit.html", rows=rows, total=total, page=page, page_size=PAGE_SIZE,
        pages=max(1, -(-total // PAGE_SIZE)), entity_options=entity_options,
        action_options=list(ACTION_LABELS.items()), source_options=list(SOURCE_LABELS.items()),
        entity_labels=ENTITY_LABELS, action_labels=ACTION_LABELS, source_labels=SOURCE_LABELS,
        selected={"entity_type": entity_type, "action": action, "source": source, "q": q},
    )
