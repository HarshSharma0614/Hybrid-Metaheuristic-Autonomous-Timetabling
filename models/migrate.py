"""
models/migrate.py - a tiny automatic "database upgrade".

`db.create_all()` creates missing TABLES but never adds new COLUMNS to a table
that already exists. When a new phase adds a column, this file adds it for you
(SQLite supports ALTER TABLE ... ADD COLUMN), so you do not lose your data.
"""
from sqlalchemy import inspect, text

# table -> [(column name, SQL type)]. Only NULL-able or defaulted columns can be added this way.
NEW_COLUMNS = {
    "generations": [
        ("stage", "VARCHAR(30)"),
        ("report", "TEXT"),
        ("lifecycle_state", "VARCHAR(20) NOT NULL DEFAULT 'draft'"),
        ("is_published", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("published_at", "DATETIME"),
        ("published_by_id", "INTEGER"),
        ("approved_at", "DATETIME"),
        ("approved_by_id", "INTEGER"),
        ("effective_from", "DATE"),
        ("is_stale", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("stale_reason", "VARCHAR(255)"),
        ("source_hash", "VARCHAR(64)"),
    ],
    "users": [
        ("reminder_enabled", "BOOLEAN DEFAULT FALSE"),
        ("reminder_minutes", "INTEGER DEFAULT 15"),
        ("reminder_channel", "VARCHAR(10) DEFAULT 'browser'"),
        ("reminder_last_key", "VARCHAR(40)"),
        ("reminder_last_sent_at", "DATETIME"),
        ("reset_token_hash", "VARCHAR(64)"),
        ("reset_token_expires_at", "DATETIME"),
        ("reset_requested_at", "DATETIME"),
        ("failed_login_attempts", "INTEGER DEFAULT 0"),
        ("locked_until", "DATETIME"),
        ("session_version", "INTEGER DEFAULT 0"),
        ("must_change_password", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("roll_number", "VARCHAR(40)"),
        ("account_active", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ],
    # University Management upgrade. (Unique indexes for the two unique columns are
    # created separately below, because SQLite cannot ADD a UNIQUE column.)
    "teachers": [
        ("user_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("employee_id", "VARCHAR(20)"),
        ("designation", "VARCHAR(60)"),
        ("phone", "VARCHAR(30)"),
        ("gender", "VARCHAR(1)"),
        ("bio", "VARCHAR(400)"),
        ("max_weekly_hours", "INTEGER NOT NULL DEFAULT 18"),
        ("photo_filename", "VARCHAR(80)"),
        ("use_default_avatar", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ],
    "classrooms": [
        ("building_id", "INTEGER REFERENCES buildings(id) ON DELETE SET NULL"),
        ("floor", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "attendance_records": [
        ("verification_status", "VARCHAR(20) NOT NULL DEFAULT 'unverified'"),
        ("source", "VARCHAR(30) NOT NULL DEFAULT 'student_self_checkin'"),
    ],
}

UNIQUE_INDEXES = [
    ("uq_teachers_user_id", "teachers", "user_id"),
    ("uq_teachers_employee_id", "teachers", "employee_id"),
]

INDEXES = [
    ("ix_users_roll_number", "users", "roll_number"),
]


def _allow_teacher_role(db):
    """Older databases have CHECK (role IN ('admin','student')) on the users table, which would
    reject teacher accounts. SQLite cannot alter a CHECK, so the table is rebuilt the way the
    SQLite documentation recommends (new table -> copy rows -> drop old -> rename). Only runs
    when the old constraint is actually present, and keeps every row and id."""
    row = db.session.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")).first()
    if not row or not row[0] or "'teacher'" in row[0] or "'student'" not in row[0]:
        return False
    old_sql = row[0]
    new_sql = old_sql.replace("'admin', 'student'", "'admin', 'teacher', 'student'", 1)
    new_sql = new_sql.replace("CREATE TABLE users", "CREATE TABLE users__new", 1).replace(
        'CREATE TABLE "users"', "CREATE TABLE users__new", 1)
    columns = [c["name"] for c in inspect(db.engine).get_columns("users")]
    cols = ", ".join(f'"{c}"' for c in columns)
    index_sql = [r[0] for r in db.session.execute(text(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='users' AND sql IS NOT NULL"))]
    raw = db.engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")
        cur.execute("BEGIN")
        cur.execute(new_sql)
        cur.execute(f"INSERT INTO users__new ({cols}) SELECT {cols} FROM users")
        cur.execute("DROP TABLE users")
        cur.execute("ALTER TABLE users__new RENAME TO users")
        for statement in index_sql:
            cur.execute(statement)
        cur.execute("COMMIT")
        cur.execute("PRAGMA foreign_keys=ON")
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()
    return True


def upgrade_schema(db):
    """Add any columns that the current models have but the database file lacks."""
    dialect = db.engine.dialect.name
    inspector = inspect(db.engine)
    changed = []
    if dialect == "sqlite" and inspector.has_table("users") and _allow_teacher_role(db):
        changed.append("users.role (teacher accounts allowed)")
        inspector = inspect(db.engine)
    for table, columns in NEW_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, sql_type in columns:
            if name not in existing:
                col_type = sql_type.replace("DATETIME", "TIMESTAMP") if dialect == "postgresql" else sql_type
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}"))
                changed.append(f"{table}.{name}")
    for name, table, column in UNIQUE_INDEXES:
        if inspector.has_table(table):
            db.session.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table} ({column})"))
    for name, table, column in INDEXES:
        if inspector.has_table(table):
            db.session.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"))
    if changed:
        db.session.commit()
    return changed
