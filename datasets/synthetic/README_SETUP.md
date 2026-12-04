# Synthetic dataset setup

These three datasets are synthetic and are intended for explicit demo training only.

- `enrollment_history_synthetic.csv`: 540 rows, target `actual_enrolled`.
- `teacher_slot_feedback_synthetic.csv`: 7,200 rows, target `preference_label`; `preference_rating` is a secondary survey scale.
- `attendance_sessions_synthetic.csv`: 1,080 rows, target `present_count`; `verification_status` is `synthetic` and must never be changed to `verified`.

See `SYNTHETIC_DATA_README.md` for provenance and limitations. The existing project templates live under `datasets/templates/` and should be treated as the canonical schema. Metadata fields such as `data_provenance`, `feedback_source`, `feedback_id`, and `session_id` are not predictive features.

The data are deliberately not real university records. Synthetic-trained artifacts must be marked `synthetic_only=true` and excluded from normal published timetable generation.
