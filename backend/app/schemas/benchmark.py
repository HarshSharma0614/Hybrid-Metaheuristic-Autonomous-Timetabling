from typing import Optional

from pydantic import BaseModel


class BenchmarkRunRequest(BaseModel):
    # Filename inside benchmark/instances/, e.g. "comp01.ctt" -- never a
    # path (see app/api/v1/benchmarks.py for why).
    instance_name: str
    algorithm: str = "sa_tabu"
    best_known_penalty: Optional[float] = None


class BenchmarkJobEnqueued(BaseModel):
    job_id: str


class BenchmarkResultRead(BaseModel):
    hard_violation_count: int
    soft_penalty: float
    solve_time_seconds: float
    pct_gap_to_best_known: Optional[float] = None
    average_student_gap_hours: float
    faculty_preference_satisfaction_rate: float


class BenchmarkJobStatus(BaseModel):
    job_id: str
    status: str  # "queued" | "running" | "done" | "failed"
    error_message: Optional[str] = None
    result: Optional[BenchmarkResultRead] = None
