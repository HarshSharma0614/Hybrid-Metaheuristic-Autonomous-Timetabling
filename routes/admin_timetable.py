"""
routes/admin_timetable.py - generate a timetable, watch progress, review the result.

    /admin/generate                    check the data and start a run
    /admin/generations                 history of all runs
    /admin/generations/<id>            progress while running, report when finished
    /admin/generations/<id>/status     JSON used by the progress animation
    /admin/generations/<id>/validate   re-check a saved timetable (POST)
    /admin/generations/<id>/delete     delete a run (POST)
"""
from flask import (abort, current_app, flash, jsonify, redirect, render_template,
                   request, url_for)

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
                           start_generation)


def weights_for_display():
    """[(name, weight or None if switched off)] for the summary on the Generate page."""
    ensure_default_settings()
    return [(s.name, s.weight if s.enabled else None)
            for s in ConstraintSetting.query.order_by(ConstraintSetting.id)]


@admin_bp.route("/generate", methods=["GET", "POST"])
def generate():
    problem = load_problem()
    issues = run_precheck(problem)
    blocked = has_errors(issues)
    running = active_run()
    max_limit = current_app.config["SOLVER_MAX_TIME_LIMIT"]
    settings = {"time_limit": current_app.config["SOLVER_DEFAULT_TIME_LIMIT"], "seed": 42,
                "optimize": True, "sa_iterations": 50000, "sa_time_limit": 30}
    errors = {}

    if request.method == "POST":
        settings = {"time_limit": request.form.get("time_limit", ""), "seed": request.form.get("seed", ""),
                    "optimize": request.form.get("optimize") == "1",
                    "sa_iterations": request.form.get("sa_iterations", ""),
                    "sa_time_limit": request.form.get("sa_time_limit", "")}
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
            gen_id = create_generation()
            start_generation(current_app._get_current_object(), gen_id, time_limit, seed,
                             sa_iterations, sa_time_limit)
            return redirect(url_for("admin.generations_detail", gen_id=gen_id))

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
        query = TimetableEntry.query.filter_by(generation_id=gen.id)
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
