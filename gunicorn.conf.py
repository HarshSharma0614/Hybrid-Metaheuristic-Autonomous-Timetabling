"""
gunicorn.conf.py - Memory-conscious WSGI server defaults for Render Free (512 MB RAM).

Uses 1 gthread worker and 2 threads by default to stay safely within Render Free's
512 MB RAM and 0.1 CPU limits while supporting interactive timetable requests.
"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
worker_class = "gthread"
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
threads = int(os.environ.get("GUNICORN_THREADS", "2"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
max_requests = 500
max_requests_jitter = 50
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info")
preload_app = False
