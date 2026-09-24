import uuid
from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field


class ScheduleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    status: str
    created_at: datetime


class ScheduleVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    assignments: Any  # list of {section_id, timeslot_id, room_id}
    soft_penalty: Optional[float] = None
    hard_violations: int
    created_at: datetime


class ScheduleDetailRead(ScheduleRead):
    """ScheduleRead plus its latest ScheduleVersion (None if it hasn't been
    solved yet -- a Schedule row is only ever created alongside its first
    version by the solve pipeline, but the field stays optional defensively)."""

    latest_version: Optional[ScheduleVersionRead] = None


class ExplainResponse(BaseModel):
    section_id: str
    explanation: str


class OverrideRequest(BaseModel):
    """A human decision to move one section. Applied even if it breaks hard
    constraints (the response warns; it never blocks) -- but ``reason`` is
    mandatory so the audit trail records *why* a person chose to do it."""

    section_id: str
    new_timeslot_id: int
    new_room_id: str
    reason: str = Field(min_length=1)


class OverrideResponse(BaseModel):
    accepted: bool
    constraint_warnings: list[str]
