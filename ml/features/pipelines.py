"""
ml/features/pipelines.py - Shared train/inference feature preparation and
adaptive scikit-learn ColumnTransformer builders.

Guarantees:
- Training and inference ALWAYS build the exact same feature columns in the exact same order.
- Direct identifiers, target columns, and sensitive demographic attributes
  (`gender`, `region`, `highest_education`, `imd_band`, `age_band`, `disability`)
  are strictly blocked from entering ANY predictive model (original source files are untouched).
- Unavailable optional columns are cleanly dropped and recorded in `dropped_features`.
- Optional numeric features use median imputation + missing-value indicator.
- Optional categorical features use 'Unknown' imputation + OneHotEncoder(handle_unknown='ignore').
- Inference rejects artifacts whose expected feature schema does not match.
"""
import re
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from ml.data.oulad import LEAKAGE_FORBIDDEN_FEATURES, SENSITIVE_DEMOGRAPHIC_FEATURES

# Feature definitions per model: (numeric_candidates, categorical_candidates)
# Sensitive demographic attributes are intentionally omitted and blocked in FORBIDDEN_ALL.
MODEL_FEATURE_SPEC: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "student-risk": {
        "numeric": (
            "num_of_prev_attempts",
            "studied_credits",
            "date_registration",
            "module_presentation_length",
            "pre_course_clicks",
            "early_total_clicks",
            "early_active_days",
            "early_unique_sites",
            "early_mean_clicks_per_event",
            "early_max_day_seen",
            "early_assessments_submitted",
            "early_mean_assessment_score",
            "has_early_vle_activity",
        ),
        "categorical": (
            "code_module",
            "code_presentation",
        ),
    },
    "enrollment": {
        "numeric": (
            "semester",
            "eligible_students",
            "repeaters",
            "previous_offering_enrolled",
            "previous_year_enrolled",
        ),
        "categorical": (
            "term",
            "department_code",
            "program_code",
            "course_code",
            "section_code",
            "course_type",
        ),
    },
    "teacher-preference": {
        "numeric": (
            "period_index",
            "start_minute",
            "daily_hours_before",
            "consecutive_classes_before",
        ),
        "categorical": (
            "teacher_ref",
            "term",
            "day_of_week",
            "course_type",
        ),
    },
    "attendance": {
        "numeric": (
            "period_index",
            "enrolled_count",
            "is_exam_week",
            "is_holiday_adjacent",
        ),
        "categorical": (
            "term",
            "department_code",
            "course_code",
            "section_code",
            "teacher_ref",
            "day_of_week",
            "room_type",
        ),
    },
}

FORBIDDEN_ALL = (
    set(LEAKAGE_FORBIDDEN_FEATURES)
    | set(SENSITIVE_DEMOGRAPHIC_FEATURES)
    | {
        "actual_enrolled",
        "preference_label",
        "preference_rating",
        "present_count",
        "attendance_rate",
        "verification_status",
        "feedback_id",
        "session_id",
        "data_provenance",
        "feedback_source",
        "created_at",
        "sex",
        "race",
        "ethnicity",
        "religion",
        "caste",
        "student_name",
        "teacher_name",
        "email",
        "phone",
    }
)


def _norm_feature_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def is_forbidden_feature(name: str) -> bool:
    """Return True if `name` is a target, leakage column, direct identifier, or sensitive demographic attribute."""
    return _norm_feature_name(name) in FORBIDDEN_ALL


def select_available_features(df: pd.DataFrame, model_key: str) -> Dict[str, List[str]]:
    """
    Adaptively select which candidate numeric and categorical features exist with
    at least one non-null value in `df`, recording any unavailable optional columns
    and any excluded sensitive/forbidden columns present in `df`.
    """
    spec = MODEL_FEATURE_SPEC[model_key]
    num_avail, cat_avail, dropped = [], [], []
    excluded_sensitive = [c for c in df.columns if _norm_feature_name(c) in SENSITIVE_DEMOGRAPHIC_FEATURES]

    for col in spec["numeric"]:
        if is_forbidden_feature(col):
            continue
        if col in df.columns and df[col].notna().any():
            num_avail.append(col)
        else:
            dropped.append(col)

    for col in spec["categorical"]:
        if is_forbidden_feature(col):
            continue
        if col in df.columns and df[col].notna().any():
            cat_avail.append(col)
        else:
            dropped.append(col)

    return {
        "numeric": num_avail,
        "categorical": cat_avail,
        "feature_names": num_avail + cat_avail,
        "dropped_features": dropped,
        "excluded_sensitive_features": sorted(excluded_sensitive),
    }


def prepare_feature_frame(
    df: pd.DataFrame,
    numeric_cols: Sequence[str],
    categorical_cols: Sequence[str],
) -> pd.DataFrame:
    """
    Build a strictly-ordered feature DataFrame shared identically by training
    and inference. Raises ValueError if any forbidden target/leakage/sensitive column is requested.
    """
    ordered = list(numeric_cols) + list(categorical_cols)
    bad = sorted({c for c in ordered if is_forbidden_feature(c)})
    if bad:
        raise ValueError(f"Forbidden target/leakage/sensitive column(s) in feature schema: {bad}")

    out = pd.DataFrame(index=df.index)
    for col in numeric_cols:
        if col in df.columns:
            out[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            out[col] = float("nan")
    for col in categorical_cols:
        if col in df.columns:
            out[col] = df[col].astype(object).where(df[col].notna(), "Unknown").astype(str).str.strip()
            out.loc[out[col] == "", col] = "Unknown"
        else:
            out[col] = "Unknown"
    return out


def validate_inference_schema(expected_features: Sequence[str], input_columns: Sequence[str]) -> Tuple[bool, List[str]]:
    """Verify whether inference input contains the required feature columns and no forbidden sensitive columns."""
    bad = sorted({c for c in expected_features if is_forbidden_feature(c)})
    if bad:
        return (False, [f"FORBIDDEN:{c}" for c in bad])
    inp = set(input_columns)
    missing = [c for c in expected_features if c not in inp]
    return (len(missing) == 0, missing)


def build_sklearn_preprocessor(numeric_cols: Sequence[str], categorical_cols: Sequence[str], dense_output: bool = True):
    """
    Build a scikit-learn ColumnTransformer with median imputation + missing indicator
    for numeric features and 'Unknown' fill + safe OneHotEncoder for categorical features.
    Lazy-imports scikit-learn so Flask runs even before `pip install -r requirements.txt`.
    """
    bad = sorted({c for c in list(numeric_cols) + list(categorical_cols) if is_forbidden_feature(c)})
    if bad:
        raise ValueError(f"Refusing to build preprocessor with forbidden/sensitive column(s): {bad}")

    try:
        from sklearn.compose import ColumnTransformer
        from sklearn.impute import SimpleImputer
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import OneHotEncoder, StandardScaler
    except ImportError as exc:
        raise ImportError(
            "scikit-learn is required for training/inference. Install with: pip install -r requirements.txt"
        ) from exc

    transformers = []
    if numeric_cols:
        num_pipe = Pipeline([
            ("imputer", SimpleImputer(strategy="median", add_indicator=True)),
            ("scaler", StandardScaler()),
        ])
        transformers.append(("num", num_pipe, list(numeric_cols)))

    if categorical_cols:
        cat_pipe = Pipeline([
            ("imputer", SimpleImputer(strategy="constant", fill_value="Unknown")),
            ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=not dense_output)),
        ])
        transformers.append(("cat", cat_pipe, list(categorical_cols)))

    if not transformers:
        raise ValueError("No valid numeric or categorical features available to build preprocessor.")

    return ColumnTransformer(transformers=transformers, remainder="drop")
