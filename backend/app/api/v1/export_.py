"""
Excel export of a schedule's latest version.

Assignment rows only store bare foreign keys (section_id, timeslot_id,
room_id -- see app.solver.types.Assignment / ScheduleVersion.assignments),
so this module joins back to Section -> Course/Instructor and
Room/TimeSlot to build a human-readable timetable sheet.
"""
import io
import uuid
from datetime import time

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_role
from app.db.models import Course, Instructor, Room, Schedule, ScheduleVersion, Section, TimeSlot, User

router = APIRouter(prefix="/schedules", tags=["schedules"])

_READ_ROLES = ["viewer", "dept_admin", "superadmin"]

_HEADERS = [
    "Day", "Start", "End", "Course Code", "Section ID", "Instructor", "Room", "Enrollment",
]

# Used only to order weekdays sensibly in the sheet; any day name not in
# here (unexpected data) sorts after the known days rather than raising.
_DAY_ORDER = {
    "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
    "Friday": 4, "Saturday": 5, "Sunday": 6,
}


def _time_str(t: time) -> str:
    return t.strftime("%H:%M")


@router.get("/{schedule_id}/export")
async def export_schedule(
    schedule_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role(_READ_ROLES)),
) -> StreamingResponse:
    """
    Build an .xlsx timetable from the schedule's latest ScheduleVersion and
    stream it back as an attachment.
    """
    result = await db.execute(select(Schedule).where(Schedule.id == schedule_id))
    schedule = result.scalar_one_or_none()
    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule '{schedule_id}' not found",
        )

    result = await db.execute(
        select(ScheduleVersion)
        .where(ScheduleVersion.schedule_id == schedule_id)
        .order_by(ScheduleVersion.version_number.desc())
        .limit(1)
    )
    version = result.scalar_one_or_none()
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Schedule '{schedule_id}' has no versions to export",
        )

    assignments: list[dict] = version.assignments or []

    section_ids = {uuid.UUID(a["section_id"]) for a in assignments}
    room_ids = {uuid.UUID(a["room_id"]) for a in assignments}
    timeslot_ids = {int(a["timeslot_id"]) for a in assignments}

    sections: dict[uuid.UUID, Section] = {}
    if section_ids:
        result = await db.execute(select(Section).where(Section.id.in_(section_ids)))
        sections = {s.id: s for s in result.scalars().all()}

    course_ids = {s.course_id for s in sections.values()}
    courses: dict[uuid.UUID, Course] = {}
    if course_ids:
        result = await db.execute(select(Course).where(Course.id.in_(course_ids)))
        courses = {c.id: c for c in result.scalars().all()}

    instructor_ids = {s.instructor_id for s in sections.values() if s.instructor_id}
    instructors: dict[uuid.UUID, Instructor] = {}
    if instructor_ids:
        result = await db.execute(select(Instructor).where(Instructor.id.in_(instructor_ids)))
        instructors = {i.id: i for i in result.scalars().all()}

    rooms: dict[uuid.UUID, Room] = {}
    if room_ids:
        result = await db.execute(select(Room).where(Room.id.in_(room_ids)))
        rooms = {r.id: r for r in result.scalars().all()}

    timeslots: dict[int, TimeSlot] = {}
    if timeslot_ids:
        result = await db.execute(select(TimeSlot).where(TimeSlot.id.in_(timeslot_ids)))
        timeslots = {t.id: t for t in result.scalars().all()}

    rows = []
    for a in assignments:
        section = sections.get(uuid.UUID(a["section_id"]))
        room = rooms.get(uuid.UUID(a["room_id"]))
        slot = timeslots.get(int(a["timeslot_id"]))
        if section is None or room is None or slot is None:
            # Referenced row no longer exists (e.g. deleted since the solve
            # ran) -- skip rather than fail the whole export.
            continue

        course = courses.get(section.course_id)
        instructor = instructors.get(section.instructor_id) if section.instructor_id else None

        rows.append(
            {
                "day": slot.day,
                "start_time": slot.start_time,
                "end_time": slot.end_time,
                "course_code": course.code if course else "",
                "section_id": str(section.id),
                "instructor": instructor.name if instructor else "",
                "room": room.code,
                "enrollment": section.enrollment_count or 0,
            }
        )

    rows.sort(key=lambda r: (_DAY_ORDER.get(r["day"], len(_DAY_ORDER)), r["start_time"]))

    wb = Workbook()
    ws = wb.active
    ws.title = "Timetable"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    for col_idx, header in enumerate(_HEADERS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for row_idx, r in enumerate(rows, start=2):
        ws.cell(row=row_idx, column=1, value=r["day"])
        ws.cell(row=row_idx, column=2, value=_time_str(r["start_time"]))
        ws.cell(row=row_idx, column=3, value=_time_str(r["end_time"]))
        ws.cell(row=row_idx, column=4, value=r["course_code"])
        ws.cell(row=row_idx, column=5, value=r["section_id"])
        ws.cell(row=row_idx, column=6, value=r["instructor"])
        ws.cell(row=row_idx, column=7, value=r["room"])
        ws.cell(row=row_idx, column=8, value=r["enrollment"])

    # Auto-size columns from the widest cell in each (header included).
    for col_idx, header in enumerate(_HEADERS, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = len(header)
        for row_idx in range(2, len(rows) + 2):
            value = ws.cell(row=row_idx, column=col_idx).value
            if value is not None:
                max_len = max(max_len, len(str(value)))
        ws.column_dimensions[col_letter].width = max_len + 2

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    filename = f"timetable_{schedule_id}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
