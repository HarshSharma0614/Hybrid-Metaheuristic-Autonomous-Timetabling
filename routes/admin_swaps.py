"""routes/admin_swaps.py - approve or deny student section-swap requests."""
from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from extensions import db
from models import SwapRequest
from models.models import utc_now
from routes.admin import admin_bp

STATUSES = ("pending", "approved", "denied", "cancelled")


@admin_bp.route("/swap-requests")
def swap_requests_list():
    status = request.args.get("status", "pending")
    query = SwapRequest.query
    if status in STATUSES:
        query = query.filter_by(status=status)
    requests_ = query.order_by(SwapRequest.created_at.desc()).limit(200).all()
    counts = {s: SwapRequest.query.filter_by(status=s).count() for s in STATUSES}
    return render_template("admin/swap_requests.html", requests=requests_, status=status, counts=counts)


@admin_bp.route("/swap-requests/<int:req_id>/decide", methods=["POST"])
def swap_requests_decide(req_id):
    req = db.session.get(SwapRequest, req_id)
    if req is None:
        flash("That request no longer exists.", "warning")
        return redirect(url_for("admin.swap_requests_list"))
    if req.status != "pending":
        flash("That request was already decided.", "warning")
        return redirect(url_for("admin.swap_requests_list"))

    decision = request.form.get("decision")
    note = (request.form.get("note") or "").strip()[:500]
    if decision == "approve":
        req.student.section_id = req.to_section_id
        req.status = "approved"
    elif decision == "deny":
        req.status = "denied"
    else:
        flash("Unknown decision.", "danger")
        return redirect(url_for("admin.swap_requests_list"))

    req.admin_note = note or None
    req.decided_at = utc_now()
    req.decided_by_id = current_user.id
    db.session.commit()
    flash(f"Swap request {'approved' if decision == 'approve' else 'denied'}.", "success")
    return redirect(url_for("admin.swap_requests_list", status="pending"))
