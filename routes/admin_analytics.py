"""
routes/admin_analytics.py - the Analytics page.

Every number comes from data already stored in the database (timetable entries and
saved run reports). Nothing is invented or estimated.
"""
from collections import Counter

from flask import abort, render_template, request

from extensions import db
from models import DAYS, Classroom, Generation, TimeSlot, Teacher
from routes.admin import admin_bp
from routes.crud_helpers import as_int
from solver.objective import SOFT_CONSTRAINTS
from solver.runner import latest_published
from timetable_view import completed_runs, load_cards


def build_heatmap(cards):
    """Day x period occupancy grid: what share of rooms/teachers are busy in
    each slot. Reuses the same cards the other charts on this page use, so
    it can never disagree with them."""
    slots = TimeSlot.query.all()
    days = [d for d in DAYS if any(s.day == d for s in slots)]
    periods = sorted({s.slot_index for s in slots})
    room_total = Classroom.query.filter_by(available=True).count()
    teacher_total = Teacher.query.count()

    by_cell = {}
    for card in cards:
        by_cell.setdefault((card.day, card.period), []).append(card)

    rows = []
    for p in periods:
        first = min((s for s in slots if s.slot_index == p), key=lambda s: DAYS.index(s.day))
        row = {"label": f"{first.start_time:%H:%M}", "cells": []}
        for d in days:
            at = by_cell.get((d, p), [])
            rooms_used = len({c.room_id for c in at})
            teachers_used = len({c.teacher_id for c in at})
            row["cells"].append({
                "day": d, "classes": len(at),
                "room_pct": round(100 * rooms_used / room_total) if room_total else 0,
                "teacher_pct": round(100 * teachers_used / teacher_total) if teacher_total else 0,
            })
        rows.append(row)
    return {"days": days, "rows": rows, "room_total": room_total, "teacher_total": teacher_total}


def build_analytics(gen, all_runs):
    """Chart data for one timetable (gen may be None) plus history across all runs."""
    data = {"has_timetable": gen is not None}
    slot_count = TimeSlot.query.count()

    if gen is not None:
        cards = load_cards(gen.id)
        data["heatmap"] = build_heatmap(cards)
        per_room = Counter(c.room_id for c in cards)
        rooms = [{"label": r.room_number, "classes": per_room.get(r.id, 0),
                  "percent": round(100 * per_room.get(r.id, 0) / slot_count, 1) if slot_count else 0}
                 for r in Classroom.query.order_by(Classroom.room_number)]
        per_teacher = Counter(c.teacher_name for c in cards)
        per_dept = Counter(c.department_code for c in cards)
        per_day = Counter(c.day for c in cards)
        data.update(
            rooms=sorted(rooms, key=lambda r: (-r["percent"], r["label"])),
            teachers=[{"label": n, "classes": k} for n, k in sorted(per_teacher.items(), key=lambda t: (-t[1], t[0]))],
            departments=[{"label": n, "classes": k} for n, k in sorted(per_dept.items())],
            days=[{"label": d, "classes": per_day.get(d, 0)} for d in DAYS if any(s.day == d for s in TimeSlot.query.all())],
            total_classes=len(cards), slot_count=slot_count)

        soft = gen.get_report().get("soft")
        if soft:
            names = {k: n for k, n, _, _ in SOFT_CONSTRAINTS}
            data["penalties"] = [{"label": names[k], "before": soft["before"]["weighted"][k],
                                  "after": soft["after"]["weighted"][k]} for k in names
                                 if k in soft["before"]["weighted"]]

    # History: oldest first so charts read left to right.
    ordered = sorted(all_runs, key=lambda g: (g.generated_at, g.id))
    history, timings = [], []
    for g in ordered:
        report = g.get_report()
        history.append({"label": f"#{g.id}", "status": g.status, "score": g.soft_constraint_score,
                        "when": f"{g.generated_at:%d %b %H:%M}"})
        if g.runtime_seconds is not None:
            cpsat = float(report.get("solver", {}).get("wall_time") or 0)
            annealing = float(report.get("soft", {}).get("optimizer", {}).get("seconds") or 0)
            timings.append({"label": f"#{g.id}", "total": g.runtime_seconds, "cpsat": cpsat,
                            "annealing": annealing,
                            "other": round(max(g.runtime_seconds - cpsat - annealing, 0), 3)})
    data["history"] = history[-30:]
    data["timings"] = timings[-30:]
    data["status_counts"] = dict(Counter(g.status for g in ordered))
    return data


@admin_bp.route("/analytics")
def analytics():
    runs = completed_runs()
    all_runs = Generation.query.order_by(Generation.generated_at, Generation.id).all()
    run_id = as_int(request.args.get("run"))
    if run_id:
        gen = db.session.get(Generation, run_id)
        if gen is None or gen.status != "completed":
            abort(404)
    else:
        gen = latest_published() or (runs[0] if runs else None)
    return render_template("admin/analytics.html", gen=gen, runs=runs,
                           data=build_analytics(gen, all_runs), total_runs=len(all_runs))
