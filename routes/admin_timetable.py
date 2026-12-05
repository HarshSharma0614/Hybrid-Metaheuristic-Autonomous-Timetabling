"""
routes/admin_timetable.py - generate a timetable, watch progress, review the result.

    /admin/generate                    check the data and start a run
    /admin/generations                 history of all runs
    /admin/generations/<id>            progress while running, report when finished
    /admin/generations/<id>/status     JSON used by the progress animation
    /admin/generations/<id>/validate   re-check a saved timetable (POST)
    /admin/generations/<id>/delete     delete a run (POST)
"""
from datetime import date as ddate
from flask import (abort, current_app, flash, jsonify, redirect, render_template,
                   request, url_for)
from flask_login import current_user
from sqlalchemy.orm import joinedload

from extensions import db
from models import (DAYS, ConstraintSetting, Generation, Section, Teacher,
                    TimetableEntry)
from models.models import utc_now
from routes.admin import admin_bp
from routes.crud_helpers import as_int, clean_int
from solver.constraints import HARD_CONSTRAINTS
from solver.objective import SOFT_CONSTRAINTS, ensure_default_settings
from solver.precheck import has_errors, run_precheck
from solver.problem import load_problem
from solver.runner import (STAGES, active_run, create_generation, revalidate,
                           start_generation, transition_generation)
from ml.services.enrollment import preview_enrollment_forecasts
from ml.services.registry import get_ml_flags, load_trained_artifact


def weights_for_display():
    """[(name, weight or None if switched off)] for the summary on the Generate page."""
    ensure_default_settings()
    return [(s.name, s.weight if s.enabled else None)
            for s in ConstraintSetting.query.order_by(ConstraintSetting.id)]


def _safe_float_flag(flags, key, default=10.0, minimum=0.0, maximum=50.0):
    """Safely parse a numeric MLSetting flag without ever raising a 500."""
    raw = (flags or {}).get(key, default)
    try:
        val = float(raw if str(raw).strip() != "" else default)
    except (TypeError, ValueError):
        val = float(default)
    return max(minimum, min(maximum, val))


def _safe_artifact_status(model_key, require_institutional_real=True, artifacts_dir=None):
    """Load artifact readiness status for the Generate page without ever raising a 500."""
    try:
        est, meta, err = load_trained_artifact(
            model_key,
            artifacts_dir=artifacts_dir,
            allow_demo=not require_institutional_real,
            require_institutional_real=require_institutional_real,
            metadata_only=True,
        )
        meta = meta or {}
        return {
            "ok": est is not None,
            "model_version": meta.get("model_version"),
            "data_provenance": meta.get("data_provenance"),
            "blocked_by_provenance": bool(meta.get("blocked_by_provenance")) or (
                bool(err) and "PROVENANCE_BLOCKED" in str(err)
            ),
            "is_stale": bool(meta.get("is_stale")) or (bool(err) and "RETRAINING_REQUIRED" in str(err)),
            "reason": err,
        }
    except Exception as exc:
        current_app.logger.exception("Failed loading ML artifact '%s' on /admin/generate", model_key)
        return {
            "ok": False,
            "model_version": None,
            "data_provenance": None,
            "blocked_by_provenance": False,
            "is_stale": False,
            "reason": f"Artifact check failed safely ({type(exc).__name__}); using deterministic fallback.",
        }


@admin_bp.route("/generate", methods=["GET", "POST"])
def generate():
    problem = load_problem()
    issues = run_precheck(problem)
    blocked = has_errors(issues)
    running = active_run()
    max_limit = current_app.config["SOLVER_MAX_TIME_LIMIT"]
    require_real = bool(current_app.config.get("OFFICIAL_ML_REQUIRE_INSTITUTIONAL_REAL", True))
    artifacts_dir = current_app.config.get("ML_ARTIFACTS_DIR")

    ml_flags = get_ml_flags()
    default_buf = _safe_float_flag(ml_flags, "ml_enrollment_buffer_pct", default=10.0)
    enr_artifact = _safe_artifact_status(
        "enrollment", require_institutional_real=require_real, artifacts_dir=artifacts_dir
    )
    tp_artifact = _safe_artifact_status(
        "teacher-preference", require_institutional_real=require_real, artifacts_dir=artifacts_dir
    )

    settings = {
        "time_limit": current_app.config["SOLVER_DEFAULT_TIME_LIMIT"],
        "seed": 42,
        "optimize": True,
        "sa_iterations": 50000,
        "sa_time_limit": 30,
        "use_ml_enrollment": ml_flags.get("ml_enrollment_enabled") == "1",
        "use_ml_teacher_pref": ml_flags.get("ml_teacher_pref_enabled") == "1",
        "enrollment_buffer_pct": default_buf,
    }
    errors = {}
    enrollment_overrides = {}

    if request.method == "POST":
        use_ml_enr = request.form.get("use_ml_enrollment") == "1"
        use_ml_tp = request.form.get("use_ml_teacher_pref") == "1"
        buf_raw = request.form.get("enrollment_buffer_pct", str(default_buf)).strip()
        try:
            buf_val = max(0.0, min(50.0, float(buf_raw or default_buf)))
        except ValueError:
            buf_val = default_buf
            errors["enrollment_buffer_pct"] = "Enter a safety buffer between 0 and 50%."

        for key, val in request.form.items():
            if key.startswith("enr_override_") and val.strip():
                parts = key.split("_")
                if len(parts) == 4:
                    try:
                        cid, sid, ov = int(parts[2]), int(parts[3]), int(val.strip())
                        if ov >= 0:
                            enrollment_overrides[(cid, sid)] = ov
                    except ValueError:
                        pass

        settings = {
            "time_limit": request.form.get("time_limit", ""),
            "seed": request.form.get("seed", ""),
            "optimize": request.form.get("optimize") == "1",
            "sa_iterations": request.form.get("sa_iterations", ""),
            "sa_time_limit": request.form.get("sa_time_limit", ""),
            "use_ml_enrollment": use_ml_enr,
            "use_ml_teacher_pref": use_ml_tp,
            "enrollment_buffer_pct": buf_val,
        }
        time_limit = clean_int(request.form, "time_limit", "Time limit", errors, minimum=5, maximum=max_limit)
        seed = clean_int(request.form, "seed", "Random seed", errors, minimum=0, maximum=1_000_000)
        sa_iterations, sa_time_limit = 0, 30
        if settings["optimize"]:
            sa_iterations = clean_int(request.form, "sa_iterations", "Optimiser steps", errors,
                                      minimum=1000, maximum=1_000_000)
            sa_time_limit = clean_int(request.form, "sa_time_limit", "Optimiser time limit", errors,
                                      minimum=5, maximum=max_limit)

        if running:
            flash("A timetable is already being generated. Wait for it to finish.", "warning")
            return redirect(url_for("admin.generations_detail", gen_id=running.id))
        if blocked:
            flash("Fix the errors listed below before generating.", "danger")
        elif not errors:
            ml_options = {
                "use_ml_enrollment": use_ml_enr,
                "use_ml_teacher_pref": use_ml_tp,
                "enrollment_buffer_pct": buf_val,
                "enrollment_overrides": enrollment_overrides,
                "artifacts_dir": artifacts_dir,
                "allow_demo": not require_real,
                "require_institutional_real": require_real,
            }
            gen_id = create_generation()
            start_generation(current_app._get_current_object(), gen_id, time_limit, seed,
                             sa_iterations, sa_time_limit, ml_options=ml_options)
            return redirect(url_for("admin.generations_detail", gen_id=gen_id))

    try:
        enrollment_preview = preview_enrollment_forecasts(
            problem,
            enabled=bool(settings["use_ml_enrollment"] and enr_artifact["ok"]),
            buffer_pct=_safe_float_flag(settings, "enrollment_buffer_pct", default=default_buf),
            overrides=enrollment_overrides,
            artifacts_dir=artifacts_dir,
            allow_demo=not require_real,
            require_institutional_real=require_real,
        )
    except Exception as exc:
        current_app.logger.exception("Failed building enrolment preview on /admin/generate")
        enrollment_preview = {
            "ml_used": False,
            "model_version": None,
            "buffer_pct": default_buf,
            "fallback_reason": f"Preview unavailable ({type(exc).__name__}); deterministic counts will be used.",
            "items": [],
            "planned_map": {},
        }

    overview = {
        "courses": len(problem.courses), "sections": len(problem.sections),
        "classes": sum(r.count for r in problem.requirements), "rooms": len(
            [r for r in problem.rooms.values() if r.available]),
        "slots": len(problem.slots), "teachers": len(problem.teachers),
    }
    return render_template(
        "admin/generate.html", issues=issues, blocked=blocked, running=running, overview=overview,
        settings=settings, errors=errors, max_limit=max_limit, constraints=HARD_CONSTRAINTS,
        weights=weights_for_display(),
        ml_enr_artifact=enr_artifact,
        ml_tp_artifact=tp_artifact,
        enrollment_preview=enrollment_preview,
    ), (400 if (errors or (request.method == "POST" and blocked)) else 200)


def trace_chart(trace, width=640, height=170, pad=8):
    """
    Turn the optimiser's trace [[step, current cost, best cost], ...] into two SVG polyline
    strings (current and best), so the result page can draw the search without any library.
    """
    if not trace or len(trace) < 2:
        return None
    steps = [t[0] for t in trace]
    top = max(max(t[1], t[2]) for t in trace) or 1
    def x(step):
        return pad + (width - 2 * pad) * (step - steps[0]) / ((steps[-1] - steps[0]) or 1)
    def y(cost):
        return height - pad - (height - 2 * pad) * cost / top
    return {
        "width": width, "height": height, "top": round(top, 1),
        "current": " ".join(f"{x(t[0]):.1f},{y(t[1]):.1f}" for t in trace),
        "best": " ".join(f"{x(t[0]):.1f},{y(t[2]):.1f}" for t in trace),
    }


@admin_bp.route("/generations")
def generations_list():
    runs = Generation.query.order_by(Generation.generated_at.desc(), Generation.id.desc()).all()
    counts = dict(db.session.query(TimetableEntry.generation_id, db.func.count(TimetableEntry.id))
                  .group_by(TimetableEntry.generation_id).all())
    return render_template("admin/generations.html", runs=runs, counts=counts)


@admin_bp.route("/generations/<int:gen_id>")
def generations_detail(gen_id):
    gen = db.session.get(Generation, gen_id)
    if gen is None:
        abort(404)
    report = gen.get_report()
    context = {"gen": gen, "report": report, "stages": STAGES, "constraints": HARD_CONSTRAINTS}

    if gen.status == "completed":
        section_id, teacher_id = as_int(request.args.get("section")), as_int(request.args.get("teacher"))
        query = (TimetableEntry.query.filter_by(generation_id=gen.id)
                 .options(joinedload(TimetableEntry.section).joinedload(Section.department),
                          joinedload(TimetableEntry.timeslot),
                          joinedload(TimetableEntry.course),
                          joinedload(TimetableEntry.teacher),
                          joinedload(TimetableEntry.classroom)))
        if section_id:
            query = query.filter_by(section_id=section_id)
        if teacher_id:
            query = query.filter_by(teacher_id=teacher_id)
        entries = sorted(query.all(), key=lambda e: (
            e.section.label, DAYS.index(e.timeslot.day), e.timeslot.slot_index))
        context.update(
            entries=entries[:600], entry_total=len(entries),
            sections=Section.query.order_by(Section.department_id, Section.semester, Section.name).all(),
            teachers=Teacher.query.order_by(Teacher.name).all(),
            section_id=section_id, teacher_id=teacher_id,
            checks=report.get("validation", {}).get("checks", []),
            violations=report.get("validation", {}).get("violations", []),
            soft=report.get("soft"), soft_names={k: n for k, n, _, _ in SOFT_CONSTRAINTS},
            chart=trace_chart(report.get("soft", {}).get("optimizer", {}).get("trace")),
        )
    return render_template("admin/generation.html", **context)


@admin_bp.route("/generations/<int:gen_id>/status")
def generations_status(gen_id):
    """Polled by the progress animation every second."""
    gen = db.session.get(Generation, gen_id)
    if gen is None:
        abort(404)
    elapsed = (utc_now() - gen.generated_at).total_seconds()
    return jsonify({"status": gen.status, "stage": gen.stage, "elapsed": round(elapsed, 1),
                    "done": gen.status != "running"})


@admin_bp.route("/generations/<int:gen_id>/validate", methods=["POST"])
def generations_validate(gen_id):
    gen = db.session.get(Generation, gen_id)
    if gen is None:
        abort(404)
    if gen.status != "completed":
        flash("Only a completed timetable can be re-checked.", "warning")
    else:
        violations = revalidate(gen)
        if violations:
            flash(f"The timetable no longer satisfies the current data: {len(violations)} violation(s). "
                  "Generate a new timetable.", "danger")
        else:
            flash("Every hard constraint still passes against the current data.", "success")
    return redirect(url_for("admin.generations_detail", gen_id=gen.id))


@admin_bp.route("/generations/<int:gen_id>/lifecycle", methods=["POST"])
def generations_lifecycle(gen_id):
    gen = db.session.get(Generation, gen_id)
    if gen is None:
        abort(404)
    action = request.form.get("action", "").strip()
    eff_raw = request.form.get("effective_from", "").strip()
    eff_date = None
    if eff_raw:
        try:
            eff_date = ddate.fromisoformat(eff_raw)
        except ValueError:
            flash("Invalid effective date format (use YYYY-MM-DD).", "danger")
            return redirect(url_for("admin.generations_detail", gen_id=gen.id))
    try:
        transition_generation(gen, action, actor_id=current_user.id, effective_from=eff_date)
    except ValueError as err:
        flash(str(err), "danger")
    else:
        labels = {
            "submit_review": "Submitted for review.",
            "approve": "Timetable approved.",
            "publish": "Timetable published to students and teachers.",
            "rollback": "Rolled back: this timetable is now live.",
            "unpublish": "Timetable unpublished (moved to Draft).",
        }
        flash(labels.get(action, "Lifecycle updated."), "success")
    return redirect(url_for("admin.generations_detail", gen_id=gen.id))


@admin_bp.route("/generations/<int:gen_id>/delete", methods=["POST"])
def generations_delete(gen_id):
    gen = db.session.get(Generation, gen_id)
    if gen is None:
        abort(404)
    if gen.status == "running":
        flash("This run is still in progress.", "warning")
        return redirect(url_for("admin.generations_detail", gen_id=gen.id))
    db.session.delete(gen)
    db.session.commit()
    flash(f"Deleted run #{gen_id}.", "success")
    return redirect(url_for("admin.generations_list"))
