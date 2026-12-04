"""
routes/crud.py - one reusable "list / add / edit / delete" engine.

Departments, teachers, rooms, ... all need the same four pages. Instead of
writing them six times, each thing is described by a small `Resource` class
(what fields it has, how to validate them) and `register_resource()` creates
the four URLs for it:

    /admin/<key>                  list (with search and filters)
    /admin/<key>/new              add form
    /admin/<key>/<id>/edit        edit form
    /admin/<key>/<id>/delete      delete (POST only)

To add a new manageable thing later, subclass Resource and register it.
"""
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from audit import record, record_changes
from extensions import db
from solver.runner import mark_timetables_stale


def field(name, label, kind="text", **options):
    """Describe one form field. kind: text, number, email, time, password, select, checkbox, slots."""
    spec = {
        "name": name, "label": label, "kind": kind,
        "required": True, "hint": "", "options": [], "blank": None,
        "min": None, "max": None, "autocomplete": None,
    }
    spec.update(options)
    return spec


def option(value, label, **data):
    """One choice in a select box. Extra keyword arguments become data-* attributes."""
    return {"value": value, "label": label, "data": data}


class Resource:
    # ---- Override these in each subclass ----
    key = ""            # URL part and endpoint prefix, e.g. "departments"
    singular = ""
    plural = ""
    icon = "circle"
    model = None
    headers = []        # column titles of the list table
    intro = ""          # one line of help shown above the table
    header_actions = [] # extra buttons: [(label, endpoint)]
    invalidates_timetable = False

    def query(self, filters):
        return self.model.query

    def order(self, objects):
        return objects

    def filter_fields(self):
        """Select boxes shown above the table: [{"name", "label", "options": [option, ...]}]"""
        return []

    def row(self, obj):
        """Cells for the list table. A cell is text, or {"text": ..., "tone": "ok|warn|muted"}."""
        raise NotImplementedError

    def label_of(self, obj):
        return getattr(obj, "name", str(obj.id))

    def form_fields(self, obj):
        raise NotImplementedError

    def initial(self, obj):
        """Values shown in the form when it first opens (obj is None for 'add')."""
        return {}

    def validate(self, form, obj):
        """Return (clean_values, errors). Errors is a dict: field name -> message."""
        raise NotImplementedError

    def apply(self, obj, values):
        raise NotImplementedError

    def delete_blockers(self, obj):
        """Return a list of reasons why this row cannot be deleted (empty = fine)."""
        return []

    def before_delete(self, obj):
        """Clean-up that must happen just before deleting (runs in the same transaction)."""

    def after_save(self, obj):
        """Return a list of non-blocking warnings to show after saving."""
        return []

    def extra_context(self):
        return {}

    # ---- Audit trail: override describe_value for a field that needs a
    #      friendlier display than "str(value)" (see TeacherResource). ----
    def describe_value(self, f, value):
        if value in (None, "", [], ()):
            return "-"
        if f["kind"] == "checkbox":
            return "Yes" if value else "No"
        if f["kind"] == "checklist":
            return f"{len(value)} subject" + ("" if len(value) == 1 else "s")
        if f["kind"] == "slots":
            return f"{len(value)} slot" + ("" if len(value) == 1 else "s")
        if f["kind"] == "select":
            for o in f["options"]:
                if str(o["value"]) == str(value):
                    return o["label"]
        return str(value)

    def snapshot(self, obj):
        """{field label: human-readable value} for the audit log, skipping passwords."""
        values = self.initial(obj)
        return {f["label"]: self.describe_value(f, values.get(f["name"]))
                for f in self.form_fields(obj) if f["kind"] != "password"}

    # ---- Provided ----
    def posted_values(self, form):
        """Turn the submitted form back into display values (used when re-showing errors)."""
        values = {}
        for f in self.form_fields(None):
            if f["kind"] in ("slots", "checklist"):
                values[f["name"]] = form.getlist(f["name"])
            elif f["kind"] == "checkbox":
                values[f["name"]] = form.get(f["name"]) == "1"
            else:
                values[f["name"]] = form.get(f["name"], "")
        return values


def register_resource(blueprint, res):
    """Create the list, add, edit and delete URLs for one Resource."""
    list_endpoint = f"admin.{res.key}_list"

    def list_view():
        q = request.args.get("q", "").strip()
        filters = {f["name"]: request.args.get(f["name"], "") for f in res.filter_fields()}
        objects = res.order(res.query(filters).all())
        rows = [{"id": o.id, "label": res.label_of(o), "cells": res.row(o)} for o in objects]
        total = len(rows)
        if q:
            needle = q.lower()
            rows = [r for r in rows if needle in " ".join(
                c["text"] if isinstance(c, dict) else str(c) for c in r["cells"]).lower()]
        return render_template(
            "admin/list.html", res=res, rows=rows, total=total, q=q, filters=filters,
            filter_fields=res.filter_fields(),
            filtering=bool(q or any(filters.values())),
        )

    def form_view(item_id=None):
        obj = None
        if item_id is not None:
            obj = db.session.get(res.model, item_id)
            if obj is None:
                abort(404)

        errors = {}
        if request.method == "POST":
            before_snapshot = res.snapshot(obj) if obj is not None else {}
            values, errors = res.validate(request.form, obj)
            if not errors:
                target = obj or res.model()
                res.apply(target, values)
                if obj is None:
                    db.session.add(target)
                try:
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
                    errors["_form"] = ("This could not be saved because it clashes with existing data "
                                       "(for example a duplicate). Check the values and try again.")
                else:
                    flash(f"{res.singular.capitalize()} {'updated' if obj else 'added'}.", "success")
                    for warning in res.after_save(target):
                        flash(warning, "warning")
                    try:
                        record_changes("form", res.key, res.label_of(target), before_snapshot,
                                       res.snapshot(target), entity_id=target.id)
                        db.session.commit()
                    except Exception:
                        db.session.rollback()   # the save above already succeeded; never lose it over a logging bug
                    if res.invalidates_timetable:
                        mark_timetables_stale(f"{res.singular.capitalize()} {'updated' if obj else 'added'}: {res.label_of(target)}")
                    return redirect(url_for(list_endpoint))
            form_values = res.posted_values(request.form)
        else:
            form_values = res.initial(obj)

        return render_template(
            "admin/form.html", res=res, obj=obj, fields=res.form_fields(obj),
            values=form_values, errors=errors, **res.extra_context(),
        ), (400 if errors else 200)

    def delete_view(item_id):
        obj = db.session.get(res.model, item_id)
        if obj is None:
            abort(404)
        name = res.label_of(obj)
        blockers = res.delete_blockers(obj)
        if blockers:
            flash(f"Cannot delete {name}. " + " ".join(blockers), "danger")
            return redirect(url_for(list_endpoint))
        item_id, snapshot = obj.id, res.snapshot(obj)
        try:
            res.before_delete(obj)
            db.session.delete(obj)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash(f"Cannot delete {name} because other data still uses it.", "danger")
        else:
            flash(f"Deleted {name}.", "success")
            try:
                record("delete", "form", res.key, name, entity_id=item_id,
                      summary=f"Deleted {res.singular} {name}", details={"was": snapshot})
                db.session.commit()
            except Exception:
                db.session.rollback()
            if res.invalidates_timetable:
                mark_timetables_stale(f"{res.singular.capitalize()} deleted: {name}")
        return redirect(url_for(list_endpoint))

    blueprint.add_url_rule(f"/{res.key}", f"{res.key}_list", list_view)
    blueprint.add_url_rule(f"/{res.key}/new", f"{res.key}_new", form_view, methods=["GET", "POST"])
    blueprint.add_url_rule(f"/{res.key}/<int:item_id>/edit", f"{res.key}_edit", form_view,
                           methods=["GET", "POST"])
    blueprint.add_url_rule(f"/{res.key}/<int:item_id>/delete", f"{res.key}_delete", delete_view,
                           methods=["POST"])
