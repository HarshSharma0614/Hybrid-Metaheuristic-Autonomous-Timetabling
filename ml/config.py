"""
ml/config.py - Centralised paths, provenance constants, separate real/demo
artifact roots, minimum-data sufficiency gates, and default feature switches
for the ML subsystem.

Uses paths relative to the project root (never hard-coded machine paths).
Maintains three strictly separated provenance groups:
  1. `public_external`    — OULAD in `datasets/raw/oulad/` (external public data; never labelled synthetic)
  2. `synthetic_demo`     — Supplied synthetic CSVs in `datasets/synthetic/` (demo/testing only)
  3. `institutional_real` — Genuine university uploads / verified DB records
"""
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from typing import Dict, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_dataset_root() -> Path:
    for candidate in ("datasets", "dataset"):
        p = PROJECT_ROOT / candidate
        if p.exists():
            return p
    return PROJECT_ROOT / "datasets"


def _persistent_data_root() -> Optional[Path]:
    raw = (os.environ.get("PERSISTENT_DATA_DIR") or os.environ.get("RENDER_DISK_PATH") or "").strip()
    return Path(raw) if raw else None


def _is_demo_mode() -> bool:
    return (os.environ.get("DEMO_MODE") or "0").strip().lower() in ("1", "true", "yes", "on")


def _ephemeral_data_root() -> Path:
    explicit = (os.environ.get("EPHEMERAL_DATA_DIR") or "").strip()
    if explicit:
        return Path(explicit)
    return Path(tempfile.gettempdir()) / "university_timetabler_demo"


def _env_or_persistent(env_key: str, subpath: str, local_default: Path) -> Path:
    explicit = (os.environ.get(env_key) or "").strip()
    if explicit:
        p = Path(explicit)
        return p if p.is_absolute() else (PROJECT_ROOT / p)
    proot = _persistent_data_root()
    if proot is not None:
        return proot / subpath
    if _is_demo_mode():
        return _ephemeral_data_root() / subpath
    return local_default


DATASET_ROOT = _resolve_dataset_root()
RAW_DIR = DATASET_ROOT / "raw"
OULAD_DIR = RAW_DIR / "oulad"
UCI_DIR = RAW_DIR / "uci_student_performance"
AISHE_DIR = RAW_DIR / "aishe"
INSTITUTIONAL_DIR = RAW_DIR / "institutional"
SYNTHETIC_DIR = DATASET_ROOT / "synthetic"
PROCESSED_DIR = _env_or_persistent("ML_PROCESSED_DIR", "processed", DATASET_ROOT / "processed")
TEMPLATES_DIR = DATASET_ROOT / "templates"
MANIFESTS_DIR = _env_or_persistent("ML_MANIFESTS_DIR", "uploads/manifests", DATASET_ROOT / "uploads_manifest")

INSTANCE_DIR = PROJECT_ROOT / "instance"
PRIVATE_UPLOADS_DIR = _env_or_persistent("ML_PRIVATE_UPLOADS_DIR", "uploads/ml_datasets", INSTANCE_DIR / "ml_uploads")

# Separate artifact roots so real/production and demo/synthetic models NEVER mix
DEPLOYMENT_ARTIFACTS_DIR = PROJECT_ROOT / "deployment" / "ml_artifacts"
ARTIFACTS_DIR = _env_or_persistent("ML_ARTIFACTS_DIR", "ml/artifacts", PROJECT_ROOT / "ml" / "artifacts")
ARTIFACTS_REAL_DIR = ARTIFACTS_DIR / "real"
ARTIFACTS_DEMO_DIR = ARTIFACTS_DIR / "demo"


def resolve_artifacts_root(mode: str = "default", artifacts_dir: Optional[Path] = None) -> Path:
    """
    Resolve the artifact directory dynamically:
      1. Explicit `artifacts_dir` argument
      2. `ML_ARTIFACTS_DIR` env var (relative paths resolved against PROJECT_ROOT)
      3. `<PERSISTENT_DATA_DIR>/ml/artifacts` if configured
      4. Local `ml/artifacts/` if trained metadata exists there
      5. Approved Git-packaged `deployment/ml_artifacts/` (for Render Free deploys)
    """
    if artifacts_dir is not None:
        p = Path(artifacts_dir)
        base = p if p.is_absolute() else (PROJECT_ROOT / p)
    else:
        explicit = (os.environ.get("ML_ARTIFACTS_DIR") or "").strip()
        if explicit:
            p = Path(explicit)
            base = p if p.is_absolute() else (PROJECT_ROOT / p)
        elif _persistent_data_root() is not None:
            base = _persistent_data_root() / "ml" / "artifacts"
        else:
            local_dir = PROJECT_ROOT / "ml" / "artifacts"
            has_local = any((local_dir / k / "metadata.json").exists() for k in ("student-risk", "enrollment", "teacher-preference", "attendance"))
            base = local_dir if has_local else (DEPLOYMENT_ARTIFACTS_DIR if DEPLOYMENT_ARTIFACTS_DIR.exists() else local_dir)
    if mode in ("real", "demo") and (base / mode).exists():
        return base / mode
    return base


RANDOM_SEED = 42
PREPROCESSING_VERSION = "2.1.0"

# Early-window cutoff (days since course start) for OULAD engagement/withdrawal risk.
# Inclusive [0, 14] guarantees early_active_days <= 15 and prevents future leakage.
OULAD_DEFAULT_CUTOFF_DAYS = 14

# Upload safety & resource limits
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024    # 15 MB per file
MAX_ZIP_EXTRACT_BYTES = 35 * 1024 * 1024  # 35 MB uncompressed cap (zip-bomb protection)
MAX_BATCH_FILES = 10
MAX_ROWS_PER_FILE = 250_000
MAX_COLS_PER_FILE = 150
SUPPORTED_EXTENSIONS = (".csv", ".tsv", ".xlsx", ".xls", ".json", ".parquet", ".zip")
TABULAR_EXTENSIONS = (".csv", ".tsv", ".xlsx", ".xls", ".json", ".parquet")

# Strict 3-way provenance / source constants
PROVENANCE_PUBLIC_EXTERNAL = "PUBLIC_OULAD"
PROVENANCE_SYNTHETIC_DEMO = "SYNTHETIC_DATA"
PROVENANCE_INSTITUTIONAL_REAL = "INSTITUTIONAL_REAL"
SYNTHETIC_PROVENANCE_TOKEN = "SYNTHETIC_DEMO_ONLY"

# Supplied synthetic demo files (discovered in-place under datasets/synthetic/, never moved)
SYNTHETIC_FILENAMES: Dict[str, str] = {
    "enrollment": "enrollment_history_synthetic.csv",
    "teacher-preference": "teacher_slot_feedback_synthetic.csv",
    "attendance": "attendance_sessions_synthetic.csv",
}

# Canonical model keys
MODEL_KEYS = ("student-risk", "enrollment", "teacher-preference", "attendance")

MODEL_META = {
    "student-risk": {
        "title": "Student Engagement & Withdrawal Risk (OULAD)",
        "module": "Module B",
        "task_type": "classification",
        "target": "is_withdrawn",
        "description": (
            "Estimates early-course withdrawal risk from online VLE activity (days 0-14). "
            "Academic-support analytics only; never physical attendance or punitive."
        ),
        "template": None,
        "uses_oulad": True,
        "production_requirements": (
            "Local institutional LMS/VLE logs and validated local outcome labels before production deployment "
            "(OULAD is external Open University public data)."
        ),
    },
    "enrollment": {
        "title": "Course / Section Enrolment Demand Forecast",
        "module": "Module A",
        "task_type": "regression",
        "target": "actual_enrolled",
        "description": (
            "Forecasts expected student registrations for future course/section offerings "
            "to inform room-capacity planning (always floored by confirmed enrolment)."
        ),
        "template": "enrollment_history_template.csv",
        "uses_oulad": False,
        "production_requirements": (
            "Minimum 30 rows (100+ recommended) of real multi-semester university enrolment history "
            "across 2+ academic terms and 3+ courses."
        ),
    },
    "teacher-preference": {
        "title": "Teacher Slot Preference Prediction",
        "module": "Module C",
        "task_type": "classification",
        "target": "preference_label",
        "description": (
            "Predicts faculty preference scores for day/period slots from explicit teacher feedback. "
            "Soft scheduling objective only; never overrides hard constraints."
        ),
        "template": "teacher_slot_feedback_template.csv",
        "uses_oulad": False,
        "production_requirements": (
            "Minimum 500 genuine faculty preference ratings across 10+ teachers, 3+ weekdays, and 3+ periods "
            "via Teacher Portal or verified faculty surveys."
        ),
    },
    "attendance": {
        "title": "Verified Class-Session Attendance Forecast",
        "module": "Module D",
        "task_type": "regression",
        "target": "present_count",
        "description": (
            "Estimates session attendance for room-utilisation analytics only. "
            "Never reduces required room capacity below confirmed enrolled headcount."
        ),
        "template": "attendance_sessions_template.csv",
        "uses_oulad": False,
        "production_requirements": (
            "Minimum 100 verified faculty/admin class-session attendance logs (300+ recommended) "
            "across 3+ weekdays with verification_status='verified'."
        ),
    },
}

# All status constants (clearly distinguishing REAL vs DEMO vs PUBLIC EXTERNAL)
STATES = (
    "NO_DATA",
    "UPLOADED",
    "NEEDS_COLUMN_MAPPING",
    "INVALID_FILE",
    "MISSING_REQUIRED_FIELDS",
    "READY_WITH_WARNINGS",
    "READY_TO_TRAIN",
    "DEMO_READY_TO_TRAIN",
    "PUBLIC_DATASET_DEMO_READY",
    "TRAINED",
    "TRAINED_REAL",
    "TRAINED_DEMO",
    "TRAINED_PUBLIC_EXTERNAL",
    "STALE_DATA",
    "RETRAINING_REQUIRED",
    "INSUFFICIENT_DATA",
    "EXPERIMENTAL_LOW_CONFIDENCE",
    "FAILED_WITH_EXPLANATION",
)


@dataclass(frozen=True)
class SufficiencyGates:
    """Configurable per-model minimum data sufficiency gates."""
    # OULAD student risk
    oulad_min_rows: int = 200
    oulad_min_presentations: int = 2
    oulad_min_positive: int = 30
    # Enrolment forecasting
    enrollment_min_rows: int = 30
    enrollment_min_terms: int = 2
    enrollment_min_courses: int = 3
    enrollment_reliable_rows: int = 100
    enrollment_reliable_terms: int = 3
    # Teacher preference
    teacher_min_rows: int = 500
    teacher_min_teachers: int = 10
    teacher_min_days: int = 3
    teacher_min_periods: int = 3
    # Verified / demo attendance
    attendance_min_rows: int = 100
    attendance_min_days: int = 3
    attendance_reliable_rows: int = 300


GATES = SufficiencyGates()

# Default feature flags — ALL OFF until owner trains and validates locally.
# Demo mode is stored strictly separately from production ML flags.
DEFAULT_FEATURE_FLAGS: Dict[str, str] = {
    "ml_enrollment_enabled": "0",
    "ml_enrollment_buffer_pct": "10",       # conservative +10% safety buffer
    "ml_teacher_pref_enabled": "0",
    "ml_teacher_pref_weight": "2",          # soft weight when enabled
    "ml_attendance_enabled": "0",
    "ml_student_risk_enabled": "0",
    "ml_demo_mode_enabled": "0",            # explicit DEMO preview flag (never affects official generation)
    "ml_oulad_cutoff_days": str(OULAD_DEFAULT_CUTOFF_DAYS),
}

# Local CPU/time bounds for controlled AutoML hyperparameter search
TUNING_BUDGET = {
    "max_cv_splits": 5,
    "max_candidates": 4,
    "small_dataset_threshold": 400,
    "n_jobs": 1,
}
