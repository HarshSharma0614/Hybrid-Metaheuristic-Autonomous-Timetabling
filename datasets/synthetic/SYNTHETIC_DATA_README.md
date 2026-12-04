# Synthetic ML datasets for University Timetabler

## Mandatory provenance warning
ALL THREE CSV FILES ARE SYNTHETIC. No row is from a real university, real teacher survey, or verified classroom attendance record. Use them only to test ingestion, preprocessing, model training mechanics, dashboard displays and integration in a clearly labelled demo environment. Never report their scores as real-world accuracy and never use synthetic-trained models for operational timetable decisions.

## Dataset files

- `enrollment_history_synthetic.csv`: 540 course-section-term rows; 30 courses, 3 sections per course, 6 academic terms, 6 terms total. Target: `actual_enrolled`.
- `teacher_slot_feedback_synthetic.csv`: 7,200 feedback rows; 30 pseudonymous teachers, 5 weekdays, 8 periods, 6 academic terms. Target: `preference_label` (`preferred` / `not_preferred`); `preference_rating` is 1–5.
- `attendance_sessions_synthetic.csv`: 1,080 class-session rows over 6 academic terms and 5 weekdays. Target: `present_count`. `verification_status` is deliberately `synthetic`, NOT `verified`.

## Seeded teacher IDs
Teacher references use the exact pseudonym scheme in the project: `TCH-` + the first 10 hex characters of SHA256(`teacher_ref_v1:<integer_id>`). The file is aligned to seeded Teacher IDs 1–30 only if the standard seed ordering remains unchanged. Verify teacher IDs before interpreting teacher-specific predictions.

## Required application handling
The application's ordinary production data gate must remain strict. Do not relabel synthetic attendance as verified. Antigravity must add a separate explicit Synthetic/Demo Training mode, with a `--allow-synthetic` option or equivalent. The mode must mark artifacts `synthetic_only=true`, show visible DEMO/SYNTHETIC warnings, and prevent these models from influencing normal live timetable generation. Only a separately enabled demo smoke test may use them.

## Data generation
Deterministic seed: 20261205. Preference labels are generated from synthetic per-teacher day/period preferences. Attendance and enrolment values follow simple invented patterns. These correlations are intentionally artificial and are not claims about real institutions.
