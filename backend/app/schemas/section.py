import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict


class SectionCreate(BaseModel):
    course_id: uuid.UUID
    instructor_id: Optional[uuid.UUID] = None
    enrollment_count: Optional[int] = None
    requires_equipment: list[str] = []


class SectionRead(SectionCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
