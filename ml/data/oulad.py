"""
ml/data/oulad.py - Memory-safe OULAD (Open University Learning Analytics Dataset)
discovery, validation, and leakage-free early-window feature builder.

CRITICAL GUARANTEES:
1. `studentVle.csv` is ~450 MB; it is ALWAYS streamed in chunks and filtered by
   `0 <= date <= cutoff_day` BEFORE aggregation so laptop RAM stays low.
2. EXACT GLOBAL UNIQUENESS:
   - `early_active_days` counts globally unique `(code_module, code_presentation, id_student, date)`
     combinations across all chunks (NEVER sums per-chunk `nunique`!).
   - `early_unique_sites` counts globally unique `(code_module, code_presentation, id_student, id_site)`
     combinations across all chunks.
   - For an inclusive `cutoff_days = 14` window (`0 <= date <= 14`), `early_active_days`
     is mathematically guaranteed to never exceed `15` (`cutoff_days + 1`).
3. STRICT NO-LEAKAGE & FAIRNESS:
   - `final_result` is the target only (`is_withdrawn = 1` iff `final_result == 'Withdrawn'`).
   - `date_unregistration` is NEVER included as a feature (it directly encodes withdrawal).
   - Sensitive demographic attributes (`gender`, `region`, `highest_education`, `imd_band`,
     `age_band`, `disability`) are NEVER included in predictive model features (original
     source CSVs remain untouched).
   - No VLE clicks or assessment submissions/scores with `date > cutoff_day` are ever read
     into features.
4. OULAD is an online-learning VLE dataset — NEVER labelled as physical attendance.
"""
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ml.config import OULAD_DEFAULT_CUTOFF_DAYS, OULAD_DIR

REQUIRED_OULAD_FILES = ("studentInfo.csv", "studentRegistration.csv", "studentVle.csv")
OPTIONAL_OULAD_FILES = ("courses.csv", "assessments.csv", "studentAssessment.csv", "vle.csv")
ALL_OULAD_FILES = REQUIRED_OULAD_FILES + OPTIONAL_OULAD_FILES

SENSITIVE_DEMOGRAPHIC_FEATURES = frozenset({
    "gender",
    "region",
    "highest_education",
    "imd_band",
    "age_band",
    "disability",
})

LEAKAGE_FORBIDDEN_FEATURES = frozenset({
    "final_result",
    "is_withdrawn",
    "date_unregistration",
    "id_student",
}) | SENSITIVE_DEMOGRAPHIC_FEATURES

OULAD_FEATURE_COLUMNS = [
    "code_module",
    "code_presentation",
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
]


def inspect_oulad_directory(oulad_dir: Optional[Path] = None) -> Dict:
    """Inspect presence and basic metadata of the OULAD CSV files without loading studentVle into memory."""
    base = Path(oulad_dir) if oulad_dir else OULAD_DIR
    files_status = {}
    missing_required = []
    missing_optional = []

    for fname in ALL_OULAD_FILES:
        p = base / fname
        exists = p.exists() and p.is_file()
        size = p.stat().st_size if exists else 0
        files_status[fname] = {"exists": exists, "size_bytes": size, "path": str(p)}
        if not exists:
            if fname in REQUIRED_OULAD_FILES:
                missing_required.append(fname)
            else:
                missing_optional.append(fname)

    row_count_estimate = 0
    presentations: List[str] = []
    modules: List[str] = []
    withdrawn_count = 0
    if files_status["studentInfo.csv"]["exists"]:
        try:
            info = pd.read_csv(base / "studentInfo.csv", usecols=["code_module", "code_presentation", "final_result"])
            row_count_estimate = int(len(info))
            presentations = sorted(info["code_presentation"].dropna().astype(str).unique().tolist())
            modules = sorted(info["code_module"].dropna().astype(str).unique().tolist())
            withdrawn_count = int((info["final_result"] == "Withdrawn").sum())
        except Exception:
            pass

    return {
        "oulad_dir": str(base),
        "dir_exists": base.exists(),
        "files": files_status,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "student_info_rows": row_count_estimate,
        "withdrawn_count": withdrawn_count,
        "presentations": presentations,
        "modules": modules,
    }


def build_oulad_early_features(
    oulad_dir: Optional[Path] = None,
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    vle_chunksize: int = 250_000,
) -> Tuple[pd.DataFrame, Dict]:
    """
    Build the leakage-free, fairness-safe early-window feature table for Module B (Student Risk).
    - Strictly excludes all VLE clicks and assessment submissions after `cutoff_days`.
    - Computes globally unique `(student, day)` and `(student, site)` counts across all chunks.
    - Guarantees `early_active_days <= cutoff_days + 1` (e.g., <= 15 for inclusive 14-day cutoff).
    - Never includes `final_result`, `date_unregistration`, `id_student`, or sensitive
      demographic attributes in model features.
    """
    if cutoff_days < 0:
        raise ValueError("cutoff_days must be >= 0.")

    base = Path(oulad_dir) if oulad_dir else OULAD_DIR
    warnings: List[str] = []

    for req in REQUIRED_OULAD_FILES:
        if not (base / req).exists():
            raise FileNotFoundError(f"Required OULAD file missing: {base / req}")

    # 1. Student info (academic/programme context + target; sensitive demographics stay out of model features)
    info = pd.read_csv(
        base / "studentInfo.csv",
        dtype={"id_student": str, "code_module": str, "code_presentation": str},
    )
    if "final_result" not in info.columns:
        raise ValueError("studentInfo.csv is missing required target column 'final_result'.")
    info = info[info["final_result"].notna()].copy()
    info["is_withdrawn"] = (info["final_result"].astype(str).str.strip() == "Withdrawn").astype(int)

    # Keep only non-sensitive join keys & academic attributes in the feature DataFrame
    # (Original studentInfo.csv on disk is untouched.)
    keep_info_cols = [
        c for c in ("code_module", "code_presentation", "id_student", "num_of_prev_attempts", "studied_credits", "is_withdrawn")
        if c in info.columns
    ]
    df = info[keep_info_cols].copy()

    # 2. Registration timing ONLY (explicitly exclude date_unregistration to prevent target leakage!)
    reg = pd.read_csv(
        base / "studentRegistration.csv",
        usecols=["code_module", "code_presentation", "id_student", "date_registration"],
        dtype={"id_student": str, "code_module": str, "code_presentation": str},
    )
    reg["date_registration"] = pd.to_numeric(reg["date_registration"], errors="coerce")
    reg = reg.drop_duplicates(subset=["code_module", "code_presentation", "id_student"], keep="first")

    df = pd.merge(df, reg, on=["code_module", "code_presentation", "id_student"], how="left")

    # 3. Optional courses metadata
    courses_path = base / "courses.csv"
    if courses_path.exists():
        courses = pd.read_csv(courses_path, dtype={"code_module": str, "code_presentation": str})
        if "module_presentation_length" in courses.columns:
            courses["module_presentation_length"] = pd.to_numeric(courses["module_presentation_length"], errors="coerce")
            df = pd.merge(
                df,
                courses[["code_module", "code_presentation", "module_presentation_length"]].drop_duplicates(),
                on=["code_module", "code_presentation"],
                how="left",
            )
    else:
        warnings.append("Optional courses.csv unavailable; omitting module_presentation_length.")
        df["module_presentation_length"] = pd.NA

    # 4. Chunked early-window VLE aggregation with EXACT GLOBAL deduplication for days & sites
    key_cols = ["code_module", "code_presentation", "id_student"]
    click_parts: List[pd.DataFrame] = []
    pre_parts: List[pd.DataFrame] = []
    unique_day_parts: List[pd.DataFrame] = []
    unique_site_parts: List[pd.DataFrame] = []
    max_vle_date_used: Optional[float] = None

    for chunk in pd.read_csv(
        base / "studentVle.csv",
        usecols=["code_module", "code_presentation", "id_student", "id_site", "date", "sum_click"],
        dtype={"id_student": str, "code_module": str, "code_presentation": str, "id_site": str},
        chunksize=vle_chunksize,
    ):
        chunk["date"] = pd.to_numeric(chunk["date"], errors="coerce")
        chunk["sum_click"] = pd.to_numeric(chunk["sum_click"], errors="coerce").fillna(0)
        valid_early = chunk[chunk["date"].notna() & (chunk["date"] <= cutoff_days)]
        if valid_early.empty:
            continue

        cur_max = float(valid_early["date"].max())
        max_vle_date_used = cur_max if max_vle_date_used is None else max(max_vle_date_used, cur_max)

        # Pre-course clicks (date < 0): tracked separately so early_active_days strictly spans [0, cutoff_days]
        pre = valid_early[valid_early["date"] < 0]
        if not pre.empty:
            pre_parts.append(
                pre.groupby(key_cols, as_index=False).agg(pre_course_clicks=("sum_click", "sum"))
            )

        # In-window active days & clicks: inclusive [0, cutoff_days] -> at most cutoff_days + 1 unique days
        in_win = valid_early[valid_early["date"] >= 0].copy()
        if in_win.empty:
            continue
        in_win["date_int"] = in_win["date"].astype(int)

        click_parts.append(
            in_win.groupby(key_cols, as_index=False).agg(
                early_total_clicks=("sum_click", "sum"),
                early_events=("sum_click", "count"),
                early_max_day_seen=("date_int", "max"),
            )
        )
        # Deduplicate (student, day) and (student, site) per chunk, then deduplicate GLOBALLY after loop
        unique_day_parts.append(in_win[key_cols + ["date_int"]].drop_duplicates())
        unique_site_parts.append(in_win[key_cols + ["id_site"]].drop_duplicates())

    if pre_parts:
        pre_agg = pd.concat(pre_parts, ignore_index=True).groupby(key_cols, as_index=False).agg(
            pre_course_clicks=("pre_course_clicks", "sum")
        )
        df = pd.merge(df, pre_agg, on=key_cols, how="left")
    else:
        df["pre_course_clicks"] = 0.0

    if click_parts:
        clicks_agg = (
            pd.concat(click_parts, ignore_index=True)
            .groupby(key_cols, as_index=False)
            .agg(
                early_total_clicks=("early_total_clicks", "sum"),
                early_events=("early_events", "sum"),
                early_max_day_seen=("early_max_day_seen", "max"),
            )
        )
        clicks_agg["early_mean_clicks_per_event"] = (
            clicks_agg["early_total_clicks"] / clicks_agg["early_events"].clip(lower=1)
        ).round(3)

        # Exact global unique (student, day) count across ALL chunks
        global_days = (
            pd.concat(unique_day_parts, ignore_index=True)
            .drop_duplicates(subset=key_cols + ["date_int"])
            .groupby(key_cols, as_index=False)
            .size()
            .rename(columns={"size": "early_active_days"})
        )

        # Exact global unique (student, site) count across ALL chunks
        global_sites = (
            pd.concat(unique_site_parts, ignore_index=True)
            .drop_duplicates(subset=key_cols + ["id_site"])
            .groupby(key_cols, as_index=False)
            .size()
            .rename(columns={"size": "early_unique_sites"})
        )

        vle_agg = pd.merge(clicks_agg.drop(columns=["early_events"]), global_days, on=key_cols, how="left")
        vle_agg = pd.merge(vle_agg, global_sites, on=key_cols, how="left")
        df = pd.merge(df, vle_agg, on=key_cols, how="left")
    else:
        for c in ("early_total_clicks", "early_active_days", "early_unique_sites", "early_mean_clicks_per_event", "early_max_day_seen"):
            df[c] = 0.0
        warnings.append(f"No VLE events found in inclusive window [0, {cutoff_days}].")

    for c in ("pre_course_clicks", "early_total_clicks", "early_active_days", "early_unique_sites", "early_mean_clicks_per_event"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    df["has_early_vle_activity"] = ((df["early_total_clicks"] > 0) | (df["pre_course_clicks"] > 0)).astype(int)

    # Hard mathematical invariant: inclusive [0, cutoff_days] can have at most cutoff_days + 1 unique days
    max_active = int(df["early_active_days"].max()) if len(df) else 0
    if max_active > cutoff_days + 1:
        raise ValueError(
            f"OULAD aggregation invariant violated: early_active_days={max_active} exceeds cutoff_days+1 ({cutoff_days + 1})."
        )

    # 5. Optional early assessments (strictly date_submitted <= cutoff_days AND assessment date <= cutoff_days)
    assess_path = base / "assessments.csv"
    sa_path = base / "studentAssessment.csv"
    used_assessments = False
    if assess_path.exists() and sa_path.exists():
        assess = pd.read_csv(assess_path, dtype={"code_module": str, "code_presentation": str})
        sa = pd.read_csv(sa_path, dtype={"id_student": str})
        assess["date"] = pd.to_numeric(assess["date"], errors="coerce")
        sa["date_submitted"] = pd.to_numeric(sa["date_submitted"], errors="coerce")
        sa["score"] = pd.to_numeric(sa["score"], errors="coerce")

        # Strict cutoff filter to prevent future assessment leakage
        early_assess = assess[assess["date"].notna() & (assess["date"] <= cutoff_days)]
        merged_sa = pd.merge(
            sa,
            early_assess[["id_assessment", "code_module", "code_presentation"]],
            on="id_assessment",
            how="inner",
        )
        merged_sa = merged_sa[merged_sa["date_submitted"].notna() & (merged_sa["date_submitted"] <= cutoff_days)]
        if not merged_sa.empty:
            sa_agg = merged_sa.groupby(key_cols, as_index=False).agg(
                early_assessments_submitted=("id_assessment", "count"),
                early_mean_assessment_score=("score", "mean"),
            )
            df = pd.merge(df, sa_agg, on=key_cols, how="left")
            used_assessments = True
        else:
            df["early_assessments_submitted"] = 0
            df["early_mean_assessment_score"] = pd.NA
            warnings.append(f"No assessment submissions occurred on or before day {cutoff_days}; using registration + VLE features.")
    else:
        df["early_assessments_submitted"] = 0
        df["early_mean_assessment_score"] = pd.NA
        warnings.append("Optional assessment table unavailable; model will use registration and early VLE activity features only.")

    df["early_assessments_submitted"] = pd.to_numeric(df["early_assessments_submitted"], errors="coerce").fillna(0)
    df["num_of_prev_attempts"] = pd.to_numeric(df.get("num_of_prev_attempts"), errors="coerce")
    df["studied_credits"] = pd.to_numeric(df.get("studied_credits"), errors="coerce")

    feature_cols = [c for c in OULAD_FEATURE_COLUMNS if c in df.columns]
    if not used_assessments and "early_mean_assessment_score" in feature_cols:
        feature_cols.remove("early_mean_assessment_score")

    verify_no_future_leakage(feature_cols, max_vle_date_used, cutoff_days)

    meta = {
        "cutoff_days": cutoff_days,
        "rows": int(len(df)),
        "positive_withdrawn": int(df["is_withdrawn"].sum()),
        "presentations": sorted(df["code_presentation"].dropna().astype(str).unique().tolist()),
        "modules": sorted(df["code_module"].dropna().astype(str).unique().tolist()),
        "feature_columns": feature_cols,
        "excluded_sensitive_features": sorted(SENSITIVE_DEMOGRAPHIC_FEATURES),
        "dropped_optional_features": [c for c in OULAD_FEATURE_COLUMNS if c not in feature_cols],
        "used_assessments": used_assessments,
        "max_vle_date_used": max_vle_date_used,
        "max_early_active_days": max_active,
        "warnings": warnings,
        "source_attribution": "Open University Learning Analytics Dataset (OULAD), CC BY 4.0",
    }
    return df, meta


def verify_no_future_leakage(feature_columns: List[str], max_event_day: Optional[float], cutoff_days: int) -> None:
    """Explicit leakage & fairness guard called during preprocessing and automated tests."""
    norm_cols = {str(c).strip().lower() for c in feature_columns}
    bad = LEAKAGE_FORBIDDEN_FEATURES.intersection(norm_cols)
    if bad:
        raise ValueError(f"Leakage or sensitive-attribute violation! Forbidden column(s) present: {sorted(bad)}")
    if max_event_day is not None and max_event_day > cutoff_days:
        raise ValueError(
            f"Temporal leakage detected! Event at day {max_event_day} exceeds cutoff_days={cutoff_days}."
        )
