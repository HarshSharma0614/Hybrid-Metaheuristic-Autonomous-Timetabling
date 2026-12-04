"""
gunicorn.conf.py - Production WSGI server configuration for Render.

Automatically discovered by `gunicorn app:app`.
- Binds to Render's assigned $PORT on 0.0.0.0.
- Uses 1 gthread worker with 4 threads by default so CP-SAT / Simulated Annealing
  background solver threads run reliably within Render Starter RAM limits while
  handling concurrent HTTP requests cleanly.
"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
worker_class = "gthread"
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "180"))
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info")
preload_app = False
