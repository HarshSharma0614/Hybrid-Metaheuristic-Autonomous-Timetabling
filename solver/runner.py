"""
solver/runner.py - runs a whole timetable generation from start to finish.

    1. validating  input checks (precheck)
    2. init        load the data and build the model
    3. solving     CP-SAT finds a timetable that obeys every hard rule
    4. optimizing  Simulated Annealing improves the soft-constraint score
    5. verifying   the independent validator re-checks every hard rule
    6. saving      write the timetable entries to the database

The web page starts a run in a background thread and polls `Generation.stage`
so it can show live progress. Every outcome is saved as a `Generation` row
(completed, infeasible or failed) together with a JSON report.
"""
import hashlib
import logging
import os
import threading
import time

from flask import current_app

from extensions import db
from models import Generation, TimetableEntry
from models.models import utc_now
from solver.cp_sat_solver import solve
from solver.objective import evaluate, load_weights, slot_facts
from solver.precheck import has_errors, run_precheck
from solver.problem import Assignment, apply_ml_planning, load_problem
from solver.room_affinity import room_homes, tidy_rooms
from solver.simulated_annealing import anneal
from solver.validator import validate

log = logging.getLogger(__name__)

# (stage key, label shown to the admin, is it built yet?)
STAGES = [
    ("validating", "Input validation", True),
    ("init", "Solver initialisation", True),
    ("solving", "CP-SAT constraint solving", True),
    ("optimizing", "Simulated Annealing optimisation", True),
    ("verifying", "Constraint verification", True),
    ("saving", "Saving the timetable", True),
]


def choose_workers(problem, configured):
    """
    How many CP-SAT threads to use. One thread makes the result repeatable (same data +
    same seed = same timetable) and is fast enough for colleges of up to about a thousand
    classes. Only bigger problems use several threads (faster, but not exactly repeatable).
    """
    if configured and configured > 0:
        return configured
    classes = sum(r.count for r in problem.requirements)
    return 1 if classes <= 1000 else min(8, os.cpu_count() or 1)


def active_run():
    """The generation that is running right now, if any."""
    return Generation.query.filter_by(status="running").first()


def latest_published():
    """The currently published valid timetable (or newest valid run if none was explicitly published)."""
    explicit = (Generation.query.filter_by(status="completed", is_published=True, hard_constraint_violations=0)
                .order_by(Generation.published_at.desc(), Generation.id.desc()).first())
    if explicit is not None:
        return explicit
    return (Generation.query.filter_by(status="completed", hard_constraint_violations=0)
            .filter(Generation.lifecycle_state != "archived")
            .order_by(Generation.generated_at.desc(), Generation.id.desc()).first())


def compute_source_hash():
    """Stable hash of the scheduling input data so stale timetables can be detected."""
    from models import Classroom, Course, Department, Section, Teacher, TimeSlot
    parts = []
    for d in Department.query.order_by(Department.id).all():
        parts.append(f"D:{d.id}:{d.code}")
    for s in TimeSlot.query.order_by(TimeSlot.id).all():
        parts.append(f"T:{s.id}:{s.day}:{s.slot_index}:{s.start_time}:{s.end_time}")
    for r in Classroom.query.order_by(Classroom.id).all():
        parts.append(f"R:{r.id}:{r.capacity}:{r.room_type}:{r.available}")
    for t in Teacher.query.order_by(Teacher.id).all():
        parts.append(f"F:{t.id}:{t.availability}:{t.max_weekly_hours}")
    for c in Course.query.order_by(Course.id).all():
        parts.append(f"C:{c.id}:{c.department_id}:{c.semester}:{c.teacher_id}:{c.room_type}:{c.weekly_classes}:{c.student_count}")
    for sec in Section.query.order_by(Section.id).all():
        parts.append(f"S:{sec.id}:{sec.department_id}:{sec.semester}:{sec.student_count}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def mark_timetables_stale(reason="Source data changed"):
    """Flag completed generations as stale when scheduling master data is modified."""
    updated = (Generation.query.filter_by(status="completed", is_stale=False)
               .update({"is_stale": True, "stale_reason": reason[:255]}, synchronize_session=False))
    if updated:
        db.session.commit()
    return updated


def transition_generation(gen, action, actor_id=None, effective_from=None):
    """Move a completed generation through Draft -> Review -> Approved -> Published / Rollback."""
    if gen.status != "completed":
        raise ValueError("Only completed timetables can change lifecycle state.")
    if action == "submit_review":
        gen.lifecycle_state = "review"
    elif action == "approve":
        if gen.hard_constraint_violations > 0:
            raise ValueError("Cannot approve a timetable with hard constraint violations.")
        gen.lifecycle_state = "approved"
        gen.approved_at = utc_now()
        gen.approved_by_id = actor_id
    elif action in ("publish", "rollback"):
        if gen.hard_constraint_violations > 0:
            raise ValueError("Cannot publish a timetable with hard constraint violations.")
        for prev in Generation.query.filter_by(is_published=True).all():
            if prev.id != gen.id:
                prev.is_published = False
                prev.lifecycle_state = "archived"
        gen.is_published = True
        gen.lifecycle_state = "published"
        gen.published_at = utc_now()
        gen.published_by_id = actor_id
        if effective_from is not None:
            gen.effective_from = effective_from
    elif action == "unpublish":
        gen.is_published = False
        gen.lifecycle_state = "draft"
    else:
        raise ValueError(f"Unknown lifecycle action: {action}")
    db.session.commit()
    return gen


def fail_interrupted_runs():
    """A run still marked 'running' when the app starts was killed by a restart."""
    stuck = Generation.query.filter_by(status="running").all()
    for gen in stuck:
        gen.status = "failed"
        gen.message = "This run was interrupted because the application restarted."
    if stuck:
        db.session.commit()


def create_generation():
    gen = Generation(status="running", stage="validating")
    db.session.add(gen)
    db.session.commit()
    return gen.id


def start_generation(app, generation_id, time_limit, seed, sa_iterations=50000, sa_time_limit=30,
                     ml_options=None):
    """Run inline (tests) or in a background thread (normal use)."""
    if app.config.get("SOLVER_SYNC"):
        run_generation(generation_id, time_limit, seed, sa_iterations, sa_time_limit,
                       ml_options=ml_options)
        return

    def worker():
        with app.app_context():
            run_generation(generation_id, time_limit, seed, sa_iterations, sa_time_limit,
                           ml_options=ml_options)

    threading.Thread(target=worker, name=f"generation-{generation_id}", daemon=True).start()


def _finish(gen, started, status, message, report, violations=0, score=None):
    gen.status = status
    gen.soft_constraint_score = score
    gen.stage = None
    gen.message = message
    gen.hard_constraint_violations = violations
    gen.runtime_seconds = round(time.perf_counter() - started, 3)
    gen.set_report(report)
    db.session.commit()


def run_generation(generation_id, time_limit, seed, sa_iterations=50000, sa_time_limit=30,
                   ml_options=None):
    """
    Do the whole job. Must be called inside an application context.

    time_limit      seconds CP-SAT may use
    sa_iterations   Simulated Annealing steps (0 = skip optimisation)
    sa_time_limit   seconds Simulated Annealing may use
    ml_options      optional dict controlling ML enrolment & teacher preference integration
    """
    started = time.perf_counter()
    gen = db.session.get(Generation, generation_id)
    report = {"settings": {"time_limit": time_limit, "seed": seed,
                           "sa_iterations": sa_iterations, "sa_time_limit": sa_time_limit}}

    def stage(name):
        gen.stage = name
        db.session.commit()

    try:
        # 1. Input validation
        stage("validating")
        problem = load_problem()
        ml_audit = apply_ml_planning(problem, ml_options=ml_options)
        report["ml"] = ml_audit
        issues = run_precheck(problem)
        report["precheck"] = [i.to_dict() for i in issues]
        if has_errors(issues):
            n = sum(1 for i in issues if i.severity == "error")
            return _finish(gen, started, "infeasible",
                           f"{n} problem{'s' if n != 1 else ''} in the input data make a valid timetable impossible.",
                           report)

        # 2 and 3. Build the model and solve it
        stage("init")
        workers = choose_workers(problem, current_app.config.get("SOLVER_WORKERS", 0))
        stage("solving")
        result = solve(problem, time_limit=time_limit, seed=seed, workers=workers)
        report["solver"] = result.stats

        if result.outcome == "infeasible":
            report["core"] = [{"course": problem.courses[r.course_id].code,
                               "section": problem.sections[r.section_id].label} for r in result.core]
            report["core_found"] = result.core_found
            return _finish(gen, started, "infeasible", result.message, report)
        if result.outcome == "timeout":
            report["reason"] = "timeout"
            return _finish(gen, started, "failed", result.message, report)
        if result.outcome != "solved":
            report["reason"] = "error"
            return _finish(gen, started, "failed", result.message, report)

        # 4. Improve the timetable (soft constraints). Hard rules stay satisfied throughout.
        weights = load_weights()
        facts = slot_facts(problem)
        before = evaluate(problem, result.assignments, weights, facts)
        soft = {"weights": weights, "before": before.to_dict(), "optimizer": {"enabled": False}}
        candidate = result.assignments
        if sa_iterations > 0:
            stage("optimizing")
            annealed = anneal(problem, result.assignments, weights, iterations=sa_iterations,
                              time_limit=sa_time_limit, seed=seed)
            candidate = annealed.assignments
            soft["optimizer"] = dict(annealed.stats, enabled=True, trace=[list(t) for t in annealed.trace])

        # 4b. Put classes into their own department's building where a suitable room is free
        #     (no effect when rooms are not linked to campus buildings).
        homes = room_homes()
        if homes:
            candidate = tidy_rooms(problem, candidate, homes)
            result_assignments_for_fallback = tidy_rooms(problem, result.assignments, homes)
        else:
            result_assignments_for_fallback = result.assignments

        # 5. Do not trust the solver or the optimiser: verify every rule independently.
        stage("verifying")
        violations, checks = validate(problem, candidate)
        if violations and sa_iterations > 0:
            # The optimiser must never be able to make a timetable worse. Fall back to CP-SAT's.
            log.error("Optimiser result rejected by the validator: %s", violations[0].message)
            soft["optimizer"]["rejected"] = True
            candidate = result_assignments_for_fallback
            violations, checks = validate(problem, candidate)
        after = evaluate(problem, candidate, weights, facts)
        soft["after"] = after.to_dict()
        report["soft"] = soft
        report["validation"] = {"checks": checks, "violations": [v.to_dict() for v in violations],
                                "checked_at": utc_now().isoformat(timespec="seconds")}
        if violations:
            report["reason"] = "validation"
            return _finish(gen, started, "failed",
                           f"The solver's answer broke {len(violations)} hard rule(s), so it was rejected.",
                           report, violations=len(violations))

        # 6. Save
        stage("saving")
        db.session.add_all(
            TimetableEntry(generation_id=gen.id, course_id=a.course_id, teacher_id=a.teacher_id,
                           classroom_id=a.room_id, timeslot_id=a.slot_id, section_id=a.section_id)
            for a in candidate)
        summary = f"{len(candidate)} classes scheduled with 0 hard-constraint violations."
        if sa_iterations > 0 and before.total > 0:
            gain = round(100 * (before.total - after.total) / before.total)
            summary += f" Soft penalty {before.total:g} -> {after.total:g} ({gain}% lower)."
        elif sa_iterations > 0:
            summary += " Soft penalty is already 0."
        else:
            summary += f" Not optimised (soft penalty {after.total:g})."
        gen.source_hash = compute_source_hash()
        gen.is_stale = False
        gen.stale_reason = None
        if not Generation.query.filter_by(is_published=True).first():
            gen.is_published = True
            gen.lifecycle_state = "published"
            gen.published_at = utc_now()
        else:
            gen.is_published = False
            gen.lifecycle_state = "draft"
        _finish(gen, started, "completed", summary, report, score=after.total)

    except MemoryError:
        db.session.rollback()
        log.error("Timetable generation hit memory limit on low-RAM host")
        gen = db.session.get(Generation, generation_id)
        report["reason"] = "memory"
        _finish(
            gen, started, "failed",
            "The solver reached the memory limit of this hosting plan. Try a shorter time limit or turn off Simulated Annealing.",
            report,
        )
    except Exception as problem:            # never leave a run stuck on "running"
        db.session.rollback()
        log.exception("Timetable generation failed")
        gen = db.session.get(Generation, generation_id)
        report["reason"] = "error"
        _finish(gen, started, "failed", f"Unexpected error: {problem}", report)


def resync_after_edit(gen):
    """
    Refresh a Generation's stored hard-constraint check and soft-constraint score after a
    manual edit (see routes/admin_preview.py timetable_move) changed one of its entries
    directly in the database. Re-uses the same validate()/evaluate() the generation pipeline
    itself trusts, so a hand-edited timetable is scored exactly like a solved one.
    """
    problem = load_problem()
    assignments = [Assignment(e.course_id, e.section_id, e.teacher_id, e.classroom_id, e.timeslot_id)
                   for e in gen.entries]
    violations, checks = validate(problem, assignments)
    report = gen.get_report()
    report["validation"] = {"checks": checks, "violations": [v.to_dict() for v in violations],
                            "checked_at": utc_now().isoformat(timespec="seconds")}
    if not violations:
        weights = load_weights()
        score = evaluate(problem, assignments, weights)
        report.setdefault("soft", {})["after"] = score.to_dict()
        gen.soft_constraint_score = score.total
    gen.set_report(report)
    gen.hard_constraint_violations = len(violations)
    if not violations:
        gen.is_stale = False
        gen.stale_reason = None
        gen.source_hash = compute_source_hash()
    db.session.commit()
    return violations


def revalidate(gen):
    """
    Re-check a saved timetable against the CURRENT data (rooms, teachers, courses
    may have changed since it was generated). Updates the stored report.
    """
    problem = load_problem()
    assignments = [Assignment(e.course_id, e.section_id, e.teacher_id, e.classroom_id, e.timeslot_id)
                   for e in gen.entries]
    violations, checks = validate(problem, assignments)
    report = gen.get_report()
    report["validation"] = {"checks": checks, "violations": [v.to_dict() for v in violations],
                            "checked_at": utc_now().isoformat(timespec="seconds")}
    gen.set_report(report)
    gen.hard_constraint_violations = len(violations)
    if not violations:
        gen.is_stale = False
        gen.stale_reason = None
        gen.source_hash = compute_source_hash()
    db.session.commit()
    return violations
