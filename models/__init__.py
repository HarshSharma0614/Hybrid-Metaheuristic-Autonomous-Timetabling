"""Importing everything here lets other files write: from models import User, Course"""
from .models import (  # noqa: F401
    AttendanceRecord,
    Classroom,
    ConstraintSetting,
    Course,
    Department,
    Generation,
    Section,
    SwapRequest,
    Teacher,
    TimeSlot,
    TimetableEntry,
    User,
    DAYS,
    MAX_SEMESTER,
    ROOM_TYPES,
)
