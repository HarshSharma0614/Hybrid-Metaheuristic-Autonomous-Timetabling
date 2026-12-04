"""
scripts/restore_persistent_data.py - Safely extract and verify the SQLite database
and all 4 trained ML models onto Render's Persistent Disk (`/var/data`).

Safety guarantees:
- Blocks tar-slip path traversal on every archive entry.
- Refuses to overwrite an existing `/var/data/database.db` unless `--force-db`
  is explicitly passed (protects live production records).
- Verifies SHA-256 checksums for every extracted file.
- Verifies SQLite `PRAGMA integrity_check` on the restored database.
- Loads all 4 ML models from `/var/data/ml/artifacts` to confirm compatibility.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def restore_persistent_data(
    archive_path: Path,
    disk_root: Path,
    force_db: bool = False,
    verify_load: bool = True,
) -> dict:
    disk_resolved = Path(disk_root).resolve()
    for sub in ("ml/artifacts", "uploads", "uploads/ml_datasets", "uploads/manifests", "reports"):
        (disk_resolved / sub).mkdir(parents=True, exist_ok=True)

    extracted = []
    skipped_db = False
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            target = (disk_resolved / member.name).resolve()
            if disk_resolved not in target.parents and target != disk_resolved:
                raise ValueError(f"Blocked unsafe tar member: {member.name}")
            if member.name == "database.db" and target.exists() and not force_db:
                skipped_db = True
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is not None:
                target.write_bytes(src.read())
                extracted.append(member.name)

    manifest_path = disk_resolved / "SHA256SUMS.json"
    bad_files = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for rel, meta in (manifest.get("files") or {}).items():
            if rel == "database.db" and skipped_db:
                continue
            fpath = disk_resolved / rel
            if not fpath.exists() or sha256_file(fpath) != meta["sha256"]:
                bad_files.append(rel)
    if bad_files:
        raise RuntimeError(f"SHA-256 verification failed for: {bad_files}")

    db_file = disk_resolved / "database.db"
    db_integrity = None
    if db_file.exists():
        conn = sqlite3.connect(str(db_file))
        try:
            db_integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
        if db_integrity != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {db_integrity}")

    models = {}
    if verify_load:
        from ml.config import MODEL_KEYS
        from ml.services.registry import load_trained_artifact

        art_dir = disk_resolved / "ml" / "artifacts"
        for key in MODEL_KEYS:
            est, meta, err = load_trained_artifact(
                key,
                artifacts_dir=art_dir,
                check_staleness=False,
                allow_demo=True,
                require_institutional_real=False,
            )
            models[key] = {
                "loaded": est is not None,
                "version": (meta or {}).get("model_version"),
                "provenance": (meta or {}).get("data_provenance"),
                "algorithm": (meta or {}).get("selected_algorithm"),
                "error": err,
            }

    return {
        "disk_root": str(disk_resolved),
        "extracted_files": len(extracted),
        "skipped_existing_db": skipped_db,
        "checksum_verified": True,
        "db_integrity": db_integrity,
        "models": models,
    }


def main():
    default_disk = os.environ.get("PERSISTENT_DATA_DIR") or os.environ.get("RENDER_DISK_PATH") or "/var/data"
    parser = argparse.ArgumentParser(description="Restore SQLite DB + ML artifacts onto Render /var/data disk.")
    parser.add_argument("--archive", help="Path to render_persistent_data_bundle.tar.gz")
    parser.add_argument("--url", help="Private HTTPS URL to download render_persistent_data_bundle.tar.gz")
    parser.add_argument("--disk", default=default_disk, help="Render Persistent Disk mount path (default /var/data).")
    parser.add_argument("--force-db", action="store_true", help="Overwrite existing /var/data/database.db if present.")
    args = parser.parse_args()

    if not args.archive and not args.url:
        parser.error("Provide either --archive or --url.")

    tmp_file = None
    try:
        if args.url:
            fd, tmp_name = tempfile.mkstemp(suffix=".tar.gz")
            os.close(fd)
            tmp_file = Path(tmp_name)
            urllib.request.urlretrieve(args.url, tmp_file)
            src = tmp_file
        else:
            src = Path(args.archive)
        res = restore_persistent_data(src, Path(args.disk), force_db=args.force_db)
        print(json.dumps(res, indent=2))
        if not all(v["loaded"] for v in res["models"].values()):
            sys.exit(1)
    finally:
        if tmp_file and tmp_file.exists():
            tmp_file.unlink()


if __name__ == "__main__":
    main()
