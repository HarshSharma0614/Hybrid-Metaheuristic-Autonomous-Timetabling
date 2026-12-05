"""
routes/admin_ml.py - Admin-only ML Intelligence Center and Multi-File ML Data Center.

Routes (all protected by admin_bp.before_request -> admin role required):
    /admin/ml                               ML Intelligence Center & readiness dashboard
    /admin/ml/flags                         Update ML feature flags & safety buffer (POST)
    /admin/ml/readiness.json                Download JSON readiness & validation report
    /admin/ml/templates/<filename>          Download blank UTF-8 CSV template
    /admin/ml/datasets                      ML Data Center: upload 1..N files & manage batches
    /admin/ml/datasets/upload               Ingest multi-file upload batch (POST, never trains!)
    /admin/ml/datasets/<batch_uid>          Visual inspection, sheet, join & mapping wizard
    /admin/ml/datasets/<batch_uid>/sheet    Select Excel sheet & re-profile (POST)
    /admin/ml/datasets/<batch_uid>/join     Confirm multi-file join or keep-separate (POST)
    /admin/ml/datasets/<batch_uid>/mapping  Confirm column mapping & run validation (POST)
    /admin/ml/datasets/<batch_uid>/delete   Delete uploaded batch & raw private files (POST)

Strict rules:
- NEVER runs model training from web requests.
- Raw uploaded files stay in private `instance/ml_uploads/<batch_uid>/raw/` (never `static/`).
- Audit logs record metadata only — never raw uploaded rows or PII values.
"""
import gc
import json
import secrets
import shutil
from pathlib import Path

import pandas as pd
from flask import (
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user

from audit import record
from extensions import db
from models import MLDatasetBatch, MLDatasetFile, TeacherSlotFeedback
from models.models import utc_now
from routes.admin import admin_bp
from solver.cp_sat_solver import solve
from solver.objective import evaluate, load_weights
from solver.precheck import has_errors, run_precheck
from solver.problem import apply_ml_planning, load_problem
from solver.simulated_annealing import anneal
from solver.validator import validate

from ml.config import (
    MAX_BATCH_FILES,
    MAX_FILE_SIZE_BYTES,
    MODEL_KEYS,
    MODEL_META,
    PRIVATE_UPLOADS_DIR,
    TEMPLATES_DIR,
    resolve_artifacts_root,
)
from ml.data.ingestion import (
    IngestionError,
    ingest_upload_batch,
    load_dataframe,
    profile_dataframe,
)
from ml.data.joins import propose_join_candidates, safe_merge_frames
from ml.data.readiness import (
    delete_batch_manifest,
    evaluate_batch_files_separately,
    full_readiness_report,
    load_task_dataframe_from_batch,
    write_batch_manifest,
)
from ml.data.schemas import (
    TASK_SCHEMAS,
    detect_pii_columns,
    recommend_task_from_columns,
    suggest_column_mappings,
)
from ml.services.attendance import forecast_session_attendance
from ml.services.enrollment import preview_enrollment_forecasts
from ml.services.registry import get_ml_flags, set_ml_flag
from ml.services.student_risk import load_aggregate_risk_analytics

ALLOWED_TEMPLATES = {
    "enrollment_history_template.csv",
    "teacher_slot_feedback_template.csv",
    "attendance_sessions_template.csv",
}

ALLOWED_PLOT_FILES = {
    "confusion_matrix.png",
    "roc_pr_curves.png",
    "actual_vs_predicted.png",
    "residuals.png",
}

UPLOAD_TASK_CHOICES = [
    ("auto", "Not sure yet — inspect files and suggest task"),
    ("enrollment", "Module A: Historical Enrolment (Course / Section Headcounts)"),
    ("teacher-preference", "Module C: Faculty Slot Preference Feedback"),
    ("attendance", "Module D: Verified Session Attendance Logs"),
    ("student-risk", "Module B: Student Engagement / OULAD Risk Data"),
]


def _uploads_root() -> Path:
    custom = current_app.config.get("ML_PRIVATE_UPLOADS_DIR")
    return Path(custom) if custom else PRIVATE_UPLOADS_DIR


def _manifests_root() -> Path | None:
    custom = current_app.config.get("ML_MANIFESTS_DIR")
    return Path(custom) if custom else None


def _artifacts_root() -> Path | None:
    custom = current_app.config.get("ML_ARTIFACTS_DIR")
    return Path(custom) if custom else None


def _db_teacher_feedback_df() -> pd.DataFrame | None:
    rows = TeacherSlotFeedback.query.order_by(TeacherSlotFeedback.created_at.desc()).all()
    if not rows:
        return None
    data = [
        {
            "teacher_ref": r.teacher_ref,
            "academic_year": r.academic_year,
            "term": r.term,
            "day_of_week": r.day_of_week,
            "period_index": r.period_index,
            "start_minute": r.start_minute if r.start_minute is not None else "",
            "preference_label": r.preference_label,
            "preference_rating": r.preference_rating if r.preference_rating is not None else "",
            "feedback_source": r.feedback_source,
        }
        for r in rows
    ]
    return pd.DataFrame(data)


def _sync_batch_manifest(batch: MLDatasetBatch) -> dict:
    """Build and persist the non-sensitive JSON manifest shared with the local CLI."""
    mappings_blob = batch.get_mapping()
    excluded_map = {}
    clean_mappings = {}
    for tkey, cfg in mappings_blob.items():
        if isinstance(cfg, dict):
            clean_mappings[tkey] = {
                "confirmed": bool(cfg.get("confirmed", False)),
                "columns": dict(cfg.get("columns") or {}),
            }
            if cfg.get("excluded_columns"):
                excluded_map[tkey] = list(cfg["excluded_columns"])

    tasks = [t.strip() for t in (batch.intended_tasks or "").split(",") if t.strip() and t.strip() != "auto"]
    for tkey in clean_mappings:
        if tkey not in tasks:
            tasks.append(tkey)

    manifest = {
        "batch_uid": batch.batch_uid,
        "title": batch.title,
        "description": batch.description or "",
        "intended_tasks": tasks,
        "status": batch.status,
        "fingerprint": batch.fingerprint or batch.batch_uid,
        "uploaded_by": batch.uploaded_by_name,
        "created_at": batch.created_at.isoformat(timespec="seconds") if batch.created_at else None,
        "updated_at": utc_now().isoformat(timespec="seconds"),
        "is_deleted": bool(batch.is_deleted),
        "files": [
            {
                "original_filename": f.original_filename,
                "stored_filename": f.stored_filename,
                "file_format": f.file_format,
                "file_size_bytes": f.file_size_bytes,
                "sha256": f.sha256,
                "selected_sheet": f.selected_sheet,
                "status": f.status,
                "error_message": f.error_message,
                "row_count": f.row_count,
                "col_count": f.col_count,
            }
            for f in batch.files
        ],
        "mappings": clean_mappings,
        "excluded_columns": excluded_map,
        "join_config": batch.get_join_config(),
    }
    write_batch_manifest(batch.batch_uid, manifest, manifests_dir=_manifests_root())
    return manifest


def _load_batch_frames(batch: MLDatasetBatch) -> list[tuple[str, pd.DataFrame]]:
    raw_dir = _uploads_root() / batch.batch_uid / "raw"
    frames = []
    for f in batch.files:
        if f.status != "INSPECTED" or not f.stored_filename:
            continue
        fpath = raw_dir / f.stored_filename
        if not fpath.exists():
            continue
        try:
            df, _ = load_dataframe(fpath, f.file_format, sheet_name=f.selected_sheet)
            frames.append((f.original_filename, df))
        except Exception:
            continue
    return frames


def _working_columns_for_batch(batch: MLDatasetBatch, task: str) -> tuple[list[str], str | None]:
    """Return available columns after applying any confirmed join/primary-file choice."""
    frames = _load_batch_frames(batch)
    if not frames:
        return [], "No valid inspected files available in this batch."

    frames_by_name = dict(frames)
    jcfg = (batch.get_join_config() or {}).get(task) or batch.get_join_config() or {}
    if jcfg.get("mode") == "merge" and jcfg.get("left_file") in frames_by_name and jcfg.get("right_file") in frames_by_name:
        try:
            merged, _ = safe_merge_frames(
                frames_by_name[jcfg["left_file"]],
                frames_by_name[jcfg["right_file"]],
                jcfg["left_key"],
                jcfg["right_key"],
                how=jcfg.get("how", "left"),
                allow_many_to_many=bool(jcfg.get("allow_many_to_many", False)),
            )
            return list(merged.columns), None
        except ValueError as exc:
            return list(frames[0][1].columns), str(exc)
    if jcfg.get("primary_file") in frames_by_name:
        return list(frames_by_name[jcfg["primary_file"]].columns), None

    # Union of columns preserving order
    cols = []
    for _, df in frames:
        for c in df.columns:
            if c not in cols:
                cols.append(c)
    return cols, None


# ------------------------------------------------------------------ ML Intelligence Center
@admin_bp.route("/ml")
def ml_center():
    flags = get_ml_flags()
    req_mode = (request.args.get("mode") or "default").strip().lower()
    active_mode = req_mode if req_mode in ("default", "real_only") else "default"

    db_fb_df = _db_teacher_feedback_df()
    report = full_readiness_report(
        mode=active_mode,
        manifests_dir=_manifests_root(),
        uploads_root=_uploads_root(),
        artifacts_dir=_artifacts_root(),
        db_feedback_df=db_fb_df,
    )

    run_log = None
    log_path = resolve_artifacts_root(mode=active_mode, artifacts_dir=_artifacts_root()) / "training_run_log.json"
    if log_path.exists():
        try:
            run_log = json.loads(log_path.read_text(encoding="utf-8"))
        except Exception:
            run_log = None

    risk_analytics = load_aggregate_risk_analytics(artifacts_dir=_artifacts_root(), mode=active_mode)

    try:
        buf_pct = max(0.0, min(50.0, float(flags.get("ml_enrollment_buffer_pct", "10") or 10)))
    except (TypeError, ValueError):
        buf_pct = 10.0

    problem = load_problem()
    enr_preview = preview_enrollment_forecasts(
        problem,
        enabled=(flags.get("ml_enrollment_enabled") == "1"),
        buffer_pct=buf_pct,
        artifacts_dir=_artifacts_root(),
        mode=active_mode,
    )
    att_enabled = flags.get("ml_attendance_enabled") == "1"
    att_items = []
    att_ml_used = False
    att_reason = None
    for r in problem.requirements[:10]:
        course = problem.courses[r.course_id]
        sec = problem.sections[r.section_id]
        res = forecast_session_attendance(
            enrolled_count=r.students,
            session_features={
                "course_code": course.code,
                "section_code": sec.label,
                "course_type": course.room_type,
            },
            enabled=att_enabled,
            artifacts_dir=_artifacts_root(),
            mode=active_mode,
        )
        att_ml_used = att_ml_used or bool(res.get("ml_used"))
        if not att_reason and res.get("fallback_reason"):
            att_reason = res.get("fallback_reason")
        att_items.append({
            "course_code": course.code,
            "section_label": sec.label,
            **res,
        })
    att_preview = {
        "ml_used": att_ml_used,
        "fallback_reason": None if att_ml_used else (att_reason or "ML attendance analytics is disabled."),
        "items": att_items,
    }

    batches = (
        MLDatasetBatch.query.filter_by(is_deleted=False)
        .order_by(MLDatasetBatch.created_at.desc())
        .limit(8)
        .all()
    )
    feedback_count = TeacherSlotFeedback.query.count()

    return render_template(
        "admin/ml_center.html",
        active_mode=active_mode,
        report=report,
        run_log=run_log,
        model_keys=MODEL_KEYS,
        flags=flags,
        risk_analytics=risk_analytics,
        enr_preview=enr_preview,
        att_preview=att_preview,
        batches=batches,
        feedback_count=feedback_count,
    )


@admin_bp.route("/ml/flags", methods=["POST"])
def ml_update_flags():
    enr_on = request.form.get("ml_enrollment_enabled") == "1"
    tp_on = request.form.get("ml_teacher_pref_enabled") == "1"
    risk_on = request.form.get("ml_student_risk_enabled") == "1"
    att_on = request.form.get("ml_attendance_enabled") == "1"
    demo_on = request.form.get("ml_demo_mode_enabled") == "1"

    buf_raw = request.form.get("ml_enrollment_buffer_pct", "10").strip()
    try:
        buf_val = max(0, min(50, int(float(buf_raw))))
    except ValueError:
        buf_val = 10

    set_ml_flag("ml_enrollment_enabled", "1" if enr_on else "0")
    set_ml_flag("ml_teacher_pref_enabled", "1" if tp_on else "0")
    set_ml_flag("ml_student_risk_enabled", "1" if risk_on else "0")
    set_ml_flag("ml_attendance_enabled", "1" if att_on else "0")
    set_ml_flag("ml_demo_mode_enabled", "1" if demo_on else "0")
    set_ml_flag("ml_enrollment_buffer_pct", str(buf_val))

    record(
        "update",
        "form",
        "ml_settings",
        "ML Feature Flags",
        summary=(
            f"enrolment={int(enr_on)}, teacher_pref={int(tp_on)}, risk={int(risk_on)}, "
            f"attendance={int(att_on)}, demo_mode={int(demo_on)}, buffer={buf_val}%"
        ),
    )
    db.session.commit()
    flash("ML feature flags and demo-mode switch updated.", "success")
    return redirect(url_for("admin.ml_center"))


@admin_bp.route("/ml/demo-preview", methods=["GET", "POST"])
def ml_demo_preview():
    """
    Isolated IN-MEMORY TIMETABLE PREVIEW / SMOKE TEST.
    - Runs strictly in memory using trained artifacts in `ml/artifacts/`.
    - NEVER creates a Generation row, NEVER writes TimetableEntry rows, and has NO publish action.
    - Compares Baseline (ML OFF) vs ML ON and verifies 0 hard-constraint violations.
    """
    flags = get_ml_flags()
    demo_report = full_readiness_report(mode="default", artifacts_dir=_artifacts_root())
    risk_analytics = load_aggregate_risk_analytics(artifacts_dir=_artifacts_root(), mode="default")
    smoke = None

    if request.method == "POST":
        buf = float(flags.get("ml_enrollment_buffer_pct", "10") or 10)
        p_base = load_problem()
        p_demo = load_problem()

        base_issues = run_precheck(p_base)
        if has_errors(base_issues) or not p_base.requirements:
            smoke = {
                "ran": False,
                "error": "Current scheduling master data has pre-check errors or no requirements; fix master data before running a preview.",
            }
        else:
            try:
                ml_audit = apply_ml_planning(
                    p_demo,
                    {
                        "mode": "demo",
                        "allow_demo": True,
                        "use_ml_enrollment": True,
                        "use_ml_teacher_pref": True,
                        "enrollment_buffer_pct": buf,
                        "artifacts_dir": _artifacts_root(),
                    },
                )
                weights = load_weights()

                res_base = solve(p_base, time_limit=10, seed=42, workers=1)
                res_demo = solve(p_demo, time_limit=10, seed=42, workers=1)

                base_eval = demo_eval = None
                base_viols = demo_viols = []
                changed_rooms = 0
                changed_headcounts = []

                base_req_map = {(r.course_id, r.section_id): r.students for r in p_base.requirements}
                for r in p_demo.requirements:
                    b_stud = base_req_map.get((r.course_id, r.section_id), r.students)
                    if r.students != b_stud:
                        changed_headcounts.append({
                            "course": p_demo.courses[r.course_id].code,
                            "section": p_demo.sections[r.section_id].label,
                            "confirmed": b_stud,
                            "demo_planned": r.students,
                        })

                if res_base.outcome == "solved":
                    ann_base = anneal(p_base, res_base.assignments, weights, iterations=2500, time_limit=4, seed=42)
                    base_viols, _ = validate(p_base, ann_base.assignments)
                    base_eval = evaluate(p_base, ann_base.assignments, weights)
                    base_rooms = {(a.course_id, a.section_id): a.room_id for a in ann_base.assignments}
                else:
                    base_rooms = {}

                if res_demo.outcome == "solved":
                    ann_demo = anneal(p_demo, res_demo.assignments, weights, iterations=2500, time_limit=4, seed=42)
                    demo_viols, _ = validate(p_demo, ann_demo.assignments)
                    demo_eval = evaluate(p_demo, ann_demo.assignments, weights)
                    demo_rooms = {(a.course_id, a.section_id): a.room_id for a in ann_demo.assignments}
                    changed_rooms = sum(1 for k, rid in demo_rooms.items() if base_rooms.get(k) != rid)

                att_items = []
                for r in p_demo.requirements[:10]:
                    course = p_demo.courses[r.course_id]
                    sec = p_demo.sections[r.section_id]
                    att_res = forecast_session_attendance(
                        enrolled_count=r.students,
                        session_features={"course_code": course.code, "section_code": sec.label, "course_type": course.room_type},
                        enabled=True,
                        artifacts_dir=_artifacts_root(),
                        mode="demo",
                        allow_demo=True,
                    )
                    att_items.append({"course": course.code, "section": sec.label, **att_res})

                smoke = {
                    "ran": True,
                    "ml_audit": ml_audit,
                    "base_outcome": res_base.outcome,
                    "demo_outcome": res_demo.outcome,
                    "base_violations": len(base_viols),
                    "demo_violations": len(demo_viols),
                    "base_soft": round(base_eval.total, 2) if base_eval else None,
                    "demo_soft": round(demo_eval.total, 2) if demo_eval else None,
                    "changed_headcounts": changed_headcounts[:20],
                    "changed_rooms": changed_rooms,
                    "attendance_preview": att_items,
                }
            except MemoryError:
                smoke = {
                    "ran": False,
                    "error": "Demo preview hit the 512 MB memory limit of Render Free. Wait a moment and retry.",
                }
            finally:
                gc.collect()

    return render_template(
        "admin/ml_demo_preview.html",
        demo_report=demo_report,
        risk_analytics=risk_analytics,
        flags=flags,
        smoke=smoke,
    )


@admin_bp.route("/ml/readiness.json")
def ml_readiness_json():
    mode = (request.args.get("mode") or "default").strip().lower()
    if mode not in ("default", "real_only", "demo"):
        mode = "default"
    report = full_readiness_report(
        mode=mode,
        manifests_dir=_manifests_root(),
        uploads_root=_uploads_root(),
        artifacts_dir=_artifacts_root(),
        db_feedback_df=_db_teacher_feedback_df(),
    )
    payload = json.dumps(report, indent=2, default=str)
    return Response(
        payload,
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=ml_readiness_report.json"},
    )


@admin_bp.route("/ml/templates/<path:filename>")
def ml_download_template(filename):
    if filename not in ALLOWED_TEMPLATES:
        abort(404)
    target = (TEMPLATES_DIR / filename).resolve()
    if not target.exists() or target.parent != TEMPLATES_DIR.resolve():
        abort(404)
    return send_file(target, as_attachment=True, download_name=filename, mimetype="text/csv")


@admin_bp.route("/ml/plots/<model_key>/<plot_name>")
def ml_artifact_plot(model_key, plot_name):
    """Serve genuine saved evaluation plots (confusion matrix, regression charts) for trained models only."""
    if model_key not in MODEL_KEYS or plot_name not in ALLOWED_PLOT_FILES:
        abort(404)
    mode = (request.args.get("mode") or "default").strip().lower()
    base = resolve_artifacts_root(mode=mode, artifacts_dir=_artifacts_root()) / model_key
    target = (base / plot_name).resolve()
    if not target.exists() or target.parent != base.resolve():
        abort(404)
    return send_file(target, mimetype="image/png")


# ------------------------------------------------------------------ ML Data Center
@admin_bp.route("/ml/datasets")
def ml_datasets():
    batches = (
        MLDatasetBatch.query.filter_by(is_deleted=False)
        .order_by(MLDatasetBatch.created_at.desc())
        .all()
    )
    report = full_readiness_report(
        manifests_dir=_manifests_root(),
        uploads_root=_uploads_root(),
        artifacts_dir=_artifacts_root(),
        db_feedback_df=_db_teacher_feedback_df(),
    )
    return render_template(
        "admin/ml_datasets.html",
        batches=batches,
        report=report,
        task_choices=UPLOAD_TASK_CHOICES,
        task_schemas=TASK_SCHEMAS,
        model_meta=MODEL_META,
        max_files=current_app.config.get("ML_MAX_BATCH_FILES", MAX_BATCH_FILES),
        max_file_mb=round(current_app.config.get("ML_MAX_FILE_BYTES", MAX_FILE_SIZE_BYTES) / (1024 * 1024)),
    )


@admin_bp.route("/ml/datasets/upload", methods=["POST"])
def ml_datasets_upload():
    uploaded = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploaded:
        flash("Select at least one tabular file (.csv, .tsv, .xlsx, .xls, .json, .parquet, or .zip).", "danger")
        return redirect(url_for("admin.ml_datasets"))

    max_files = current_app.config.get("ML_MAX_BATCH_FILES", MAX_BATCH_FILES)
    if len(uploaded) > max_files:
        flash(f"Too many files in one upload batch (maximum {max_files}).", "danger")
        return redirect(url_for("admin.ml_datasets"))

    title = (request.form.get("title") or "").strip()[:160]
    if not title:
        title = uploaded[0].filename[:120] if len(uploaded) == 1 else f"Dataset Batch ({len(uploaded)} files)"
    description = (request.form.get("description") or "").strip()[:500]
    intended_task = (request.form.get("intended_task") or "auto").strip()
    valid_tasks = {"auto", *MODEL_KEYS}
    if intended_task not in valid_tasks:
        intended_task = "auto"

    file_items = [(f.filename, f.read()) for f in uploaded]
    batch_uid = f"batch_{utc_now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
    max_file_bytes = current_app.config.get("ML_MAX_FILE_BYTES", MAX_FILE_SIZE_BYTES)

    try:
        result = ingest_upload_batch(
            file_items,
            batch_uid=batch_uid,
            storage_root=_uploads_root(),
            max_file_bytes=max_file_bytes,
        )
    except IngestionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.ml_datasets"))

    # If user picked 'auto', inspect detected columns and recommend the closest task
    resolved_task = intended_task
    if resolved_task == "auto":
        all_cols = []
        for fmeta in result["files"]:
            if fmeta["status"] == "INSPECTED":
                for col_item in fmeta["profile"].get("columns", []):
                    all_cols.append(col_item["name"] if isinstance(col_item, dict) else str(col_item))
        if all_cols:
            rec_info = recommend_task_from_columns(all_cols)
            if rec_info.get("recommended_task") in TASK_SCHEMAS:
                resolved_task = rec_info["recommended_task"]

    batch = MLDatasetBatch(
        batch_uid=batch_uid,
        title=title,
        description=description,
        intended_tasks=resolved_task,
        status=result["status"],
        uploaded_by_id=current_user.id,
        uploaded_by_name=current_user.name,
        fingerprint=result["fingerprint"],
    )
    db.session.add(batch)
    db.session.flush()

    for fmeta in result["files"]:
        db.session.add(
            MLDatasetFile(
                batch_id=batch.id,
                original_filename=fmeta["original_filename"][:200],
                stored_filename=fmeta.get("stored_filename", "")[:120],
                file_format=fmeta["file_format"][:20],
                file_size_bytes=int(fmeta.get("file_size_bytes", 0)),
                sha256=fmeta["sha256"],
                selected_sheet=fmeta.get("selected_sheet"),
                status=fmeta["status"],
                error_message=(fmeta.get("error_message") or "")[:500] or None,
                row_count=int(fmeta.get("row_count", 0)),
                col_count=int(fmeta.get("col_count", 0)),
                profile_json=json.dumps(fmeta.get("profile") or {}, default=str),
            )
        )

    db.session.flush()
    _sync_batch_manifest(batch)

    # Privacy-safe audit record: filenames/counts only, NEVER raw rows or PII
    record(
        "create",
        "import",
        "ml_dataset_batch",
        batch.title,
        summary=f"Uploaded {len(result['files'])} file(s): {result['valid_count']} inspected, {result['invalid_count']} invalid. Task={resolved_task}.",
    )
    db.session.commit()

    if result["valid_count"] == 0:
        flash("No valid tabular files could be parsed from this upload. Review the file errors below.", "warning")
    elif result["invalid_count"] > 0:
        flash(
            f"Inspected {result['valid_count']} valid file(s); {result['invalid_count']} file(s) had errors and were skipped safely.",
            "warning",
        )
    else:
        flash(
            f"Uploaded and profiled {result['valid_count']} file(s). Next: review column mappings and confirm before running local CLI training.",
            "success",
        )
    return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid))


@admin_bp.route("/ml/datasets/<batch_uid>")
def ml_batch_wizard(batch_uid):
    batch = MLDatasetBatch.query.filter_by(batch_uid=batch_uid, is_deleted=False).first()
    if batch is None:
        abort(404)

    active_task = (request.args.get("task") or "").strip()
    if active_task not in TASK_SCHEMAS:
        first_intended = (batch.intended_tasks or "").split(",")[0].strip()
        active_task = first_intended if first_intended in TASK_SCHEMAS else "enrollment"

    frames = _load_batch_frames(batch)
    join_proposals = propose_join_candidates(frames) if len(frames) >= 2 else []

    working_cols, join_error = _working_columns_for_batch(batch, active_task)
    pii_list = detect_pii_columns(working_cols)
    pii_detected = {item["column"]: item["reason"] for item in pii_list}
    suggestions = (
        suggest_column_mappings(active_task, working_cols)
        if working_cols
        else {"task": active_task, "fields": {}, "ambiguous_fields": [], "unmapped_source_columns": []}
    )
    task_recs = recommend_task_from_columns(working_cols) if working_cols else None

    saved_mappings = batch.get_mapping()
    saved_task_map = saved_mappings.get(active_task) or {}
    effective_map = {
        fname: finfo["source_column"]
        for fname, finfo in suggestions["fields"].items()
        if finfo.get("source_column")
    }
    if saved_task_map.get("columns"):
        effective_map.update(saved_task_map["columns"])
    excluded_cols = set(saved_task_map.get("excluded_columns") or [])
    # Default-suggest excluding detected PII columns if mapping not yet confirmed
    if not saved_task_map.get("confirmed"):
        excluded_cols |= set(pii_detected.keys())

    join_cfg_all = batch.get_join_config()
    active_join = join_cfg_all.get(active_task) or join_cfg_all or {"mode": "separate"}
    validation_summary = (batch.get_validation() or {}).get(active_task)
    manifest_snapshot = _sync_batch_manifest(batch)
    per_file_reports = evaluate_batch_files_separately(manifest_snapshot, active_task, uploads_root=_uploads_root())

    return render_template(
        "admin/ml_batch_wizard.html",
        batch=batch,
        files=batch.files,
        active_task=active_task,
        task_schema=TASK_SCHEMAS[active_task],
        model_keys=MODEL_KEYS,
        model_meta=MODEL_META,
        working_cols=working_cols,
        join_error=join_error,
        join_proposals=join_proposals,
        active_join=active_join,
        pii_detected=pii_detected,
        suggestions=suggestions,
        effective_map=effective_map,
        excluded_cols=excluded_cols,
        mapping_confirmed=bool(saved_task_map.get("confirmed")),
        task_recs=task_recs,
        validation_summary=validation_summary,
        per_file_reports=per_file_reports,
    )


@admin_bp.route("/ml/datasets/<batch_uid>/sheet", methods=["POST"])
def ml_batch_sheet(batch_uid):
    batch = MLDatasetBatch.query.filter_by(batch_uid=batch_uid, is_deleted=False).first()
    if batch is None:
        abort(404)
    file_id = request.form.get("file_id", type=int)
    sheet_name = (request.form.get("sheet_name") or "").strip()
    active_task = (request.form.get("task") or "enrollment").strip()

    frec = MLDatasetFile.query.filter_by(id=file_id, batch_id=batch.id).first()
    if frec is None or frec.file_format not in ("xlsx", "xls"):
        flash("Selected file is not an Excel workbook.", "danger")
        return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=active_task))

    fpath = _uploads_root() / batch.batch_uid / "raw" / frec.stored_filename
    try:
        df, meta = load_dataframe(fpath, frec.file_format, sheet_name=sheet_name)
        profile = profile_dataframe(df, meta)
        frec.selected_sheet = profile.get("selected_sheet") or sheet_name
        frec.row_count = profile["row_count"]
        frec.col_count = profile["col_count"]
        frec.set_profile(profile)
        batch.updated_at = utc_now()
        _sync_batch_manifest(batch)
        db.session.commit()
        flash(f"Switched '{frec.original_filename}' to sheet '{frec.selected_sheet}' ({frec.row_count} rows).", "success")
    except Exception as exc:
        flash(f"Could not load sheet '{sheet_name}': {exc}", "danger")
    return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=active_task))


@admin_bp.route("/ml/datasets/<batch_uid>/join", methods=["POST"])
def ml_batch_join(batch_uid):
    batch = MLDatasetBatch.query.filter_by(batch_uid=batch_uid, is_deleted=False).first()
    if batch is None:
        abort(404)

    task = (request.form.get("task") or "enrollment").strip()
    if task not in TASK_SCHEMAS:
        task = "enrollment"
    mode = (request.form.get("mode") or "separate").strip()
    confirm_merge = request.form.get("confirm_merge") == "1"
    jcfg_all = batch.get_join_config()

    if mode == "merge":
        if not confirm_merge:
            flash("Check the explicit confirmation box before merging multiple datasets.", "warning")
            return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))
        left_file = request.form.get("left_file", "").strip()
        right_file = request.form.get("right_file", "").strip()
        left_key = request.form.get("left_key", "").strip()
        right_key = request.form.get("right_key", "").strip()
        how = request.form.get("how", "left").strip()
        allow_m2m = request.form.get("allow_many_to_many") == "1"

        frames = dict(_load_batch_frames(batch))
        if left_file not in frames or right_file not in frames or left_file == right_file:
            flash("Select two distinct valid files to merge.", "danger")
            return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))
        try:
            merged, jstats = safe_merge_frames(
                frames[left_file],
                frames[right_file],
                left_key,
                right_key,
                how=how,
                allow_many_to_many=allow_m2m,
            )
        except ValueError as exc:
            flash(f"Join blocked: {exc}", "danger")
            return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))

        jcfg_all[task] = {
            "mode": "merge",
            "merge_type": "key_join",
            "confirmed": True,
            "left_file": left_file,
            "right_file": right_file,
            "left_key": left_key,
            "right_key": right_key,
            "how": how,
            "allow_many_to_many": allow_m2m,
            "cardinality": jstats["cardinality"],
            "output_rows": jstats["output_rows"],
        }
        flash(
            f"Confirmed {jstats['cardinality']} {how.upper()} join on '{left_key}' = '{right_key}' -> {len(merged)} rows.",
            "success",
        )
    elif mode == "merge_append":
        if not confirm_merge:
            flash("Check the explicit confirmation box before merging files with identical schemas.", "warning")
            return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))
        jcfg_all[task] = {
            "mode": "merge_append",
            "merge_type": "append",
            "confirmed": True,
        }
        flash("Configured identical-schema vertical merge (validated during mapping confirmation).", "success")
    elif mode == "single":
        primary_file = request.form.get("primary_file", "").strip()
        jcfg_all[task] = {"mode": "single", "primary_file": primary_file}
        flash(f"Selected '{primary_file}' as the primary file for {MODEL_META[task]['title']}.", "success")
    else:
        jcfg_all[task] = {"mode": "separate", "confirmed": False}
        flash("Files kept completely separate — each file is validated independently and never auto-concatenated.", "info")

    batch.set_join_config(jcfg_all)
    batch.updated_at = utc_now()
    _sync_batch_manifest(batch)
    db.session.commit()
    return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))


@admin_bp.route("/ml/datasets/<batch_uid>/mapping", methods=["POST"])
def ml_batch_mapping(batch_uid):
    batch = MLDatasetBatch.query.filter_by(batch_uid=batch_uid, is_deleted=False).first()
    if batch is None:
        abort(404)

    task = (request.form.get("task") or "enrollment").strip()
    if task not in TASK_SCHEMAS:
        flash("Invalid ML task selected.", "danger")
        return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid))

    schema_specs = TASK_SCHEMAS[task]
    col_map = {}
    for spec in schema_specs:
        src = (request.form.get(f"map_{spec.name}") or "").strip()
        if src:
            col_map[spec.name] = src

    excluded = [c.strip() for c in request.form.getlist("exclude_col") if c.strip()]

    mappings_all = batch.get_mapping()
    mappings_all[task] = {
        "confirmed": True,
        "columns": col_map,
        "excluded_columns": excluded,
        "confirmed_at": utc_now().isoformat(timespec="seconds"),
    }
    batch.set_mapping(mappings_all)

    # Ensure intended_tasks contains this confirmed task
    tasks = [t.strip() for t in (batch.intended_tasks or "").split(",") if t.strip() and t.strip() != "auto"]
    if task not in tasks:
        tasks.append(task)
    batch.intended_tasks = ",".join(tasks)
    batch.updated_at = utc_now()

    manifest = _sync_batch_manifest(batch)
    _, clean_rep = load_task_dataframe_from_batch(manifest, task, uploads_root=_uploads_root())

    val_all = batch.get_validation()
    val_all[task] = {
        "valid_rows": int(clean_rep.get("valid_rows", 0)),
        "raw_rows": int(clean_rep.get("input_rows", 0)),
        "excluded_rows": int(clean_rep.get("dropped_rows", 0)),
        "missing_required": list(clean_rep.get("missing_required") or []),
        "errors": list(clean_rep.get("errors") or []),
        "warnings": list(clean_rep.get("warnings") or []),
        "distinct_terms": int(clean_rep.get("distinct_terms", 0)),
        "distinct_courses": int(clean_rep.get("distinct_courses", 0)),
        "distinct_teachers": int(clean_rep.get("distinct_teachers", 0)),
        "validated_at": utc_now().isoformat(timespec="seconds"),
    }
    batch.set_validation(val_all)

    if clean_rep.get("missing_required") or clean_rep.get("errors"):
        batch.status = "MISSING_REQUIRED_FIELDS"
    elif int(clean_rep.get("valid_rows", 0)) == 0:
        batch.status = "INSUFFICIENT_DATA"
    else:
        batch.status = "VALIDATED"

    _sync_batch_manifest(batch)
    record(
        "update",
        "form",
        "ml_dataset_mapping",
        batch.title,
        summary=f"Confirmed {task} mapping ({len(col_map)} cols, {len(excluded)} excluded). Valid rows={clean_rep.get('valid_rows', 0)}.",
    )
    db.session.commit()

    if clean_rep.get("missing_required"):
        flash(
            f"Mapping saved, but required field(s) are still missing: {', '.join(clean_rep['missing_required'])}.",
            "warning",
        )
    elif clean_rep.get("errors"):
        flash(f"Mapping saved with validation issues: {clean_rep['errors'][0]}", "warning")
    else:
        flash(
            f"Mapping confirmed and validated for {MODEL_META[task]['title']} ({clean_rep.get('valid_rows', 0)} valid rows). "
            "Run the local CLI when ready to train.",
            "success",
        )
    return redirect(url_for("admin.ml_batch_wizard", batch_uid=batch.batch_uid, task=task))


@admin_bp.route("/ml/datasets/<batch_uid>/delete", methods=["POST"])
def ml_batch_delete(batch_uid):
    batch = MLDatasetBatch.query.filter_by(batch_uid=batch_uid, is_deleted=False).first()
    if batch is None:
        abort(404)

    batch_dir = (_uploads_root() / batch.batch_uid).resolve()
    root_resolved = _uploads_root().resolve()
    if batch_dir.exists() and root_resolved in batch_dir.parents:
        shutil.rmtree(batch_dir, ignore_errors=True)

    delete_batch_manifest(batch.batch_uid, manifests_dir=_manifests_root())
    batch.is_deleted = True
    batch.deleted_at = utc_now()
    batch.status = "DELETED"

    record("delete", "form", "ml_dataset_batch", batch.title, summary=f"Deleted ML dataset batch {batch.batch_uid}")
    db.session.commit()
    flash(f"Deleted dataset batch '{batch.title}' and removed all stored raw files.", "success")
    return redirect(url_for("admin.ml_datasets"))
