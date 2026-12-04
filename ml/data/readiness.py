"""
ml/data/readiness.py - Per-model data discovery, manifest persistence,
sufficiency gate evaluation, staleness detection, and actionable alert builder.

Shared by BOTH the Flask ML Data Center AND the standalone local CLI
(`python -m ml.cli readiness`, `validate-data`, `train --all-ready`).
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ml.config import (
    ARTIFACTS_DIR,
    GATES,
    INSTITUTIONAL_DIR,
    MANIFESTS_DIR,
    MODEL_KEYS,
    MODEL_META,
    OULAD_DEFAULT_CUTOFF_DAYS,
    OULAD_DIR,
    PREPROCESSING_VERSION,
    PRIVATE_UPLOADS_DIR,
    PROCESSED_DIR,
    PROVENANCE_INSTITUTIONAL_REAL,
    PROVENANCE_PUBLIC_EXTERNAL,
    PROVENANCE_SYNTHETIC_DEMO,
    SYNTHETIC_DIR,
    SYNTHETIC_FILENAMES,
    resolve_artifacts_root,
)
from ml.data.cleaning import clean_for_task
from ml.data.ingestion import load_dataframe
from ml.data.joins import safe_merge_frames
from ml.data.oulad import inspect_oulad_directory
from ml.features.pipelines import MODEL_FEATURE_SPEC

INSTITUTIONAL_FILENAMES = {
    "enrollment": "enrollment_history.csv",
    "teacher-preference": "teacher_slot_feedback.csv",
    "attendance": "attendance_sessions.csv",
}

# In-memory cache for large-file (> 20 MB) content hashes keyed by (resolved_path, size, mtime_ns)
_LARGE_FILE_HASH_CACHE: Dict[Tuple[str, int, int], str] = {}
_LARGE_FILE_THRESHOLD_BYTES = 20 * 1024 * 1024


def hash_file_content(path: Path) -> str:
    """
    Compute the true SHA-256 content hash of `path` by streaming bytes.
    For large files (> 20 MB, e.g. 453 MB studentVle.csv), safely caches by
    `(resolved_path, size, mtime_ns)` in memory and `datasets/processed/.hash_cache.json`
    and automatically invalidates whenever size or mtime changes.
    For smaller files (<= 20 MB), always reads actual bytes directly.
    """
    p = Path(path).resolve()
    st = p.stat()
    if st.st_size > _LARGE_FILE_THRESHOLD_BYTES:
        cache_key = (str(p), st.st_size, st.st_mtime_ns)
        if cache_key in _LARGE_FILE_HASH_CACHE:
            return _LARGE_FILE_HASH_CACHE[cache_key]
        disk_cache_path = PROCESSED_DIR / ".hash_cache.json"
        disk_key = f"{p}|{st.st_size}|{st.st_mtime_ns}"
        disk_cache = {}
        if disk_cache_path.exists():
            try:
                disk_cache = json.loads(disk_cache_path.read_text(encoding="utf-8"))
                if disk_key in disk_cache:
                    _LARGE_FILE_HASH_CACHE[cache_key] = disk_cache[disk_key]
                    return disk_cache[disk_key]
            except Exception:
                disk_cache = {}
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        digest = h.hexdigest()
        _LARGE_FILE_HASH_CACHE[cache_key] = digest
        try:
            PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
            disk_cache[disk_key] = digest
            disk_cache_path.write_text(json.dumps(disk_cache, indent=2), encoding="utf-8")
        except Exception:
            pass
        return digest

    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_model_fingerprint(
    model_key: str,
    file_hashes: Dict[str, str],
    provenance: str,
    mapping: Optional[Dict] = None,
    excluded_columns: Optional[List[str]] = None,
    join_config: Optional[Dict] = None,
    cutoff_days: Optional[int] = None,
    extra: Optional[Dict] = None,
) -> str:
    """
    Compute a deterministic, content-aware fingerprint combining:
    - actual content SHA-256 of every input dataset file
    - confirmed column mapping, excluded columns, merge/join config
    - target definition, OULAD cutoff_days, MODEL_FEATURE_SPEC, PREPROCESSING_VERSION, provenance
    Changing ANY input byte, mapping, exclusion, merge config, cutoff, or feature spec
    immediately changes the fingerprint and invalidates stale artifacts.
    """
    payload = {
        "model_key": model_key,
        "target": MODEL_META[model_key]["target"],
        "provenance": provenance,
        "preprocessing_version": PREPROCESSING_VERSION,
        "feature_spec": MODEL_FEATURE_SPEC[model_key],
        "cutoff_days": cutoff_days if model_key == "student-risk" else None,
        "file_hashes": dict(sorted(file_hashes.items())),
        "mapping": mapping or {},
        "excluded_columns": sorted(excluded_columns or []),
        "join_config": join_config or {},
        "extra": extra or {},
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _check_teacher_ref_alignment(teacher_refs: List[str]) -> Dict:
    """
    Compare dataset `teacher_ref` IDs against current database Teacher records
    using the exact project pseudonym scheme (`TCH-<sha256[:10]>`).
    Never silently maps an unknown teacher onto another teacher.
    """
    unique_refs = sorted({str(r).strip() for r in teacher_refs if pd.notna(r) and str(r).strip()})
    info = {
        "dataset_teacher_refs": len(unique_refs),
        "db_teachers": 0,
        "matched_refs": 0,
        "unmatched_db_teachers": 0,
        "warning": None,
    }
    try:
        from models import Teacher
        from ml.services.registry import pseudonymise_teacher

        db_teachers = Teacher.query.all()
        if not db_teachers:
            return info
        db_refs = {pseudonymise_teacher(t.id) for t in db_teachers}
        matched = db_refs & set(unique_refs)
        info["db_teachers"] = len(db_refs)
        info["matched_refs"] = len(matched)
        info["unmatched_db_teachers"] = len(db_refs - matched)
        if len(matched) == 0:
            info["warning"] = (
                f"Teacher ID alignment warning: 0 of {len(db_refs)} database teachers matched dataset teacher_ref IDs. "
                "Cold-start/global slot preference fallback will be used; never mapped to another teacher."
            )
        elif info["unmatched_db_teachers"] > 0:
            info["warning"] = (
                f"Teacher ID alignment note: {len(matched)}/{len(db_refs)} database teachers matched dataset teacher_ref IDs; "
                f"{info['unmatched_db_teachers']} teacher(s) will use cold-start/global fallback."
            )
    except Exception:
        pass
    return info


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_batch_manifest(batch_uid: str, manifest: Dict, manifests_dir: Optional[Path] = None) -> Path:
    """Save a non-sensitive JSON manifest for a dataset upload batch (no raw rows or PII)."""
    mdir = Path(manifests_dir) if manifests_dir else MANIFESTS_DIR
    mdir.mkdir(parents=True, exist_ok=True)
    path = mdir / f"{batch_uid}.json"
    path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return path


def load_all_manifests(manifests_dir: Optional[Path] = None) -> List[Dict]:
    """Load all active (non-deleted) batch manifests newest-first."""
    mdir = Path(manifests_dir) if manifests_dir else MANIFESTS_DIR
    if not mdir.exists():
        return []
    out = []
    for p in sorted(mdir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.name.startswith("readiness_report"):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not data.get("is_deleted"):
                out.append(data)
        except Exception:
            continue
    return out


def delete_batch_manifest(batch_uid: str, manifests_dir: Optional[Path] = None) -> None:
    mdir = Path(manifests_dir) if manifests_dir else MANIFESTS_DIR
    p = mdir / f"{batch_uid}.json"
    if p.exists():
        p.unlink()


def load_artifact_metadata(
    model_key: str,
    artifacts_dir: Optional[Path] = None,
    mode: str = "default",
) -> Optional[Dict]:
    adir = resolve_artifacts_root(mode=mode, artifacts_dir=artifacts_dir)
    meta_path = adir / model_key / "metadata.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {"corrupt": True, "error": "Corrupt metadata.json artifact."}


def _series_logical_type(series: pd.Series) -> str:
    """Classify a column's logical type for cross-file compatibility checks."""
    non_null = series.dropna()
    if non_null.empty:
        return "empty"
    if pd.api.types.is_bool_dtype(non_null):
        return "boolean"
    if pd.api.types.is_numeric_dtype(non_null):
        return "numeric"
    if pd.api.types.is_datetime64_any_dtype(non_null):
        return "datetime"
    num = pd.to_numeric(non_null, errors="coerce")
    if num.notna().mean() >= 0.95:
        return "numeric"
    return "string"


def _validate_identical_canonical_schemas(
    cleaned_items: List[Tuple[str, pd.DataFrame]],
) -> Tuple[bool, List[str]]:
    """
    Verify that files/datasets being merged vertically have IDENTICAL canonical
    column sets and compatible logical column types.
    """
    if len(cleaned_items) < 2:
        return True, []

    errors: List[str] = []
    ref_name, ref_df = cleaned_items[0]
    ref_cols = set(ref_df.columns)
    ref_types = {col: _series_logical_type(ref_df[col]) for col in ref_df.columns}

    for fname, df in cleaned_items[1:]:
        cols = set(df.columns)
        if cols != ref_cols:
            only_ref = sorted(ref_cols - cols)
            only_cur = sorted(cols - ref_cols)
            errors.append(
                f"Schema mismatch between '{ref_name}' and '{fname}': "
                f"missing in '{fname}'={only_ref or 'none'}, extra in '{fname}'={only_cur or 'none'}."
            )
            continue
        for col in sorted(ref_cols):
            t1 = ref_types[col]
            t2 = _series_logical_type(df[col])
            if t1 != "empty" and t2 != "empty" and t1 != t2:
                errors.append(
                    f"Incompatible column type for '{col}': '{ref_name}' is {t1}, '{fname}' is {t2}."
                )

    return (len(errors) == 0), errors


def evaluate_batch_files_separately(
    manifest: Dict,
    task: str,
    uploads_root: Optional[Path] = None,
) -> List[Dict]:
    """
    Process every valid uploaded file inside a batch independently and return
    a separate readiness/validation report per file (never mixing files).
    """
    root = Path(uploads_root) if uploads_root else PRIVATE_UPLOADS_DIR
    raw_dir = root / manifest["batch_uid"] / "raw"
    valid_files = [f for f in manifest.get("files", []) if f.get("status") == "INSPECTED" and f.get("stored_filename")]
    mapping_cfg = (manifest.get("mappings") or {}).get(task) or {}
    excluded_cols = (manifest.get("excluded_columns") or {}).get(task) or []
    col_map = mapping_cfg.get("columns") or None

    reports: List[Dict] = []
    for finfo in valid_files:
        fname = finfo["original_filename"]
        fpath = raw_dir / finfo["stored_filename"]
        if not fpath.exists():
            reports.append({
                "dataset_name": fname,
                "batch_uid": manifest["batch_uid"],
                "status": "INVALID_FILE",
                "input_rows": 0,
                "valid_rows": 0,
                "dropped_rows": 0,
                "canonical_columns": [],
                "column_dtypes": {},
                "missing_required": [],
                "errors": [f"Stored raw file for '{fname}' is missing from private storage."],
                "warnings": [],
            })
            continue

        try:
            df, _ = load_dataframe(fpath, finfo["file_format"], sheet_name=finfo.get("selected_sheet"))
            cleaned, rep = clean_for_task(df, task, mapping=col_map, exclude_columns=excluded_cols)
            dtypes = {c: _series_logical_type(cleaned[c]) for c in cleaned.columns} if len(cleaned) else {}
            if rep.get("missing_required"):
                fstatus = "MISSING_REQUIRED_FIELDS"
            elif rep.get("errors"):
                fstatus = "INVALID_FILE"
            elif not mapping_cfg.get("confirmed"):
                fstatus = "NEEDS_COLUMN_MAPPING"
            elif rep.get("valid_rows", 0) == 0:
                fstatus = "INSUFFICIENT_DATA"
            else:
                fstatus = "VALIDATED"
            reports.append({
                "dataset_name": fname,
                "batch_uid": manifest["batch_uid"],
                "status": fstatus,
                "input_rows": int(rep.get("input_rows", 0)),
                "valid_rows": int(rep.get("valid_rows", 0)),
                "dropped_rows": int(rep.get("dropped_rows", 0)),
                "canonical_columns": sorted(cleaned.columns.tolist()),
                "column_dtypes": dtypes,
                "missing_required": list(rep.get("missing_required") or []),
                "errors": list(rep.get("errors") or []),
                "warnings": list(rep.get("warnings") or []),
            })
        except Exception as exc:
            reports.append({
                "dataset_name": fname,
                "batch_uid": manifest["batch_uid"],
                "status": "INVALID_FILE",
                "input_rows": 0,
                "valid_rows": 0,
                "dropped_rows": 0,
                "canonical_columns": [],
                "column_dtypes": {},
                "missing_required": [],
                "errors": [f"Could not inspect '{fname}': {exc}"],
                "warnings": [],
            })
    return reports


def load_task_dataframe_from_batch(
    manifest: Dict,
    task: str,
    uploads_root: Optional[Path] = None,
    selected_file: Optional[str] = None,
) -> Tuple[Optional[pd.DataFrame], Dict]:
    """
    Reconstruct the working DataFrame for `task` from a batch manifest's saved
    private raw files, sheet selections, confirmed join config, and column mapping.

    P0 Fix 1 guarantees:
    - Separate mode processes every file independently and NEVER concatenates unrelated files.
    - Merge mode requires explicit user confirmation (`confirmed=True`) and validates
      identical canonical schemas & compatible column types before combining.
    - Always returns `per_file_reports` so every uploaded file has its own readiness report.
    """
    root = Path(uploads_root) if uploads_root else PRIVATE_UPLOADS_DIR
    raw_dir = root / manifest["batch_uid"] / "raw"
    valid_files = [f for f in manifest.get("files", []) if f.get("status") == "INSPECTED" and f.get("stored_filename")]
    if not valid_files:
        return None, {"errors": ["No valid inspected files in this upload batch."], "per_file_reports": []}

    join_cfg = (manifest.get("join_config") or {}).get(task) or manifest.get("join_config") or {}
    mapping_cfg = (manifest.get("mappings") or {}).get(task) or {}
    excluded_cols = (manifest.get("excluded_columns") or {}).get(task) or []

    frames_by_name: Dict[str, pd.DataFrame] = {}
    for finfo in valid_files:
        fpath = raw_dir / finfo["stored_filename"]
        if not fpath.exists():
            continue
        df, _ = load_dataframe(fpath, finfo["file_format"], sheet_name=finfo.get("selected_sheet"))
        frames_by_name[finfo["original_filename"]] = df

    if not frames_by_name:
        return None, {"errors": ["Uploaded raw files are no longer present in private storage."], "per_file_reports": []}

    per_file_reports = evaluate_batch_files_separately(manifest, task, uploads_root=root)

    if selected_file and selected_file in frames_by_name:
        raw_df = frames_by_name[selected_file]
        source_info = {"mode": "single_file", "file": selected_file}
    elif len(frames_by_name) == 1:
        fname, raw_df = next(iter(frames_by_name.items()))
        source_info = {"mode": "single_file", "file": fname}
    else:
        mode = str(join_cfg.get("mode") or "separate").strip().lower()
        if mode == "single" and join_cfg.get("primary_file") in frames_by_name:
            raw_df = frames_by_name[join_cfg["primary_file"]]
            source_info = {"mode": "single_file", "file": join_cfg["primary_file"]}
        elif mode in ("merge", "merge_append"):
            if not bool(join_cfg.get("confirmed", False)):
                return None, {
                    "task": task,
                    "input_rows": sum(len(d) for d in frames_by_name.values()),
                    "valid_rows": 0,
                    "dropped_rows": 0,
                    "missing_required": [],
                    "errors": [
                        "Multi-file merge requires explicit user confirmation before combining files."
                    ],
                    "warnings": [],
                    "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                    "source_info": {"mode": "merge_unconfirmed", "files": list(frames_by_name.keys())},
                    "per_file_reports": per_file_reports,
                    "requires_confirmation": True,
                }

            merge_type = str(join_cfg.get("merge_type") or ("append" if mode == "merge_append" else "key_join"))
            if merge_type == "append":
                chosen_names = [
                    n for n in (join_cfg.get("files") or list(frames_by_name.keys()))
                    if n in frames_by_name
                ]
                cleaned_parts: List[Tuple[str, pd.DataFrame]] = []
                col_map = mapping_cfg.get("columns") or None
                for fn in chosen_names:
                    c_df, c_rep = clean_for_task(
                        frames_by_name[fn], task, mapping=col_map, exclude_columns=excluded_cols
                    )
                    if c_rep.get("missing_required") or c_rep.get("errors"):
                        return None, {
                            "task": task,
                            "input_rows": sum(len(frames_by_name[x]) for x in chosen_names),
                            "valid_rows": 0,
                            "dropped_rows": 0,
                            "missing_required": list(c_rep.get("missing_required") or []),
                            "errors": [
                                f"Cannot merge '{fn}': " + "; ".join(c_rep.get("errors") or [f"missing {c_rep.get('missing_required')}"])
                            ],
                            "warnings": [],
                            "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                            "source_info": {"mode": "merge_rejected", "files": chosen_names},
                            "per_file_reports": per_file_reports,
                        }
                    cleaned_parts.append((fn, c_df))

                schema_ok, schema_errs = _validate_identical_canonical_schemas(cleaned_parts)
                if not schema_ok:
                    return None, {
                        "task": task,
                        "input_rows": sum(len(frames_by_name[x]) for x in chosen_names),
                        "valid_rows": 0,
                        "dropped_rows": 0,
                        "missing_required": [],
                        "errors": [
                            "Merge rejected: files do not have identical canonical schemas or compatible column types."
                        ] + schema_errs,
                        "warnings": [],
                        "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                        "source_info": {"mode": "merge_rejected", "files": chosen_names},
                        "per_file_reports": per_file_reports,
                    }

                combined_clean = pd.concat([df for _, df in cleaned_parts], ignore_index=True)
                cleaned, report = clean_for_task(combined_clean, task, mapping=None)
                report["mapping_confirmed"] = bool(mapping_cfg.get("confirmed"))
                report["source_info"] = {"mode": "merged_identical_schema", "files": chosen_names}
                report["per_file_reports"] = per_file_reports
                return cleaned, report

            lf = join_cfg.get("left_file")
            rf = join_cfg.get("right_file")
            if lf not in frames_by_name or rf not in frames_by_name or lf == rf:
                return None, {
                    "task": task,
                    "input_rows": sum(len(d) for d in frames_by_name.values()),
                    "valid_rows": 0,
                    "dropped_rows": 0,
                    "missing_required": [],
                    "errors": ["Confirmed merge references missing or identical left/right files."],
                    "warnings": [],
                    "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                    "source_info": {"mode": "merge_invalid"},
                    "per_file_reports": per_file_reports,
                }
            lk, rk = join_cfg.get("left_key"), join_cfg.get("right_key")
            if lk not in frames_by_name[lf].columns or rk not in frames_by_name[rf].columns:
                return None, {
                    "task": task,
                    "input_rows": len(frames_by_name[lf]) + len(frames_by_name[rf]),
                    "valid_rows": 0,
                    "dropped_rows": 0,
                    "missing_required": [],
                    "errors": [f"Join key column not found in '{lf}' or '{rf}'."],
                    "warnings": [],
                    "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                    "source_info": {"mode": "merge_invalid"},
                    "per_file_reports": per_file_reports,
                }
            try:
                merged, jstats = safe_merge_frames(
                    frames_by_name[lf],
                    frames_by_name[rf],
                    lk,
                    rk,
                    how=join_cfg.get("how", "left"),
                    allow_many_to_many=bool(join_cfg.get("allow_many_to_many", False)),
                )
            except ValueError as exc:
                return None, {
                    "task": task,
                    "input_rows": len(frames_by_name[lf]) + len(frames_by_name[rf]),
                    "valid_rows": 0,
                    "dropped_rows": 0,
                    "missing_required": [],
                    "errors": [f"Join blocked: {exc}"],
                    "warnings": [],
                    "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                    "source_info": {"mode": "merge_blocked"},
                    "per_file_reports": per_file_reports,
                }
            raw_df = merged
            source_info = {"mode": "merged", "join_stats": jstats}
        else:
            # SEPARATE MODE: NEVER concatenate multiple files!
            return None, {
                "task": task,
                "input_rows": sum(len(d) for d in frames_by_name.values()),
                "valid_rows": 0,
                "dropped_rows": 0,
                "missing_required": [],
                "errors": [
                    f"Batch contains {len(frames_by_name)} files in separate mode. "
                    "Separate files are processed independently and are NEVER auto-concatenated. "
                    "Select a single primary file or explicitly confirm a schema-compatible merge."
                ],
                "warnings": [
                    f"Independent readiness reports generated for {len(per_file_reports)} file(s)."
                ],
                "mapping_confirmed": bool(mapping_cfg.get("confirmed")),
                "source_info": {"mode": "separate", "files": list(frames_by_name.keys())},
                "per_file_reports": per_file_reports,
            }

    if mapping_cfg and mapping_cfg.get("confirmed"):
        cleaned, report = clean_for_task(raw_df, task, mapping=mapping_cfg.get("columns") or {}, exclude_columns=excluded_cols)
        report["mapping_confirmed"] = True
        report["source_info"] = source_info
        report["per_file_reports"] = per_file_reports
        return cleaned, report

    cleaned, report = clean_for_task(raw_df, task, mapping=mapping_cfg.get("columns") or None, exclude_columns=excluded_cols)
    report["mapping_confirmed"] = False
    report["source_info"] = source_info
    report["per_file_reports"] = per_file_reports
    return cleaned, report


def resolve_institutional_data(
    task: str,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    db_feedback_df: Optional[pd.DataFrame] = None,
    include_supplied_synthetic: bool = True,
) -> Tuple[Optional[pd.DataFrame], Dict]:
    """
    Locate and load the best validated dataset for `task`:
    1. Admin-uploaded batch(es) mapped to `task` (INSTITUTIONAL_REAL — highest priority).
    2. Database-collected TeacherSlotFeedback rows (INSTITUTIONAL_REAL).
    3. Local institutional CSV in `datasets/raw/institutional/` (INSTITUTIONAL_REAL).
    4. Supplied synthetic dataset in `datasets/synthetic/` (marked `SYNTHETIC_DATA`,
       automatically discovered when `include_supplied_synthetic=True` and no real dataset
       is uploaded yet, so all 4 models are genuinely READY_TO_TRAIN).
    """
    manifests = load_all_manifests(manifests_dir)
    matching = [
        m for m in manifests
        if task in (m.get("intended_tasks") or []) or task in (m.get("mappings") or {})
    ]

    if matching:
        # Combine all confirmed batches for the same task (e.g., admin uploads Semester 1 then Semester 2)
        confirmed = [m for m in matching if ((m.get("mappings") or {}).get(task) or {}).get("confirmed")]
        target_batches = confirmed if confirmed else [matching[0]]
        named_frames: List[Tuple[str, pd.DataFrame]] = []
        reports = []
        per_dataset_reports: List[Dict] = []
        fingerprints = []
        for batch in target_batches:
            df, rep = load_task_dataframe_from_batch(batch, task, uploads_root=uploads_root)
            per_dataset_reports.extend(rep.get("per_file_reports") or [])
            if df is not None:
                named_frames.append((batch.get("title") or batch["batch_uid"], df))
            reports.append(rep)
            fingerprints.append(batch.get("fingerprint", batch["batch_uid"]))

        if named_frames:
            if len(named_frames) > 1:
                schema_ok, schema_errs = _validate_identical_canonical_schemas(named_frames)
                if not schema_ok:
                    latest_name, combined = named_frames[0]
                    combined, final_rep = clean_for_task(combined, task, mapping=None)
                    final_rep["warnings"] = list(final_rep.get("warnings") or []) + [
                        f"Multiple uploaded batches had differing canonical schemas; using newest batch '{latest_name}' only without mixing."
                    ] + schema_errs
                    fingerprints = [fingerprints[0]]
                    target_batches = [target_batches[0]]
                else:
                    combined = pd.concat([d for _, d in named_frames], ignore_index=True)
                    combined, final_rep = clean_for_task(combined, task, mapping=None)
            else:
                combined, final_rep = clean_for_task(named_frames[0][1], task, mapping=None)
            final_rep["mapping_confirmed"] = bool(confirmed)
            final_rep["source_type"] = "website_upload"
            final_rep["data_provenance"] = PROVENANCE_INSTITUTIONAL_REAL
            final_rep["batch_uids"] = [b["batch_uid"] for b in target_batches]
            final_rep["dataset_files"] = [
                f["original_filename"]
                for b in target_batches
                for f in (b.get("files") or [])
                if f.get("status") == "INSPECTED"
            ]
            final_rep["per_dataset_reports"] = per_dataset_reports
            # True content-based fingerprint incorporating file bytes + mappings + exclusions + join config + feature spec
            u_root = Path(uploads_root) if uploads_root else PRIVATE_UPLOADS_DIR
            file_hashes: Dict[str, str] = {}
            all_mappings = {}
            all_excluded: List[str] = []
            all_joins = {}
            for b in target_batches:
                b_raw = u_root / b["batch_uid"] / "raw"
                for finfo in (b.get("files") or []):
                    if finfo.get("status") == "INSPECTED" and finfo.get("stored_filename"):
                        fp = b_raw / finfo["stored_filename"]
                        if fp.exists():
                            file_hashes[f"{b['batch_uid']}/{finfo['original_filename']}"] = hash_file_content(fp)
                        elif finfo.get("sha256"):
                            file_hashes[f"{b['batch_uid']}/{finfo['original_filename']}"] = finfo["sha256"]
                all_mappings[b["batch_uid"]] = (b.get("mappings") or {}).get(task) or {}
                all_excluded.extend((b.get("excluded_columns") or {}).get(task) or [])
                all_joins[b["batch_uid"]] = (b.get("join_config") or {}).get(task) or {}
            extra_fp = {}
            if db_feedback_df is not None and task == "teacher-preference" and len(db_feedback_df):
                combined = pd.concat([combined, db_feedback_df], ignore_index=True)
                combined, final_rep = clean_for_task(combined, task, mapping=None)
                final_rep["mapping_confirmed"] = bool(confirmed)
                final_rep["source_type"] = "website_upload+teacher_portal"
                final_rep["data_provenance"] = PROVENANCE_INSTITUTIONAL_REAL
                final_rep["per_dataset_reports"] = per_dataset_reports
                extra_fp["portal_feedback_hash"] = hashlib.sha256(
                    db_feedback_df.to_csv(index=False).encode("utf-8")
                ).hexdigest()
            final_rep["data_fingerprint"] = compute_model_fingerprint(
                task,
                file_hashes=file_hashes,
                provenance=PROVENANCE_INSTITUTIONAL_REAL,
                mapping=all_mappings,
                excluded_columns=all_excluded,
                join_config=all_joins,
                extra=extra_fp,
            )
            return combined, final_rep

        merged_errors = []
        merged_warnings = []
        for r in reports:
            merged_errors.extend(r.get("errors") or [])
            merged_warnings.extend(r.get("warnings") or [])
        return None, {
            "source_type": "website_upload",
            "data_provenance": PROVENANCE_INSTITUTIONAL_REAL,
            "valid_rows": 0,
            "dropped_rows": 0,
            "mapping_confirmed": bool(confirmed),
            "errors": merged_errors,
            "warnings": merged_warnings,
            "per_dataset_reports": per_dataset_reports,
            "data_fingerprint": hashlib.sha256("|".join(sorted(fingerprints)).encode()).hexdigest() if fingerprints else None,
        }

    # Fallback 2: Teacher portal collected feedback in SQLite
    if task == "teacher-preference" and db_feedback_df is not None and len(db_feedback_df) > 0:
        cleaned, rep = clean_for_task(db_feedback_df, task, mapping=None)
        rep["mapping_confirmed"] = True
        rep["source_type"] = "teacher_portal"
        rep["data_provenance"] = PROVENANCE_INSTITUTIONAL_REAL
        rep["dataset_files"] = ["SQLite: teacher_slot_feedback"]
        rep["data_fingerprint"] = compute_model_fingerprint(
            task,
            file_hashes={"teacher_slot_feedback_db": hashlib.sha256(cleaned.to_csv(index=False).encode("utf-8")).hexdigest()},
            provenance=PROVENANCE_INSTITUTIONAL_REAL,
        )
        return cleaned, rep

    # Fallback 3: Optional local real institutional CSV in datasets/raw/institutional/
    inst_dir = Path(institutional_dir) if institutional_dir else INSTITUTIONAL_DIR
    fname = INSTITUTIONAL_FILENAMES.get(task)
    if fname and (inst_dir / fname).exists():
        fpath = inst_dir / fname
        raw_df, _ = load_dataframe(fpath, "csv")
        cleaned, rep = clean_for_task(raw_df, task, mapping=None, allow_synthetic=False)
        rep["mapping_confirmed"] = True
        rep["source_type"] = "INSTITUTIONAL_REAL"
        rep["data_provenance"] = PROVENANCE_INSTITUTIONAL_REAL
        rep["file_path"] = str(fpath)
        rep["dataset_files"] = [fname]
        rep["data_fingerprint"] = compute_model_fingerprint(
            task,
            file_hashes={fname: hash_file_content(fpath)},
            provenance=PROVENANCE_INSTITUTIONAL_REAL,
        )
        return cleaned, rep

    # Fallback 4: Supplied synthetic datasets under datasets/synthetic/ (marked SYNTHETIC_DATA)
    if include_supplied_synthetic:
        sdir = Path(synthetic_dir) if synthetic_dir is not None else SYNTHETIC_DIR
        sfname = SYNTHETIC_FILENAMES.get(task)
        if sfname and (sdir / sfname).exists():
            return resolve_synthetic_demo_data(task, synthetic_dir=sdir)

    return None, {"source_type": "none", "data_provenance": "none", "valid_rows": 0, "errors": [], "warnings": []}


def resolve_synthetic_demo_data(
    task: str,
    synthetic_dir: Optional[Path] = None,
) -> Tuple[Optional[pd.DataFrame], Dict]:
    """
    Discover and validate a supplied synthetic dataset under `datasets/synthetic/`.
    - Marked explicitly as `source_type = 'SYNTHETIC_DATA'` and `data_provenance = 'SYNTHETIC_DATA'`.
    - Never moves or copies files into `datasets/raw/institutional/`.
    - Preserves attendance `verification_status='synthetic'` honestly (never relabels 'verified').
    """
    sdir = Path(synthetic_dir) if synthetic_dir else SYNTHETIC_DIR
    fname = SYNTHETIC_FILENAMES.get(task)
    if not fname:
        return None, {"source_type": "none", "data_provenance": "none", "valid_rows": 0, "errors": [], "warnings": []}
    fpath = sdir / fname
    if not fpath.exists():
        return None, {
            "source_type": "none",
            "data_provenance": "none",
            "valid_rows": 0,
            "errors": [f"Supplied synthetic dataset not found at {fpath}."],
            "warnings": [],
        }

    raw_df, _ = load_dataframe(fpath, "csv")
    cleaned, rep = clean_for_task(raw_df, task, mapping=None, allow_synthetic=True)
    rep["mapping_confirmed"] = True
    rep["source_type"] = PROVENANCE_SYNTHETIC_DEMO
    rep["data_provenance"] = PROVENANCE_SYNTHETIC_DEMO
    rep["synthetic_only"] = True
    rep["file_path"] = str(fpath)
    rep["dataset_files"] = [f"datasets/synthetic/{fname}"]
    rep["data_fingerprint"] = compute_model_fingerprint(
        task,
        file_hashes={fname: hash_file_content(fpath)},
        provenance=PROVENANCE_SYNTHETIC_DEMO,
        extra={"source": PROVENANCE_SYNTHETIC_DEMO},
    )
    if task == "teacher-preference" and "teacher_ref" in cleaned.columns:
        tmap = _check_teacher_ref_alignment(cleaned["teacher_ref"].tolist())
        rep["teacher_mapping_info"] = tmap
        if tmap.get("warning"):
            rep["warnings"] = list(rep.get("warnings") or []) + [tmap["warning"]]
    return cleaned, rep


def evaluate_model_readiness(
    model_key: str,
    oulad_dir: Optional[Path] = None,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    artifacts_dir: Optional[Path] = None,
    db_feedback_df: Optional[pd.DataFrame] = None,
    mode: str = "default",
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    include_supplied_synthetic: Optional[bool] = None,
) -> Dict:
    """
    Evaluate one ML model independently against actual dataset, schema,
    provenance, and sufficiency checks.

    - All 4 models report `READY_TO_TRAIN` ONLY after passing actual validation checks.
    - Supplied synthetic datasets under `datasets/synthetic/` are marked `SYNTHETIC_DATA`
      as their source and are fully eligible for training without blocking.
    - Existing OULAD data under `datasets/raw/oulad/` is marked `PUBLIC_OULAD` and reports
      `READY_TO_TRAIN` once validated.
    - Pass `include_supplied_synthetic=False` (or `mode="real_only"`) to check strictly
      against real institutional uploads only.
    """
    mode_norm = str(mode).strip().lower()
    if include_supplied_synthetic is None:
        include_supplied_synthetic = (mode_norm != "real_only")

    meta_def = MODEL_META[model_key]
    artifact = load_artifact_metadata(model_key, artifacts_dir=artifacts_dir, mode=mode_norm)
    artifact_valid = bool(artifact and not artifact.get("corrupt") and artifact.get("model_key") == model_key)

    card: Dict = {
        "model_key": model_key,
        "mode": mode_norm,
        "code_status": "CODE_READY",
        "title": meta_def["title"],
        "module": meta_def["module"],
        "task_type": meta_def["task_type"],
        "target": meta_def["target"],
        "description": meta_def["description"],
        "template": meta_def["template"],
        "production_requirements": meta_def.get("production_requirements", ""),
        "status": "NO_DATA",
        "training_status": "NOT_TRAINED",
        "reliability_status": "UNAVAILABLE",
        "data_provenance": "none",
        "synthetic_only": False,
        "external_domain_validation_required": False,
        "production_eligible": False,
        "eligible_to_train": False,
        "row_count": 0,
        "dropped_rows": 0,
        "duplicate_rows": 0,
        "missing_pct": 0.0,
        "source_type": "none",
        "dataset_files": [],
        "term_coverage": None,
        "date_range": None,
        "class_counts": None,
        "data_fingerprint": None,
        "missing_fields": [],
        "warnings": [],
        "alerts": [],
        "next_action": "",
        "artifact": artifact if artifact_valid else None,
        "metrics": artifact.get("metrics") if artifact_valid else None,
        "trained_at": artifact.get("created_at") if artifact_valid else None,
        "model_version": artifact.get("model_version") if artifact_valid else None,
        "selected_algorithm": artifact.get("selected_algorithm") if artifact_valid else None,
        "is_stale": False,
        "per_dataset_reports": [],
    }

    if artifact and artifact.get("corrupt"):
        card["warnings"].append("Saved model metadata file is corrupt; retrain locally to regenerate.")

    # ---------------- Module B: OULAD Student Risk (PUBLIC_OULAD) ----------------
    if model_key == "student-risk":
        info = inspect_oulad_directory(oulad_dir)
        card["source_type"] = PROVENANCE_PUBLIC_EXTERNAL
        card["data_provenance"] = PROVENANCE_PUBLIC_EXTERNAL
        card["synthetic_only"] = False
        card["external_domain_validation_required"] = True
        card["production_eligible"] = False
        card["row_count"] = info["student_info_rows"]
        card["oulad_files"] = info["files"]
        card["presentations"] = info["presentations"]
        card["modules"] = info["modules"]
        card["dataset_files"] = [f"datasets/raw/oulad/{k}" for k, v in sorted(info["files"].items()) if v["exists"]]
        if info["presentations"]:
            card["term_coverage"] = f"{info['presentations'][0]} to {info['presentations'][-1]} ({len(info['presentations'])} presentations)"
        if info["student_info_rows"]:
            card["class_counts"] = {
                "withdrawn": info["withdrawn_count"],
                "not_withdrawn": max(0, info["student_info_rows"] - info["withdrawn_count"]),
            }

        file_hashes = {}
        for k, v in sorted(info["files"].items()):
            if v["exists"]:
                file_hashes[k] = hash_file_content(Path(v["path"]))
        card["data_fingerprint"] = (
            compute_model_fingerprint(
                "student-risk",
                file_hashes=file_hashes,
                provenance=PROVENANCE_PUBLIC_EXTERNAL,
                cutoff_days=cutoff_days,
            )
            if file_hashes
            else None
        )

        if not info["dir_exists"] or len(info["missing_required"]) == 3:
            card["status"] = "NO_DATA"
            card["alerts"].append("OULAD dataset not found in datasets/raw/oulad/.")
            card["next_action"] = "Place the OULAD CSV files (studentInfo.csv, studentRegistration.csv, studentVle.csv) into datasets/raw/oulad/."
        elif info["missing_required"]:
            card["status"] = "MISSING_REQUIRED_FIELDS"
            card["missing_fields"] = info["missing_required"]
            card["alerts"].append(
                "OULAD risk model cannot train: missing required table(s): " + ", ".join(info["missing_required"]) + "."
            )
            card["next_action"] = "Add the missing required OULAD CSV file(s) to datasets/raw/oulad/."
        elif info["student_info_rows"] < GATES.oulad_min_rows or info["withdrawn_count"] < GATES.oulad_min_positive:
            card["status"] = "INSUFFICIENT_DATA"
            card["alerts"].append(
                f"OULAD risk model has only {info['student_info_rows']} rows ({info['withdrawn_count']} withdrawn); "
                f"minimum gate is {GATES.oulad_min_rows} rows and {GATES.oulad_min_positive} positive cases."
            )
            card["next_action"] = "Provide the full OULAD studentInfo.csv and studentVle.csv files."
        else:
            card["eligible_to_train"] = True
            card["status"] = "READY_TO_TRAIN"
            card["warnings"].append(
                "Source: PUBLIC_OULAD (Open University Learning Analytics Dataset, CC BY 4.0). "
                "External public research dataset — validate locally before institutional production decisions."
            )
            if info["missing_optional"]:
                card["warnings"].append(
                    "Optional OULAD table(s) unavailable ("
                    + ", ".join(info["missing_optional"])
                    + "); model will use registration and early VLE activity features only."
                )
            card["reliability_status"] = (
                "READY_FOR_EVALUATION"
                if len(info["presentations"]) >= GATES.oulad_min_presentations
                else "EXPERIMENTAL_LOW_CONFIDENCE"
            )
            card["next_action"] = f"Run locally: train_ml.bat  (or python -m ml.cli train --model student-risk --cutoff-days {cutoff_days})"

    # ---------------- Modules A, C, D: Institutional Real OR Supplied SYNTHETIC_DATA ----------------
    else:
        if mode_norm == "demo":
            df, rep = resolve_synthetic_demo_data(model_key, synthetic_dir=synthetic_dir)
        else:
            df, rep = resolve_institutional_data(
                model_key,
                manifests_dir=manifests_dir,
                uploads_root=uploads_root,
                institutional_dir=institutional_dir,
                synthetic_dir=synthetic_dir,
                db_feedback_df=db_feedback_df,
                include_supplied_synthetic=bool(include_supplied_synthetic),
            )

        card["source_type"] = rep.get("source_type", "none")
        card["data_provenance"] = rep.get("data_provenance", "none")
        card["synthetic_only"] = bool(rep.get("data_provenance") == PROVENANCE_SYNTHETIC_DEMO)
        card["production_eligible"] = bool(rep.get("data_provenance") == PROVENANCE_INSTITUTIONAL_REAL)
        card["row_count"] = rep.get("valid_rows", 0)
        card["dropped_rows"] = rep.get("dropped_rows", 0)
        card["duplicate_rows"] = rep.get("duplicate_rows", 0)
        card["missing_pct"] = rep.get("missing_pct", 0.0)
        card["dataset_files"] = list(rep.get("dataset_files") or [])
        card["term_coverage"] = rep.get("term_coverage")
        card["date_range"] = rep.get("date_range")
        card["class_counts"] = rep.get("class_counts")
        card["teacher_mapping_info"] = rep.get("teacher_mapping_info")
        card["data_fingerprint"] = rep.get("data_fingerprint")
        card["missing_fields"] = rep.get("missing_required", [])
        card["warnings"].extend(rep.get("warnings") or [])
        card["per_dataset_reports"] = list(rep.get("per_dataset_reports") or rep.get("per_file_reports") or [])
        card["validation_summary"] = rep

        if card["synthetic_only"]:
            card["warnings"].append(
                "Source: SYNTHETIC_DATA (supplied synthetic dataset under datasets/synthetic/). "
                "Eligible for full local training and workflow integration; replace with real institutional data for official production use."
            )

        if df is None:
            if rep.get("errors"):
                card["status"] = "NEEDS_COLUMN_MAPPING"
                card["alerts"].extend(rep["errors"])
                card["next_action"] = "Open the ML Data Center wizard to choose one primary file or explicitly confirm a schema-compatible merge."
            else:
                card["status"] = "NO_DATA"
                if model_key == "enrollment":
                    card["alerts"].append("Enrolment forecast not ready: no historical course/section enrolment dataset found.")
                    card["next_action"] = "Upload multi-semester enrolment history (CSV/XLSX) via ML Data Center."
                elif model_key == "teacher-preference":
                    card["alerts"].append("Teacher preference model not ready: no explicit teacher slot preference feedback found.")
                    card["next_action"] = "Collect explicit slot ratings via Teacher Portal or upload survey CSV/XLSX."
                elif model_key == "attendance":
                    card["alerts"].append("Attendance model not ready: no class-session attendance history found.")
                    card["next_action"] = "Upload verified session-wise attendance logs via ML Data Center."

        elif rep.get("errors"):
            card["status"] = "INVALID_FILE"
            card["alerts"].extend(rep["errors"])
            card["next_action"] = "Resolve the validation/schema errors above before training."

        elif not rep.get("mapping_confirmed", True):
            card["status"] = "NEEDS_COLUMN_MAPPING"
            card["alerts"].append("Uploaded file(s) need column mapping confirmation before validation and training.")
            card["next_action"] = "Open the ML Data Center mapping wizard and confirm target & join-key columns."

        elif rep.get("missing_required"):
            card["status"] = "MISSING_REQUIRED_FIELDS"
            card["alerts"].append(
                f"{meta_def['title']} cannot train: missing required column(s): {', '.join(rep['missing_required'])}."
            )
            card["next_action"] = f"Map the missing column(s) or download {meta_def['template']} and re-upload."

        elif model_key == "enrollment":
            terms = rep.get("distinct_terms", 0)
            courses = rep.get("distinct_courses", 0)
            granularity = rep.get("granularity", "course")
            card["granularity"] = granularity
            if rep["valid_rows"] < GATES.enrollment_min_rows or terms < GATES.enrollment_min_terms:
                card["status"] = "INSUFFICIENT_DATA"
                card["alerts"].append(
                    f"Enrolment forecast not ready: only {rep['valid_rows']} valid rows across {terms} terms "
                    f"(minimum gate: {GATES.enrollment_min_rows} rows across {GATES.enrollment_min_terms}+ terms)."
                )
                card["next_action"] = "Upload additional historical academic terms with actual_enrolled counts."
            else:
                card["eligible_to_train"] = True
                if rep["valid_rows"] < GATES.enrollment_reliable_rows or terms < GATES.enrollment_reliable_terms or courses < GATES.enrollment_min_courses:
                    card["status"] = "READY_WITH_WARNINGS"
                    card["reliability_status"] = "EXPERIMENTAL_LOW_CONFIDENCE"
                    card["warnings"].append(
                        f"Small enrolment history ({rep['valid_rows']} rows, {terms} terms, {courses} courses): "
                        "model will train with simpler regularised algorithms and be marked EXPERIMENTAL_LOW_CONFIDENCE."
                    )
                else:
                    card["status"] = "READY_TO_TRAIN"
                    card["reliability_status"] = "READY_FOR_EVALUATION"
                if granularity == "course":
                    card["warnings"].append(
                        "Source data is course-level (no section_code). Forecasts will be proportionally allocated "
                        "across sections at inference time rather than duplicated."
                    )
                card["next_action"] = "Run locally: train_ml.bat  (or python -m ml.cli train --model enrollment)"

        elif model_key == "teacher-preference":
            n_rows = rep["valid_rows"]
            n_teachers = rep.get("distinct_teachers", 0)
            n_days = rep.get("distinct_days", 0)
            n_periods = rep.get("distinct_periods", 0)
            class_counts = rep.get("class_counts") or {}
            if len(class_counts) < 2:
                card["status"] = "INSUFFICIENT_DATA"
                card["alerts"].append(
                    "Teacher preference model not ready: feedback labels contain fewer than 2 classes "
                    "(need both preferred and not-preferred examples)."
                )
                card["next_action"] = "Collect balanced preferred and not-preferred slot ratings from faculty."
            elif (
                n_rows < GATES.teacher_min_rows
                or n_teachers < GATES.teacher_min_teachers
                or n_days < GATES.teacher_min_days
                or n_periods < GATES.teacher_min_periods
            ):
                card["status"] = "INSUFFICIENT_DATA"
                card["alerts"].append(
                    f"Teacher preference model not ready: {n_rows}/{GATES.teacher_min_rows} examples, "
                    f"{n_teachers}/{GATES.teacher_min_teachers} distinct teachers, "
                    f"{n_days}/{GATES.teacher_min_days} weekdays, {n_periods}/{GATES.teacher_min_periods} periods. "
                    "Existing rule-based Teacher.preferred_slots fallback remains active."
                )
                card["next_action"] = "Collect additional explicit teacher slot ratings via the Teacher Portal or upload feedback CSV."
            else:
                card["eligible_to_train"] = True
                card["status"] = "READY_TO_TRAIN"
                card["reliability_status"] = "READY_FOR_EVALUATION"
                card["next_action"] = "Run locally: train_ml.bat  (or python -m ml.cli train --model teacher-preference)"

        elif model_key == "attendance":
            n_rows = rep["valid_rows"]
            n_days = rep.get("distinct_days", 0)
            unverified = rep.get("unverified_excluded", 0)
            if n_rows == 0 and unverified > 0:
                card["status"] = "INSUFFICIENT_DATA"
                card["alerts"].append(
                    f"Attendance model not ready: all {unverified} uploaded rows were unverified."
                )
                card["next_action"] = "Upload session-wise records marked verification_status=verified."
            elif n_rows < GATES.attendance_min_rows or n_days < GATES.attendance_min_days:
                card["status"] = "INSUFFICIENT_DATA"
                card["alerts"].append(
                    f"Attendance model not ready: only {n_rows} valid sessions across {n_days} weekdays "
                    f"(minimum gate: {GATES.attendance_min_rows} sessions across {GATES.attendance_min_days}+ weekdays)."
                )
                card["next_action"] = "Upload more session-wise present_count and enrolled_count records."
            else:
                card["eligible_to_train"] = True
                if n_rows < GATES.attendance_reliable_rows:
                    card["status"] = "READY_WITH_WARNINGS"
                    card["reliability_status"] = "EXPERIMENTAL_LOW_CONFIDENCE"
                    card["warnings"].append(
                        f"Moderate sample size ({n_rows} sessions); model will be marked EXPERIMENTAL_LOW_CONFIDENCE."
                    )
                else:
                    card["status"] = "READY_TO_TRAIN"
                    card["reliability_status"] = "READY_FOR_EVALUATION"
                if card["synthetic_only"]:
                    card["warnings"].append(
                        "Attendance verification_status is preserved honestly as 'synthetic' (never relabelled 'verified')."
                    )
                card["next_action"] = "Run locally: train_ml.bat  (or python -m ml.cli train --model attendance)"

    # ---------------- Reconcile with Saved Trained Artifact ----------------
    if artifact_valid:
        card["training_status"] = "TRAINED"
        card["reliability_status"] = artifact.get("reliability_status", "EVALUATED")
        trained_fp = artifact.get("data_fingerprint")
        if not trained_fp or (card["data_fingerprint"] and trained_fp != card["data_fingerprint"]):
            card["status"] = "RETRAINING_REQUIRED"
            card["training_status"] = "RETRAINING_REQUIRED"
            card["is_stale"] = True
            card["warnings"].append(
                "RETRAINING_REQUIRED: Dataset content, mapping, or preprocessing specification changed since last training run "
                "(artifact fingerprint mismatch). Stale model is blocked from inference; retrain locally."
            )
            card["next_action"] = f"Retrain locally: python -m ml.cli train --model {model_key}"
        else:
            card["status"] = "TRAINED"
    else:
        card["training_status"] = "NOT_TRAINED"

    return card


def full_readiness_report(mode: str = "default", **kwargs) -> Dict:
    """Build a complete readiness report across all 4 ML models."""
    mode_norm = str(mode).strip().lower()
    models = {key: evaluate_model_readiness(key, mode=mode_norm, **kwargs) for key in MODEL_KEYS}
    ready_keys = [k for k, v in models.items() if v["eligible_to_train"]]
    trained_keys = [
        k for k, v in models.items()
        if v["training_status"] in ("TRAINED", "TRAINED_REAL", "TRAINED_DEMO", "TRAINED_PUBLIC_EXTERNAL")
    ]
    return {
        "generated_at": _now_iso(),
        "mode": mode_norm,
        "models": models,
        "ready_to_train_models": ready_keys,
        "trained_models": trained_keys,
        "summary": {
            "mode": mode_norm,
            "total_models": len(MODEL_KEYS),
            "ready_count": len(ready_keys),
            "trained_count": len(trained_keys),
            "synthetic_source_count": sum(1 for v in models.values() if v.get("data_provenance") == PROVENANCE_SYNTHETIC_DEMO),
            "public_source_count": sum(1 for v in models.values() if v.get("data_provenance") == PROVENANCE_PUBLIC_EXTERNAL),
            "institutional_source_count": sum(1 for v in models.values() if v.get("data_provenance") == PROVENANCE_INSTITUTIONAL_REAL),
        },
    }
