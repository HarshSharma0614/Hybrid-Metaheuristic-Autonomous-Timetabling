"""
scripts/migrate_sqlite_to_postgres.py - Safe, idempotent migration of local
SQLite data (`database.db`) into Render PostgreSQL (or another SQLAlchemy target).

Guarantees:
- NEVER modifies or overwrites the source SQLite database.
- Copies all 25 tables in strict foreign-key dependency order, preserving primary keys.
- Converts SQLite integer booleans/dates/times cleanly for PostgreSQL.
- Resets PostgreSQL SERIAL sequences via `setval()` after import.
- Verifies row counts across every table when `--verify` is passed.

Usage:
    python scripts/migrate_sqlite_to_postgres.py --source database.db --target "$DATABASE_URL" --verify
"""
import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import Date, DateTime, Time, Boolean, text

from config import Config, _normalize_database_url
from extensions import db

# Strict topological order respecting every foreign key across all 25 tables
TABLE_ORDER = [
    "departments",
    "buildings",
    "timeslots",
    "sections",
    "users",
    "teachers",
    "classrooms",
    "courses",
    "programs",
    "teacher_expertise",
    "generations",
    "timetable_entries",
    "constraint_settings",
    "leave_requests",
    "class_change_requests",
    "substitute_assignments",
    "swap_requests",
    "attendance_records",
    "notifications",
    "campus_paths",
    "audit_logs",
    "ml_dataset_batches",
    "ml_dataset_files",
    "teacher_slot_feedback",
    "ml_settings",
]


def _coerce_value(col, val):
    """Coerce raw SQLite cell values into strict Python types for PostgreSQL."""
    if val is None:
        return None
    ctype = col.type
    if isinstance(ctype, Boolean):
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return str(val).strip().lower() in ("1", "true", "t", "yes")
    if isinstance(ctype, DateTime) and isinstance(val, str):
        return dt.datetime.fromisoformat(val.replace("Z", "+00:00")).replace(tzinfo=None)
    if isinstance(ctype, Date) and not isinstance(ctype, DateTime) and isinstance(val, str):
        return dt.date.fromisoformat(val[:10])
    if isinstance(ctype, Time) and isinstance(val, str):
        return dt.time.fromisoformat(val)
    return val


def migrate(source_sqlite: Path, target_url: str, clear_target: bool = False, verify: bool = True) -> dict:
    source_sqlite = Path(source_sqlite).resolve()
    if not source_sqlite.exists():
        raise FileNotFoundError(f"Source SQLite database not found: {source_sqlite}")

    norm_target = _normalize_database_url(target_url)

    # Refuse to migrate a SQLite file onto itself
    if norm_target.startswith("sqlite:///"):
        tgt_path = Path(norm_target.replace("sqlite:///", "", 1)).resolve()
        if tgt_path == source_sqlite:
            raise ValueError("Refusing to migrate source database onto itself.")

    from app import create_app

    class _MigrationConfig(Config):
        SQLALCHEMY_DATABASE_URI = norm_target
        SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True} if norm_target.startswith("postgresql") else {}
        TESTING = True
        WTF_CSRF_ENABLED = False

    app = create_app(_MigrationConfig)

    # Open source SQLite in strict read-only mode so it can NEVER be altered
    src_uri = f"file:{source_sqlite.as_posix()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    src_conn.row_factory = sqlite3.Row

    summary = {"tables": {}, "total_rows": 0}
    try:
        src_tables = {
            r[0]
            for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        with app.app_context():
            dialect = db.engine.dialect.name
            meta = db.metadata

            if clear_target:
                for tname in reversed(TABLE_ORDER):
                    if tname in meta.tables:
                        db.session.execute(meta.tables[tname].delete())
                db.session.commit()

            for tname in TABLE_ORDER:
                if tname not in src_tables or tname not in meta.tables:
                    continue
                table = meta.tables[tname]
                existing_count = db.session.execute(
                    text(f'SELECT COUNT(*) FROM "{tname}"')
                ).scalar() or 0

                rows = src_conn.execute(f'SELECT * FROM "{tname}"').fetchall()
                if existing_count > 0 and not clear_target:
                    summary["tables"][tname] = {"source": len(rows), "copied": 0, "skipped_existing": existing_count}
                    continue

                if not rows:
                    summary["tables"][tname] = {"source": 0, "copied": 0}
                    continue

                table_cols = {c.name: c for c in table.columns}
                payload = []
                for row in rows:
                    item = {}
                    for cname in row.keys():
                        if cname in table_cols:
                            item[cname] = _coerce_value(table_cols[cname], row[cname])
                    payload.append(item)

                db.session.execute(table.insert(), payload)
                db.session.commit()

                # Reset PostgreSQL SERIAL sequence so subsequent inserts never collide
                if dialect == "postgresql" and "id" in table_cols:
                    db.session.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('\"{tname}\"', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM \"{tname}\"), 1), true)"
                        )
                    )
                    db.session.commit()

                summary["tables"][tname] = {"source": len(rows), "copied": len(payload)}
                summary["total_rows"] += len(payload)

            if verify:
                mismatches = []
                for tname in TABLE_ORDER:
                    if tname not in src_tables or tname not in meta.tables:
                        continue
                    src_n = src_conn.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0]
                    tgt_n = db.session.execute(text(f'SELECT COUNT(*) FROM "{tname}"')).scalar() or 0
                    if src_n != tgt_n:
                        mismatches.append((tname, src_n, tgt_n))
                summary["verified"] = len(mismatches) == 0
                summary["mismatches"] = mismatches

            db.session.remove()
            db.engine.dispose()
    finally:
        src_conn.close()

    return summary


def main():
    parser = argparse.ArgumentParser(description="Migrate SQLite database.db to Render PostgreSQL safely.")
    parser.add_argument("--source", default="database.db", help="Source SQLite database path (read-only).")
    parser.add_argument("--target", required=True, help="Target DATABASE_URL (PostgreSQL or test SQLite URI).")
    parser.add_argument("--clear-target", action="store_true", help="Clear existing target tables before copying.")
    parser.add_argument("--verify", action="store_true", help="Verify exact row counts across all 25 tables.")
    args = parser.parse_args()

    res = migrate(Path(args.source), args.target, clear_target=args.clear_target, verify=args.verify)
    print(f"Migrated {res['total_rows']} total rows across {len(res['tables'])} tables.")
    for tname, info in res["tables"].items():
        if info.get("source", 0) > 0:
            print(f"  {tname:25s} source={info['source']:4d}  copied={info['copied']:4d}")
    if args.verify:
        if res.get("verified"):
            print("VERIFICATION PASSED: All table row counts match 100%.")
        else:
            print("VERIFICATION MISMATCHES:", res.get("mismatches"))
            sys.exit(1)


if __name__ == "__main__":
    main()
