# Render Deployment Guide — University Timetabler (Single Web Service + SQLite + Persistent Disk)

This guide deploys the complete **University Timetabler** application on **Render** using a single Web Service with **Flask + Gunicorn + SQLite** and a **Render Persistent Disk** mounted at `/var/data` (no PostgreSQL, no Redis, no separate database service).

---

## 1. Persistent Disk Layout (`/var/data`)

All stateful runtime data is stored on the Render Persistent Disk mounted at `/var/data` so records, uploads, trained ML models, and generated reports survive restarts and redeployments:

| Data Type | Persistent Disk Path | Environment Variable |
|---|---|---|
| **SQLite Database** | `/var/data/database.db` | `SQLITE_DB_PATH` & `DATABASE_URL=sqlite:////var/data/database.db` |
| **Trained ML Artifacts** | `/var/data/ml/artifacts/` | `ML_ARTIFACTS_DIR=/var/data/ml/artifacts` |
| **Uploaded Datasets & Files** | `/var/data/uploads/` | `UPLOAD_FOLDER=/var/data/uploads` (`ml_datasets` & `manifests` subfolders) |
| **Generated Reports & Exports** | `/var/data/reports/` | `REPORTS_DIR=/var/data/reports` & `EXPORT_FOLDER=/var/data/reports` |

SQLite automatically enables `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, and `PRAGMA busy_timeout=15000` on every connection, paired with single-worker multi-threaded Gunicorn (`WEB_CONCURRENCY=1`, `GUNICORN_THREADS=4`, `GUNICORN_TIMEOUT=180`) to prevent multi-process write locks.

> **ML Provenance Protection:**
> `OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL=1` stays enforced in production. `PUBLIC_OULAD` and `SYNTHETIC_DATA` models are **blocked (`PROVENANCE_BLOCKED`) from official timetable generation** on `/admin/generate` and are accessible only for inspection in `/admin/ml` and isolated in-memory testing in `/admin/ml/demo-preview`.

---

## 2. Exact Render Dashboard Configuration

### Option A — One-Click Blueprint (`render.yaml`, Recommended)
1. Ensure your GitHub repository (`HarshSharma0614/Hybrid-Metaheuristic-Autonomous-Timetabling`) is **Private** and up to date on branch `main`.
2. Generate a strong 64-character `SECRET_KEY` locally (never commit it):
   ```powershell
   .\venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
   ```
3. Open [https://dashboard.render.com](https://dashboard.render.com) → **New + → Blueprint**.
4. Connect GitHub and select `HarshSharma0614/Hybrid-Metaheuristic-Autonomous-Timetabling` (branch: `main`).
5. Render reads `render.yaml` and automatically configures the Web Service, 2 GB Persistent Disk at `/var/data`, `/health` check, and all non-secret environment variables.
6. Because `SECRET_KEY` and `GEMINI_API_KEY` use `sync: false`, Render will prompt you for their values before creating the service — paste your generated `SECRET_KEY` (required) and your `GEMINI_API_KEY` (optional, for the AI Assistant).
7. Click **Apply** and wait for the build and `/health` check to turn **Live**.

### Option B — Manual Render Web Service Setup
- **Service Type:** Web Service
- **Runtime:** Python 3 (`PYTHON_VERSION=3.13.7`)
- **Branch:** `main`
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `gunicorn app:app`
- **Health Check Path:** `/health`
- **Instance Type:** Starter (required for Persistent Disk support; 512 MB RAM fits 1 Gunicorn worker cleanly)
- **Persistent Disk:** Name `timetabler-data`, Mount Path `/var/data`, Size `2 GB`

#### Environment Variables (Render Dashboard → Environment)
| Key | Value |
|---|---|
| `PYTHON_VERSION` | `3.13.7` |
| `APP_ENV` | `production` |
| `FLASK_DEBUG` | `0` |
| `SECRET_KEY` | `sync: false` — generate locally (`python -c "import secrets; print(secrets.token_hex(32))"`) and paste into Render Dashboard (never commit to Git) |
| `PERSISTENT_DATA_DIR` | `/var/data` |
| `RENDER_DISK_PATH` | `/var/data` |
| `SQLITE_DB_PATH` | `/var/data/database.db` |
| `DATABASE_URL` | `sqlite:////var/data/database.db` |
| `ML_ARTIFACTS_DIR` | `/var/data/ml/artifacts` |
| `UPLOAD_FOLDER` | `/var/data/uploads` |
| `ML_PRIVATE_UPLOADS_DIR` | `/var/data/uploads/ml_datasets` |
| `ML_MANIFESTS_DIR` | `/var/data/uploads/manifests` |
| `REPORTS_DIR` | `/var/data/reports` |
| `EXPORT_FOLDER` | `/var/data/reports` |
| `SESSION_COOKIE_SECURE` | `1` |
| `TRUST_PROXY_HEADERS` | `1` |
| `OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL` | `1` |
| `ALLOW_REGISTRATION` | `0` |
| `APP_TIMEZONE` | `Asia/Kolkata` |
| `WEB_CONCURRENCY` | `1` |
| `GUNICORN_THREADS` | `4` |
| `GUNICORN_TIMEOUT` | `180` |
| `GEMINI_API_KEY` | *(Optional — paste your Gemini API key directly in Render Environment)* |

---

## 3. Transfer Your Local SQLite Database & 4 Trained ML Models to `/var/data`

Your local `database.db` (1,059 records across 25 tables) and all 4 locally trained ML models (`ml/artifacts/`, 18 files, 29.59 MB raw) are packaged safely without modifying or retraining anything:

- **Combined bundle (DB + all 4 ML models):** `render_persistent_data_bundle.tar.gz` (~5.4 MB compressed, SHA-256 manifest included; regenerate anytime via `.\venv\Scripts\python.exe scripts\bundle_persistent_data.py`)
- **ML artifacts only bundle:** `ml_artifacts_bundle.tar.gz` (~5.36 MB compressed; regenerate anytime via `.\venv\Scripts\python.exe scripts\bundle_ml_artifacts.py`)

### Transfer Steps (One-Time Setup on Render)
1. Upload `render_persistent_data_bundle.tar.gz` to a **private temporary download URL** (e.g., private S3/R2/GCS presigned URL or private file link).
2. In **Render Dashboard → `university-timetabler` → Shell**, run:

```bash
python scripts/restore_persistent_data.py --url "PASTE_PRIVATE_BUNDLE_URL_HERE" --disk /var/data
```

*(Or if transferring via Render SSH/SCP, copy the archive to `/tmp/bundle.tar.gz` and run `python scripts/restore_persistent_data.py --archive /tmp/bundle.tar.gz --disk /var/data && rm /tmp/bundle.tar.gz`.)*

3. The script automatically:
   - Extracts `/var/data/database.db` (refuses to overwrite an existing production DB unless `--force-db` is passed) and all 18 files into `/var/data/ml/artifacts/`
   - Verifies every file's SHA-256 checksum
   - Runs SQLite `PRAGMA integrity_check`
   - Loads all 4 ML models (`student-risk`, `enrollment`, `teacher-preference`, `attendance`) to confirm runtime compatibility
4. Restart the service once from Render Dashboard (so SQLite WAL & app state open cleanly against the restored `/var/data/database.db`).

---

## 4. Verification After Deploy

1. `GET https://<your-app>.onrender.com/health` returns HTTP `200`:
   ```json
   {
     "database": "ok",
     "database_backend": "sqlite",
     "ml_artifacts_present": 4,
     "ml_models_total": 4,
     "status": "ok",
     "storage": "persistent"
   }
   ```
2. Home (`/`), Login (`/login`), Admin Dashboard (`/admin/dashboard`), Teacher Portal (`/teacher/dashboard`), and Student Portal (`/student/dashboard`) load over HTTPS with `Secure; HttpOnly; SameSite=Lax` cookies.
3. `/admin/ml` displays all 4 trained models with genuine metrics, confusion matrices, regression charts, and provenance badges (`PUBLIC_OULAD` / `SYNTHETIC_DATA`).
4. `/admin/ml/demo-preview` runs the isolated in-memory smoke preview with 0 hard-constraint violations without modifying `/var/data/database.db`.
5. `/admin/generate` blocks synthetic/public artifacts (`PROVENANCE_BLOCKED`) and generates valid timetables using deterministic DB counts with 0 hard violations.
6. Upload a dataset on `/admin/ml/datasets`, trigger a Render redeploy/restart, and confirm the uploaded batch, database records, and all 4 ML artifacts on `/var/data` remain intact.
