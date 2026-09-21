import uuid
from datetime import time
from pydantic import BaseModel, ConfigDict


class TimeSlotCreate(BaseModel):
    day: str
    start_time: time
    end_time: time


class TimeSlotRead(TimeSlotCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: uuid.UUID
