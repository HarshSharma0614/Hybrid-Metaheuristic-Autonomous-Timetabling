# Machine Learning Upgrade (`ml/`) — University Timetabler

This package implements a **data-first, optional, privacy-safe ML layer** on top of the existing OR-Tools CP-SAT + Simulated Annealing timetable engine.

## Core Design Guarantees

1. **Hard constraints are never weakened.** OR-Tools CP-SAT (`solver/cp_sat_solver.py`) and the independent verifier (`solver/validator.py`) still enforce all 10 hard rules unchanged.
2. **All ML features are OFF by default** (`ml_settings` flags default to `0`). When disabled, missing, corrupt, or incompatible, the app falls back transparently to deterministic database values and rule-based preferences.
3. **Training never runs inside Flask web requests.** Uploading files in the Admin ML Data Center (`/admin/ml/datasets`) inspects, profiles, maps, validates, and stores datasets privately — model training is strictly manual via the local CLI (`python -m ml.cli`).
4. **No fake artifacts or synthetic institutional data.** Models remain `NO_DATA` / `NOT_TRAINED` until real institutional or OULAD datasets pass sufficiency gates and the owner trains them locally.
5. **No external transmission of raw data.** Institutional and student datasets are never sent to Claude (`ai_assistant.py`) or any external API.

---

## Architecture Overview

| Module | Model Key | Task Type | Target | Integration Point |
|---|---|---|---|---|
| **Module A** | `enrollment` | Regression | `actual_enrolled` | `solver/problem.py` (`Requirement.students` room-capacity planning with safety buffer + confirmed-registration floor + admin overrides in `/admin/generate`) |
| **Module B** | `student-risk` | Binary Classification | `withdrawn` (`final_result == "Withdrawn"` on OULAD, early-window `date <= cutoff_days`) | Admin-only aggregate academic-support analytics in `/admin/ml` (never linked to physical attendance or punishment) |
| **Module C** | `teacher-preference` | Binary Classification | `preference_label` (explicit faculty feedback from `/teacher/slot-feedback` or uploaded surveys) | Soft-penalty-only scoring in `solver/objective.py` & `solver/simulated_annealing.py` |
| **Module D** | `attendance` | Regression | `present_count` (strictly `verification_status == 'verified'`) | Room-utilisation analytics in `/admin/ml` — hard invariant `required_room_capacity >= enrolled_count` |

### Package Layout

```text
ml/
  config.py                 Paths, limits, sufficiency gates, model metadata, feature flags
  cli.py                    Standalone local CLI (inspect-uploads, validate-data, readiness, preprocess, train, evaluate, status)
  data/
    schemas.py              Canonical schemas, fuzzy column matcher, PII detector, task recommender
    ingestion.py            Magic-byte validation, encoding/delimiter detection, Excel sheets, Zip-Slip safe unzip, fault-isolated batch ingestion
    joins.py                Cardinality detection (1:1, 1:N, N:1, M:N), overlap checks, safe_merge_frames
    cleaning.py             Task-specific cleaning & validation (never imputes targets)
    oulad.py                Memory-safe chunked early-window OULAD builder + leakage assertion
    readiness.py            Manifest persistence, per-model readiness & staleness evaluation
  features/
    pipelines.py            Adaptive feature selection + sklearn ColumnTransformer builders + inference schema validation
  evaluation/
    metrics.py              Chronological/group splits, MAE/RMSE/R²/ROC-AUC/PR-AUC/F1/Brier, calibration & error plots
  training/
    trainer.py              Controlled AutoML (baseline comparison + bounded CV strictly inside train split) + artifact serialization
  services/
    registry.py             Feature flags, teacher pseudonymisation, safe artifact loader
    enrollment.py           Module A inference with safety buffer, confirmed floor, proportional section allocation & overrides
    teacher_preference.py   Module C soft-penalty inference with rule fallback
    attendance.py           Module D room-utilisation analytics with capacity floor invariant
    student_risk.py         Module B aggregate OULAD support analytics loader
  artifacts/                Trained .joblib + metadata.json + plots (git-ignored except .gitkeep)
```

---

## Private Storage & Remote Deployment Note

- Raw uploaded institutional files are stored privately under `instance/ml_uploads/<batch_uid>/raw/` (never under `static/` and excluded from Git).
- Non-sensitive manifests (filenames, SHA-256 hashes, confirmed column mappings, join config, validation summary — **zero raw rows or PII**) are written to `datasets/uploads_manifest/<batch_uid>.json`.
- **Single-machine (local / same server):** The Flask app and `python -m ml.cli` read the exact same `instance/ml_uploads/` and `datasets/uploads_manifest/` directories directly.
- **Remote web host + separate local training laptop:** If you host the Flask app on a remote server and train on a local workstation, copy or sync the private `instance/ml_uploads/` and `datasets/uploads_manifest/` folders over an encrypted channel (e.g., `scp`/`rsync` or private object storage), run `python -m ml.cli train ...` locally, and then deploy only the validated `ml/artifacts/<model>/` folder back to the server.

---

## Local Windows PowerShell CLI Commands

### 1. Install ML Dependencies (One-Time Setup)

```powershell
cd "e:\MINI PROJECT\university_timetabler"
pip install -r requirements.txt
```

*(For optional Parquet uploads, also install `pip install pyarrow`.)*

### 2. Inspect Uploaded Batches & Model Readiness (Read-Only)

```powershell
python -m ml.cli inspect-uploads
python -m ml.cli validate-data
python -m ml.cli readiness
python -m ml.cli status
```

### 3. Preprocess Ready Datasets (No Training Yet)

```powershell
python -m ml.cli preprocess --all
# Or a single model:
python -m ml.cli preprocess --model student-risk --cutoff-days 30
```

### 4. Train Models Locally (Run Manually When Ready)

```powershell
# Train OULAD early-window student engagement risk model (ready immediately with datasets/raw/oulad/)
python -m ml.cli train --model student-risk --cutoff-days 30

# Train institutional models after uploading & confirming column mappings in /admin/ml/datasets
python -m ml.cli train --model enrollment
python -m ml.cli train --model teacher-preference
python -m ml.cli train --model attendance

# Or train all models currently READY_TO_TRAIN / READY_WITH_WARNINGS (skips unready ones safely)
python -m ml.cli train --all-ready
```

### 5. Evaluate Trained Artifacts

```powershell
python -m ml.cli evaluate --model student-risk
python -m ml.cli evaluate --model enrollment
python -m ml.cli evaluate --model teacher-preference
python -m ml.cli evaluate --model attendance
```

---

## Dataset Attribution

- **OULAD (Open University Learning Analytics Dataset):** Kuzilek, J., Hlosta, M., & Zdrahal, Z. (2017), *Scientific Data*, 4, 170171. License: **CC BY 4.0**. Used exclusively for Module B (early-window engagement & withdrawal support risk).
- **UCI Student Performance (`student-mat.csv`, `student-por.csv`):** Cortez, P., & Silva, A. (2008). Reference/research only; not used for university physical attendance.
- **AISHE Final Report 2023-24:** Ministry of Education, Government of India. Macro higher-education benchmarks only.
