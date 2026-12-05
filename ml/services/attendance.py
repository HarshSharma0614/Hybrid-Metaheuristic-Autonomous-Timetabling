"""
ml/services/attendance.py - Module D inference service: Verified Class-Session
Attendance Forecast.

MANDATORY SAFETY INVARIANT:
- Analytics and room-utilisation aid ONLY.
- Attendance predictions must NEVER reduce the required room capacity below
  confirmed enrolled student headcount (`required_room_capacity >= enrolled_count`).
- Never used to mark an individual student present or absent.
"""
import gc
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

from ml.features.pipelines import prepare_feature_frame
from ml.services.registry import load_trained_artifact


def forecast_session_attendance(
    enrolled_count: int,
    session_features: Dict,
    enabled: bool = False,
    artifacts_dir: Optional[Path] = None,
    synthetic_dir: Optional[Path] = None,
    mode: str = "default",
    allow_demo: bool = True,
) -> Dict:
    """
    Estimate expected attendance for one class session while guaranteeing
    `required_room_capacity` is NEVER reduced below `enrolled_count`.
    """
    eff_mode = str(mode).strip().lower()
    enrolled = max(0, int(enrolled_count))
    base = {
        "enrolled_count": enrolled,
        "required_room_capacity": enrolled,   # HARD INVARIANT: never lowered by attendance prediction
        "predicted_present": None,
        "predicted_rate_pct": None,
        "ml_used": False,
        "mode": eff_mode,
        "data_provenance": None,
        "synthetic_only": False,
        "model_version": None,
        "fallback_reason": None,
        "disclaimer": "Attendance forecast is an analytics aid only and never reduces room-capacity requirements below enrolment.",
    }
    if not enabled:
        base["fallback_reason"] = "ML attendance forecast is disabled."
        return base

    row = dict(session_features)
    row["enrolled_count"] = float(enrolled)
    estimator, meta, err = load_trained_artifact(
        "attendance",
        available_input_columns=list(row.keys()),
        artifacts_dir=artifacts_dir,
        synthetic_dir=synthetic_dir,
        mode=eff_mode,
        allow_demo=allow_demo,
        check_staleness=True,
    )
    if estimator is None or meta is None:
        base["fallback_reason"] = err
        return base

    try:
        in_df = pd.DataFrame([row])
        X = prepare_feature_frame(in_df, meta.get("numeric_features", []), meta.get("categorical_features", []))
        raw_pred = float(estimator.predict(X)[0])
        clamped = max(0.0, min(float(enrolled), raw_pred))
        base["predicted_present"] = round(clamped, 1)
        base["predicted_rate_pct"] = round(100.0 * clamped / enrolled, 1) if enrolled > 0 else 0.0
        base["ml_used"] = True
        base["data_provenance"] = meta.get("data_provenance")
        base["synthetic_only"] = bool(meta.get("synthetic_only"))
        base["model_version"] = meta.get("model_version")
        base["reliability_status"] = meta.get("reliability_status")
        # Re-assert safety invariant explicitly
        base["required_room_capacity"] = max(enrolled, int(round(clamped)))
        return base
    except Exception as exc:
        base["fallback_reason"] = f"Attendance inference failed safely ({type(exc).__name__})."
        return base
    finally:
        del estimator
        gc.collect()
