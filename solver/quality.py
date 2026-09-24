"""
solver/quality.py - the Timetable Quality Score shown on the dashboard.

Everything here reads numbers that are already saved on a Generation (the
validator's hard-rule checks and the soft-constraint raw penalties from
solver/objective.py). Nothing is invented: if there is no completed run,
the score is simply None and the dashboard says so.

    score = 100
            - 25 points per hard-rule violation (capped at 0)
            - a small, capped deduction per soft-constraint penalty

Hard violations dominate the score on purpose (a timetable that breaks a
hard rule should never look "pretty good").
"""
from solver.objective import SOFT_CONSTRAINTS

HARD_PENALTY_PER_VIOLATION = 25

# key -> (points lost per unit of raw penalty, maximum points that key may cost)
SOFT_PENALTY_WEIGHTS = {
    "student_gaps": (1.4, 16),
    "teacher_idle": (1.0, 12),
    "balanced_days": (1.6, 12),
    "weekly_spread": (1.2, 8),
    "early_late": (0.5, 8),
    "room_changes": (0.6, 6),
    "teacher_preference": (0.4, 8),
}

SOFT_LABELS = {key: name for key, name, _, _ in SOFT_CONSTRAINTS}


def _band(score):
    if score >= 90:
        return "good"
    if score >= 70:
        return "warn"
    return "bad"


def compute_quality(gen):
    """
    Return None if there is nothing to score yet, otherwise:
      {score, band, breakdown: [{status, text}], room_utilization, generation_time}
    `gen` is a Generation row (may be None).
    """
    if gen is None:
        return None
    if gen.status != "completed":
        return None

    report = gen.get_report()
    checks = report.get("validation", {}).get("checks", [])
    soft_raw = report.get("soft", {}).get("after", {}).get("raw", {})

    breakdown = []
    score = 100.0

    # ---- Hard rules: pass/fail per rule, straight from the validator ----
    for c in checks:
        if c["passed"]:
            breakdown.append({"status": "ok", "text": f"No {c['name'].lower()} issues"})
        else:
            n = c["violations"]
            breakdown.append({"status": "bad",
                              "text": f"{n} {c['name'].lower()} violation{'s' if n != 1 else ''}"})
    score -= HARD_PENALTY_PER_VIOLATION * (gen.hard_constraint_violations or 0)

    # ---- Soft constraints: small, capped deductions with a human-readable line ----
    for key, (per_unit, cap) in SOFT_PENALTY_WEIGHTS.items():
        raw = soft_raw.get(key)
        if raw is None:
            continue
        raw = round(raw)
        if raw <= 0:
            continue
        deduction = min(per_unit * raw, cap)
        score -= deduction
        label = SOFT_LABELS.get(key, key).lower()
        breakdown.append({"status": "warn", "text": f"{raw} {label} penalty point{'s' if raw != 1 else ''}"})

    score = max(0, min(100, round(score)))

    return {
        "score": score,
        "band": _band(score),
        "breakdown": breakdown,
        "generation_time": gen.runtime_seconds,
        "soft_score": gen.soft_constraint_score,
    }
