"""
ml/data/cleaning.py - Model-specific fault-isolated cleaning, canonical mapping
application, and domain semantic validation.

Strict rules:
- Never impute a missing supervised target; exclude those rows and report exact count.
- Never modify immutable raw uploaded files.
- Enforce domain rules: present_count <= enrolled_count, actual_enrolled >= 0,
  plausible calendar dates, valid preference rating/label scales, and verified
  attendance filter.
"""
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ml.config import (
    PROVENANCE_INSTITUTIONAL_REAL,
    PROVENANCE_SYNTHETIC_DEMO,
    SYNTHETIC_PROVENANCE_TOKEN,
)
from ml.data.schemas import TASK_SCHEMAS, detect_pii_columns

WEEKDAY_MAP = {
    "0": "Monday", "mon": "Monday", "monday": "Monday",
    "1": "Tuesday", "tue": "Tuesday", "tues": "Tuesday", "tuesday": "Tuesday",
    "2": "Wednesday", "wed": "Wednesday", "wednesday": "Wednesday",
    "3": "Thursday", "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday", "thursday": "Thursday",
    "4": "Friday", "fri": "Friday", "friday": "Friday",
    "5": "Saturday", "sat": "Saturday", "saturday": "Saturday",
    "6": "Sunday", "sun": "Sunday", "sunday": "Sunday",
}

VERIFIED_TOKENS = {"verified", "true", "1", "yes", "faculty_verified", "admin_verified", "approved"}
SYNTHETIC_VERIFICATION_TOKENS = {"synthetic", "synthetic_demo"}


def apply_mapping(df: pd.DataFrame, mapping: Dict[str, Optional[str]], exclude_columns: Optional[List[str]] = None) -> Tuple[pd.DataFrame, List[str]]:
    """
    Project a raw DataFrame onto canonical field names using an admin-confirmed
    mapping `{canonical_name: source_column_name}`.
    Drops explicitly excluded / sensitive columns.
    """
    excluded = set(exclude_columns or [])
    out = pd.DataFrame(index=df.index)
    actions: List[str] = []

    for canonical, src_col in mapping.items():
        if not src_col or src_col in excluded:
            continue
        if src_col not in df.columns:
            actions.append(f"Mapped source column '{src_col}' for '{canonical}' was not found; skipped.")
            continue
        out[canonical] = df[src_col]

    return out, actions


def _parse_bool_flag(val) -> Optional[int]:
    if pd.isna(val):
        return None
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "y", "preferred", "accept", "accepted"):
        return 1
    if s in ("0", "false", "no", "n", "not_preferred", "not preferred", "reject", "rejected"):
        return 0
    return None


def _parse_time_to_minutes(val) -> Optional[float]:
    if pd.isna(val):
        return None
    s = str(val).strip()
    if not s:
        return None
    if ":" in s:
        parts = s.split(":")
        try:
            return float(int(parts[0]) * 60 + int(parts[1]))
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def clean_for_task(
    df: pd.DataFrame,
    task: str,
    mapping: Optional[Dict[str, Optional[str]]] = None,
    exclude_columns: Optional[List[str]] = None,
    allow_synthetic: bool = False,
) -> Tuple[pd.DataFrame, Dict]:
    """
    Clean and validate a DataFrame for a specific ML task.
    Returns (cleaned_df, report_dict) with exact dropped counts, warnings,
    errors, data quality stats, and provenance validation.

    Strict provenance rules:
    - When `allow_synthetic=False` (REAL/production mode):
        * Rows tagged `data_provenance=SYNTHETIC_DEMO_ONLY` are REJECTED (never mixed into real data).
        * Attendance requires genuine `verification_status` in VERIFIED_TOKENS (never accepts `synthetic`).
    - When `allow_synthetic=True` (explicit DEMO mode):
        * Preserves `data_provenance=SYNTHETIC_DEMO_ONLY` and attendance `verification_status=synthetic`
          without EVER relabelling synthetic attendance as `verified`.
    """
    actions: List[str] = []
    warnings: List[str] = []
    errors: List[str] = []

    if df is None or len(df) == 0:
        return pd.DataFrame(), {
            "task": task,
            "input_rows": 0,
            "valid_rows": 0,
            "dropped_rows": 0,
            "errors": ["Dataset contains zero rows."],
            "warnings": [],
            "actions": [],
            "missing_required": [f.name for f in TASK_SCHEMAS.get(task, ()) if f.required],
        }

    # Apply confirmed mapping if provided; otherwise assume already canonical
    if mapping:
        work, map_actions = apply_mapping(df, mapping, exclude_columns=exclude_columns)
        actions.extend(map_actions)
    else:
        work = df.copy()
        if exclude_columns:
            drop_cols = [c for c in exclude_columns if c in work.columns]
            if drop_cols:
                work = work.drop(columns=drop_cols)
                actions.append(f"Excluded {len(drop_cols)} sensitive/ignored column(s).")

    input_rows = int(len(work))

    # Warn if any direct PII slipped through
    pii = detect_pii_columns(list(work.columns))
    if pii:
        warnings.append(
            "Direct identifier column(s) detected and will be excluded from predictive features: "
            + ", ".join(p["column"] for p in pii)
        )

    # Provenance detection: mark SYNTHETIC_DATA clearly; reject in strict real-only mode when allow_synthetic=False
    detected_provenance = PROVENANCE_INSTITUTIONAL_REAL
    if "data_provenance" in work.columns:
        prov_vals = work["data_provenance"].dropna().astype(str).str.strip().str.upper()
        n_syn = int(prov_vals.isin({SYNTHETIC_PROVENANCE_TOKEN, "SYNTHETIC_DATA", "SYNTHETIC"}).sum())
        if n_syn > 0:
            if not allow_synthetic:
                work = work.loc[
                    ~work["data_provenance"].astype(str).str.strip().str.upper().isin(
                        {SYNTHETIC_PROVENANCE_TOKEN, "SYNTHETIC_DATA", "SYNTHETIC"}
                    )
                ].copy()
                errors.append(
                    f"Rejected {n_syn} synthetic row(s) (SYNTHETIC_DATA) in strict real-only validation mode."
                )
            else:
                detected_provenance = PROVENANCE_SYNTHETIC_DEMO

    # Exact duplicate rows
    dup_exact = int(work.duplicated().sum())
    if dup_exact > 0:
        work = work.drop_duplicates().copy()
        actions.append(f"Removed {dup_exact} exact duplicate row(s).")

    specs = {f.name: f for f in TASK_SCHEMAS.get(task, ())}
    missing_required = [name for name, sp in specs.items() if sp.required and name not in work.columns]

    # Special case: teacher-preference may supply preference_rating (1..5) instead of binary preference_label
    if task == "teacher-preference" and "preference_label" in missing_required and "preference_rating" in work.columns:
        missing_required.remove("preference_label")
        actions.append("Derived binary preference_label (rating >= 4 -> 1, <= 3 -> 0) from explicit preference_rating.")

    if missing_required:
        errors.append("Missing required canonical column(s): " + ", ".join(missing_required))

    extra_stats: Dict = {}

    if task == "enrollment":
        if "actual_enrolled" in work.columns:
            work["actual_enrolled"] = pd.to_numeric(work["actual_enrolled"], errors="coerce")
            missing_t = int(work["actual_enrolled"].isna().sum())
            if missing_t:
                work = work[work["actual_enrolled"].notna()].copy()
                actions.append(f"Excluded {missing_t} row(s) with missing/non-numeric actual_enrolled target (targets are never imputed).")
            neg_t = int((work["actual_enrolled"] < 0).sum())
            if neg_t:
                work = work[work["actual_enrolled"] >= 0].copy()
                actions.append(f"Excluded {neg_t} row(s) with impossible negative actual_enrolled.")

        for num_col in ("semester", "eligible_students", "repeaters", "previous_offering_enrolled", "previous_year_enrolled"):
            if num_col in work.columns:
                work[num_col] = pd.to_numeric(work[num_col], errors="coerce")
                bad_neg = int((work[num_col] < 0).sum())
                if bad_neg:
                    work.loc[work[num_col] < 0, num_col] = pd.NA
                    warnings.append(f"Set {bad_neg} negative value(s) in '{num_col}' to missing for safe imputation.")

        # Detect business-key duplicates
        key_cols = [c for c in ("academic_year", "term", "course_code", "section_code") if c in work.columns]
        if len(key_cols) >= 2:
            dup_keys = int(work.duplicated(subset=key_cols).sum())
            if dup_keys:
                warnings.append(f"{dup_keys} duplicate business-key row(s) detected on {key_cols}; kept first occurrence.")
                work = work.drop_duplicates(subset=key_cols, keep="first").copy()

        extra_stats["granularity"] = "section" if ("section_code" in work.columns and work["section_code"].notna().any()) else "course"
        if "term" in work.columns:
            if "academic_year" in work.columns:
                term_key = work["academic_year"].astype(str).str.strip() + "|" + work["term"].astype(str).str.strip()
                extra_stats["distinct_terms"] = int(term_key.nunique())
            else:
                extra_stats["distinct_terms"] = int(work["term"].dropna().astype(str).str.strip().nunique())
        else:
            extra_stats["distinct_terms"] = 0
        extra_stats["distinct_courses"] = int(work["course_code"].dropna().astype(str).str.strip().nunique()) if "course_code" in work.columns else 0

    elif task == "teacher-preference":
        if "preference_rating" in work.columns:
            work["preference_rating"] = pd.to_numeric(work["preference_rating"], errors="coerce")
            out_range = int(((work["preference_rating"] < 1) | (work["preference_rating"] > 5)).sum())
            if out_range:
                work = work[work["preference_rating"].isna() | ((work["preference_rating"] >= 1) & (work["preference_rating"] <= 5))].copy()
                warnings.append(f"Excluded {out_range} row(s) with preference_rating outside 1-5 scale.")
            if "preference_label" not in work.columns:
                work["preference_label"] = work["preference_rating"].map(
                    lambda v: None if pd.isna(v) else (1 if float(v) >= 4.0 else 0)
                )

        if "preference_label" in work.columns:
            work["preference_label"] = work["preference_label"].map(_parse_bool_flag)
            missing_t = int(work["preference_label"].isna().sum())
            if missing_t:
                work = work[work["preference_label"].notna()].copy()
                actions.append(f"Excluded {missing_t} row(s) with missing/unrecognised preference_label (never imputed).")
            work["preference_label"] = work["preference_label"].astype(int)

        if "day_of_week" in work.columns:
            work["day_of_week"] = work["day_of_week"].astype(str).str.strip().str.lower().map(lambda d: WEEKDAY_MAP.get(d, d.capitalize()))
        if "period_index" in work.columns:
            work["period_index"] = pd.to_numeric(work["period_index"], errors="coerce")
        if "start_minute" in work.columns:
            work["start_minute"] = work["start_minute"].map(_parse_time_to_minutes)
        for num_col in ("daily_hours_before", "consecutive_classes_before"):
            if num_col in work.columns:
                work[num_col] = pd.to_numeric(work[num_col], errors="coerce")

        extra_stats["distinct_teachers"] = int(work["teacher_ref"].dropna().nunique()) if "teacher_ref" in work.columns else 0
        extra_stats["distinct_days"] = int(work["day_of_week"].dropna().nunique()) if "day_of_week" in work.columns else 0
        extra_stats["distinct_periods"] = int(work["period_index"].dropna().nunique()) if "period_index" in work.columns else 0
        if "preference_label" in work.columns and len(work):
            extra_stats["class_counts"] = {str(k): int(v) for k, v in work["preference_label"].value_counts().items()}

    elif task == "attendance":
        if "session_date" in work.columns:
            parsed_dates = pd.to_datetime(work["session_date"], errors="coerce", format="mixed")
            bad_dates = int(parsed_dates.isna().sum())
            if bad_dates:
                work = work[parsed_dates.notna()].copy()
                parsed_dates = parsed_dates[parsed_dates.notna()]
                actions.append(f"Excluded {bad_dates} row(s) with unparseable session_date (dates are never invented).")
            # Plausibility check: 2000-01-01 to 2035-12-31
            implausible = int(((parsed_dates.dt.year < 2000) | (parsed_dates.dt.year > 2035)).sum())
            if implausible:
                mask = (parsed_dates.dt.year >= 2000) & (parsed_dates.dt.year <= 2035)
                work = work[mask].copy()
                parsed_dates = parsed_dates[mask]
                warnings.append(f"Excluded {implausible} row(s) with implausible session_date year.")
            work["session_date"] = parsed_dates.dt.strftime("%Y-%m-%d")
            if "day_of_week" not in work.columns:
                work["day_of_week"] = parsed_dates.dt.day_name()

        if "verification_status" in work.columns:
            status_norm = work["verification_status"].astype(str).str.strip().str.lower()
            if allow_synthetic:
                # Demo mode explicitly accepts verification_status == 'synthetic' WITHOUT relabelling it 'verified'!
                syn_ok = status_norm.isin(SYNTHETIC_VERIFICATION_TOKENS)
                ver_ok = status_norm.isin(VERIFIED_TOKENS)
                if syn_ok.any() and ver_ok.any():
                    errors.append(
                        "Cannot mix 'verified' and 'synthetic' attendance rows in the same dataset."
                    )
                    work = work.iloc[0:0].copy()
                else:
                    allowed_mask = syn_ok | ver_ok
                    rejected = int((~allowed_mask).sum())
                    if rejected:
                        work = work[allowed_mask].copy()
                        actions.append(f"Excluded {rejected} unverified attendance row(s).")
                    if syn_ok.any():
                        detected_provenance = PROVENANCE_SYNTHETIC_DEMO
                        extra_stats["verification_status_values"] = sorted(
                            work["verification_status"].dropna().astype(str).str.strip().unique().tolist()
                        )
                    extra_stats["unverified_excluded"] = rejected
            else:
                verified_mask = status_norm.isin(VERIFIED_TOKENS)
                unverified = int((~verified_mask).sum())
                if unverified:
                    work = work[verified_mask].copy()
                    actions.append(
                        f"Excluded {unverified} non-verified attendance row(s) "
                        "(only genuinely verified faculty/admin sessions may train in REAL mode; "
                        "synthetic attendance is permitted only in explicit DEMO mode)."
                    )
                extra_stats["unverified_excluded"] = unverified

        for num_col in ("enrolled_count", "present_count", "period_index", "is_exam_week", "is_holiday_adjacent"):
            if num_col in work.columns:
                work[num_col] = pd.to_numeric(work[num_col], errors="coerce")

        if "present_count" in work.columns:
            miss_p = int(work["present_count"].isna().sum())
            if miss_p:
                work = work[work["present_count"].notna()].copy()
                actions.append(f"Excluded {miss_p} row(s) missing present_count target (never imputed).")
        if "enrolled_count" in work.columns:
            bad_e = int((work["enrolled_count"].isna() | (work["enrolled_count"] <= 0)).sum())
            if bad_e:
                work = work[work["enrolled_count"].notna() & (work["enrolled_count"] > 0)].copy()
                actions.append(f"Excluded {bad_e} row(s) with missing or <=0 enrolled_count.")
        if "present_count" in work.columns and "enrolled_count" in work.columns:
            impossible = int(((work["present_count"] < 0) | (work["present_count"] > work["enrolled_count"])).sum())
            if impossible:
                work = work[(work["present_count"] >= 0) & (work["present_count"] <= work["enrolled_count"])].copy()
                warnings.append(f"Excluded {impossible} row(s) where present_count < 0 or present_count > enrolled_count.")
            if len(work):
                work["attendance_rate"] = (work["present_count"] / work["enrolled_count"]).round(4)

        extra_stats["distinct_days"] = int(work["day_of_week"].dropna().nunique()) if "day_of_week" in work.columns else 0
        if "session_date" in work.columns and len(work):
            extra_stats["date_range"] = f"{work['session_date'].min()} to {work['session_date'].max()}"
        if "academic_year" in work.columns and "term" in work.columns and len(work):
            extra_stats["distinct_terms"] = int(
                (work["academic_year"].astype(str).str.strip() + "|" + work["term"].astype(str).str.strip()).nunique()
            )

    if "academic_year" in work.columns and "term" in work.columns and len(work):
        periods = sorted(
            (work["academic_year"].astype(str).str.strip() + " " + work["term"].astype(str).str.strip()).unique().tolist()
        )
        extra_stats["term_coverage"] = (
            f"{periods[0]} to {periods[-1]} ({len(periods)} terms)" if len(periods) > 1 else periods[0]
        )
    missing_pct = (
        round(100.0 * float(work.isna().sum().sum()) / max(1, work.size), 2)
        if len(work) and len(work.columns)
        else 0.0
    )

    valid_rows = int(len(work))
    report = {
        "task": task,
        "input_rows": input_rows,
        "valid_rows": valid_rows,
        "dropped_rows": max(0, input_rows - valid_rows),
        "duplicate_rows": dup_exact,
        "missing_pct": missing_pct,
        "data_provenance": detected_provenance,
        "missing_required": missing_required,
        "retained_columns": list(work.columns),
        "errors": errors,
        "warnings": warnings,
        "actions": actions,
        **extra_stats,
    }
    return work.reset_index(drop=True), report
