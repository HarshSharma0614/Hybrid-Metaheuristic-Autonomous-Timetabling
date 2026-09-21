"""
Schedule management API.

Schedules and their first ScheduleVersion are created by the async solve
pipeline (app/tasks/solver_tasks.py). This module covers the read/lifecycle
routes -- list, get (with its latest version), list all versions, publish,
soft-delete (archive) -- plus the two explainability routes:

* GET   /{id}/explain/{section_id}  plain-language "why is it here?"
* PATCH /{id}/override              a human-forced move. It is the ONLY route
  here that writes a ScheduleVersion: it appends version N+1 with the one
  assignment changed. Hard-constraint violations are reported back as
  warnings but never block it -- the person decides, the audit log records
  which constraints they knowingly broke.
"""
import dataclasses
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit_writer import write_audit
from app.core.deps import get_db, require_role
from app.db.models import Schedule, ScheduleJob, ScheduleVersion, User
from app.db.session import current_tenant_id
from app.schemas.schedule import (
    ExplainResponse,
    OverrideRequest,
    OverrideResponse,
    ScheduleDetailRead,
    ScheduleRead,
    ScheduleVersionRead,
)
from app.solver.explainer import explain_assignment, explain_rejection
from app.solver.instance_builder import build_instance
from app.solver.penalty import PenaltyWeights, compute_penalty
from app.solver.types import Assignment
from app.solver.validator import hard_constraint_violations

router = APIRouter(prefix="/schedules", tags=["schedules"])

_WRITE_ROLES = ["dept_admin", "superadmin"]
_READ_ROLES = ["viewer", "dept_admin", "superadmin"]
_DELETE_ROLES = ["superadmin"]


async def _get_schedule_or_404(db: AsyncSession, schedule_id: uuid.UUID) -> Schedule:
    result = await db.execute(select(Schedule).where(Schedule.id == schedule_id))
    schedule = result.scalar_one_or_none()
    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule '{schedule_id}' not found",
        )
    return schedule


async def _get_latest_version(
    db: AsyncSession, schedule_id: uuid.UUID
) -> ScheduleVersion | None:
    result = await db.execute(
        select(ScheduleVersion)
        .where(ScheduleVersion.schedule_id == schedule_id)
        .order_by(ScheduleVersion.version_number.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


@router.get("", response_model=list[ScheduleRead])
async def list_schedules(
    skip: int = 0,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> list[Schedule]:
    """List every Schedule for the current tenant (auto-filtered by the
    tenant-isolation event), newest first."""
    result = await db.execute(
        select(Schedule).order_by(Schedule.created_at.desc()).offset(skip).limit(limit)
    )
    return result.scalars().all()


@router.get("/{schedule_id}", response_model=ScheduleDetailRead)
async def get_schedule(
    schedule_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> ScheduleDetailRead:
    """Get one Schedule together with its latest ScheduleVersion (assignments,
    soft_penalty, hard_violations)."""
    schedule = await _get_schedule_or_404(db, schedule_id)
    latest = await _get_latest_version(db, schedule_id)
    return ScheduleDetailRead(
        id=schedule.id,
        name=schedule.name,
        status=schedule.status,
        created_at=schedule.created_at,
        latest_version=(
            ScheduleVersionRead.model_validate(latest) if latest is not None else None
        ),
    )


@router.get("/{schedule_id}/versions", response_model=list[ScheduleVersionRead])
async def list_schedule_versions(
    schedule_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> list[ScheduleVersion]:
    """All ScheduleVersions for a schedule, newest first."""
    await _get_schedule_or_404(db, schedule_id)
    result = await db.execute(
        select(ScheduleVersion)
        .where(ScheduleVersion.schedule_id == schedule_id)
        .order_by(ScheduleVersion.version_number.desc())
    )
    return result.scalars().all()


@router.post("/{schedule_id}/publish", response_model=ScheduleRead)
async def publish_schedule(
    schedule_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(_WRITE_ROLES)),
) -> Schedule:
    """Mark a schedule as published. Writes an audit-log entry."""
    schedule = await _get_schedule_or_404(db, schedule_id)
    old_status = schedule.status
    schedule.status = "published"
    await db.commit()
    await db.refresh(schedule)

    await write_audit(
        db,
        tenant_id=current_tenant_id.get(),
        user_id=current_user.id,
        action="schedule.published",
        entity_type="schedule",
        entity_id=str(schedule_id),
        old_value={"status": old_status},
        new_value={"status": schedule.status},
    )

    return schedule


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def archive_schedule(
    schedule_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(_DELETE_ROLES)),
) -> None:
    """Soft-delete a schedule: sets status='archived'. A Schedule (and the
    ScheduleVersions/audit history under it) is never hard-deleted."""
    schedule = await _get_schedule_or_404(db, schedule_id)
    old_status = schedule.status
    schedule.status = "archived"
    await db.commit()
    await db.refresh(schedule)

    await write_audit(
        db,
        tenant_id=current_tenant_id.get(),
        user_id=current_user.id,
        action="schedule.archived",
        entity_type="schedule",
        entity_id=str(schedule_id),
        old_value={"status": old_status},
        new_value={"status": schedule.status},
    )

    return None


# ---------------------------------------------------------------------------
# Explainability + human override
# ---------------------------------------------------------------------------

def _assignments_of(version: ScheduleVersion) -> list[Assignment]:
    return [
        Assignment(
            section_id=str(a["section_id"]),
            timeslot_id=int(a["timeslot_id"]),
            room_id=str(a["room_id"]),
        )
        for a in (version.assignments or [])
    ]


async def _latest_version_or_404(db: AsyncSession, schedule_id: uuid.UUID) -> ScheduleVersion:
    latest = await _get_latest_version(db, schedule_id)
    if latest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule '{schedule_id}' has no versions yet",
        )
    return latest


async def _penalty_weights_for(db: AsyncSession, schedule_id: uuid.UUID) -> PenaltyWeights:
    """The weights the solve job that produced this schedule used, so an
    override's soft_penalty is comparable with the version it derives from.
    Falls back to the defaults if no such job can be found."""
    version_ids = select(ScheduleVersion.id).where(ScheduleVersion.schedule_id == schedule_id)
    result = await db.execute(
        select(ScheduleJob)
        .where(ScheduleJob.result_schedule_id.in_(version_ids))
        .order_by(ScheduleJob.created_at.desc())
        .limit(1)
    )
    job = result.scalar_one_or_none()
    raw = ((job.weight_config or {}).get("penalty_weights") or {}) if job is not None else {}
    defaults = PenaltyWeights()
    return PenaltyWeights(
        gap_hours_weight=raw.get("gap_hours_weight", defaults.gap_hours_weight),
        preference_weight=raw.get("preference_weight", defaults.preference_weight),
        room_fit_weight=raw.get("room_fit_weight", defaults.room_fit_weight),
    )


@router.get("/{schedule_id}/explain/{section_id}", response_model=ExplainResponse)
async def explain_section(
    schedule_id: uuid.UUID,
    section_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> ExplainResponse:
    """Plain-language explanation of why a section sits where it does in the
    latest version of this schedule."""
    schedule = await _get_schedule_or_404(db, schedule_id)
    latest = await _latest_version_or_404(db, schedule_id)
    current = _assignments_of(latest)

    assignment = next((a for a in current if a.section_id == section_id), None)
    if assignment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Section '{section_id}' has no assignment in schedule '{schedule_id}'",
        )

    instance = await build_instance(db, schedule.tenant_id)
    return ExplainResponse(
        section_id=section_id,
        explanation=explain_assignment(assignment, instance, schedule=current),
    )


@router.patch("/{schedule_id}/override", response_model=OverrideResponse)
async def override_assignment(
    schedule_id: uuid.UUID,
    body: OverrideRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(_WRITE_ROLES)),
) -> OverrideResponse:
    """
    Force one section into a new (timeslot, room).

    Constraint violations do NOT block this: they come back in
    ``constraint_warnings`` and are recorded in the audit log, because the
    override is a human decision. What IS rejected is a request that names
    something that does not exist (unknown section / timeslot / room) or a
    schedule that has been archived -- those are not decisions, they are
    dangling references.

    The change is written as a NEW ScheduleVersion (version_number + 1);
    earlier versions are untouched. The version row and its AuditLog entry
    are committed in one transaction, so a version can never exist without
    its audit record or vice versa.
    """
    schedule = await _get_schedule_or_404(db, schedule_id)
    if schedule.status == "archived":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Schedule '{schedule_id}' is archived and cannot be modified",
        )
    latest = await _latest_version_or_404(db, schedule_id)
    current = _assignments_of(latest)

    old = next((a for a in current if a.section_id == body.section_id), None)
    if old is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Section '{body.section_id}' has no assignment in schedule '{schedule_id}'",
        )

    instance = await build_instance(db, schedule.tenant_id)
    if body.new_timeslot_id not in {t.slot_id for t in instance.timeslots}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Timeslot {body.new_timeslot_id} does not exist",
        )
    if body.new_room_id not in {r.room_id for r in instance.rooms}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Room '{body.new_room_id}' does not exist",
        )

    proposed = Assignment(
        section_id=body.section_id,
        timeslot_id=body.new_timeslot_id,
        room_id=body.new_room_id,
    )
    warnings = explain_rejection(proposed, current, instance)

    # Applied unconditionally: replace the one assignment, keep the order.
    new_assignments = [proposed if a.section_id == body.section_id else a for a in current]
    weights = await _penalty_weights_for(db, schedule_id)

    new_version = ScheduleVersion(
        id=uuid.uuid4(),
        schedule_id=schedule_id,
        tenant_id=schedule.tenant_id,
        version_number=latest.version_number + 1,
        assignments=[dataclasses.asdict(a) for a in new_assignments],
        soft_penalty=compute_penalty(new_assignments, instance, weights),
        hard_violations=len(hard_constraint_violations(new_assignments, instance)),
        created_by=current_user.id,
    )
    db.add(new_version)
    await db.flush()

    new_value: dict = {
        **dataclasses.asdict(proposed),
        "reason": body.reason,
        "schedule_id": str(schedule_id),
        "version_number": new_version.version_number,
    }
    if warnings:
        new_value["constraint_warnings"] = warnings

    await write_audit(
        db,
        tenant_id=schedule.tenant_id,
        user_id=current_user.id,
        action="assignment.override",
        entity_type="schedule_version",
        entity_id=str(new_version.id),
        old_value=dataclasses.asdict(old),
        new_value=new_value,
        commit=False,
    )
    await db.commit()

    return OverrideResponse(accepted=True, constraint_warnings=warnings)
