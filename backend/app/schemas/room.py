import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict


class RoomCreate(BaseModel):
    code: str
    capacity: int
    equipment: list[str] = []
    building: Optional[str] = None


class RoomRead(RoomCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
