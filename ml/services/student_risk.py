"""
ml/services/student_risk.py - Module B inference/analytics reader:
Aggregate OULAD Student Engagement & Withdrawal Risk Analytics.

Rules enforced:
- Shows aggregate risk counts by module/presentation only (no raw student IDs/PII).
- Explicitly states OULAD reflects public Open University online VLE engagement
  (`data_provenance=public_external`, `external_domain_validation_required=True`,
  `production_eligible=False`), NEVER synthetic and NEVER physical attendance.
- Optional academic-support / tutorial recommendations only — never automatically
  modifies a student's timetable or makes punitive decisions.
"""
import json
from pathlib import Path
from typing import Dict, Optional

from ml.config import PROVENANCE_PUBLIC_EXTERNAL, resolve_artifacts_root


def load_aggregate_risk_analytics(
    artifacts_dir: Optional[Path] = None,
    mode: str = "default",
) -> Dict:
    """Load saved aggregate risk summary after the owner trains Module B locally."""
    adir = resolve_artifacts_root(mode=mode, artifacts_dir=artifacts_dir) / "student-risk"
    summary_path = adir / "aggregate_risk_summary.json"
    if not summary_path.exists():
        return {
            "available": False,
            "data_provenance": PROVENANCE_PUBLIC_EXTERNAL,
            "external_domain_validation_required": True,
            "production_eligible": False,
            "groups": [],
            "recommendations": [],
            "disclaimer": (
                "OULAD student engagement/withdrawal risk has not been trained yet. "
                "Run `train_ml.bat` (or `python -m ml.cli train --model student-risk`) "
                "locally to generate aggregate support analytics."
            ),
        }

    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "available": False,
            "data_provenance": PROVENANCE_PUBLIC_EXTERNAL,
            "external_domain_validation_required": True,
            "production_eligible": False,
            "groups": [],
            "recommendations": [],
            "disclaimer": "Saved aggregate_risk_summary.json is corrupt; retrain student-risk locally.",
        }

    groups = data.get("groups") or []
    recommendations = []
    for g in sorted(groups, key=lambda x: -float(x.get("high_risk_pct", 0)))[:4]:
        pct = float(g.get("high_risk_pct", 0))
        if pct >= 35.0:
            recommendations.append(
                f"Module {g['code_module']} ({g['code_presentation']}): {pct}% estimated early withdrawal risk "
                f"({g['high_risk_count']}/{g['students']}) — optional human-approved support recommendation: "
                "offer extra advising/tutorial slots and review early LMS onboarding."
            )
    if not recommendations and groups:
        recommendations.append(
            "Aggregate early withdrawal risk across evaluated OULAD presentations is moderate; "
            "continue routine human-approved academic advising support."
        )

    return {
        "available": True,
        "data_provenance": data.get("data_provenance", PROVENANCE_PUBLIC_EXTERNAL),
        "external_domain_validation_required": bool(data.get("external_domain_validation_required", True)),
        "production_eligible": bool(data.get("production_eligible", False)),
        "generated_at": data.get("generated_at"),
        "cutoff_days": data.get("cutoff_days"),
        "model_version": data.get("model_version"),
        "groups": groups,
        "recommendations": recommendations,
        "disclaimer": data.get(
            "disclaimer",
            "Public Open University (OULAD) VLE engagement support signal only; local domain validation required before production use.",
        ),
    }
