"""
The bridge between the ORM layer and the solver layer.

``build_instance`` is the only place in the solver package that touches the
database. It reads one tenant's rows and returns plain dataclasses, so
everything downstream (cp_sat, validator, neighborhood) stays ORM-free and
testable without a DB.

Notes
-----
* Tenant scoping is explicit (``WHERE tenant_id = :tenant_id``) rather than
  relying on the ``current_tenant_id`` ContextVar hook in ``db.session``:
  Celery workers building an instance run outside a request, where that
  ContextVar is not set.
* Every query is ORDER BY id so the instance -- and therefore the CP-SAT
  model -- is identical from run to run.
* UUIDs become ``str``. A section whose ``instructor_id`` is NULL becomes
  ``NO_INSTRUCTOR`` (``""``). NULL list/int columns become ``[]`` / ``0``;
  preflight (stage 4) is what reports such rows as data errors.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Course, Enrollment, Instructor, Room, Section, TimeSlot
from app.solver.types import (
    NO_INSTRUCTOR,
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)


async def build_instance(db: AsyncSession, tenant_id: uuid.UUID) -> TimetableInstance:
    """Load one tenant's scheduling data and assemble a TimetableInstance."""

    async def _all(model):
        result = await db.execute(
            select(model).where(model.tenant_id == tenant_id).order_by(model.id)
        )
        return result.scalars().all()

    sections = await _all(Section)
    rooms = await _all(Room)
    instructors = await _all(Instructor)
    timeslots = await _all(TimeSlot)
    enrollments = await _all(Enrollment)
    # Display-only: course codes so explanations can name sections readably.
    course_code = {c.id: c.code for c in await _all(Course)}

    return TimetableInstance(
        sections=[
            SolverSection(
                section_id=str(s.id),
                course_id=str(s.course_id),
                instructor_id=str(s.instructor_id) if s.instructor_id is not None else NO_INSTRUCTOR,
                enrollment_count=s.enrollment_count or 0,
                requires_equipment=list(s.requires_equipment or []),
                code=course_code.get(s.course_id, ""),
            )
            for s in sections
        ],
        rooms=[
            SolverRoom(
                room_id=str(r.id),
                capacity=r.capacity,
                equipment=list(r.equipment or []),
                code=r.code or "",
            )
            for r in rooms
        ],
        instructors=[
            SolverInstructor(
                instructor_id=str(i.id),
                available_slot_ids=[int(x) for x in (i.available_slot_ids or [])],
                preferred_slot_ids=[int(x) for x in (i.preferred_slot_ids or [])],
                name=i.name or "",
            )
            for i in instructors
        ],
        timeslots=[
            SolverTimeSlot(
                slot_id=t.id,
                day=t.day,
                start_time=t.start_time.strftime("%H:%M:%S"),
                end_time=t.end_time.strftime("%H:%M:%S"),
            )
            for t in timeslots
        ],
        enrollments=[
            SolverEnrollment(student_id=e.student_id, section_id=str(e.section_id))
            for e in enrollments
        ],
    )
