"""
wsgi.py - Production WSGI entry point for Render Free Web Service.

Start command:
    gunicorn wsgi:app --bind 0.0.0.0:$PORT --workers 1 --threads 2 --timeout 120
"""
from app import create_app
from config import ProductionConfig

app = create_app(ProductionConfig)
