"""
Benchmark harness runner (BackgroundTasks edition -- no Celery, no Redis).

Mirrors ``app.tasks.solver_tasks``'s shape (plain sync function, never
retries, always ends in a terminal status), but for the benchmark harness
rather than a tenant's live schedule -- so it deliberately has NO database
dependency at all. A benchmark run against a static ITC instance file isn't
tenant data and doesn't produce a Schedule/ScheduleVersion row; its job
state (queued/running/done/failed + the resulting BenchmarkResult) lives in
an in-process dict, keyed by job id. Tokens/state are lost on process
restart -- acceptable for a single-server venv deployment used by
superadmin operators.
"""
from __future__ import annotations

import dataclasses

from app.core.logging import log
from benchmark.run_benchmark import run_benchmark_instance

# In-memory benchmark job store. Lost on process restart -- acceptable for
# a single-server venv deployment.
_BENCHMARK_JOBS: dict[str, dict] = {}


def job_key(job_id: str) -> str:
    return job_id


def _write_job_state(job_id: str, **fields) -> None:
    state = _BENCHMARK_JOBS.setdefault(job_id, {"job_id": job_id})
    state.update(fields)


def get_job_state(job_id: str) -> dict | None:
    return _BENCHMARK_JOBS.get(job_id)


def set_job_queued(job_id: str) -> None:
    """Seed a job's state as 'queued' before its BackgroundTask runs, so an
    immediate poll of GET /benchmarks/{job_id}/result never 404s."""
    _write_job_state(job_id, status="queued")


def run_benchmark_task(
    job_id: str,
    instance_path: str,
    algorithm: str = "sa_tabu",
    best_known_penalty: float | None = None,
) -> None:
    """
    Run the harness against ``instance_path`` and persist the result to the
    in-process store under the job's id. Every path -- success, an
    infeasible instance, or an unhandled crash -- ends with ``status`` in
    ``{"done", "failed"}`` so a poller never sees "running" forever, same
    contract as ``solve_timetable_bg``.
    """
    _write_job_state(job_id, status="running")

    try:
        metrics, _instance, _assignments, cp_result = run_benchmark_instance(
            instance_path, algorithm=algorithm, best_known_penalty=best_known_penalty
        )
        if not cp_result.feasible:
            _write_job_state(
                job_id,
                status="failed",
                error_message=(
                    "CP-SAT could not find a feasible schedule for this "
                    f"instance: {cp_result.message}"
                ),
            )
            return

        _write_job_state(
            job_id,
            status="done",
            result=dataclasses.asdict(metrics),
        )

    except Exception as exc:  # noqa: BLE001 -- always report a terminal status
        log.error("benchmark.task.failed", job_id=job_id, error=str(exc))
        _write_job_state(job_id, status="failed", error_message=str(exc))
