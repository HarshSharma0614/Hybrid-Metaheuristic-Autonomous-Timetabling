"""
ml/services/teacher_preference.py - Module C inference service: Teacher Slot
Preference Prediction.

Mandatory safety invariants:
1. Preserves existing manual `Teacher.preferred_slots` mechanism.
2. Calculates ACTUAL candidate-slot context (`course_type`, and when schedule
   assignments are provided, real `daily_hours_before` and `consecutive_classes_before`).
   NEVER silently substitutes fake `0.0` when schedule context is unavailable — uses
   NaN so the trained imputer handles missing context honestly.
3. Ensures inference features match training features exactly and rejects stale
   artifacts (`RETRAINING_REQUIRED`) via dataset fingerprint verification.
4. When trained & enabled, returns soft penalty scores in [0.0, 1.0] per
   (teacher_id, slot_id) where 0.0 = strongly preferred and 1.0 = not preferred.
5. Hard availability, clashes, and weekly workload limits ALWAYS override ML scores.
6. Transparent rule-based fallback when disabled or when feedback is insufficient.
"""
import gc
from collections import Counter
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple

import pandas as pd

from ml.features.pipelines import prepare_feature_frame
from ml.services.registry import load_trained_artifact, pseudonymise_teacher


def _hhmm_to_minutes(text: str) -> float:
    try:
        h, m = str(text).split(":")[:2]
        return float(int(h) * 60 + int(m))
    except Exception:
        return float("nan")


def _primary_course_type_for_teacher(problem, teacher_id: int) -> Optional[str]:
    """Infer the teacher's primary course type from actual assigned courses in `problem`."""
    types = [c.room_type for c in problem.courses.values() if c.teacher_id == teacher_id and c.room_type]
    if not types:
        return None
    return Counter(types).most_common(1)[0][0]


def compute_teacher_slot_context(
    problem,
    teacher_id: int,
    slot_id: int,
    assignments: Optional[Sequence] = None,
    course_type: Optional[str] = None,
) -> Dict:
    """
    Calculate real candidate-slot context for `(teacher_id, slot_id)`.
    - If `assignments` (an active schedule or partial schedule) is provided, computes:
        * `daily_hours_before`: actual hours already taught by `teacher_id` on `slot.day`
          strictly before `slot.index`.
        * `consecutive_classes_before`: actual unbroken streak of periods immediately
          preceding `slot.index` on `slot.day` (`slot.index - 1`, `slot.index - 2`, ...).
    - If `assignments` is None (context unavailable before solving), returns `NaN`
      instead of silently inventing `0.0`.
    """
    slot = problem.slots[slot_id]
    resolved_ctype = course_type or _primary_course_type_for_teacher(problem, teacher_id)

    if assignments is None:
        daily_hours_before = float("nan")
        consecutive_before = float("nan")
    else:
        prior_indices = set()
        prior_minutes = 0
        for a in assignments:
            if a.teacher_id != teacher_id:
                continue
            aslot = problem.slots.get(a.slot_id)
            if aslot is None or aslot.day != slot.day:
                continue
            if aslot.index < slot.index:
                prior_indices.add(aslot.index)
                prior_minutes += aslot.duration_minutes
        daily_hours_before = round(prior_minutes / 60.0, 3)
        streak = 0
        cursor = slot.index - 1
        while cursor in prior_indices:
            streak += 1
            cursor -= 1
        consecutive_before = float(streak)

    return {
        "day_of_week": slot.day,
        "period_index": slot.index,
        "start_minute": _hhmm_to_minutes(slot.start),
        "daily_hours_before": daily_hours_before,
        "consecutive_classes_before": consecutive_before,
        "course_type": resolved_ctype,
    }


def score_teacher_slots(
    problem,
    enabled: bool = False,
    artifacts_dir: Optional[Path] = None,
    term_label: str = "Current",
    assignments: Optional[Sequence] = None,
    manifests_dir: Optional[Path] = None,
    uploads_root: Optional[Path] = None,
    institutional_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    db_feedback_df=None,
    mode: str = "default",
    allow_demo: bool = True,
    require_institutional_real: bool = False,
) -> Dict:
    """
    Compute soft preference penalty map `{(teacher_id, slot_id): penalty_float}`
    where penalty = 1.0 - P(preferred).
    - Checks `trained_teacher_refs` alignment: unseen teachers use cold-start/global
      fallback (`teacher_ref='Unknown'`) and emit an explicit warning; NEVER silently
      maps one teacher's preferences onto another teacher.
    """
    eff_mode = str(mode).strip().lower()
    if not enabled:
        return {
            "ml_used": False,
            "mode": eff_mode,
            "model_version": None,
            "fallback_reason": "ML teacher preference is disabled; using manual Teacher.preferred_slots rules.",
            "penalties": {},
        }

    sample_cols = [
        "teacher_ref", "term", "day_of_week", "period_index",
        "start_minute", "daily_hours_before", "consecutive_classes_before", "course_type",
    ]
    estimator, meta, err = load_trained_artifact(
        "teacher-preference",
        available_input_columns=sample_cols,
        artifacts_dir=artifacts_dir,
        manifests_dir=manifests_dir,
        uploads_root=uploads_root,
        institutional_dir=institutional_dir,
        synthetic_dir=synthetic_dir,
        db_feedback_df=db_feedback_df,
        mode=eff_mode,
        allow_demo=allow_demo,
        require_institutional_real=require_institutional_real,
        check_staleness=True,
    )
    if estimator is None or meta is None:
        return {
            "ml_used": False,
            "model_version": None,
            "fallback_reason": err or "Teacher preference artifact unavailable; using manual Teacher.preferred_slots rules.",
            "penalties": {},
        }

    # Verify exact feature availability against trained schema
    expected_num = list(meta.get("numeric_features") or [])
    expected_cat = list(meta.get("categorical_features") or [])
    expected_all = list(meta.get("feature_names") or (expected_num + expected_cat))
    if set(expected_all) - set(sample_cols):
        missing = sorted(set(expected_all) - set(sample_cols))
        return {
            "ml_used": False,
            "model_version": meta.get("model_version"),
            "fallback_reason": f"Inference feature mismatch: model requires unavailable column(s) {', '.join(missing)}.",
            "penalties": {},
        }

    known_refs = set(meta.get("trained_teacher_refs") or [])
    unseen_teachers = 0
    matched_teachers = 0

    pairs = []
    rows = []
    for tid in problem.teachers:
        tref = pseudonymise_teacher(tid)
        if known_refs and tref not in known_refs:
            # Cold-start/global fallback for unseen teachers — NEVER borrow another teacher's ID
            effective_ref = "Unknown"
            unseen_teachers += 1
        else:
            effective_ref = tref
            matched_teachers += 1
        for sid in problem.slots:
            ctx = compute_teacher_slot_context(problem, tid, sid, assignments=assignments)
            pairs.append((tid, sid))
            rows.append({
                "teacher_ref": effective_ref,
                "term": term_label,
                **ctx,
            })

    teacher_mapping_warning = None
    if known_refs and unseen_teachers > 0:
        teacher_mapping_warning = (
            f"Teacher ID mapping note: {matched_teachers}/{len(problem.teachers)} teachers matched trained teacher_ref IDs; "
            f"{unseen_teachers} unseen teacher(s) used cold-start/global slot preference fallback."
        )

    if not rows:
        return {
            "ml_used": False,
            "model_version": meta.get("model_version"),
            "fallback_reason": "No teacher-slot pairs.",
            "penalties": {},
        }

    try:
        in_df = pd.DataFrame(rows)
        X = prepare_feature_frame(in_df, expected_num, expected_cat)
        if hasattr(estimator, "predict_proba"):
            probs = estimator.predict_proba(X)[:, 1]
        else:
            probs = estimator.predict(X)
        penalties: Dict[Tuple[int, int], float] = {}
        for idx, pair in enumerate(pairs):
            p = max(0.0, min(1.0, float(probs[idx])))
            penalties[pair] = round(1.0 - p, 4)
        return {
            "ml_used": True,
            "mode": eff_mode,
            "data_provenance": meta.get("data_provenance"),
            "synthetic_only": bool(meta.get("synthetic_only")),
            "model_version": meta.get("model_version"),
            "reliability_status": meta.get("reliability_status"),
            "fallback_reason": None,
            "context_mode": "schedule_aware" if assignments is not None else "static_slot",
            "teacher_mapping_warning": teacher_mapping_warning,
            "penalties": penalties,
        }
    except Exception as exc:
        return {
            "ml_used": False,
            "model_version": meta.get("model_version"),
            "fallback_reason": f"Teacher preference inference failed safely ({type(exc).__name__}); using rule fallback.",
            "penalties": {},
        }
    finally:
        del estimator
        gc.collect()
