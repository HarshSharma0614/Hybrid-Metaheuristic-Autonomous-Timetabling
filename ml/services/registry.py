"""
ml/services/registry.py - Safe artifact loader with source provenance tracking,
content-fingerprint staleness protection, rollback preservation, and persistent
ML feature flags.

Guarantees:
- Loads validated, fresh artifacts from `ml/artifacts/<model_key>/` so all 4 trained
  models (`PUBLIC_OULAD`, `SYNTHETIC_DATA`, or `INSTITUTIONAL_REAL`) integrate cleanly
  with their intended workflows while preserving visible source provenance.
- Enforces content-fingerprint staleness verification (`RETRAINING_REQUIRED` blocks
  outdated artifacts while preserving the last valid `model.joblib` for rollback).
- Blocks any artifact referencing forbidden leakage or sensitive demographic features.
- Supports optional `require_institutional_real=True` to restrict inference strictly
  to `INSTITUTIONAL_REAL` models once real university datasets replace synthetic data.
"""
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from ml.config import (
    DEFAULT_FEATURE_FLAGS,
    PROVENANCE_INSTITUTIONAL_REAL,
    PROVENANCE_PUBLIC_EXTERNAL,
    PROVENANCE_SYNTHETIC_DEMO,
    resolve_artifacts_root,
)
from ml.features.pipelines import is_forbidden_feature, validate_inference_schema


def pseudonymise_teacher(teacher_id: int) -> str:
    """Stable pseudonymous reference for a teacher (never exposes name/email/phone)."""
    digest = hashlib.sha256(f"teacher_ref_v1:{teacher_id}".encode()).hexdigest()[:10]
    return f"TCH-{digest}"


def get_ml_flags() -> Dict[str, str]:
    """Read ML feature flags from SQLite (defaulting safely to all OFF)."""
    flags = dict(DEFAULT_FEATURE_FLAGS)
    try:
        from models import MLSetting

        for row in MLSetting.query.all():
            flags[row.key] = row.value
    except Exception:
        pass
    return flags


def set_ml_flag(key: str, value: str) -> None:
    from extensions import db
    from models import MLSetting
    from models.models import utc_now

    row = MLSetting.query.filter_by(key=key).first()
    if row is None:
        row = MLSetting(key=key, value=str(value), updated_at=utc_now())
        db.session.add(row)
    else:
        row.value = str(value)
        row.updated_at = utc_now()
    db.session.commit()


def flag_enabled(key: str, flags: Optional[Dict[str, str]] = None) -> bool:
    src = flags if flags is not None else get_ml_flags()
    return str(src.get(key, "0")).strip().lower() in ("1", "true", "yes", "on")


def get_approved_dataset_fingerprint(
    model_key: str,
    mode: str = "default",
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    oulad_dir: Optional[Path] = None,
    db_feedback_df=None,
) -> Optional[str]:
    """Compute the content fingerprint of the active dataset for `model_key`."""
    try:
        from ml.data.readiness import evaluate_model_readiness

        card = evaluate_model_readiness(
            model_key,
            mode=mode,
            oulad_dir=oulad_dir,
            manifests_dir=manifests_dir,
            uploads_root=uploads_root,
            institutional_dir=institutional_dir,
            synthetic_dir=synthetic_dir,
            db_feedback_df=db_feedback_df,
        )
        return card.get("data_fingerprint")
    except Exception:
        return None


def load_trained_artifact(
    model_key: str,
    available_input_columns: Optional[Sequence[str]] = None,
    artifacts_dir: Optional[Path] = None,
    current_data_fingerprint: Optional[str] = None,
    check_staleness: bool = True,
    mode: str = "default",
    allow_demo: bool = True,
    require_institutional_real: bool = False,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    oulad_dir: Optional[Path] = None,
    db_feedback_df=None,
    metadata_only: bool = False,
) -> Tuple[Optional[Any], Optional[Dict], Optional[str]]:
    """
    Safely load `(estimator, metadata, error_reason)` for `model_key`.
    - Rejects missing, corrupt, schema-mismatched, sensitive-feature, or stale
      (`RETRAINING_REQUIRED`) artifacts.
    - When `require_institutional_real=True`, blocks `SYNTHETIC_DATA` / `PUBLIC_OULAD`
      artifacts with `PROVENANCE_BLOCKED`.
    - Preserves the last valid artifact file on disk for rollback without serving it
      against incompatible data.
    """
    eff_mode = str(mode).strip().lower()
    adir = resolve_artifacts_root(mode=eff_mode, artifacts_dir=artifacts_dir) / model_key
    meta_path = adir / "metadata.json"
    if not meta_path.exists():
        return None, None, f"No trained artifact found for '{model_key}'."

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None, None, f"Metadata file for '{model_key}' is corrupt."

    if not isinstance(meta, dict) or meta.get("model_key") != model_key:
        return None, None, f"Metadata for '{model_key}' is incompatible or malformed."

    prov = str(meta.get("data_provenance") or PROVENANCE_INSTITUTIONAL_REAL)
    is_synthetic = bool(meta.get("synthetic_only")) or prov in (PROVENANCE_SYNTHETIC_DEMO, "synthetic_demo")
    is_public_ext = prov in (PROVENANCE_PUBLIC_EXTERNAL, "public_external")

    if require_institutional_real or (not allow_demo):
        if is_synthetic:
            return None, {**meta, "blocked_by_provenance": True}, (
                f"PROVENANCE_BLOCKED: Refusing SYNTHETIC_DATA artifact for '{model_key}' when institutional-real data is required."
            )
        if is_public_ext:
            return None, {**meta, "blocked_by_provenance": True}, (
                f"PROVENANCE_BLOCKED: Artifact for '{model_key}' ({prov}) requires local institutional validation."
            )

    expected_features = meta.get("feature_names") or []
    if not expected_features:
        return None, None, f"Artifact metadata for '{model_key}' has no feature_names schema."

    forbidden_found = [c for c in expected_features if is_forbidden_feature(c)]
    if forbidden_found:
        return None, {**meta, "status": "RETRAINING_REQUIRED", "is_stale": True}, (
            f"RETRAINING_REQUIRED: Artifact for '{model_key}' uses prohibited feature(s) "
            f"{', '.join(forbidden_found)}. Retrain locally with the updated pipeline."
        )

    trained_fp = meta.get("data_fingerprint")
    if check_staleness:
        if not trained_fp:
            return None, {**meta, "status": "RETRAINING_REQUIRED", "is_stale": True}, (
                f"RETRAINING_REQUIRED: Artifact for '{model_key}' has no recorded data_fingerprint. "
                "Retrain locally so dataset provenance is verified."
            )
        expected_fp = current_data_fingerprint
        if expected_fp is None:
            expected_fp = get_approved_dataset_fingerprint(
                model_key,
                mode=eff_mode,
                manifests_dir=manifests_dir,
                uploads_root=uploads_root,
                institutional_dir=institutional_dir,
                synthetic_dir=synthetic_dir,
                oulad_dir=oulad_dir,
                db_feedback_df=db_feedback_df,
            )
        if expected_fp and trained_fp != expected_fp:
            return None, {**meta, "status": "RETRAINING_REQUIRED", "is_stale": True}, (
                f"RETRAINING_REQUIRED: Current dataset fingerprint differs from the dataset used "
                f"to train '{model_key}' (saved artifact preserved for rollback, blocked from inference)."
            )

    if available_input_columns is not None:
        ok, missing = validate_inference_schema(expected_features, available_input_columns)
        if not ok:
            return None, meta, (
                f"Inference schema mismatch for '{model_key}': missing or invalid feature(s) {', '.join(missing)}."
            )

    model_file = adir / meta.get("artifact_file", "model.joblib")
    if not model_file.exists():
        return None, meta, f"Model binary missing at {model_file.name}."

    if metadata_only:
        return True, meta, None

    try:
        import joblib
    except ImportError:
        return None, meta, "Optional dependency 'joblib' is not installed; run pip install -r requirements.txt."

    try:
        estimator = joblib.load(model_file)
    except Exception:
        return None, meta, f"Model artifact '{model_file.name}' is corrupt or unreadable."

    if not hasattr(estimator, "predict"):
        return None, meta, f"Loaded object for '{model_key}' does not implement predict()."

    return estimator, meta, None
