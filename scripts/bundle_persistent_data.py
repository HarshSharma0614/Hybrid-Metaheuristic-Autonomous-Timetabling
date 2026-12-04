"""
scripts/bundle_persistent_data.py - Safely package the existing local SQLite
database (`database.db`) and all 4 locally trained ML models (`ml/artifacts/`)
into a single SHA-256-verified `.tar.gz` archive for Render Persistent Disk
(`/var/data`).

Guarantees:
- Uses `sqlite3.Connection.backup()` from a read-only connection so the local
  `database.db` is NEVER locked, modified, or overwritten.
- Packages all existing trained ML models, metadata, and evaluation charts
  verbatim without retraining or altering any file.
- Records SHA-256 checksums for every file inside `SHA256SUMS.json`.
"""
import argparse
import hashlib
import io
import json
import sqlite3
import tarfile
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_persistent_data(
    db_path: Path,
    artifacts_dir: Path,
    out_archive: Path,
    include_db: bool = True,
) -> dict:
    db_path = Path(db_path).resolve()
    artifacts_dir = Path(artifacts_dir).resolve()
    out_archive = Path(out_archive).resolve()

    if include_db and not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    if not artifacts_dir.exists():
        raise FileNotFoundError(f"ML artifacts directory not found: {artifacts_dir}")

    artifact_files = sorted(
        p for p in artifacts_dir.rglob("*")
        if p.is_file() and p.name != ".gitkeep" and not p.name.startswith("SHA256SUMS")
    )
    if not artifact_files:
        raise RuntimeError(f"No trained ML artifacts found in {artifacts_dir}")

    checksums = {}
    total_raw_bytes = 0

    with tempfile.TemporaryDirectory(prefix="tt_bundle_") as tmp_dir:
        tmp_db = Path(tmp_dir) / "database.db"
        if include_db:
            src_conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
            dst_conn = sqlite3.connect(str(tmp_db))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            checksums["database.db"] = {
                "sha256": sha256_file(tmp_db),
                "size_bytes": tmp_db.stat().st_size,
            }
            total_raw_bytes += tmp_db.stat().st_size

        for f in artifact_files:
            rel = "ml/artifacts/" + f.relative_to(artifacts_dir).as_posix()
            checksums[rel] = {"sha256": sha256_file(f), "size_bytes": f.stat().st_size}
            total_raw_bytes += f.stat().st_size

        manifest_bytes = json.dumps(
            {"file_count": len(checksums), "includes_database": include_db, "files": checksums},
            indent=2,
        ).encode("utf-8")

        with tarfile.open(out_archive, "w:gz") as tf:
            if include_db:
                tf.add(tmp_db, arcname="database.db")
            for f in artifact_files:
                rel = "ml/artifacts/" + f.relative_to(artifacts_dir).as_posix()
                tf.add(f, arcname=rel)
            info = tarfile.TarInfo(name="SHA256SUMS.json")
            info.size = len(manifest_bytes)
            tf.addfile(info, io.BytesIO(manifest_bytes))

    return {
        "archive": str(out_archive),
        "includes_database": include_db,
        "artifact_files": len(artifact_files),
        "total_files": len(checksums),
        "raw_bytes": total_raw_bytes,
        "archive_bytes": out_archive.stat().st_size,
        "archive_sha256": sha256_file(out_archive),
    }


def main():
    parser = argparse.ArgumentParser(description="Bundle SQLite database + trained ML artifacts for Render /var/data.")
    parser.add_argument("--db", default=str(PROJECT_ROOT / "database.db"))
    parser.add_argument("--artifacts", default=str(PROJECT_ROOT / "ml" / "artifacts"))
    parser.add_argument("--out", default=str(PROJECT_ROOT / "render_persistent_data_bundle.tar.gz"))
    parser.add_argument("--artifacts-only", action="store_true", help="Exclude database.db and bundle ML artifacts only.")
    args = parser.parse_args()

    res = bundle_persistent_data(
        Path(args.db),
        Path(args.artifacts),
        Path(args.out),
        include_db=not args.artifacts_only,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
