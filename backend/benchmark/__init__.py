"""
Stage 13 -- formal benchmarking harness.

Runs the existing CP-SAT + SA/Tabu pipeline (``app.solver``) against
ITC2007 track-3 (curriculum-based course timetabling) instances and reports
a measured percent gap to the track's published best-known soft-penalty
scores, turning the "100% feasibility" claim from earlier stages into a
defensible, reproducible number.

Sibling of ``app`` (not a sub-package of it) so it stays a standalone,
independently runnable harness -- ``python benchmark/run_benchmark.py`` works
from a checkout with no ASGI server, Celery worker, or database running.
"""
