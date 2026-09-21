"""
API wrapper around the stage-13 benchmark harness (``benchmark/``).

Superadmin-only: running the harness burns CP-SAT/SA-Tabu compute against a
benchmark instance file, not tenant data, so it's an operator action rather
than something every tenant admin should be able to trigger.

Like ``app.tasks.solver_tasks``, the actual run happens via FastAPI
BackgroundTasks (``app.tasks.benchmark_tasks.run_benchmark_task``) off the
request/response cycle -- POST /benchmarks/run only enqueues and returns a
job id; progress and the final BenchmarkResult are polled via
GET /benchmarks/{job_id}/result, same shape as GET /jobs/{id}.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status

from app.core.deps import require_role
from app.db.models import User
from app.schemas.benchmark import (
    BenchmarkJobEnqueued,
    BenchmarkJobStatus,
    BenchmarkResultRead,
    BenchmarkRunRequest,
)
from app.tasks.benchmark_tasks import get_job_state, run_benchmark_task, set_job_queued

router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])

_SUPERADMIN_ONLY = ["superadmin"]

# benchmark/instances/ relative to the backend/ package root (this file is
# backend/app/api/v1/benchmarks.py).
_INSTANCES_DIR = Path(__file__).resolve().parents[3] / "benchmark" / "instances"


def _resolve_instance_path(instance_name: str) -> Path:
    """
    Resolve ``instance_name`` to a file inside ``benchmark/instances/``,
    rejecting anything that would escape that directory (a bare filename
    is expected, not a path -- no '/', no '..').
    """
    candidate = (_INSTANCES_DIR / instance_name).resolve()
    instances_dir = _INSTANCES_DIR.resolve()
    if instances_dir not in candidate.parents and candidate != instances_dir:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="instance_name must name a file directly inside benchmark/instances/",
        )
    if not candidate.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Instance file '{instance_name}' not found in benchmark/instances/. "
                "See benchmark/README_INSTANCES.md for where to download real "
                "ITC2007/ITC2019 instances."
            ),
        )
    return candidate


@router.post("/run", response_model=BenchmarkJobEnqueued)
async def run_benchmark(
    body: BenchmarkRunRequest,
    background_tasks: BackgroundTasks,
    _user: User = Depends(require_role(_SUPERADMIN_ONLY)),
) -> BenchmarkJobEnqueued:
    instance_path = _resolve_instance_path(body.instance_name)

    job_id = str(uuid.uuid4())
    set_job_queued(job_id)
    background_tasks.add_task(
        run_benchmark_task, job_id, str(instance_path), body.algorithm, body.best_known_penalty
    )

    return BenchmarkJobEnqueued(job_id=job_id)


@router.get("/{job_id}/result", response_model=BenchmarkJobStatus)
async def get_benchmark_result(
    job_id: str,
    _user: User = Depends(require_role(_SUPERADMIN_ONLY)),
) -> BenchmarkJobStatus:
    state = get_job_state(job_id)
    if state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Benchmark job '{job_id}' not found",
        )

    result = state.get("result")
    return BenchmarkJobStatus(
        job_id=job_id,
        status=state.get("status", "unknown"),
        error_message=state.get("error_message"),
        result=BenchmarkResultRead(**result) if result else None,
    )
