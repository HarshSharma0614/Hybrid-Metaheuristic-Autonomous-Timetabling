import uuid
from pydantic import BaseModel, ConfigDict


class EnrollmentCreate(BaseModel):
    student_id: str
    section_id: uuid.UUID


class EnrollmentRead(EnrollmentCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
