"""routes/media.py - avatars, profile photos and leave documents (login required for all of them)."""
from flask import Blueprint, Response, abort, send_file, url_for
from flask_login import current_user, login_required

from avatars import build_svg
from extensions import db
from models import LeaveRequest, Teacher
from uploads import stored_path

media_bp = Blueprint("media", __name__)


def teacher_avatar_url(teacher):
    """URL of the picture to show for a teacher: their uploaded photo or the generated avatar."""
    if teacher is None:
        return url_for("static", filename="images/logo.svg")
    if teacher.photo_filename and not teacher.use_default_avatar:
        return url_for("media.teacher_photo", teacher_id=teacher.id, v=teacher.photo_filename[:8])
    return url_for("media.teacher_avatar", teacher_id=teacher.id, v=teacher.gender or "F")


@media_bp.route("/media/avatar/<int:teacher_id>.svg")
@login_required
def teacher_avatar(teacher_id):
    teacher = db.session.get(Teacher, teacher_id)
    if teacher is None:
        abort(404)
    resp = Response(build_svg(teacher.id, teacher.gender or "F"), mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


@media_bp.route("/media/photo/<int:teacher_id>")
@login_required
def teacher_photo(teacher_id):
    teacher = db.session.get(Teacher, teacher_id)
    if teacher is None or not teacher.photo_filename:
        abort(404)
    path = stored_path("avatars", teacher.photo_filename)
    if not path.exists():
        abort(404)
    resp = send_file(path)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@media_bp.route("/media/leave-document/<int:leave_id>")
@login_required
def leave_document(leave_id):
    """Only the teacher who applied, and administrators, can open a leave document."""
    leave = db.session.get(LeaveRequest, leave_id)
    if leave is None or not leave.document_filename:
        abort(404)
    owner_ok = current_user.is_teacher and current_user.teacher_profile is not None \
        and current_user.teacher_profile.id == leave.teacher_id
    if not (current_user.is_admin or owner_ok):
        abort(403)
    path = stored_path("leave_documents", leave.document_filename)
    if not path.exists():
        abort(404)
    return send_file(path, as_attachment=True, download_name=leave.document_original_name or "document")
