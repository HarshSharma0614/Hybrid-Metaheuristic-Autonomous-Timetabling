"""
reminders.py - "your next class starts soon" email reminders.

Browser reminders are handled entirely client-side (static/js/reminders.js)
using the schedule already on the page, since a Notification only makes
sense while the browser is open anyway.

Email reminders need a real send at the right moment, so this module:
  - computes each student's next class from the real published timetable
    (timetable_view.next_occurrence - the same helper the admin dashboard's
    "next class" widget uses), never invented data;
  - sends one plain-text email via smtplib when that class is due within the
    student's own reminder_minutes;
  - remembers what it already sent (User.reminder_last_key) so calling this
    twice for the same class never double-emails.

If MAIL_SERVER is not configured, send_email() logs and returns False rather
than raising, so a deployment that hasn't set up SMTP still runs fine -
browser reminders and everything else keep working.
"""
import smtplib
from datetime import datetime
from email.message import EmailMessage

from extensions import db
from models import User
from timetable_view import load_cards, next_occurrence


def send_email(app, to_addr, subject, body):
    """Send one plain-text email. Returns True on success, False if email
    is not configured or the send failed (both are logged, never raised)."""
    if not app.config.get("MAIL_SERVER"):
        app.logger.info("reminders: MAIL_SERVER not configured, skipping email to %s", to_addr)
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = app.config.get("MAIL_FROM") or "no-reply@timetable-ai.local"
    msg["To"] = to_addr
    msg.set_content(body)
    try:
        with smtplib.SMTP(app.config["MAIL_SERVER"], app.config["MAIL_PORT"], timeout=10) as server:
            if app.config.get("MAIL_USE_TLS"):
                server.starttls()
            if app.config.get("MAIL_USERNAME"):
                server.login(app.config["MAIL_USERNAME"], app.config["MAIL_PASSWORD"])
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        app.logger.warning("reminders: could not email %s (%s)", to_addr, exc)
        return False


def due_reminder(user, latest, now=None):
    """(card, when) if this student has an upcoming class inside their own
    reminder window, else (None, None). Pure computation, no side effects."""
    if not user.reminder_enabled or not user.section_id or latest is None:
        return None, None
    cards = [c for c in load_cards(latest.id) if c.section_id == user.section_id]
    card, when = next_occurrence(cards, now)
    if card is None:
        return None, None
    now = now or datetime.now()
    minutes_until = (when - now).total_seconds() / 60
    if 0 < minutes_until <= user.reminder_minutes:
        return card, when
    return None, None


def maybe_send_for_user(app, user, latest, now=None):
    """Send (and remember) a reminder email for one student, if one is due
    and channel includes email. Returns True if an email was actually sent."""
    if user.reminder_channel not in ("email", "both"):
        return False
    card, when = due_reminder(user, latest, now)
    if card is None:
        return False
    key = f"{card.entry_id}:{when.date().isoformat()}"
    if user.reminder_last_key == key:
        return False  # already sent for this exact occurrence
    subject = f"{card.course_code} starts at {when:%H:%M}"
    body = (f"Hi {user.name.split()[0]},\n\n"
           f"{card.course_code} - {card.course_name} starts at {when:%H:%M} "
           f"({card.start}-{card.end}) in room {card.room_number} with {card.teacher_name}.\n\n"
           "- Timetable AI")
    sent = send_email(app, user.email, subject, body)
    if sent:
        user.reminder_last_key = key
        user.reminder_last_sent_at = datetime.now()
        db.session.commit()
    return sent


def send_due_reminders(app):
    """Check every student with email reminders on and send whichever are
    due right now. Meant to be called periodically (see the `flask
    send-reminders` CLI command in app.py) - it is safe to call often since
    the dedupe key stops repeat sends for the same class."""
    from solver.runner import latest_published
    latest = latest_published()
    if latest is None:
        return 0
    students = User.query.filter_by(role="student", reminder_enabled=True).filter(
        User.reminder_channel.in_(("email", "both"))).all()
    sent = 0
    for student in students:
        if maybe_send_for_user(app, student, latest):
            sent += 1
    return sent
