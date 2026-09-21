"""
Bulk CSV/Excel import of scheduling entities, plus preflight validation
of the resulting DB state.

Import order matters: courses/rooms/instructors/timeslots are upserted
first (no dependencies), then sections (references course_id /
instructor_id), then enrollments (references section_id). IDs present
in the source files are preserved as the actual primary keys wherever
another file's foreign key depends on them (courses, instructors,
sections) so that cross-file references stay intact after import.
"""
import io
import uuid
from datetime import datetime
from typing import Any, Optional

import pandas as pd
from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._common import load_current_tenant_instance
from app.core.deps import get_db, require_role
from app.db.models import Course, Enrollment, Instructor, Room, Section, TimeSlot
from app.db.session import current_tenant_id
from app.solver.preflight import validate_instance

router = APIRouter(prefix="/import", tags=["import"])

_WRITE_ROLES = ["dept_admin", "superadmin"]


# ---------------------------------------------------------------------------
# File parsing / value-cleaning helpers
# ---------------------------------------------------------------------------

async def _read_table(upload: UploadFile) -> pd.DataFrame:
    raw = await upload.read()
    name = (upload.filename or "").lower()
    buf = io.BytesIO(raw)
    if name.endswith(".xlsx") or name.endswith(".xls"):
        return pd.read_excel(buf, dtype=str)
    return pd.read_csv(buf, dtype=str)


def _clean(val: Any) -> Optional[str]:
    """Normalize a pandas cell to None or a stripped string."""
    if val is None:
        return None
    if isinstance(val, float) and pd.isna(val):
        return None
    s = str(val).strip()
    return s if s != "" else None


def _clean_int(val: Any) -> Optional[int]:
    s = _clean(val)
    return int(s) if s is not None else None


def _clean_uuid(val: Any) -> Optional[uuid.UUID]:
    s = _clean(val)
    return uuid.UUID(s) if s is not None else None


def _split_list(val: Any) -> list[str]:
    s = _clean(val)
    if s is None:
        return []
    return [v.strip() for v in s.split(";") if v.strip()]


def _split_int_list(val: Any) -> list[int]:
    return [int(v) for v in _split_list(val)]


def _clean_time(val: Any):
    s = _clean(val)
    if s is None:
        return None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized time format: {s!r}")


# ---------------------------------------------------------------------------
# Per-entity upsert (insert-or-update) functions
# ---------------------------------------------------------------------------

async def _upsert_courses(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    n = 0
    for _, row in df.iterrows():
        code = _clean(row.get("code"))
        if not code:
            continue
        row_id = _clean_uuid(row.get("id"))
        existing = None
        if row_id is not None:
            existing = (
                await db.execute(
                    select(Course).where(Course.tenant_id == tenant_id, Course.id == row_id)
                )
            ).scalar_one_or_none()
        if existing is None:
            existing = (
                await db.execute(
                    select(Course).where(Course.tenant_id == tenant_id, Course.code == code)
                )
            ).scalar_one_or_none()

        title = _clean(row.get("title"))
        credit_hours = _clean_int(row.get("credit_hours"))

        if existing is None:
            db.add(
                Course(
                    id=row_id or uuid.uuid4(),
                    tenant_id=tenant_id,
                    code=code,
                    title=title,
                    credit_hours=credit_hours,
                )
            )
        else:
            existing.title = title
            existing.credit_hours = credit_hours
        n += 1
    await db.flush()
    return n


async def _upsert_rooms(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    n = 0
    for _, row in df.iterrows():
        code = _clean(row.get("code"))
        if not code:
            continue
        row_id = _clean_uuid(row.get("id"))
        existing = None
        if row_id is not None:
            existing = (
                await db.execute(
                    select(Room).where(Room.tenant_id == tenant_id, Room.id == row_id)
                )
            ).scalar_one_or_none()
        if existing is None:
            existing = (
                await db.execute(
                    select(Room).where(Room.tenant_id == tenant_id, Room.code == code)
                )
            ).scalar_one_or_none()

        # capacity is NOT NULL at the DB level, so a blank/missing value
        # is stored as 0 rather than crashing the import — preflight's
        # "missing or zero required field" check is what should surface
        # this as an actionable error, not an unhandled DB IntegrityError.
        capacity = _clean_int(row.get("capacity"))
        if capacity is None:
            capacity = 0
        equipment = _split_list(row.get("equipment"))
        building = _clean(row.get("building"))

        if existing is None:
            db.add(
                Room(
                    id=row_id or uuid.uuid4(),
                    tenant_id=tenant_id,
                    code=code,
                    capacity=capacity,
                    equipment=equipment,
                    building=building,
                )
            )
        else:
            existing.capacity = capacity
            existing.equipment = equipment
            existing.building = building
        n += 1
    await db.flush()
    return n


async def _upsert_instructors(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    n = 0
    for _, row in df.iterrows():
        row_id = _clean_uuid(row.get("id"))
        name = _clean(row.get("name"))
        if not name:
            continue
        existing = None
        if row_id is not None:
            existing = (
                await db.execute(
                    select(Instructor).where(
                        Instructor.tenant_id == tenant_id, Instructor.id == row_id
                    )
                )
            ).scalar_one_or_none()

        email = _clean(row.get("email"))
        available_slot_ids = _split_int_list(row.get("available_slot_ids"))
        preferred_slot_ids = _split_int_list(row.get("preferred_slot_ids"))

        if existing is None:
            db.add(
                Instructor(
                    id=row_id or uuid.uuid4(),
                    tenant_id=tenant_id,
                    name=name,
                    email=email,
                    available_slot_ids=available_slot_ids,
                    preferred_slot_ids=preferred_slot_ids,
                )
            )
        else:
            existing.name = name
            existing.email = email
            existing.available_slot_ids = available_slot_ids
            existing.preferred_slot_ids = preferred_slot_ids
        n += 1
    await db.flush()
    return n


async def _upsert_timeslots(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    """
    TimeSlot's PK is a global autoincrement int not referenced by any
    other imported entity, so — unlike courses/instructors/sections —
    we never force the source file's id onto the row. Upsert instead by
    the model's own natural unique key (tenant_id, day, start_time).
    """
    n = 0
    for _, row in df.iterrows():
        day = _clean(row.get("day"))
        start_time = _clean_time(row.get("start_time"))
        end_time = _clean_time(row.get("end_time"))
        if not day or start_time is None or end_time is None:
            continue

        existing = (
            await db.execute(
                select(TimeSlot).where(
                    TimeSlot.tenant_id == tenant_id,
                    TimeSlot.day == day,
                    TimeSlot.start_time == start_time,
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            db.add(TimeSlot(tenant_id=tenant_id, day=day, start_time=start_time, end_time=end_time))
        else:
            existing.end_time = end_time
        n += 1
    await db.flush()
    return n


async def _upsert_sections(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    n = 0
    for _, row in df.iterrows():
        row_id = _clean_uuid(row.get("id"))
        course_id = _clean_uuid(row.get("course_id"))
        if course_id is None:
            continue
        instructor_id = _clean_uuid(row.get("instructor_id"))
        enrollment_count = _clean_int(row.get("enrollment_count"))
        requires_equipment = _split_list(row.get("requires_equipment"))

        existing = None
        if row_id is not None:
            existing = (
                await db.execute(
                    select(Section).where(Section.tenant_id == tenant_id, Section.id == row_id)
                )
            ).scalar_one_or_none()

        if existing is None:
            db.add(
                Section(
                    id=row_id or uuid.uuid4(),
                    tenant_id=tenant_id,
                    course_id=course_id,
                    instructor_id=instructor_id,
                    enrollment_count=enrollment_count,
                    requires_equipment=requires_equipment,
                )
            )
        else:
            existing.course_id = course_id
            existing.instructor_id = instructor_id
            existing.enrollment_count = enrollment_count
            existing.requires_equipment = requires_equipment
        n += 1
    await db.flush()
    return n


async def _upsert_enrollments(db: AsyncSession, df: pd.DataFrame, tenant_id) -> int:
    n = 0
    for _, row in df.iterrows():
        row_id = _clean_uuid(row.get("id"))
        student_id = _clean(row.get("student_id"))
        section_id = _clean_uuid(row.get("section_id"))
        if not student_id or section_id is None:
            continue

        existing = None
        if row_id is not None:
            existing = (
                await db.execute(
                    select(Enrollment).where(
                        Enrollment.tenant_id == tenant_id, Enrollment.id == row_id
                    )
                )
            ).scalar_one_or_none()
        if existing is None:
            existing = (
                await db.execute(
                    select(Enrollment).where(
                        Enrollment.tenant_id == tenant_id,
                        Enrollment.student_id == student_id,
                        Enrollment.section_id == section_id,
                    )
                )
            ).scalar_one_or_none()

        if existing is None:
            db.add(
                Enrollment(
                    id=row_id or uuid.uuid4(),
                    tenant_id=tenant_id,
                    student_id=student_id,
                    section_id=section_id,
                )
            )
        else:
            existing.student_id = student_id
            existing.section_id = section_id
        n += 1
    await db.flush()
    return n


# ---------------------------------------------------------------------------
# POST /import/upload
# ---------------------------------------------------------------------------

@router.post("/upload")
async def upload_import(
    courses: Optional[UploadFile] = File(None),
    sections: Optional[UploadFile] = File(None),
    rooms: Optional[UploadFile] = File(None),
    instructors: Optional[UploadFile] = File(None),
    timeslots: Optional[UploadFile] = File(None),
    enrollments: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    _user=Depends(require_role(_WRITE_ROLES)),
) -> dict:
    """
    Accepts up to 6 optional CSV/XLSX files (courses, sections, rooms,
    instructors, timeslots, enrollments) and upserts each into the DB.
    After every provided file is imported, runs preflight.validate_instance()
    against the tenant's combined data and reports the result. Import is
    idempotent — a 200 with preflight errors still means the import
    succeeded; it's the *data* that needs fixing before a solve.
    """
    tenant_id = current_tenant_id.get()
    imported: dict[str, int] = {}

    # Dependency order: courses/rooms/instructors/timeslots have no FKs
    # into other imported entities; sections depend on courses+instructors;
    # enrollments depend on sections.
    if courses is not None:
        df = await _read_table(courses)
        imported["courses"] = await _upsert_courses(db, df, tenant_id)
    if rooms is not None:
        df = await _read_table(rooms)
        imported["rooms"] = await _upsert_rooms(db, df, tenant_id)
    if instructors is not None:
        df = await _read_table(instructors)
        imported["instructors"] = await _upsert_instructors(db, df, tenant_id)
    if timeslots is not None:
        df = await _read_table(timeslots)
        imported["timeslots"] = await _upsert_timeslots(db, df, tenant_id)
    if sections is not None:
        df = await _read_table(sections)
        imported["sections"] = await _upsert_sections(db, df, tenant_id)
    if enrollments is not None:
        df = await _read_table(enrollments)
        imported["enrollments"] = await _upsert_enrollments(db, df, tenant_id)

    await db.commit()

    instance = await load_current_tenant_instance(db)
    preflight_result = validate_instance(instance)

    return {
        "imported": imported,
        "preflight": {
            "is_valid": preflight_result.is_valid,
            "errors": preflight_result.errors,
        },
    }
