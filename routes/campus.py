"""
routes/campus.py - the interactive Campus Map (students, teachers and administrators).

Page:  /campus/
JSON:  /campus/api/data     buildings, rooms (with live status), walkways
       /campus/api/search   find a subject, teacher, classroom or building
       /campus/api/mine     the signed-in person's own upcoming classes (Find My Classroom)
       /campus/api/route    walking route from the main gate to a building

Everything comes from the database. "Current occupancy" is the number of students enrolled in
the class that is in session in that room right now (the section size) - the system has no
door sensors, so it is the expected headcount, not a live count.
"""
import datetime as dt
import heapq
import math
from collections import defaultdict

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required

from extensions import db
from models import Building, CampusPath, Classroom, Course, Teacher
from routes.crud_helpers import as_int
from schedule_service import Schedule

campus_bp = Blueprint("campus", __name__, url_prefix="/campus")


def _at():
    """The moment to show: ?at=YYYY-MM-DDTHH:MM, or right now."""
    raw = request.args.get("at", "")
    for pattern in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(raw, pattern)
        except ValueError:
            pass
    return dt.datetime.now().replace(second=0, microsecond=0)


def _brief(s):
    return {"course": s.course_name, "code": s.course_code, "teacher": s.teacher_name, "section": s.section_label,
            "date": s.date.isoformat(), "day": s.day, "start": f"{s.start:%H:%M}", "end": f"{s.end:%H:%M}",
            "status": s.status, "students": s.student_count}


def _timeline(at, days=8):
    schedule = Schedule()
    sessions = schedule.sessions(at.date(), at.date() + dt.timedelta(days=days), only_active=True)
    by_room = defaultdict(list)
    for s in sessions:
        by_room[s.room_id].append(s)
    return schedule, sessions, by_room


def _room_state(room, by_room, at):
    current = nxt = None
    for s in by_room.get(room.id, []):
        if s.start_dt <= at < s.end_dt:
            current = s
        elif s.start_dt > at and nxt is None:
            nxt = s
    return current, nxt


@campus_bp.route("/")
@login_required
def index():
    return render_template("campus/map.html", role=current_user.role,
                           now=dt.datetime.now().strftime("%Y-%m-%dT%H:%M"))


@campus_bp.route("/api/data")
@login_required
def api_data():
    at = _at()
    schedule, sessions, by_room = _timeline(at)
    buildings = Building.query.order_by(Building.name).all()
    rooms = Classroom.query.order_by(Classroom.room_number).all()
    out_rooms, per_building = [], defaultdict(lambda: {"rooms": 0, "busy": 0})
    for r in rooms:
        current, nxt = _room_state(r, by_room, at)
        state = "closed" if not r.available else ("busy" if current else "free")
        if r.building_id:
            per_building[r.building_id]["rooms"] += 1
            per_building[r.building_id]["busy"] += 1 if current else 0
        out_rooms.append({
            "id": r.id, "number": r.room_number, "building_id": r.building_id, "floor": r.floor,
            "capacity": r.capacity, "type": r.room_type, "state": state,
            "occupancy": current.student_count if current else 0,
            "current": _brief(current) if current else None, "next": _brief(nxt) if nxt else None})
    return jsonify(
        at=at.strftime("%Y-%m-%dT%H:%M"), has_timetable=schedule.generation is not None,
        buildings=[{
            "id": b.id, "name": b.name, "code": b.code, "kind": b.kind, "floors": b.floors, "color": b.color,
            "x": b.plan_x, "z": b.plan_z, "w": b.plan_w, "d": b.plan_d, "lat": b.latitude, "lng": b.longitude,
            "description": b.description or "", "department": b.department.name if b.department else None,
            "rooms": per_building[b.id]["rooms"], "busy": per_building[b.id]["busy"]} for b in buildings],
        rooms=out_rooms,
        paths=[[p.from_building_id, p.to_building_id] for p in CampusPath.query.all()])


@campus_bp.route("/api/search")
@login_required
def api_search():
    q = request.args.get("q", "").strip().lower()
    if len(q) < 2:
        return jsonify(results=[])
    at = _at()
    schedule, sessions, by_room = _timeline(at, days=8)
    results = []

    def room_hit(room, kind, label, sub, session=None):
        results.append({"type": kind, "label": label, "sub": sub, "room_id": room.id,
                        "building_id": room.building_id, "floor": room.floor,
                        "session": _brief(session) if session else None})

    for b in Building.query.order_by(Building.name):
        if q in b.name.lower() or q in b.code.lower():
            results.append({"type": "building", "label": b.name, "sub": f"{b.kind.capitalize()} - {b.floors} floor(s)",
                            "room_id": None, "building_id": b.id, "floor": None, "session": None})
    for r in Classroom.query.order_by(Classroom.room_number):
        if q in r.room_number.lower():
            room_hit(r, "room", f"Room {r.room_number}", f"{r.building}, floor {r.floor} - {r.capacity} seats")
    for c in Course.query.order_by(Course.code):
        if q in c.name.lower() or q in c.code.lower():
            mine = [s for s in sessions if s.course_id == c.id]
            if not mine:
                continue
            future = [s for s in mine if s.end_dt > at] or mine
            s = future[0]
            room = db.session.get(Classroom, s.room_id)
            room_hit(room, "subject", f"{c.code} {c.name}",
                     f"Next: {s.day} {s.start:%H:%M} - room {room.room_number}, {room.building}", s)
    for t in Teacher.query.order_by(Teacher.name):
        if q in t.name.lower():
            mine = [s for s in sessions if s.teacher_id == t.id and s.end_dt > at]
            if not mine:
                continue
            s = mine[0]
            room = db.session.get(Classroom, s.room_id)
            room_hit(room, "teacher", t.name, f"{s.course_code} {s.day} {s.start:%H:%M} - room {room.room_number}, {room.building}", s)
    return jsonify(results=results[:25])


@campus_bp.route("/api/mine")
@login_required
def api_mine():
    """Find My Classroom: the signed-in person's own upcoming classes (next 7 days)."""
    at = _at()
    schedule = Schedule()
    kwargs = {}
    if current_user.role == "student":
        if not current_user.section_id:
            return jsonify(classes=[], note="Set your section in your profile to see your classes here.")
        kwargs["section_id"] = current_user.section_id
    elif current_user.role == "teacher" and current_user.teacher_profile:
        kwargs["teacher_id"] = current_user.teacher_profile.id
    else:
        return jsonify(classes=[], note="Administrators can use the search box to find any class.")
    sessions = [s for s in schedule.sessions(at.date(), at.date() + dt.timedelta(days=7), **kwargs)
                if s.active and s.end_dt > at and (s.teacher_id == kwargs.get("teacher_id", s.teacher_id))]
    out = []
    for s in sessions[:14]:
        room = db.session.get(Classroom, s.room_id)
        out.append({"label": f"{s.course_code} {s.course_name}", "when": f"{s.day} {s.date:%d %b}, {s.start:%H:%M}",
                    "room": room.room_number, "building": room.building, "room_id": room.id,
                    "building_id": room.building_id, "floor": room.floor})
    return jsonify(classes=out, note="")


@campus_bp.route("/api/route")
@login_required
def api_route():
    """Shortest walking route (along the campus walkways) from the main gate to a building."""
    target = as_int(request.args.get("to"))
    start_id = as_int(request.args.get("from"))
    buildings = {b.id: b for b in Building.query.all()}
    if target not in buildings:
        return jsonify(route=[], steps=[])
    if start_id not in buildings:
        gate = next((b for b in buildings.values() if b.kind == "gate"), None)
        if gate is None:
            return jsonify(route=[], steps=[])
        start_id = gate.id
    graph = defaultdict(list)
    for p in CampusPath.query.all():
        a, b = buildings.get(p.from_building_id), buildings.get(p.to_building_id)
        if a and b:
            w = math.hypot(a.plan_x - b.plan_x, a.plan_z - b.plan_z)
            graph[a.id].append((b.id, w))
            graph[b.id].append((a.id, w))
    dist, prev, heap = {start_id: 0.0}, {}, [(0.0, start_id)]
    while heap:
        d, node = heapq.heappop(heap)
        if d > dist.get(node, 1e18):
            continue
        for nxt, w in graph[node]:
            if d + w < dist.get(nxt, 1e18):
                dist[nxt], prev[nxt] = d + w, node
                heapq.heappush(heap, (d + w, nxt))
    if target not in dist:
        return jsonify(route=[], steps=[], message="No walkway connects these buildings yet.")
    route, node = [target], target
    while node != start_id:
        node = prev[node]
        route.append(node)
    route.reverse()
    steps = [f"Start at {buildings[route[0]].name}."]
    for i in range(1, len(route) - 1):
        steps.append(f"Walk on to {buildings[route[i]].name}.")
    if len(route) > 1:
        steps.append(f"Arrive at {buildings[route[-1]].name}.")
    return jsonify(route=route, steps=steps, distance=round(dist[target]))
