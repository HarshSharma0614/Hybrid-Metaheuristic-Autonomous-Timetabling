"""
models/migrate.py - a tiny automatic "database upgrade".

`db.create_all()` creates missing TABLES but never adds new COLUMNS to a table
that already exists. When a new phase adds a column, this file adds it for you
(SQLite supports ALTER TABLE ... ADD COLUMN), so you do not lose your data.
"""
from sqlalchemy import inspect, text

# table -> [(column name, SQL type)]. Only NULL-able columns can be added this way.
NEW_COLUMNS = {
    "generations": [("stage", "VARCHAR(30)"), ("report", "TEXT")],
    "users": [
        ("reminder_enabled", "BOOLEAN DEFAULT 0"),
        ("reminder_minutes", "INTEGER DEFAULT 15"),
        ("reminder_channel", "VARCHAR(10) DEFAULT 'browser'"),
        ("reminder_last_key", "VARCHAR(40)"),
        ("reminder_last_sent_at", "DATETIME"),
    ],
}


def upgrade_schema(db):
    """Add any columns that the current models have but the database file lacks."""
    inspector = inspect(db.engine)
    changed = []
    for table, columns in NEW_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, sql_type in columns:
            if name not in existing:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
                changed.append(f"{table}.{name}")
    if changed:
        db.session.commit()
    return changed
