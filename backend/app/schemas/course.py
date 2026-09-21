import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict


class CourseCreate(BaseModel):
    code: str
    title: str
    credit_hours: Optional[int] = None


class CourseRead(CourseCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
