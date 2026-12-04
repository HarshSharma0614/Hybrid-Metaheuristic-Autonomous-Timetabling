"""
scripts/bundle_ml_artifacts.py - Package existing locally trained ML artifacts
into a SHA-256-verified `.tar.gz` bundle for reliable transfer to Render's
Persistent Disk (`/var/data/ml_artifacts`).

Never retrains, modifies, or deletes any existing artifact.
"""
import argparse
import hashlib
import json
import tarfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = PROJECT_ROOT / "ml" / "artifacts"
DEFAULT_OUT = PROJECT_ROOT / "ml_artifacts_bundle.tar.gz"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_artifacts(src_dir: Path, out_archive: Path) -> dict:
    src_dir = Path(src_dir).resolve()
    out_archive = Path(out_archive).resolve()
    if not src_dir.exists():
        raise FileNotFoundError(f"Artifacts directory not found: {src_dir}")

    files = sorted(
        p for p in src_dir.rglob("*")
        if p.is_file() and p.name != ".gitkeep" and not p.name.startswith("SHA256SUMS")
    )
    if not files:
        raise RuntimeError(f"No trained artifact files found in {src_dir}")

    checksums = {}
    total_bytes = 0
    for f in files:
        rel = f.relative_to(src_dir).as_posix()
        checksums[rel] = {"sha256": sha256_file(f), "size_bytes": f.stat().st_size}
        total_bytes += f.stat().st_size

    manifest_bytes = json.dumps({"file_count": len(files), "files": checksums}, indent=2).encode("utf-8")

    with tarfile.open(out_archive, "w:gz") as tf:
        for f in files:
            rel = f.relative_to(src_dir).as_posix()
            tf.add(f, arcname=rel)
        import io
        info = tarfile.TarInfo(name="SHA256SUMS.json")
        info.size = len(manifest_bytes)
        tf.addfile(info, io.BytesIO(manifest_bytes))

    return {
        "archive": str(out_archive),
        "file_count": len(files),
        "raw_bytes": total_bytes,
        "archive_bytes": out_archive.stat().st_size,
        "archive_sha256": sha256_file(out_archive),
    }


def main():
    parser = argparse.ArgumentParser(description="Bundle existing trained ML artifacts for Render transfer.")
    parser.add_argument("--src", default=str(DEFAULT_SRC), help="Source ml/artifacts directory.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output .tar.gz path.")
    args = parser.parse_args()
    res = bundle_artifacts(Path(args.src), Path(args.out))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
