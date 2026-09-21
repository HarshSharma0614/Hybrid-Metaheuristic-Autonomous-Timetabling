"""
Response schemas for the analytics API (app/api/v1/analytics.py).

These are plain read models -- the analytics endpoints never write
anything, they only aggregate existing ScheduleVersion / TimeSlot /
Section / Instructor rows for a tenant.
"""
import uuid
from datetime import datetime

from pydantic import BaseModel


class RoomUtilizationRead(BaseModel):
    room_id: uuid.UUID
    room_code: str
    utilization_pct: float
    assigned_count: int
    total_slots: int


class FacultyLoadRead(BaseModel):
    instructor_id: uuid.UUID
    instructor_name: str
    scheduled_hours: float
    section_count: int


class GapHoursTrendPoint(BaseModel):
    schedule_version_id: uuid.UUID
    created_at: datetime
    avg_gap_hours: float
