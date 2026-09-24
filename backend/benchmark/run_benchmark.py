#!/usr/bin/env python
"""
Standalone benchmark runner -- NOT a FastAPI route. Runs the full CP-SAT ->
SA/Tabu pipeline against one ITC2007 track-3 instance file and writes a
markdown report.

Usage
-----
::

    python benchmark/run_benchmark.py <instance_file> [--best-known <score>]
    python benchmark/run_benchmark.py <instance_file> --algorithm cp_sat_only

Run from the ``backend/`` directory (or with ``backend/`` on ``PYTHONPATH``)
so both the ``app`` and ``benchmark`` packages resolve.

When real instances are available (see benchmark/README_INSTANCES.md),
prioritize the ITC2007 Early set first (comp01-comp07): these have the most
complete published best-known scores, so they're the ones ``--best-known``
is actually comparable against.

Never hangs: CP-SAT is always given ``--time-limit`` seconds (default
``settings.SOLVER_TIME_LIMIT_SECONDS``) as a hard wall-clock cap, exactly
like the rest of the solver pipeline.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Optional

# Allow ``python benchmark/run_benchmark.py ...`` to work when invoked
# directly (sys.path[0] is then benchmark/, not backend/, so the sibling
# ``app`` and ``benchmark`` packages wouldn't otherwise resolve). A no-op
# when the script is already run as ``python -m benchmark.run_benchmark``
# or with backend/ already on PYTHONPATH.
_BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from app.core.config import settings
from app.solver import cp_sat, sa_tabu
from app.solver.penalty import PenaltyWeights
from app.solver.types import Assignment, CPSATResult, TimetableInstance
from benchmark import itc_loader
from benchmark.metrics import BenchmarkResult, compute_metrics

_PROJECT_ROOT = Path(__file__).resolve().parents[2]  # .../timetabler/
_DEFAULT_REPORT_PATH = _PROJECT_ROOT / "benchmark_report.md"


def run_benchmark_instance(
    instance_path: str,
    algorithm: str = "sa_tabu",
    best_known_penalty: Optional[float] = None,
    time_limit: Optional[int] = None,
) -> tuple[BenchmarkResult, TimetableInstance, list[Assignment], CPSATResult]:
    """
    Load ``instance_path``, run the pipeline, and score the result.

    Returns ``(metrics, instance, assignments, cp_result)`` so a caller
    (the CLI below, tests, or a future batch script) has both the summary
    numbers and the raw pieces that produced them. If CP-SAT itself is
    infeasible/times out, ``assignments`` is ``[]`` and the returned
    metrics are computed against that empty schedule (so every metric
    field is still populated -- ``hard_violation_count`` will simply be
    high, one UNASSIGNED violation per course).
    """
    time_limit = time_limit or settings.SOLVER_TIME_LIMIT_SECONDS
    instance = itc_loader.parse_itc2007(instance_path)

    start = time.perf_counter()
    cp_result = cp_sat.solve(
        instance, time_limit=time_limit, num_workers=settings.SOLVER_NUM_WORKERS
    )

    if not cp_result.feasible:
        solve_time = time.perf_counter() - start
        metrics = compute_metrics([], instance, solve_time, best_known_penalty)
        return metrics, instance, [], cp_result

    if algorithm == "sa_tabu":
        best_assignments = sa_tabu.optimize(
            cp_result, instance, PenaltyWeights(), job_id="benchmark"
        )
    elif algorithm == "cp_sat_only":
        best_assignments = cp_result.assignments
    else:
        raise ValueError(f"Unknown algorithm '{algorithm}' (expected 'sa_tabu' or 'cp_sat_only')")

    solve_time = time.perf_counter() - start
    metrics = compute_metrics(best_assignments, instance, solve_time, best_known_penalty)
    return metrics, instance, best_assignments, cp_result


def _fmt(value) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def render_report(
    metrics: BenchmarkResult,
    instance_path: str,
    algorithm: str,
    cp_result: CPSATResult,
) -> str:
    lines = [
        "# Benchmark Report",
        "",
        f"* Instance: `{instance_path}`",
        f"* Algorithm: `{algorithm}`",
        f"* CP-SAT status: `{cp_result.status}`" + ("" if cp_result.feasible else f" -- {cp_result.message}"),
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Hard violations | {_fmt(metrics.hard_violation_count)} |",
        f"| Soft penalty | {_fmt(metrics.soft_penalty)} |",
        f"| Solve time (s) | {_fmt(metrics.solve_time_seconds)} |",
        f"| % gap to best-known | {_fmt(metrics.pct_gap_to_best_known)} |",
        f"| Avg. student gap-hours | {_fmt(metrics.average_student_gap_hours)} |",
        f"| Faculty preference satisfaction rate | {_fmt(metrics.faculty_preference_satisfaction_rate)} |",
        "",
    ]
    return "\n".join(lines)


def write_report(
    metrics: BenchmarkResult,
    instance_path: str,
    algorithm: str,
    cp_result: CPSATResult,
    out_path: Optional[Path] = None,
) -> Path:
    out_path = out_path or _DEFAULT_REPORT_PATH
    out_path.write_text(render_report(metrics, instance_path, algorithm, cp_result), encoding="utf-8")
    return out_path


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance_file", help="Path to an ITC2007 track-3 instance file")
    parser.add_argument("--best-known", type=float, default=None, dest="best_known")
    parser.add_argument("--algorithm", default="sa_tabu", choices=["sa_tabu", "cp_sat_only"])
    parser.add_argument(
        "--time-limit",
        type=int,
        default=None,
        help="CP-SAT wall-clock cap in seconds (default: settings.SOLVER_TIME_LIMIT_SECONDS)",
    )
    args = parser.parse_args(argv)

    metrics, _instance, _assignments, cp_result = run_benchmark_instance(
        args.instance_file,
        algorithm=args.algorithm,
        best_known_penalty=args.best_known,
        time_limit=args.time_limit,
    )
    report_path = write_report(metrics, args.instance_file, args.algorithm, cp_result)
    print(render_report(metrics, args.instance_file, args.algorithm, cp_result))
    print(f"Wrote {report_path}")

    if not cp_result.feasible:
        print(f"WARNING: CP-SAT could not find a feasible schedule: {cp_result.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
