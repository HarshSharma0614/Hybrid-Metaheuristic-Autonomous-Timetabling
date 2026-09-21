"""
Analytics API.

Read-only aggregation endpoints backing the Streamlit analytics sidecar
(analytics/app.py): room utilization, faculty load balance, and the
gap-hours trend across a tenant's solve history. Every route here reads
existing ScheduleVersion / TimeSlot / Section / Instructor / AuditLog
rows -- nothing here writes anything or produces its own audit entries.

Open to any authenticated role (viewer, dept_admin, superadmin): this is
reporting, not a write privilege -- same rationale as GET /audit.
"""
from __future__ import annotations

import uuid
from datetime import time as dt_time

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_role
from app.db.models import (
    AuditLog,
    Instructor,
    Room,
    ScheduleVersion,
    Section,
    TimeSlot,
    User,
)
from app.db.session import current_tenant_id
from app.schemas.analytics import (
    FacultyLoadRead,
    GapHoursTrendPoint,
    RoomUtilizationRead,
)
from app.solver.instance_builder import build_instance
from app.solver.types import Assignment
from benchmark.metrics import compute_metrics

router = APIRouter(prefix="/analytics", tags=["analytics"])

_ANY_AUTHENTICATED = ["viewer", "dept_admin", "superadmin"]

# AuditLog actions that mark a finished solve (see app/tasks/solver_tasks.py).
_COMPLETION_ACTIONS = ("job.completed", "job.resolve_completed")


def _hours(t: dt_time) -> float:
    """A datetime.time as a plain float number of hours since midnight."""
    return t.hour + t.minute / 60 + t.second / 3600


async def _get_version_or_404(
    db: AsyncSession, schedule_version_id: uuid.UUID
) -> ScheduleVersion:
    result = await db.execute(
        select(ScheduleVersion).where(ScheduleVersion.id == schedule_version_id)
    )
    version = result.scalar_one_or_none()
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ScheduleVersion '{schedule_version_id}' not found",
        )
    return version


# ---------------------------------------------------------------------------
# GET /analytics/room-utilization
# ---------------------------------------------------------------------------

@router.get("/room-utilization", response_model=list[RoomUtilizationRead])
async def room_utilization(
    schedule_version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_ANY_AUTHENTICATED)),
) -> list[RoomUtilizationRead]:
    """
    For every room belonging to the version's tenant: what fraction of the
    tenant's total timeslots this room is occupied in this ScheduleVersion.
    """
    version = await _get_version_or_404(db, schedule_version_id)
    assignments = version.assignments or []

    rooms_result = await db.execute(
        select(Room).where(Room.tenant_id == version.tenant_id).order_by(Room.code)
    )
    rooms = rooms_result.scalars().all()

    timeslots_result = await db.execute(
        select(TimeSlot).where(TimeSlot.tenant_id == version.tenant_id)
    )
    total_slots = len(timeslots_result.scalars().all())

    assigned_counts: dict[str, int] = {}
    for a in assignments:
        room_id = str(a.get("room_id"))
        assigned_counts[room_id] = assigned_counts.get(room_id, 0) + 1

    return [
        RoomUtilizationRead(
            room_id=room.id,
            room_code=room.code,
            utilization_pct=(
                assigned_counts.get(str(room.id), 0) / total_slots * 100.0
                if total_slots
                else 0.0
            ),
            assigned_count=assigned_counts.get(str(room.id), 0),
            total_slots=total_slots,
        )
        for room in rooms
    ]


# ---------------------------------------------------------------------------
# GET /analytics/faculty-load
# ---------------------------------------------------------------------------

@router.get("/faculty-load", response_model=list[FacultyLoadRead])
async def faculty_load(
    schedule_version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_ANY_AUTHENTICATED)),
) -> list[FacultyLoadRead]:
    """
    Total scheduled hours and section count per instructor in this
    ScheduleVersion. Sections with no instructor assigned don't count
    toward anyone's load; an instructor with no assigned sections in this
    version is simply absent from the result (nothing to plot on a load
    balance chart).
    """
    version = await _get_version_or_404(db, schedule_version_id)
    assignments = version.assignments or []

    sections_result = await db.execute(
        select(Section).where(Section.tenant_id == version.tenant_id)
    )
    instructor_of_section = {
        str(s.id): s.instructor_id for s in sections_result.scalars().all()
    }

    timeslots_result = await db.execute(
        select(TimeSlot).where(TimeSlot.tenant_id == version.tenant_id)
    )
    hours_of_slot = {
        t.id: _hours(t.end_time) - _hours(t.start_time)
        for t in timeslots_result.scalars().all()
    }

    instructors_result = await db.execute(
        select(Instructor).where(Instructor.tenant_id == version.tenant_id)
    )
    instructors_by_id = {i.id: i for i in instructors_result.scalars().all()}

    hours_by_instructor: dict[uuid.UUID, float] = {}
    sections_by_instructor: dict[uuid.UUID, int] = {}

    for a in assignments:
        instructor_id = instructor_of_section.get(str(a.get("section_id")))
        if instructor_id is None:
            continue  # unassigned-instructor section: nobody's load
        duration = hours_of_slot.get(int(a["timeslot_id"]), 0.0)
        hours_by_instructor[instructor_id] = (
            hours_by_instructor.get(instructor_id, 0.0) + duration
        )
        sections_by_instructor[instructor_id] = (
            sections_by_instructor.get(instructor_id, 0) + 1
        )

    out = [
        FacultyLoadRead(
            instructor_id=instructor_id,
            instructor_name=instructors_by_id[instructor_id].name or "",
            scheduled_hours=hours,
            section_count=sections_by_instructor[instructor_id],
        )
        for instructor_id, hours in hours_by_instructor.items()
        if instructor_id in instructors_by_id
    ]
    out.sort(key=lambda r: r.instructor_name)
    return out


# ---------------------------------------------------------------------------
# GET /analytics/gap-hours-trend
# ---------------------------------------------------------------------------

@router.get("/gap-hours-trend", response_model=list[GapHoursTrendPoint])
async def gap_hours_trend(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_ANY_AUTHENTICATED)),
) -> list[GapHoursTrendPoint]:
    """
    Average student gap-hours across every completed/resolved solve for the
    current tenant, oldest first. Never errors on sparse history: with zero
    or one qualifying ScheduleVersion this simply returns a (possibly
    empty) list of that length rather than raising -- the sidecar shows an
    info message instead of a line chart when there are fewer than two
    points to draw a trend from.
    """
    tenant_id = current_tenant_id.get()

    audit_result = await db.execute(
        select(AuditLog)
        .where(AuditLog.action.in_(_COMPLETION_ACTIONS))
        .order_by(AuditLog.created_at.asc())
    )

    version_ids: list[uuid.UUID] = []
    for row in audit_result.scalars().all():
        raw_id = (row.new_value or {}).get("result_schedule_id")
        if not raw_id:
            continue
        try:
            version_ids.append(uuid.UUID(raw_id))
        except (TypeError, ValueError):
            continue

    if not version_ids:
        return []

    instance = await build_instance(db, tenant_id)

    points: list[GapHoursTrendPoint] = []
    for version_id in version_ids:
        version = await db.get(ScheduleVersion, version_id)
        if version is None:
            continue
        assignments = [
            Assignment(
                section_id=str(a["section_id"]),
                timeslot_id=int(a["timeslot_id"]),
                room_id=str(a["room_id"]),
            )
            for a in (version.assignments or [])
        ]
        metrics = compute_metrics(assignments, instance, solve_time=0.0)
        points.append(
            GapHoursTrendPoint(
                schedule_version_id=version.id,
                created_at=version.created_at,
                avg_gap_hours=metrics.average_student_gap_hours,
            )
        )

    points.sort(key=lambda p: p.created_at)
    return points
