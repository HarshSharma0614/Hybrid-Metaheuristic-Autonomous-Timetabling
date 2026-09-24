"""
slot_tools.py - helpers for creating time slots in bulk.

Typing 30 time slots by hand is boring, so the admin can describe a weekly
pattern ("Monday to Friday, 6 periods of 60 minutes starting at 09:00, with a
60 minute break after period 4") and this file turns it into TimeSlot rows.
The demo data uses the same functions.
"""
from datetime import datetime, timedelta

from extensions import db
from models import TimeSlot

_BASE_DAY = datetime(2000, 1, 1)


def build_week_pattern(days, first_start, period_minutes, periods, break_after=0, break_minutes=0):
    """
    Return a list of (day, slot_index, start_time, end_time).

    first_start   - a datetime.time for the first period
    break_after   - insert a break after this many periods (0 = no break)
    Raises ValueError if the periods would run past midnight.
    """
    pattern = []
    for day in days:
        cursor = datetime.combine(_BASE_DAY, first_start)
        for index in range(periods):
            if break_after and index == break_after:
                cursor += timedelta(minutes=break_minutes)
            end = cursor + timedelta(minutes=period_minutes)
            if end.day != _BASE_DAY.day:
                raise ValueError("The periods run past midnight. Use fewer or shorter periods.")
            pattern.append((day, index, cursor.time(), end.time()))
            cursor = end
    return pattern


def add_slots(pattern):
    """
    Add the pattern to the database (the caller commits).
    A slot is skipped if that day and period already exist, or if it overlaps
    an existing slot on the same day.  Returns (created, skipped).
    """
    existing = {}
    for slot in TimeSlot.query.all():
        existing.setdefault(slot.day, []).append(slot)

    created = skipped = 0
    for day, index, start, end in pattern:
        others = existing.setdefault(day, [])
        clash = any(o.slot_index == index or (start < o.end_time and o.start_time < end) for o in others)
        if clash:
            skipped += 1
            continue
        slot = TimeSlot(day=day, slot_index=index, start_time=start, end_time=end)
        db.session.add(slot)
        others.append(slot)
        created += 1
    return created, skipped
