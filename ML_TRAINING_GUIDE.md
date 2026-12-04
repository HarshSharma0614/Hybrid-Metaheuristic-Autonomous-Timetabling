# University Timetabler — All-4-Models Local ML Training Guide

All **four** Machine Learning models are **`READY_TO_TRAIN`** out of the box using the existing public OULAD dataset (`datasets/raw/oulad/`, source `PUBLIC_OULAD`) and the three supplied synthetic datasets (`datasets/synthetic/`, source `SYNTHETIC_DATA`). When real institutional datasets are later uploaded through **Admin → ML Data Center** (`/admin/ml/datasets`), they automatically take priority (`INSTITUTIONAL_REAL`).

---

## 1. All Four Models & Dataset Sources

| Model Key | Module | Task | Source Label | Dataset Location | Validated Rows |
|---|---|---|---|---|---:|
| `student-risk` | Module B | Binary Classification (`is_withdrawn`) | `PUBLIC_OULAD` | `datasets/raw/oulad/` | `32,593` |
| `enrollment` | Module A | Regression (`actual_enrolled`) | `SYNTHETIC_DATA` | `datasets/synthetic/enrollment_history_synthetic.csv` | `540` |
| `teacher-preference` | Module C | Binary Classification (`preference_label`) | `SYNTHETIC_DATA` | `datasets/synthetic/teacher_slot_feedback_synthetic.csv` | `7,200` |
| `attendance` | Module D | Regression (`present_count`) | `SYNTHETIC_DATA` | `datasets/synthetic/attendance_sessions_synthetic.csv` | `1,080` |

### Key Safeguards
- **Provenance transparency:** Every dataset and saved model metadata file explicitly records `data_provenance` (`PUBLIC_OULAD`, `SYNTHETIC_DATA`, or `INSTITUTIONAL_REAL`). Synthetic attendance preserves `verification_status='synthetic'` honestly (never relabelled `'verified'`).
- **Leakage & Fairness:** OULAD uses inclusive days `0–14` (`early_active_days <= 15`) and excludes `date_unregistration`, `final_result`, and sensitive demographic attributes (`gender`, `region`, `highest_education`, `imd_band`, `age_band`, `disability`).
- **Staleness Protection:** Changing any dataset byte, column mapping, exclusion, merge config, cutoff, or feature spec changes the SHA-256 content fingerprint and marks outdated models `RETRAINING_REQUIRED`.
- **Hard Scheduling Constraints Sacred:** OR-Tools CP-SAT and the independent validator (`solver/validator.py`) always enforce all 10 hard rules (0 violations).

---

## 2. One-Time Local Windows Setup (PowerShell)

```powershell
cd "e:\MINI PROJECT\university_timetabler"

python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

*(Optional: install `pip install pyarrow>=14.0` only if uploading `.parquet` files.)*

---

## 3. Check All 4 Models Are `READY_TO_TRAIN` (Read-Only, Zero Training)

```powershell
.\check_ml_data.bat
```

Expected output: all 4 models (`student-risk`, `enrollment`, `teacher-preference`, `attendance`) report **`READY_TO_TRAIN`** (`ready_count=4`, `trained_count=0`).

---

## 4. Train All 4 Models Locally in ONE Command

Run this manually on your computer:

```powershell
.\train_ml.bat
```

This runs fault-isolated preprocessing, baseline vs candidate algorithm comparison with bounded cross-validation, held-out evaluation, plot generation, and artifact saving under `ml\artifacts\<model_key>\`.

### Optional Single-Model & Evaluation Commands
```powershell
python -m ml.cli train --model student-risk --cutoff-days 14
python -m ml.cli train --model enrollment
python -m ml.cli train --model teacher-preference
python -m ml.cli train --model attendance

python -m ml.cli evaluate --model student-risk
python -m ml.cli evaluate --model enrollment
python -m ml.cli evaluate --model teacher-preference
python -m ml.cli evaluate --model attendance
```

---

## 5. Launch the Website After Training

```powershell
cd "e:\MINI PROJECT\university_timetabler"
.\venv\Scripts\Activate.ps1

$env:SECRET_KEY = (python -c "import secrets; print(secrets.token_hex(32))")
python app.py
```

1. Open `http://127.0.0.1:5000` and sign in as **Administrator**.
2. Visit **ML Intelligence** (`/admin/ml`) to inspect real held-out metrics, confusion matrices, feature importance, evaluation charts, and `PUBLIC_OULAD` / `SYNTHETIC_DATA` / `INSTITUTIONAL_REAL` badges.
3. Enable desired ML flags in `/admin/ml`, test in **Timetable Smoke Test** (`/admin/ml/demo-preview`), or run **Generate Timetable** (`/admin/generate`).
