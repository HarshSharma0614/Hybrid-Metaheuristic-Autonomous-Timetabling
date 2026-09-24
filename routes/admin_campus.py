"""
routes/admin_campus.py - the Campus View page.

Shows every classroom, grouped by building, with its real weekly utilisation
(from the published timetable) and - when it's currently inside one of the
college's own time slots - the class actually happening there right now.
Nothing here is a mock-up; a college with no published timetable simply
shows every room as "Available".
"""
from collections import defaultdict
from datetime import datetime

from flask import render_template

from models import DAYS, Classroom, TimeSlot
from routes.admin import admin_bp
from solver.runner import latest_published
from timetable_view import load_cards


def _status(percent):
    if percent >= 70:
        return "full", "Fully occupied"
    if percent >= 25:
        return "partial", "Partially used"
    return "free", "Available"


def _current_card(cards_by_room, room_id):
    """The class in this room right now, if the server clock falls inside one of
    the college's own time slots for today. Real comparison, no invented state."""
    now = datetime.now()
    day = DAYS[now.weekday()] if now.weekday() < len(DAYS) else None
    if day is None:
        return None
    for card in cards_by_room.get(room_id, []):
        if card.day == day and card.start <= now.strftime("%H:%M") <= card.end:
            return card
    return None


@admin_bp.route("/campus")
def campus_view():
    published = latest_published()
    slot_count = TimeSlot.query.count()

    cards_by_room = defaultdict(list)
    room_class_count = defaultdict(int)
    if published:
        for card in load_cards(published.id):
            cards_by_room[card.room_id].append(card)
            room_class_count[card.room_id] += 1

    buildings = defaultdict(list)
    for room in Classroom.query.order_by(Classroom.building, Classroom.room_number):
        percent = round(100 * room_class_count.get(room.id, 0) / slot_count, 1) if slot_count else 0
        status_key, status_label = _status(percent) if room.available else ("full", "Out of service")
        current = _current_card(cards_by_room, room.id) if room.available else None
        buildings[room.building].append({
            "id": room.id, "number": room.room_number, "type": room.room_type,
            "capacity": room.capacity, "available": room.available,
            "percent": percent, "status_key": status_key, "status_label": status_label,
            "current": current,
        })

    return render_template("admin/campus.html", buildings=dict(sorted(buildings.items())),
                           has_timetable=published is not None)
