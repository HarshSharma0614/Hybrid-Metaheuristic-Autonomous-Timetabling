"""
extensions.py - the shared Flask extension objects.

They are created here (not in app.py) so that models and routes can import
them without causing circular imports.
"""
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()
