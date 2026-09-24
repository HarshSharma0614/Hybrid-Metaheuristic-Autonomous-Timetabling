"""
routes/admin_constraints.py - the Constraint Settings page.

Soft constraints can be switched on or off and given a weight. The optimiser
multiplies each constraint's penalty by its weight, so a bigger weight means
"try harder to avoid this". Hard constraints are always enforced and cannot
be changed here.
"""
from flask import flash, redirect, render_template, request, url_for

from extensions import db
from models import ConstraintSetting
from routes.admin import admin_bp
from routes.crud_helpers import clean_int
from solver.constraints import HARD_CONSTRAINTS
from solver.objective import DEFAULT_WEIGHTS, KEY_BY_NAME, SOFT_CONSTRAINTS, ensure_default_settings

MAX_WEIGHT = 100


def _rows():
    ensure_default_settings()
    settings = {s.name: s for s in ConstraintSetting.query.all()}
    return [{"key": key, "name": name, "description": description, "default": default,
             "enabled": settings[name].enabled, "weight": settings[name].weight}
            for key, name, description, default in SOFT_CONSTRAINTS]


@admin_bp.route("/constraints", methods=["GET", "POST"])
def constraints():
    rows, errors = _rows(), {}

    if request.method == "POST":
        for row in rows:
            row["enabled"] = request.form.get(f"enabled_{row['key']}") == "1"
            row["weight_text"] = request.form.get(f"weight_{row['key']}", "")
            weight = clean_int(request.form, f"weight_{row['key']}", "Weight", errors,
                               minimum=0, maximum=MAX_WEIGHT)
            if weight is not None:
                row["weight"] = weight
        if not errors:
            by_name = {s.name: s for s in ConstraintSetting.query.all()}
            for row in rows:
                setting = by_name[row["name"]]
                setting.enabled, setting.weight = row["enabled"], row["weight"]
            db.session.commit()
            flash("Constraint settings saved. They apply to timetables you generate from now on.", "success")
            return redirect(url_for("admin.constraints"))
        flash("Please fix the highlighted weights.", "danger")

    return render_template("admin/constraints.html", rows=rows, errors=errors,
                           hard=HARD_CONSTRAINTS, max_weight=MAX_WEIGHT), (400 if errors else 200)


@admin_bp.route("/constraints/reset", methods=["POST"])
def constraints_reset():
    ensure_default_settings()
    for setting in ConstraintSetting.query.all():
        if setting.name in KEY_BY_NAME:
            setting.enabled = True
            setting.weight = DEFAULT_WEIGHTS[KEY_BY_NAME[setting.name]]
    db.session.commit()
    flash("Constraint settings were reset to their defaults.", "success")
    return redirect(url_for("admin.constraints"))
