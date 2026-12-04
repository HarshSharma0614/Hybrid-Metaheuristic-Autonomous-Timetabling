"""
calendar_feed.py - turns a student's real published timetable into an .ics
calendar (RFC 5545), for a one-off download or for subscribing in Google
Calendar / Apple Calendar / Outlook so it stays up to date automatically.

Every event comes straight from a TimetableEntry already stored in the
database - nothing here invents a class or a time.

Subscriptions need a URL a calendar app can refetch on its own schedule,
without a login session. Rather than add a new database column for that,
the token is a signed (itsdangerous) encoding of the user id, verified
against the app's own SECRET_KEY - so it needs no migration and can't be
forged without that key.
"""
from datetime import date, datetime, timedelta, timezone

from itsdangerous import BadSignature, URLSafeSerializer

from models import DAYS

_BYDAY = {
    "Monday": "MO",
    "Tuesday": "TU",
    "Wednesday": "WE",
    "Thursday": "TH",
    "Friday": "FR",
    "Saturday": "SA",
    "Sunday": "SU",
}
_SALT = "student-calendar-feed"


def feed_token(app, user_id):
    """A stable, unguessable token for this user's calendar feed URL."""
    return URLSafeSerializer(app.secret_key, salt=_SALT).dumps(int(user_id))


def verify_feed_token(app, token):
    """Return the user id encoded in a feed token, or None if it's invalid."""
    try:
        return URLSafeSerializer(app.secret_key, salt=_SALT).loads(token)
    except (BadSignature, ValueError, TypeError):
        return None


def _escape(text):
    return str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _next_occurrence(day_name):
    """The next calendar date (today included) that falls on this weekday."""
    today = date.today()
    target = DAYS.index(day_name)
    return today + timedelta(days=(target - today.weekday()) % 7)


def build_ics(entries, calendar_name):
    """entries: TimetableEntry rows (with .timeslot/.course/.teacher/.classroom loaded).
    Returns the full .ics file content as a string."""
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Timetable AI//Student Calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(calendar_name)}",
        "X-WR-TIMEZONE:UTC",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    for entry in sorted(entries, key=lambda e: (DAYS.index(e.timeslot.day), e.timeslot.slot_index)):
        slot = entry.timeslot
        start_date = _next_occurrence(slot.day)
        dtstart = datetime.combine(start_date, slot.start_time)
        dtend = datetime.combine(start_date, slot.end_time)
        uid = f"tt-entry-{entry.id}@timetable-ai"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{now}",
            f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%S')}",
            f"DTEND:{dtend.strftime('%Y%m%dT%H%M%S')}",
            f"RRULE:FREQ=WEEKLY;BYDAY={_BYDAY[slot.day]}",
            f"SUMMARY:{_escape(entry.course.code + ' - ' + entry.course.name)}",
            f"LOCATION:{_escape(entry.classroom.room_number)}",
            f"DESCRIPTION:{_escape(entry.teacher.name)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
