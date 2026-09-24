"""
Shared helper for the v1 API layer: loads the current tenant's scheduling
data out of the DB into an InstanceData, ready for preflight.validate_instance().
Used by both the bulk-import endpoint (to validate right after an upload)
and the standalone GET /validate endpoint, so both run the exact same
query shape and the same checks.
"""
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Course, Enrollment, Instructor, Room, Section, TimeSlot
from app.solver.preflight import InstanceData


def _row(obj: Any, fields: list[str]) -> dict:
    return {f: getattr(obj, f) for f in fields}


async def load_current_tenant_instance(db: AsyncSession) -> InstanceData:
    """
    Query every scheduling entity table (auto-filtered to the tenant
    pinned on this request by the do_orm_execute event) and assemble
    an InstanceData out of the results.
    """
    courses = (await db.execute(select(Course))).scalars().all()
    rooms = (await db.execute(select(Room))).scalars().all()
    instructors = (await db.execute(select(Instructor))).scalars().all()
    timeslots = (await db.execute(select(TimeSlot))).scalars().all()
    sections = (await db.execute(select(Section))).scalars().all()
    enrollments = (await db.execute(select(Enrollment))).scalars().all()

    return InstanceData(
        courses=[_row(c, ["id", "code", "title", "credit_hours"]) for c in courses],
        rooms=[_row(r, ["id", "code", "capacity", "equipment", "building"]) for r in rooms],
        instructors=[
            _row(i, ["id", "name", "email", "available_slot_ids", "preferred_slot_ids"])
            for i in instructors
        ],
        timeslots=[_row(t, ["id", "day", "start_time", "end_time"]) for t in timeslots],
        sections=[
            _row(s, ["id", "course_id", "instructor_id", "enrollment_count", "requires_equipment"])
            for s in sections
        ],
        enrollments=[_row(e, ["id", "student_id", "section_id"]) for e in enrollments],
    )
