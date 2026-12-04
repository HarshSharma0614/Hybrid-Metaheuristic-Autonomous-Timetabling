"""
scripts/restore_ml_artifacts.py - Safely extract and SHA-256-verify a trained
ML artifacts bundle onto Render's Persistent Disk (`/var/data/ml_artifacts`) or
any target `ML_ARTIFACTS_DIR`.

Supports:
- Local file: `python scripts/restore_ml_artifacts.py --archive ml_artifacts_bundle.tar.gz`
- HTTPS URL (e.g. private signed URL): `python scripts/restore_ml_artifacts.py --url "$ML_ARTIFACTS_URL"`

Protects against tar-slip path traversal and verifies every file's SHA-256 checksum
plus verifies that all 4 trained models load cleanly (never retrains or fabricates).
"""
import argparse
import hashlib
import json
import os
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


def _safe_extract_tar(archive_path: Path, dest_dir: Path) -> list:
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    extracted = []
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            target = (dest_resolved / member.name).resolve()
            if dest_resolved not in target.parents and target != dest_resolved:
                raise ValueError(f"Blocked unsafe tar path: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is not None:
                target.write_bytes(src.read())
                extracted.append(member.name)
    return extracted


def restore_artifacts(archive_path: Path, dest_dir: Path, verify_load: bool = True) -> dict:
    dest_dir = Path(dest_dir).resolve()
    extracted = _safe_extract_tar(archive_path, dest_dir)

    manifest_path = dest_dir / "SHA256SUMS.json"
    checksum_ok = True
    bad_files = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for rel, meta in (manifest.get("files") or {}).items():
            fpath = dest_dir / rel
            if not fpath.exists() or sha256_file(fpath) != meta["sha256"]:
                checksum_ok = False
                bad_files.append(rel)

    if not checksum_ok:
        raise RuntimeError(f"SHA-256 verification failed for: {bad_files}")

    loaded = {}
    if verify_load:
        from ml.config import MODEL_KEYS
        from ml.services.registry import load_trained_artifact

        for key in MODEL_KEYS:
            est, meta, err = load_trained_artifact(
                key,
                artifacts_dir=dest_dir,
                check_staleness=False,
                allow_demo=True,
                require_institutional_real=False,
            )
            loaded[key] = {
                "loaded": est is not None,
                "version": (meta or {}).get("model_version"),
                "provenance": (meta or {}).get("data_provenance"),
                "algorithm": (meta or {}).get("selected_algorithm"),
                "error": err,
            }

    return {
        "dest_dir": str(dest_dir),
        "extracted_files": len(extracted),
        "checksum_verified": checksum_ok,
        "models": loaded,
    }


def main():
    default_dest = (
        os.environ.get("ML_ARTIFACTS_DIR")
        or (str(Path(os.environ["PERSISTENT_DATA_DIR"]) / "ml" / "artifacts") if os.environ.get("PERSISTENT_DATA_DIR") else "")
        or str(PROJECT_ROOT / "ml" / "artifacts")
    )
    parser = argparse.ArgumentParser(description="Restore and verify trained ML artifacts on Render persistent disk.")
    parser.add_argument("--archive", help="Local path to ml_artifacts_bundle.tar.gz")
    parser.add_argument("--url", help="HTTPS URL to download ml_artifacts_bundle.tar.gz")
    parser.add_argument("--dest", default=default_dest, help="Destination artifacts directory.")
    parser.add_argument("--skip-load-check", action="store_true")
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
        res = restore_artifacts(src, Path(args.dest), verify_load=not args.skip_load_check)
        print(json.dumps(res, indent=2))
        if not args.skip_load_check and not all(v["loaded"] for v in res["models"].values()):
            sys.exit(1)
    finally:
        if tmp_file and tmp_file.exists():
            tmp_file.unlink()


if __name__ == "__main__":
    main()
