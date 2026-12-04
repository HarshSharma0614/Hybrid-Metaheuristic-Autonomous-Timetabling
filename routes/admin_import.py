"""
routes/admin_import.py - upload CSV / Excel files, preview the result, then confirm.

    /admin/import                                 the six import cards
    /admin/import/<kind>/template.csv             sample file to download
    /admin/import/<kind>/upload      (POST)       save the file, then go to the preview
    /admin/import/<kind>/preview/<token>          what WOULD happen (nothing is saved yet)
    /admin/import/<kind>/confirm     (POST)       do it for real, all or nothing
    /admin/import/cancel             (POST)       throw the upload away
"""
import logging
import os

from flask import (Response, abort, current_app, flash, redirect, render_template, request,
                   session, url_for)
from werkzeug.utils import secure_filename

from import_data import (ALLOWED_EXTENSIONS, KINDS, MAX_ROWS, ImportProblem, new_token, prepare_rows,
                         read_table, remove_old_uploads, run_import, stored_path, summarise,
                         template_csv, TOKEN_PATTERN)
from routes.admin import admin_bp
from solver.runner import mark_timetables_stale

log = logging.getLogger(__name__)
PREVIEW_ROWS = 300


def _kind_or_404(key):
    kind = KINDS.get(key)
    if kind is None:
        abort(404)
    return kind


def _mode():
    return "update" if request.values.get("mode") == "update" else "skip"


def _forget(token):
    session["import_tokens"] = [t for t in session.get("import_tokens", []) if t != token]


def _load(kind, token, extension):
    """Read the stored upload again. Raises ImportProblem if it is gone or not this admin's."""
    if token not in session.get("import_tokens", []):
        raise ImportProblem("That upload is not valid any more. Please upload the file again.")
    path = stored_path(current_app.config, token, kind.key, extension)
    if not os.path.exists(path):
        raise ImportProblem("The uploaded file has expired. Please upload it again.")
    return path, prepare_rows(read_table(path, extension), kind)


@admin_bp.route("/import")
def import_home():
    return render_template("admin/import.html", kinds=KINDS.values(), max_rows=MAX_ROWS)


@admin_bp.route("/import/<kind_key>/template.csv")
def import_template(kind_key):
    kind = _kind_or_404(kind_key)
    return Response(template_csv(kind), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={kind.key}_template.csv"})


@admin_bp.route("/import/<kind_key>/upload", methods=["POST"])
def import_upload(kind_key):
    if (request.content_length or 0) > 5 * 1024 * 1024:
        abort(413)
    kind = _kind_or_404(kind_key)
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Choose a .csv or .xlsx file first.", "danger")
        return redirect(url_for("admin.import_home"))
    extension = os.path.splitext(secure_filename(upload.filename))[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        flash("Only .csv and .xlsx files can be imported. In Excel, use Save As and pick CSV or Excel Workbook.", "danger")
        return redirect(url_for("admin.import_home"))

    remove_old_uploads(current_app.config)
    token = new_token()
    path = stored_path(current_app.config, token, kind.key, extension)
    upload.save(path)
    try:
        prepare_rows(read_table(path, extension), kind)        # reject unreadable files right away
    except ImportProblem as problem:
        os.remove(path)
        flash(str(problem), "danger")
        return redirect(url_for("admin.import_home"))

    session["import_tokens"] = (session.get("import_tokens", []) + [token])[-5:]
    return redirect(url_for("admin.import_preview", kind_key=kind.key, token=token,
                            ext=extension.lstrip("."), mode=_mode()))


@admin_bp.route("/import/<kind_key>/preview/<token>")
def import_preview(kind_key, token):
    kind = _kind_or_404(kind_key)
    extension = "." + request.args.get("ext", "")
    try:
        _, (rows, notes) = _load(kind, token, extension)
    except ImportProblem as problem:
        flash(str(problem), "danger")
        return redirect(url_for("admin.import_home"))

    results = run_import(kind, rows, _mode(), commit=False)      # dry run: nothing is kept
    counts = summarise(results)
    return render_template(
        "admin/import_preview.html", kind=kind, token=token, ext=extension.lstrip("."), mode=_mode(),
        results=results[:PREVIEW_ROWS], hidden=max(0, len(results) - PREVIEW_ROWS), counts=counts,
        problems=[r for r in results if r.action == "error"][:50], notes=notes,
        total=len(results),
    )


@admin_bp.route("/import/<kind_key>/confirm", methods=["POST"])
def import_confirm(kind_key):
    kind = _kind_or_404(kind_key)
    token, extension = request.form.get("token", ""), "." + request.form.get("ext", "")
    try:
        path, (rows, _) = _load(kind, token, extension)
    except ImportProblem as problem:
        flash(str(problem), "danger")
        return redirect(url_for("admin.import_home"))

    try:
        results = run_import(kind, rows, _mode(), commit=True)
    except Exception:
        log.exception("Import failed")
        flash("The import failed and nothing was saved. Please try again.", "danger")
        return redirect(url_for("admin.import_home"))

    counts = summarise(results)
    if counts["error"]:
        flash("The data has changed since the preview and now contains errors. Nothing was imported.", "danger")
        return redirect(url_for("admin.import_preview", kind_key=kind.key, token=token,
                                ext=extension.lstrip("."), mode=_mode()))

    os.remove(path)
    _forget(token)
    if (counts["create"] or counts["update"]) and kind.key in (
        "departments", "teachers", "classrooms", "timeslots", "sections", "courses"
    ):
        mark_timetables_stale(f"Imported {kind.label.lower()}")
    flash(f"Import finished: {counts['create']} added, {counts['update']} updated, "
          f"{counts['skip']} skipped.", "success")
    endpoint = "admin.users_list" if kind.key == "students" else f"admin.{kind.key}_list"
    return redirect(url_for(endpoint))


@admin_bp.route("/import/cancel", methods=["POST"])
def import_cancel():
    token, kind_key = request.form.get("token", ""), request.form.get("kind", "")
    extension = "." + request.form.get("ext", "")
    if token in session.get("import_tokens", []) and TOKEN_PATTERN.match(token):
        try:
            path = stored_path(current_app.config, token, kind_key, extension)
            if os.path.exists(path):
                os.remove(path)
        except ImportProblem:
            pass
        _forget(token)
    flash("Import cancelled. Nothing was changed.", "info")
    return redirect(url_for("admin.import_home"))
