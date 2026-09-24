"""
Async job pipeline API (BackgroundTasks edition).

POST /jobs/solve runs preflight, snapshots data into a ScheduleJob row,
then hands off to a BackgroundTask that runs solve_timetable_bg() in a
thread pool thread. The handler returns under 200ms; progress is polled
via GET /jobs/{id}, which reads progress_pct from the DB row.
"""
import dataclasses
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._common import load_current_tenant_instance
from app.core.deps import get_current_user, get_db, require_role
from app.core.logging import log
from app.core.rate_limit import limiter
from app.db.models import ScheduleJob, ScheduleVersion, User
from app.db.session import current_tenant_id
from app.schemas.job import JobRead, ResolveRequest, SolveRequest
from app.solver import instance_builder
from app.solver.preflight import validate_instance
from app.tasks.solver_tasks import resolve_timetable_bg, solve_timetable_bg

router = APIRouter(prefix="/jobs", tags=["jobs"])

_WRITE_ROLES = ["dept_admin", "superadmin"]
_READ_ROLES = ["viewer", "dept_admin", "superadmin"]


def _to_job_read(job: ScheduleJob) -> JobRead:
    return JobRead(
        id=job.id,
        status=job.status,
        progress_pct=job.progress_pct,
        error_message=job.error_message,
        result_schedule_id=job.result_schedule_id,
        result_data=job.result_data,
        created_at=job.created_at,
    )


@router.post("/solve", response_model=JobRead)
@limiter.limit("5/minute")
async def enqueue_solve(
    request: Request,
    body: SolveRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(_WRITE_ROLES)),
) -> JobRead:
    tenant_id = current_tenant_id.get()

    instance_data = await load_current_tenant_instance(db)
    preflight = validate_instance(instance_data)
    if not preflight.is_valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"is_valid": False, "errors": preflight.errors},
        )

    instance = await instance_builder.build_instance(db, tenant_id)
    job = ScheduleJob(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        status="queued",
        input_snapshot=dataclasses.asdict(instance),
        weight_config=body.model_dump(),
        created_by=current_user.id,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    background_tasks.add_task(solve_timetable_bg, str(job.id))
    log.info("api.job.enqueued", job_id=str(job.id), tenant_id=str(tenant_id))

    return _to_job_read(job)


@router.post("/resolve", response_model=JobRead)
async def enqueue_resolve(
    body: ResolveRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(_WRITE_ROLES)),
) -> JobRead:
    tenant_id = current_tenant_id.get()

    base_version = await db.get(ScheduleVersion, body.base_schedule_version_id)
    if base_version is None or base_version.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Schedule version not found")

    instance = await instance_builder.build_instance(db, tenant_id)
    job = ScheduleJob(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        status="queued",
        input_snapshot=dataclasses.asdict(instance),
        weight_config={
            "disrupted_section_ids": body.disrupted_section_ids,
            "reason": body.reason,
            "penalty_weights": body.penalty_weights,
        },
        base_schedule_id=body.base_schedule_version_id,
        created_by=current_user.id,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    background_tasks.add_task(resolve_timetable_bg, str(job.id))
    return _to_job_read(job)


@router.get("/{job_id}", response_model=JobRead)
async def get_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> JobRead:
    result = await db.execute(select(ScheduleJob).where(ScheduleJob.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return _to_job_read(job)


@router.delete("/{job_id}", status_code=204)
async def cancel_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_WRITE_ROLES)),
) -> None:
    """
    Mark a job as cancelled. With BackgroundTasks, the running thread cannot
    be stopped mid-solve; it will finish naturally but its result will not be
    committed because we set status="cancelled" here and the task checks this.
    """
    result = await db.execute(select(ScheduleJob).where(ScheduleJob.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    if job.status not in ("queued", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is already {job.status}",
        )
    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    await db.commit()
