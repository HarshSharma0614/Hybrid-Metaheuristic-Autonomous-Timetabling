"""
notifications.py - create database-backed notifications.

    notify(user_ids, title, message, category, link)      add one row per user (caller commits)
    admin_user_ids(), section_student_ids(section_id), teacher_user_id(teacher)

Every notification is a Notification row, so it shows in the bell, the unread counter and
the full history page, and survives restarts. Nothing here sends e-mail.
"""
from extensions import db
from models import Notification, Teacher, User

CATEGORY_ICONS = {
    "leave": "calendar-off", "cancellation": "ban", "postponement": "calendar-clock",
    "substitute": "user-round-check", "timetable": "calendar-days", "profile": "user-round", "info": "bell",
}


def notify(user_ids, title, message, category="info", link=None):
    """Add one notification per distinct user id. Returns how many were added."""
    count = 0
    for uid in {u for u in user_ids if u}:
        db.session.add(Notification(user_id=uid, title=title[:150], message=message[:600],
                                    category=category, link=link))
        count += 1
    return count


def admin_user_ids():
    return [u.id for u in User.query.filter_by(role="admin")]


def section_student_ids(section_id):
    return [u.id for u in User.query.filter_by(role="student", section_id=section_id)]


def teacher_user_id(teacher):
    """The login account of a Teacher record (None if the teacher has no account)."""
    if teacher is None:
        return None
    return teacher.user_id


def unread_count(user_id):
    return Notification.query.filter_by(user_id=user_id, is_read=False).count()
