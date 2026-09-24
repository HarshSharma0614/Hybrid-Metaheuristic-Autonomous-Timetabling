import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict


class InstructorCreate(BaseModel):
    name: str
    email: Optional[str] = None
    available_slot_ids: list[int] = []
    preferred_slot_ids: list[int] = []


class InstructorRead(InstructorCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
