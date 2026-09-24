"""
Structured (JSON) logging configuration.

Every log line the app emits — API layer, Celery workers, solver — goes
through ``log`` (a ``structlog`` bound logger) instead of ``print()`` or
the stdlib ``logging`` module directly, so log aggregators (CloudWatch,
Loki, Datadog, ...) get one JSON object per line with a consistent shape:
``{"event": "...", "level": "...", "logger": "...", "timestamp": "...",
...structured fields}``.

Import ``log`` from here anywhere in the codebase:

    from app.core.logging import log
    log.info("solver.cp_sat.started", job_id=job_id, section_count=42)

``configure_logging()`` is called once, at process start, from
``app.main`` (API/gunicorn process) and from ``app.tasks.celery_app``
(worker process) — both processes get the same JSON shape so a single
log pipeline can parse both.
"""
from __future__ import annotations

import logging
import sys

import structlog


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog (and the stdlib logging it wraps) for JSON output."""
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, level.upper(), logging.INFO),
    )

    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        cache_logger_on_first_use=True,
    )


# Configure eagerly at import time too, with the sensible default, so any
# module that does `from app.core.logging import log` before
# configure_logging() has explicitly run (e.g. in tests that import
# app.main indirectly) still gets JSON-formatted output rather than
# structlog's unconfigured default.
configure_logging()

log = structlog.get_logger()
