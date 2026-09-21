"""
Async solve pipeline, run via FastAPI BackgroundTasks (no Celery, no Redis).

The API's POST /jobs/solve handler only ever calls
background_tasks.add_task(solve_timetable_bg, job_id) and returns; the
actual CP-SAT + SA/Tabu solve (which can run for minutes) happens here, in
a thread pool thread, off the request/response cycle.

Sync DB access
--------------
BackgroundTasks run in a worker thread, so this module never touches the
app's async engine (app.db.session) -- that engine's AsyncSession cannot
safely cross the thread boundary a background task runs in. Instead we
build a completely separate, plain synchronous SQLAlchemy engine here by
stripping "+aiosqlite" from settings.DATABASE_URL.

``SyncSessionLocal`` is looked up as a module attribute *inside* each
function body (``SyncSessionLocal()``), never captured in a default
argument or a closure at import time, so tests can point it at a
throwaway test database with a simple
``monkeypatch.setattr(solver_tasks, "SyncSessionLocal", ...)`` without
touching any production wiring.

Progress
--------
There is no Redis. Progress is written directly to the DB via
``job.progress_pct`` (see ``_set_progress``) and read back by
GET /jobs/{id} straight from the same column.
"""
from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.logging import log
from app.db.models import AuditLog, Schedule, ScheduleJob, ScheduleVersion
from app.solver import cp_sat, sa_tabu
from app.solver.penalty import PenaltyWeights, compute_penalty
from app.solver.reoptimize import build_disruption_instance
from app.solver.types import (
    Assignment,
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from app.solver.validator import hard_constraint_valid, hard_constraint_violations

# ── Sync DB engine for background tasks ───────────────────────────────────────
# BackgroundTasks run in a thread; the async engine cannot be used here.
# Strip "+aiosqlite" to get the plain sync SQLite URL.
_SYNC_DATABASE_URL = settings.DATABASE_URL.replace("+aiosqlite", "")
_sync_engine = create_engine(
    _SYNC_DATABASE_URL,
    connect_args={"check_same_thread": False},
    pool_size=1,          # SQLite supports only one writer at a time
    pool_pre_ping=False,  # not needed for SQLite file-based connections
)
SyncSessionLocal: sessionmaker = sessionmaker(
    bind=_sync_engine, expire_on_commit=False
)


def _deserialize_instance(snapshot: dict) -> TimetableInstance:
    return TimetableInstance(
        sections=[SolverSection(**s) for s in snapshot.get("sections", [])],
        rooms=[SolverRoom(**r) for r in snapshot.get("rooms", [])],
        instructors=[SolverInstructor(**i) for i in snapshot.get("instructors", [])],
        timeslots=[SolverTimeSlot(**t) for t in snapshot.get("timeslots", [])],
        enrollments=[SolverEnrollment(**e) for e in snapshot.get("enrollments", [])],
    )


def _deserialize_weights(weight_config: dict) -> PenaltyWeights:
    raw = weight_config.get("penalty_weights") or {}
    defaults = PenaltyWeights()
    return PenaltyWeights(
        gap_hours_weight=raw.get("gap_hours_weight", defaults.gap_hours_weight),
        preference_weight=raw.get("preference_weight", defaults.preference_weight),
        room_fit_weight=raw.get("room_fit_weight", defaults.room_fit_weight),
    )


def _next_version_number(db: Session, schedule_id: uuid.UUID) -> int:
    latest = (
        db.query(ScheduleVersion.version_number)
        .filter(ScheduleVersion.schedule_id == schedule_id)
        .order_by(ScheduleVersion.version_number.desc())
        .first()
    )
    return (latest[0] + 1) if latest is not None else 1


def _set_progress(db: Session, job: ScheduleJob, pct: int) -> None:
    """Write progress percentage to DB. Failures are silently ignored."""
    try:
        job.progress_pct = pct
        db.commit()
    except Exception:
        pass


def solve_timetable_bg(job_id: str) -> None:
    """
    Plain sync function -- called via FastAPI BackgroundTasks.
    Runs CP-SAT then SA/Tabu in a thread pool thread.
    Every code path ends with a terminal job.status.
    """
    db: Session = SyncSessionLocal()
    job: Optional[ScheduleJob] = None

    try:
        job = db.get(ScheduleJob, uuid.UUID(job_id))
        if job is None:
            log.error("solve_timetable.job_not_found", job_id=job_id)
            return

        job.status = "running"
        job.started_at = datetime.now(timezone.utc)
        db.commit()

        instance = _deserialize_instance(job.input_snapshot)
        weights = _deserialize_weights(job.weight_config)
        time_limit = job.weight_config.get("time_limit_seconds", settings.SOLVER_TIME_LIMIT_SECONDS)

        _set_progress(db, job, 5)

        result = cp_sat.solve(instance, time_limit=time_limit, num_workers=1)
        log.info("solver.cp_sat.done", job_id=job_id, feasible=result.feasible)

        if not result.feasible:
            job.status = "failed"
            job.error_message = (
                "CP-SAT returned INFEASIBLE within time limit. Check preflight errors."
            )
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
            return

        _set_progress(db, job, 50)

        def _report_progress(pct: int) -> None:
            _set_progress(db, job, pct)

        # sa_tabu.optimize no longer takes a redis_client parameter (see its change below)
        best_assignments: list[Assignment] = sa_tabu.optimize(
            result, instance, weights, job_id,
            progress_callback=_report_progress,
        )

        violations = hard_constraint_violations(best_assignments, instance)
        soft_penalty = compute_penalty(best_assignments, instance, weights)
        assignments_payload = [dataclasses.asdict(a) for a in best_assignments]

        if job.base_schedule_id is None:
            schedule = Schedule(
                id=uuid.uuid4(),
                tenant_id=job.tenant_id,
                name=f"Schedule from job {job_id[:8]}",
                status="draft",
                created_by=job.created_by,
            )
            db.add(schedule)
            db.flush()
            schedule_id = schedule.id
            version_number = 1
        else:
            base_version = db.get(ScheduleVersion, job.base_schedule_id)
            schedule_id = base_version.schedule_id
            version_number = _next_version_number(db, schedule_id)

        version = ScheduleVersion(
            id=uuid.uuid4(),
            schedule_id=schedule_id,
            tenant_id=job.tenant_id,
            version_number=version_number,
            assignments=assignments_payload,
            soft_penalty=soft_penalty,
            hard_violations=len(violations),
            created_by=job.created_by,
        )
        db.add(version)
        db.flush()

        db.add(AuditLog(
            id=uuid.uuid4(),
            tenant_id=job.tenant_id,
            user_id=job.created_by,
            action="job.completed",
            entity_type="schedule_job",
            entity_id=str(job_id),
            new_value={"result_schedule_id": str(version.id)},
        ))

        # Re-read from DB before committing result — user may have
        # cancelled the job while the solver was running.
        db.refresh(job)
        if job.status == "cancelled":
            log.info("solver.result_discarded_cancelled", job_id=job_id)
            return
        job.status = "done"
        job.result_schedule_id = version.id
        job.progress_pct = 100
        job.finished_at = datetime.now(timezone.utc)
        db.commit()

    except Exception as exc:
        db.rollback()
        if job is not None:
            job.status = "failed"
            job.error_message = str(exc)
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
        log.error("solve_timetable.unhandled_error", job_id=job_id, error=str(exc))
    finally:
        db.close()


def resolve_timetable_bg(job_id: str) -> None:
    """
    Disruption re-solve as a plain sync background function.
    Same logic as the original Celery resolve_timetable task.
    """
    db: Session = SyncSessionLocal()
    job: Optional[ScheduleJob] = None

    def _fail(msg: str) -> None:
        job.status = "failed"
        job.error_message = msg
        job.finished_at = datetime.now(timezone.utc)
        db.commit()

    try:
        job = db.get(ScheduleJob, uuid.UUID(job_id))
        if job is None:
            return

        job.status = "running"
        job.started_at = datetime.now(timezone.utc)
        db.commit()

        _set_progress(db, job, 5)

        if job.base_schedule_id is None:
            _fail("resolve requires job.base_schedule_id")
            return

        base_version = db.get(ScheduleVersion, job.base_schedule_id)
        if base_version is None:
            _fail(f"base_schedule_id {job.base_schedule_id} not found")
            return

        full_instance = _deserialize_instance(job.input_snapshot)
        disrupted_ids: list[str] = list(job.weight_config.get("disrupted_section_ids", []))
        base_assignments = [Assignment(**a) for a in base_version.assignments]

        reduced_instance, fixed_assignments = build_disruption_instance(
            base_assignments, disrupted_ids, full_instance
        )

        _set_progress(db, job, 20)

        time_limit = min(30, settings.SOLVER_TIME_LIMIT_SECONDS)
        result = cp_sat.solve(reduced_instance, time_limit=time_limit, num_workers=1)

        if not result.feasible:
            _fail(f"Disruption re-solve infeasible for sections {sorted(disrupted_ids)}")
            return

        _set_progress(db, job, 70)

        full_assignments = fixed_assignments + result.assignments

        if not hard_constraint_valid(full_assignments, full_instance):
            violations = hard_constraint_violations(full_assignments, full_instance)
            _fail("Combined schedule fails hard constraints: " + "; ".join(violations[:5]))
            return

        schedule_id = base_version.schedule_id
        version_number = _next_version_number(db, schedule_id)
        assignments_payload = [dataclasses.asdict(a) for a in full_assignments]

        version = ScheduleVersion(
            id=uuid.uuid4(),
            schedule_id=schedule_id,
            tenant_id=job.tenant_id,
            version_number=version_number,
            assignments=assignments_payload,
            soft_penalty=None,
            hard_violations=0,
            created_by=job.created_by,
        )
        db.add(version)
        db.flush()

        scheduled_ids = {a.section_id for a in full_assignments}
        unfeasible = sorted(sid for sid in disrupted_ids if sid not in scheduled_ids)

        db.add(AuditLog(
            id=uuid.uuid4(),
            tenant_id=job.tenant_id,
            user_id=job.created_by,
            action="job.resolve_completed",
            entity_type="schedule_job",
            entity_id=str(job_id),
            new_value={"result_schedule_id": str(version.id), "unfeasible_sections": unfeasible},
        ))

        # Re-read from DB before committing result — user may have
        # cancelled the job while the solver was running.
        db.refresh(job)
        if job.status == "cancelled":
            log.info("solver.result_discarded_cancelled", job_id=job_id)
            return
        job.status = "done"
        job.result_schedule_id = version.id
        job.result_data = {"unfeasible_sections": unfeasible} if unfeasible else None
        job.progress_pct = 100
        job.finished_at = datetime.now(timezone.utc)
        db.commit()

    except Exception as exc:
        db.rollback()
        if job is not None:
            job.status = "failed"
            job.error_message = str(exc)
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
    finally:
        db.close()
