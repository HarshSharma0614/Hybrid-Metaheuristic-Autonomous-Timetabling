import uuid
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict


class SolveRequest(BaseModel):
    penalty_weights: dict[str, float]
    time_limit_seconds: int = 120
    algorithm: str = "sa_tabu"


class ResolveRequest(BaseModel):
    """Body for POST /jobs/resolve -- a warm-start disruption re-solve."""

    base_schedule_version_id: uuid.UUID
    disrupted_section_ids: list[str]
    reason: str
    penalty_weights: dict[str, float] = {}


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    progress_pct: int
    error_message: Optional[str] = None
    result_schedule_id: Optional[uuid.UUID] = None
    result_data: Optional[dict] = None
    created_at: datetime
