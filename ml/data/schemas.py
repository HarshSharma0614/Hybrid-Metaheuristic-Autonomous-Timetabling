"""
ml/data/schemas.py - Canonical schema registry, alias dictionary, conservative
fuzzy column matcher, and direct-identifier (PII) detector.

Rules enforced:
- Never silently guess an ambiguous target or join key.
- Flag likely direct identifiers (names, email, phone, roll number, govt IDs)
  so they are warned on upload and excluded from predictive features.
- Preserve pseudonymous join keys separately from model features.
"""
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class FieldSpec:
    name: str
    role: str                    # target | key | feature | meta
    dtype: str                   # string | int | float | date | categorical | binary
    required: bool
    description: str
    aliases: Tuple[str, ...]
    confirm_semantics: bool = False  # True if admin MUST confirm exact meaning


# Canonical schemas per institutional ML task (OULAD uses its documented native tables)
TASK_SCHEMAS: Dict[str, Tuple[FieldSpec, ...]] = {
    "enrollment": (
        FieldSpec("academic_year", "key", "string", False,
                  "Academic year (e.g. 2024-25).",
                  ("academic_year", "year", "acad_year", "ay", "session_year")),
        FieldSpec("term", "key", "string", True,
                  "Academic term/semester label (e.g. Fall, Spring, Sem-3).",
                  ("term", "session", "semester_name", "presentation", "academic_term", "semester"),
                  confirm_semantics=True),
        FieldSpec("course_code", "key", "string", True,
                  "Canonical course/subject code (leading zeros preserved).",
                  ("course_code", "course", "subject", "subject_code", "module", "code_module", "course_id")),
        FieldSpec("section_code", "key", "string", False,
                  "Section identifier (if omitted, treated as course-level granularity).",
                  ("section_code", "section", "batch", "group", "division", "class_section")),
        FieldSpec("department_code", "feature", "categorical", False,
                  "Department code.",
                  ("department_code", "department", "dept", "dept_code", "faculty_dept")),
        FieldSpec("program_code", "feature", "categorical", False,
                  "Degree programme code.",
                  ("program_code", "program", "programme", "degree", "branch")),
        FieldSpec("semester", "feature", "int", False,
                  "Numeric semester (1-10).",
                  ("semester", "sem", "semester_no", "sem_num")),
        FieldSpec("course_type", "feature", "categorical", False,
                  "lecture, lab, or seminar.",
                  ("course_type", "room_type", "class_type", "delivery_type")),
        FieldSpec("eligible_students", "feature", "float", False,
                  "Eligible cohort count before registration.",
                  ("eligible_students", "eligible", "cohort_size", "intake", "capacity_target")),
        FieldSpec("repeaters", "feature", "float", False,
                  "Repeating/backlog student count.",
                  ("repeaters", "backlogs", "retakers", "repeat_count")),
        FieldSpec("previous_offering_enrolled", "feature", "float", False,
                  "Enrolment in the immediately prior offering.",
                  ("previous_offering_enrolled", "prev_enrolled", "last_term_enrolled", "prior_enrolled")),
        FieldSpec("previous_year_enrolled", "feature", "float", False,
                  "Enrolment in the same term one year ago.",
                  ("previous_year_enrolled", "prev_year_enrolled", "yoy_enrolled")),
        FieldSpec("actual_enrolled", "target", "float", True,
                  "Ground-truth final enrolled student count (regression target, >= 0).",
                  ("actual_enrolled", "enrolled", "enrolment", "enrollment", "students",
                   "registration_count", "strength", "student_count", "headcount"),
                  confirm_semantics=True),
    ),
    "teacher-preference": (
        FieldSpec("feedback_id", "meta", "string", False,
                  "Unique feedback record ID.",
                  ("feedback_id", "id", "record_id", "response_id")),
        FieldSpec("teacher_ref", "key", "string", True,
                  "Pseudonymous teacher identifier (no real names/emails).",
                  ("teacher_ref", "staff_id", "instructor_id", "faculty_id", "teacher_id",
                   "faculty", "teacher", "emp_code", "employee_id")),
        FieldSpec("academic_year", "meta", "string", False,
                  "Academic year.",
                  ("academic_year", "year", "ay")),
        FieldSpec("term", "feature", "categorical", False,
                  "Academic term.",
                  ("term", "session", "semester", "academic_term"),
                  confirm_semantics=True),
        FieldSpec("day_of_week", "feature", "categorical", True,
                  "Weekday (Monday-Saturday or 0-5).",
                  ("day_of_week", "day", "weekday", "day_name")),
        FieldSpec("period_index", "feature", "int", True,
                  "Time-slot period index.",
                  ("period_index", "period", "slot_index", "slot", "period_no")),
        FieldSpec("start_minute", "feature", "float", False,
                  "Start time in minutes from midnight (or HH:MM).",
                  ("start_minute", "start_time", "slot_start", "time_start")),
        FieldSpec("daily_hours_before", "feature", "float", False,
                  "Teaching hours already scheduled earlier on that day.",
                  ("daily_hours_before", "hours_before", "prior_daily_hours")),
        FieldSpec("consecutive_classes_before", "feature", "float", False,
                  "Consecutive periods immediately before this slot.",
                  ("consecutive_classes_before", "consecutive_before", "streak_before")),
        FieldSpec("course_type", "feature", "categorical", False,
                  "Course type (lecture/lab/seminar).",
                  ("course_type", "room_type", "class_type")),
        FieldSpec("preference_label", "target", "binary", True,
                  "Explicit binary teacher preference (1=preferred, 0=not preferred).",
                  ("preference_label", "preferred", "accept", "accepted", "is_preferred", "preference"),
                  confirm_semantics=True),
        FieldSpec("preference_rating", "target", "float", False,
                  "Explicit 1-5 Likert rating (can derive label if confirmed).",
                  ("preference_rating", "rating", "score", "likert_rating"),
                  confirm_semantics=True),
        FieldSpec("feedback_source", "meta", "string", False,
                  "Provenance of feedback (e.g. teacher_portal, survey).",
                  ("feedback_source", "source", "origin")),
        FieldSpec("created_at", "meta", "date", False,
                  "Timestamp of feedback submission.",
                  ("created_at", "submitted_at", "timestamp", "date")),
    ),
    "attendance": (
        FieldSpec("session_id", "meta", "string", False,
                  "Unique class-session occurrence ID.",
                  ("session_id", "id", "occurrence_id")),
        FieldSpec("session_date", "key", "date", True,
                  "Real calendar date of the class session.",
                  ("session_date", "date", "class_date", "held_on")),
        FieldSpec("academic_year", "meta", "string", False,
                  "Academic year.",
                  ("academic_year", "year", "ay")),
        FieldSpec("term", "feature", "categorical", False,
                  "Academic term.",
                  ("term", "session", "semester", "academic_term"),
                  confirm_semantics=True),
        FieldSpec("department_code", "feature", "categorical", False,
                  "Department code.",
                  ("department_code", "department", "dept", "dept_code")),
        FieldSpec("course_code", "key", "string", True,
                  "Course code.",
                  ("course_code", "course", "subject", "subject_code", "module")),
        FieldSpec("section_code", "key", "string", False,
                  "Section identifier.",
                  ("section_code", "section", "batch", "division")),
        FieldSpec("teacher_ref", "feature", "categorical", False,
                  "Pseudonymous teacher reference.",
                  ("teacher_ref", "staff_id", "instructor_id", "teacher_id", "faculty_id")),
        FieldSpec("day_of_week", "feature", "categorical", False,
                  "Weekday (derived from session_date if omitted).",
                  ("day_of_week", "day", "weekday")),
        FieldSpec("period_index", "feature", "int", True,
                  "Period index.",
                  ("period_index", "period", "slot_index", "slot")),
        FieldSpec("room_type", "feature", "categorical", False,
                  "Room type (lecture/lab/seminar).",
                  ("room_type", "course_type", "venue_type")),
        FieldSpec("enrolled_count", "feature", "float", True,
                  "Confirmed enrolled students for the session (> 0).",
                  ("enrolled_count", "enrolled", "students", "strength", "roster_count", "registered"),
                  confirm_semantics=True),
        FieldSpec("present_count", "target", "float", True,
                  "Verified count of students physically present (0 <= present <= enrolled).",
                  ("present_count", "present", "attendance", "attended", "attendance_count"),
                  confirm_semantics=True),
        FieldSpec("verification_status", "meta", "string", True,
                  "Must indicate verified faculty/admin attendance (not unverified self-check-in).",
                  ("verification_status", "verified", "is_verified", "status", "attendance_status"),
                  confirm_semantics=True),
        FieldSpec("is_exam_week", "feature", "binary", False,
                  "1 if session falls in exam week.",
                  ("is_exam_week", "exam_week")),
        FieldSpec("is_holiday_adjacent", "feature", "binary", False,
                  "1 if adjacent to a public holiday.",
                  ("is_holiday_adjacent", "holiday_adjacent")),
    ),
    "student-risk": (
        FieldSpec("student_ref", "key", "string", True,
                  "Pseudonymous student reference (join key only; excluded from features).",
                  ("id_student", "student_id", "learner_id", "student_ref")),
        FieldSpec("course_code", "key", "string", True,
                  "Course / module code.",
                  ("code_module", "course_code", "module", "subject_code")),
        FieldSpec("term", "key", "string", True,
                  "Course presentation / term.",
                  ("code_presentation", "presentation", "term", "session")),
        FieldSpec("final_result", "target", "categorical", True,
                  "Final outcome label (Withdrawn / Pass / Distinction / Fail).",
                  ("final_result", "outcome", "status", "withdrawal_status"),
                  confirm_semantics=True),
    ),
}

# Likely direct-identifier (PII) column name patterns — warned & excluded from ML features
PII_PATTERNS = (
    (re.compile(r"(^|_)(first_?name|last_?name|full_?name|student_?name|teacher_?name|faculty_?name|name)($|_)", re.I),
     "Personal name"),
    (re.compile(r"(^|_)(e?mail|email_?address)($|_)", re.I),
     "Email address"),
    (re.compile(r"(^|_)(phone|mobile|contact_?no|tel|telephone)($|_)", re.I),
     "Phone number"),
    (re.compile(r"(^|_)(aadhaar|aadhar|ssn|passport|pan_?no|gov_?id|national_?id|dob|birth_?date|address)($|_)", re.I),
     "Government ID / sensitive personal attribute"),
    (re.compile(r"(^|_)(roll_?no|roll_?number|reg_?no|registration_?number|admission_?no)($|_)", re.I),
     "Direct student roll/registration number (use pseudonymous key for joins only)"),
)

EMAIL_VALUE_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_VALUE_RE = re.compile(r"^\+?\d[\d\s\-()]{8,16}\d$")


def normalize_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def detect_pii_columns(columns: Sequence[str], sample_rows: Optional[List[Dict]] = None) -> List[Dict]:
    """Detect likely direct identifiers from column names and (optionally) sample value shapes."""
    flagged = []
    seen = set()
    for col in columns:
        norm = normalize_col(col)
        for pattern, label in PII_PATTERNS:
            if pattern.search(norm):
                flagged.append({"column": col, "reason": label, "recommended_action": "exclude_or_pseudonymise"})
                seen.add(col)
                break
        if col in seen or not sample_rows:
            continue
        vals = [str(r.get(col, "")).strip() for r in sample_rows[:25] if r.get(col) not in (None, "")]
        if not vals:
            continue
        email_hits = sum(1 for v in vals if EMAIL_VALUE_RE.match(v))
        phone_hits = sum(1 for v in vals if PHONE_VALUE_RE.match(v))
        if email_hits >= max(2, len(vals) // 2):
            flagged.append({"column": col, "reason": "Email-like values detected", "recommended_action": "exclude"})
        elif phone_hits >= max(2, len(vals) // 2):
            flagged.append({"column": col, "reason": "Phone-like values detected", "recommended_action": "exclude"})
    return flagged


def suggest_column_mappings(task: str, source_columns: Sequence[str]) -> Dict:
    """
    Propose canonical field mappings for `source_columns` against `task`.
    - Exact alias match: confidence 1.0 (still requires confirmation if `confirm_semantics` is True).
    - Conservative fuzzy match (>= 0.78 similarity): marked ambiguous / needs_confirmation.
    - Multiple competing candidates for the same canonical field: flagged ambiguous so
      nothing is ever silently mis-mapped.
    """
    specs = TASK_SCHEMAS.get(task, ())
    norm_sources = {col: normalize_col(col) for col in source_columns}
    suggestions = {}
    ambiguous_fields = []
    used_sources = set()

    for spec in specs:
        candidates = []
        alias_set = {normalize_col(a) for a in spec.aliases}
        alias_set.add(normalize_col(spec.name))

        for orig, norm in norm_sources.items():
            if norm in alias_set:
                score = 1.0 if norm == normalize_col(spec.name) else 0.96
                candidates.append((score, orig, "exact_alias"))
            else:
                best_ratio = max(SequenceMatcher(None, norm, a).ratio() for a in alias_set)
                if best_ratio >= 0.78:
                    candidates.append((round(best_ratio, 3), orig, "fuzzy"))

        candidates.sort(key=lambda item: -item[0])
        if not candidates:
            suggestions[spec.name] = {
                "canonical": spec.name,
                "role": spec.role,
                "required": spec.required,
                "source_column": None,
                "confidence": 0.0,
                "match_type": "missing",
                "needs_confirmation": spec.required,
                "candidates": [],
                "description": spec.description,
                "example_aliases": list(spec.aliases[:4]),
            }
            continue

        top_score, top_col, top_type = candidates[0]
        competing = [c for c in candidates if c[0] >= top_score - 0.08]
        is_ambiguous = (
            len(competing) > 1
            or top_type == "fuzzy"
            or spec.confirm_semantics
            or top_col in used_sources
        )
        chosen = None if (len(competing) > 1 and spec.role in ("target", "key")) else top_col
        if chosen:
            used_sources.add(chosen)
        if is_ambiguous:
            ambiguous_fields.append(spec.name)

        suggestions[spec.name] = {
            "canonical": spec.name,
            "role": spec.role,
            "required": spec.required,
            "source_column": chosen,
            "confidence": top_score,
            "match_type": top_type,
            "needs_confirmation": is_ambiguous,
            "candidates": [{"column": c[1], "confidence": c[0], "match_type": c[2]} for c in candidates[:4]],
            "description": spec.description,
            "example_aliases": list(spec.aliases[:4]),
        }

    return {
        "task": task,
        "fields": suggestions,
        "ambiguous_fields": ambiguous_fields,
        "unmapped_source_columns": [c for c in source_columns if c not in used_sources],
    }


def recommend_task_from_columns(columns: Sequence[str]) -> Dict:
    """Inspect columns and recommend the most plausible ML task without forcing it."""
    scores = {}
    for task in ("enrollment", "teacher-preference", "attendance", "student-risk"):
        res = suggest_column_mappings(task, columns)
        req_total = sum(1 for f in res["fields"].values() if f["required"])
        req_matched = sum(1 for f in res["fields"].values() if f["required"] and f["candidates"])
        any_matched = sum(1 for f in res["fields"].values() if f["candidates"])
        scores[task] = round((req_matched / max(1, req_total)) * 0.75 + (any_matched / max(1, len(res["fields"]))) * 0.25, 3)

    best_task = max(scores, key=scores.get)
    return {
        "recommended_task": best_task if scores[best_task] >= 0.35 else "unknown",
        "scores": scores,
    }


def get_schema_field_names(task: str) -> List[str]:
    return [f.name for f in TASK_SCHEMAS.get(task, ())]
