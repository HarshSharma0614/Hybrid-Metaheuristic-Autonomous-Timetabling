"""
timetable_view.py - turns saved timetable entries into something a page or a
spreadsheet can show: cards, filters, a weekly grid, and clash detection.

Used by the admin Timetable Preview, the student Timetable page and the Excel export,
so they all agree about what a timetable contains.
"""
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.orm import joinedload

from models import DAYS, Department, Generation, TimeSlot, TimetableEntry

COLOR_COUNT = 6          # departments get colours 0..5 (then they repeat)


@dataclass
class Card:
    """One scheduled class, with everything needed to display it."""
    entry_id: int
    course_id: int
    course_code: str
    course_name: str
    teacher_id: int
    teacher_name: str
    teacher_email: str
    room_id: int
    room_number: str
    room_type: str
    section_id: int
    section_label: str
    department_id: int
    department_code: str
    semester: int
    slot_id: int
    day: str
    period: int
    start: str
    end: str
    color: int = 0
    conflict: bool = False

    @property
    def search_text(self):
        return " ".join([self.course_code, self.course_name, self.teacher_name, self.room_number,
                         self.section_label, self.department_code]).lower()

    @property
    def tooltip(self):
        text = (f"{self.course_code} {self.course_name} | {self.teacher_name} | room {self.room_number} | "
                f"{self.section_label} | {self.day} {self.start}-{self.end}")
        return text + (" | CLASH" if self.conflict else "")


def department_colors():
    """{department id: colour number}, stable because it follows the department ids."""
    ids = [d.id for d in Department.query.order_by(Department.id)]
    return {dept_id: i % COLOR_COUNT for i, dept_id in enumerate(ids)}


def load_cards(generation_id):
    """All classes of one generation as Card objects (clashes are already marked)."""
    entries = (TimetableEntry.query.filter_by(generation_id=generation_id)
               .options(joinedload(TimetableEntry.course), joinedload(TimetableEntry.teacher),
                        joinedload(TimetableEntry.classroom), joinedload(TimetableEntry.timeslot),
                        joinedload(TimetableEntry.section))
               .all())
    colors = department_colors()
    dept_codes = {d.id: d.code for d in Department.query.all()}
    cards = []
    for e in entries:
        dept_id = e.course.department_id
        cards.append(Card(
            entry_id=e.id, course_id=e.course_id, course_code=e.course.code, course_name=e.course.name,
            teacher_id=e.teacher_id, teacher_name=e.teacher.name, teacher_email=e.teacher.email or "",
            room_id=e.classroom_id, room_number=e.classroom.room_number, room_type=e.classroom.room_type,
            section_id=e.section_id, section_label=e.section.label, department_id=dept_id,
            department_code=dept_codes.get(dept_id, "?"), semester=e.course.semester,
            slot_id=e.timeslot_id, day=e.timeslot.day, period=e.timeslot.slot_index,
            start=f"{e.timeslot.start_time:%H:%M}", end=f"{e.timeslot.end_time:%H:%M}",
            color=colors.get(dept_id, 0)))
    mark_conflicts(cards)
    return cards


def mark_conflicts(cards):
    """
    Flag every card that shares a slot with another class of the same teacher, room or section.
    A valid timetable has none; this is what the admin sees if data changed after generation.
    Returns the number of flagged cards.
    """
    groups = defaultdict(list)
    for card in cards:
        groups[("teacher", card.teacher_id, card.slot_id)].append(card)
        groups[("room", card.room_id, card.slot_id)].append(card)
        groups[("section", card.section_id, card.slot_id)].append(card)
    for members in groups.values():
        if len(members) > 1:
            for card in members:
                card.conflict = True
    return sum(1 for card in cards if card.conflict)


def filter_cards(cards, section_id=None, teacher_id=None, room_id=None, department_id=None,
                 semester=None, q=""):
    """Keep only the cards that match every filter that is set."""
    needle = (q or "").strip().lower()
    return [c for c in cards
            if (not section_id or c.section_id == section_id)
            and (not teacher_id or c.teacher_id == teacher_id)
            and (not room_id or c.room_id == room_id)
            and (not department_id or c.department_id == department_id)
            and (not semester or c.semester == semester)
            and (not needle or needle in c.search_text)]


def build_grid(cards):
    """
    Arrange cards as a weekly grid.

    Returns {"days": [...], "periods": [{"index", "label", "cells": {day: [cards]}}],
             "agenda": {day: [cards in time order]}}
    Rows and columns come from the real time slots, so empty periods are shown too.
    """
    slots = TimeSlot.query.all()
    days = [d for d in DAYS if any(s.day == d for s in slots)]
    by_cell = defaultdict(list)
    for card in cards:
        by_cell[(card.day, card.period)].append(card)

    slot_id_lookup = {(s.day, s.slot_index): s.id for s in slots}

    periods = []
    for index in sorted({s.slot_index for s in slots}):
        first = min((s for s in slots if s.slot_index == index), key=lambda s: DAYS.index(s.day))
        cells = {d: sorted(by_cell.get((d, index), []), key=lambda c: (c.section_label, c.course_code))
                 for d in days}
        # The real TimeSlot id behind each (day, period) cell, or None where that day simply
        # has no such period (e.g. a short Saturday). Used by the drag-and-drop editor to know
        # which cells are real drop targets.
        slot_ids = {d: slot_id_lookup.get((d, index)) for d in days}
        periods.append({"index": index, "label": f"{first.start_time:%H:%M}-{first.end_time:%H:%M}",
                        "cells": cells, "slot_ids": slot_ids})
    agenda = {d: sorted((c for c in cards if c.day == d), key=lambda c: (c.period, c.section_label))
              for d in days}
    return {"days": days, "periods": periods, "agenda": agenda,
            "has_classes": bool(cards)}


def completed_runs():
    """Completed timetables, newest first."""
    return (Generation.query.filter_by(status="completed")
            .order_by(Generation.generated_at.desc(), Generation.id.desc()).all())


def next_occurrence(cards, now=None):
    """The next real occurrence of a scheduled class from `now` (default: this
    instant), walking forward day by day so a weekly-recurring timetable wraps
    correctly into next week. Returns (card, datetime) or (None, None)."""
    import datetime as dt
    if not cards:
        return None, None
    now = now or dt.datetime.now()
    for offset in range(8):  # today + a full week ahead is always enough
        day_date = now.date() + dt.timedelta(days=offset)
        day_name = day_date.strftime("%A")
        if day_name not in DAYS:
            continue
        for c in sorted((c for c in cards if c.day == day_name), key=lambda c: c.period):
            candidate = dt.datetime.combine(day_date, dt.datetime.strptime(c.start, "%H:%M").time())
            if candidate > now:
                return c, candidate
    return None, None
