"""routes/notify.py - the notification bell and the notification history page (all roles)."""
from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from extensions import db
from models import Notification
from notifications import CATEGORY_ICONS, unread_count
from utils import is_safe_redirect_target

notify_bp = Blueprint("notify", __name__, url_prefix="/notifications")


def _serialise(n):
    return {"id": n.id, "title": n.title, "message": n.message, "category": n.category,
            "icon": CATEGORY_ICONS.get(n.category, "bell"), "link": n.link, "read": n.is_read,
            "when": n.created_at.strftime("%d %b %H:%M")}


@notify_bp.route("/")
@login_required
def history():
    status = request.args.get("status", "all")
    category = request.args.get("category", "")
    query = Notification.query.filter_by(user_id=current_user.id)
    if status == "unread":
        query = query.filter_by(is_read=False)
    if category in CATEGORY_ICONS:
        query = query.filter_by(category=category)
    page = max(1, request.args.get("page", 1, type=int))
    total = query.count()
    items = query.order_by(Notification.created_at.desc(), Notification.id.desc()) \
                 .offset((page - 1) * 25).limit(25).all()
    return render_template("notifications.html", items=items, status=status, category=category,
                           categories=list(CATEGORY_ICONS), icons=CATEGORY_ICONS, page=page,
                           pages=max(1, -(-total // 25)), total=total, unread=unread_count(current_user.id))


@notify_bp.route("/recent.json")
@login_required
def recent():
    """Used by the bell: the unread count and the latest few notifications."""
    items = (Notification.query.filter_by(user_id=current_user.id)
             .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(8).all())
    return jsonify(unread=unread_count(current_user.id), items=[_serialise(n) for n in items])


@notify_bp.route("/<int:notification_id>/open", methods=["POST", "GET"])
@login_required
def open_notification(notification_id):
    """Mark one notification read, then go to the page it points to."""
    n = db.session.get(Notification, notification_id)
    if n is None or n.user_id != current_user.id:
        return redirect(url_for("notify.history"))
    n.is_read = True
    db.session.commit()
    target = n.link if n.link and is_safe_redirect_target(n.link) else url_for("notify.history")
    return redirect(target)


@notify_bp.route("/<int:notification_id>/read", methods=["POST"])
@login_required
def mark_read(notification_id):
    n = db.session.get(Notification, notification_id)
    if n is not None and n.user_id == current_user.id:
        n.is_read = True
        db.session.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(unread=unread_count(current_user.id))
    return redirect(request.referrer or url_for("notify.history"))


@notify_bp.route("/read-all", methods=["POST"])
@login_required
def mark_all_read():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(unread=0)
    return redirect(request.referrer or url_for("notify.history"))
