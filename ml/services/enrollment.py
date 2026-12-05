"""
ml/services/enrollment.py - Module A inference service: Course / Section
Enrolment Demand Forecasting integrated with solver/problem.py.

Mandatory safety invariants:
1. NEVER reuse current confirmed enrolment as a substitute for historical
   `previous_offering_enrolled`, `previous_year_enrolled`, or `eligible_students`.
   Historical lag features come STRICTLY from uploaded, validated historical
   enrolment records (or NaN when unavailable — never fabricated).
2. NEVER use the prediction target (`actual_enrolled`) as an input feature.
3. Reject stale/incompatible artifacts (`RETRAINING_REQUIRED`) via fingerprint check.
4. Never predict a negative student count.
5. Confirmed registrations (`max(section.students, course.students)`) must NEVER
   be lowered by an ML forecast.
6. Apply a configurable conservative safety buffer (`buffer_pct`, default +10%).
7. Course-level granularity guard: proportionally allocate course-level forecasts
   across sections — NEVER duplicate the full course total into every section.
8. When historical data is insufficient or ML is disabled/stale, fall back cleanly
   to confirmed student counts with an explicit status (`INSUFFICIENT_DATA` /
   `RETRAINING_REQUIRED` / disabled).
"""
import gc
import math
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ml.data.readiness import resolve_institutional_data, resolve_synthetic_demo_data
from ml.features.pipelines import prepare_feature_frame
from ml.services.registry import load_trained_artifact


def _allocate_course_forecast_to_sections(course_forecast: float, section_confirmed: Dict[int, int]) -> Dict[int, int]:
    """
    Proportionally allocate a course-level enrolment forecast across sections
    so the course total is never wrongly duplicated into every section.
    """
    sec_ids = sorted(section_confirmed.keys())
    if not sec_ids:
        return {}
    total_confirmed = sum(max(0, c) for c in section_confirmed.values())
    allocated = {}
    if total_confirmed > 0:
        for sid in sec_ids:
            share = max(0, section_confirmed[sid]) / total_confirmed
            allocated[sid] = int(math.ceil(course_forecast * share))
    else:
        per_sec = int(math.ceil(course_forecast / len(sec_ids)))
        for sid in sec_ids:
            allocated[sid] = per_sec
    return allocated


def build_historical_enrolment_lookup(
    history_df: Optional[pd.DataFrame] = None,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    mode: str = "default",
) -> Tuple[Dict[Tuple[str, Optional[str]], Dict], Dict[str, Dict]]:
    """
    Build real historical lag feature lookups from uploaded or supplied historical
    enrolment records ONLY. NEVER copies current confirmed counts as historical lags.
    """
    if history_df is None:
        if mode == "demo":
            history_df, _ = resolve_synthetic_demo_data("enrollment", synthetic_dir=synthetic_dir)
        else:
            history_df, _ = resolve_institutional_data(
                "enrollment",
                manifests_dir=manifests_dir,
                uploads_root=uploads_root,
                institutional_dir=institutional_dir,
                synthetic_dir=synthetic_dir,
                include_supplied_synthetic=(mode != "real_only"),
            )
    if history_df is None or history_df.empty or "course_code" not in history_df.columns:
        return {}, {}

    work = history_df.copy()
    work["_course"] = work["course_code"].astype(str).str.strip().str.upper()
    work["_section"] = (
        work["section_code"].astype(str).str.strip().str.upper()
        if "section_code" in work.columns
        else ""
    )
    ay = work["academic_year"].astype(str).str.strip() if "academic_year" in work.columns else ""
    tm = work["term"].astype(str).str.strip() if "term" in work.columns else ""
    work["_period_sort"] = ay + " | " + tm
    work = work.sort_values("_period_sort", kind="mergesort")

    def _summarise_group(grp: pd.DataFrame) -> Dict:
        vals = pd.to_numeric(grp["actual_enrolled"], errors="coerce").dropna().tolist() if "actual_enrolled" in grp.columns else []
        prev_offering = float(vals[-1]) if vals else float("nan")
        prev_year = float(vals[-2]) if len(vals) >= 2 else float("nan")

        elig = float("nan")
        if "eligible_students" in grp.columns:
            ev = pd.to_numeric(grp["eligible_students"], errors="coerce").dropna()
            if not ev.empty:
                elig = float(ev.iloc[-1])

        rep = float("nan")
        if "repeaters" in grp.columns:
            rv = pd.to_numeric(grp["repeaters"], errors="coerce").dropna()
            if not rv.empty:
                rep = float(rv.iloc[-1])

        dept = None
        if "department_code" in grp.columns:
            dv = grp["department_code"].dropna().astype(str).str.strip()
            dv = dv[dv != ""]
            if not dv.empty:
                dept = dv.iloc[-1]

        prog = None
        if "program_code" in grp.columns:
            pv = grp["program_code"].dropna().astype(str).str.strip()
            pv = pv[pv != ""]
            if not pv.empty:
                prog = pv.iloc[-1]

        return {
            "previous_offering_enrolled": prev_offering,
            "previous_year_enrolled": prev_year,
            "eligible_students": elig,
            "repeaters": rep,
            "department_code": dept,
            "program_code": prog,
        }

    by_course: Dict[str, Dict] = {}
    for ccode, grp in work.groupby("_course"):
        by_course[str(ccode)] = _summarise_group(grp)

    by_course_section: Dict[Tuple[str, Optional[str]], Dict] = {}
    if "section_code" in work.columns:
        for (ccode, scode), grp in work.groupby(["_course", "_section"]):
            if scode:
                by_course_section[(str(ccode), str(scode))] = _summarise_group(grp)

    return by_course_section, by_course


def _department_code_map() -> Dict[int, str]:
    """Read real Department.code values from SQLite if inside an app context."""
    try:
        from models import Department

        return {d.id: d.code for d in Department.query.all()}
    except Exception:
        return {}


def preview_enrollment_forecasts(
    problem,
    enabled: bool = False,
    buffer_pct: float = 10.0,
    overrides: Optional[Dict[Tuple[int, int], int]] = None,
    artifacts_dir: Optional[Path] = None,
    term_label: str = "Upcoming",
    history_df: Optional[pd.DataFrame] = None,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    mode: str = "default",
    allow_demo: bool = True,
    require_institutional_real: bool = False,
) -> Dict:
    """
    Compute planning headcount forecasts for every Requirement in `problem`.
    Loads validated, fresh artifacts from `ml/artifacts/enrollment/` and always
    enforces confirmed-registration floor and safety buffer.
    """
    eff_mode = str(mode).strip().lower()
    overrides = overrides or {}
    buffer_pct = max(0.0, min(50.0, float(buffer_pct)))

    if not problem.requirements:
        return {
            "ml_used": False,
            "mode": eff_mode,
            "data_provenance": None,
            "model_version": None,
            "granularity": None,
            "buffer_pct": buffer_pct,
            "fallback_reason": "No scheduling requirements present.",
            "items": [],
            "planned_map": {},
        }

    dept_codes = _department_code_map()
    by_cs, by_course = (
        build_historical_enrolment_lookup(
            history_df=history_df,
            manifests_dir=manifests_dir,
            uploads_root=uploads_root,
            institutional_dir=institutional_dir,
            synthetic_dir=synthetic_dir,
            mode=eff_mode,
        )
        if enabled
        else ({}, {})
    )

    rows_input = []
    req_keys = []
    for req in problem.requirements:
        course = problem.courses[req.course_id]
        sec = problem.sections[req.section_id]
        req_keys.append((req.course_id, req.section_id))

        ckey = str(course.code).strip().upper()
        skey = str(sec.label).strip().upper()
        hist = by_cs.get((ckey, skey)) or by_course.get(ckey) or {}

        dept_code = hist.get("department_code") or dept_codes.get(course.department_id) or str(course.department_id)
        prog_code = hist.get("program_code") or dept_code

        # NEVER substitute current confirmed enrolment for historical lags!
        rows_input.append({
            "term": term_label,
            "department_code": dept_code,
            "program_code": prog_code,
            "semester": course.semester,
            "course_code": course.code,
            "section_code": sec.label,
            "course_type": course.room_type,
            "eligible_students": hist.get("eligible_students", float("nan")),
            "repeaters": hist.get("repeaters", float("nan")),
            "previous_offering_enrolled": hist.get("previous_offering_enrolled", float("nan")),
            "previous_year_enrolled": hist.get("previous_year_enrolled", float("nan")),
        })

    estimator, meta, err = (None, None, "ML enrolment forecasting is disabled.")
    if enabled:
        input_cols = list(rows_input[0].keys())
        estimator, meta, err = load_trained_artifact(
            "enrollment",
            available_input_columns=input_cols,
            artifacts_dir=artifacts_dir,
            manifests_dir=manifests_dir,
            uploads_root=uploads_root,
            institutional_dir=institutional_dir,
            synthetic_dir=synthetic_dir,
            mode=eff_mode,
            allow_demo=allow_demo,
            require_institutional_real=require_institutional_real,
            check_staleness=True,
        )

    raw_preds: Dict[Tuple[int, int], Optional[float]] = {}
    ml_used = False
    granularity = meta.get("granularity", "section") if meta else None

    if estimator is not None and meta is not None:
        try:
            in_df = pd.DataFrame(rows_input)
            X = prepare_feature_frame(in_df, meta.get("numeric_features", []), meta.get("categorical_features", []))
            preds = estimator.predict(X)
            ml_used = True

            if granularity == "course":
                by_course_sec = defaultdict(dict)
                course_raw = {}
                for idx, (cid, sid) in enumerate(req_keys):
                    sec = problem.sections[sid]
                    by_course_sec[cid][sid] = sec.students
                    if cid not in course_raw:
                        course_raw[cid] = max(0.0, float(preds[idx]))
                for cid, sec_map in by_course_sec.items():
                    alloc = _allocate_course_forecast_to_sections(course_raw[cid], sec_map)
                    for sid, val in alloc.items():
                        raw_preds[(cid, sid)] = float(val)
            else:
                for idx, key in enumerate(req_keys):
                    raw_preds[key] = max(0.0, float(preds[idx]))
        except Exception as exc:
            ml_used = False
            err = f"Enrolment inference failed safely ({type(exc).__name__}); using confirmed enrolment fallback."
        finally:
            del estimator
            gc.collect()

    items: List[Dict] = []
    planned_map: Dict[Tuple[int, int], int] = {}

    for req in problem.requirements:
        key = (req.course_id, req.section_id)
        course = problem.courses[req.course_id]
        sec = problem.sections[req.section_id]
        confirmed = max(sec.students, course.students)
        raw_val = raw_preds.get(key) if ml_used else None

        if raw_val is not None:
            raw_clamped = max(0.0, float(raw_val))
            buffered = int(math.ceil(raw_clamped * (1.0 + buffer_pct / 100.0)))
            planned = max(confirmed, buffered)
            source = "ml_forecast" if planned > confirmed else "confirmed_floor"
        else:
            raw_clamped = None
            buffered = None
            planned = confirmed
            source = "fallback_confirmed"

        overridden = False
        if key in overrides and overrides[key] is not None:
            try:
                ov = int(overrides[key])
                if ov >= 0:
                    planned = max(confirmed, ov)
                    overridden = True
                    source = "admin_override"
            except (TypeError, ValueError):
                pass

        planned_map[key] = planned
        items.append({
            "course_id": req.course_id,
            "section_id": req.section_id,
            "course_code": course.code,
            "course_name": course.name,
            "section_label": sec.label,
            "confirmed": confirmed,
            "raw_forecast": round(raw_clamped, 1) if raw_clamped is not None else None,
            "buffered_forecast": buffered,
            "planned_students": planned,
            "source": source,
            "overridden": overridden,
        })

    return {
        "ml_used": ml_used,
        "mode": eff_mode,
        "data_provenance": meta.get("data_provenance") if ml_used and meta else None,
        "synthetic_only": bool(meta.get("synthetic_only")) if ml_used and meta else False,
        "model_version": meta.get("model_version") if ml_used and meta else None,
        "reliability_status": meta.get("reliability_status") if ml_used and meta else None,
        "granularity": granularity if ml_used else None,
        "buffer_pct": buffer_pct,
        "fallback_reason": None if ml_used else err,
        "items": items,
        "planned_map": planned_map,
    }
