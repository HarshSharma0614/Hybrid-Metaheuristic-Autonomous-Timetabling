"""
Shared slowapi rate limiter.

One ``Limiter`` instance, imported by ``app.main`` (to register it on the
app + the SlowAPIMiddleware + the 429 exception handler) and by any route
module that wants to put a per-route limit on an endpoint (``app.api.v1
.jobs`` for POST /jobs/solve, ``app.api.v1.auth`` for POST /auth/login).

Keyed by remote IP (``get_remote_address``) — good enough for a
departmental deployment behind Nginx, which is configured to pass the
real client IP through ``X-Real-IP``/``X-Forwarded-For``.

In-memory storage: the default ``slowapi``/``limits`` in-memory storage
is per-process. That's fine for this deployment (single Nginx-fronted API
process/replica set behind a shared Redis-backed Celery queue, not a
horizontally-scaled fleet of stateless rate-limit-critical API replicas);
see the README's "Known limitations" for the multi-replica caveat.
"""
from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)
