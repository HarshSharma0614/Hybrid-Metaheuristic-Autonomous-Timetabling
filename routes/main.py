"""routes/main.py - public pages anyone can open."""
from flask import Blueprint, Response, abort, current_app, render_template

from calendar_feed import build_ics, verify_feed_token
from extensions import db
from models import Section, TimetableEntry, User
from solver.runner import latest_published

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    return render_template("index.html")


@main_bp.route("/calendar/<token>.ics")
def calendar_feed(token):
    """Public, token-authenticated .ics feed for calendar apps to subscribe to
    (Google Calendar, Apple Calendar, Outlook all poll a URL like this on their
    own schedule, so this route can't require a login session). The token
    encodes one student's id and is signed with the app's SECRET_KEY - see
    calendar_feed.feed_token/verify_feed_token."""
    user_id = verify_feed_token(current_app, token)
    if user_id is None:
        abort(404)
    user = db.session.get(User, user_id)
    if user is None or user.role != "student" or not user.section_id:
        abort(404)
    latest = latest_published()
    entries = []
    if latest is not None:
        entries = TimetableEntry.query.filter_by(generation_id=latest.id,
                                                  section_id=user.section_id).all()
    section = db.session.get(Section, user.section_id)
    ics = build_ics(entries, f"{section.label} timetable" if section else "My timetable")
    return Response(ics, mimetype="text/calendar")
