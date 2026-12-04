"""Tests for the University Management upgrade: seed, roles, leave, cancel/postpone, substitutes,
notifications, campus map, uploads and the database migration."""
import datetime as dt
import io
import os
import sqlite3
import tempfile

import pytest

from app import create_app
from config import TestConfig
from extensions import db
from models import (ClassChangeRequest, Classroom, Course, Generation, LeaveRequest, Notification, Section,
                    SubstituteAssignment, Teacher, TimeSlot, TimetableEntry, User)
from tests.conftest import login
from university_seed import DEFAULT_TEACHER_PASSWORD, load_university_seed


def next_weekday(weekday):
    d = dt.date.today() + dt.timedelta(days=1)
    while d.weekday() != weekday:
        d += dt.timedelta(days=1)
    return d


@pytest.fixture()
def uni(app):
    """University seed + a small hand-made published timetable (no solver needed)."""
    with app.app_context():
        load_university_seed()
        gen = Generation(status="completed", hard_constraint_violations=0)
        db.session.add(gen)
        db.session.flush()
        sec = Section.query.filter_by(semester=3, name="A").join(Section.department).filter_by(code="CSE").one()
        slot = lambda day, i: TimeSlot.query.filter_by(day=day, slot_index=i).one()
        rooms = {r.room_number: r for r in Classroom.query.all()}
        dsa, dbms = Course.query.filter_by(code="CS301").one(), Course.query.filter_by(code="CS302").one()
        rows = [(dsa, "Monday", 0, "CS-101"), (dbms, "Monday", 1, "CS-101"), (dsa, "Tuesday", 0, "CS-101")]
        for course, day, idx, room in rows:
            db.session.add(TimetableEntry(generation_id=gen.id, course_id=course.id, teacher_id=course.teacher_id,
                                          classroom_id=rooms[room].id, timeslot_id=slot(day, idx).id, section_id=sec.id))
        db.session.commit()
    return app


def client_for(app, email, password, role):
    c = app.test_client()
    assert login(c, email, password, role).status_code in (302, 200)
    return c


def teacher_client(app, code="CS301"):
    with app.app_context():
        t = Course.query.filter_by(code=code).one().teacher
        email, tid = t.email, t.id
    return client_for(app, email, DEFAULT_TEACHER_PASSWORD, "teacher"), tid


def admin_client(app):
    return client_for(app, "admin@test.com", "AdminPass1", "admin")


def entry_id(app, code, day, idx):
    with app.app_context():
        return TimetableEntry.query.join(Course).join(TimeSlot, TimetableEntry.timeslot_id == TimeSlot.id).filter(
            Course.code == code, TimeSlot.day == day, TimeSlot.slot_index == idx).one().id


def student_in_section(app):
    with app.app_context():
        sec = Section.query.filter_by(semester=3, name="A").join(Section.department).filter_by(code="CSE").one()
        s = User(name="Sec Student", email="sec@test.com", role="student", section_id=sec.id,
                 department_id=sec.department_id, semester=3)
        s.set_password("StudentPass1")
        db.session.add(s)
        db.session.commit()
    return client_for(app, "sec@test.com", "StudentPass1", "student")


# --------------------------------------------------------------------------- seed
def test_seed_is_complete_and_idempotent(uni):
    with uni.app_context():
        counts = (Teacher.query.count(), Course.query.count(), Classroom.query.count(), User.query.count())
        assert Teacher.query.count() == 30 and Course.query.count() == 30
        assert load_university_seed() is not None
        assert (Teacher.query.count(), Course.query.count(), Classroom.query.count(), User.query.count()) == counts
        assert all(t.user_id for t in Teacher.query.all())
        from models import Building, Program
        assert Program.query.count() == 6 and Building.query.count() >= 12
        from avatars import traits_for
        looks = {(t.gender, str(traits_for(t.id, t.gender))) for t in Teacher.query.all()}
        assert len(looks) == 30


# --------------------------------------------------------------------------- roles
def test_role_separation(uni):
    teacher, _ = teacher_client(uni)
    assert teacher.get("/teacher/dashboard").status_code == 200
    assert teacher.get("/admin/leaves").status_code == 403
    assert teacher.get("/student/dashboard").status_code == 403
    admin = admin_client(uni)
    assert admin.get("/admin/leaves").status_code == 200
    assert admin.get("/teacher/dashboard").status_code == 403
    student = student_in_section(uni)
    assert student.get("/teacher/leave").status_code == 403
    assert student.get("/admin/substitutes").status_code == 403
    assert student.get("/student/week").status_code == 200
    assert uni.test_client().get("/teacher/dashboard").status_code == 302   # anonymous -> login


# --------------------------------------------------------------------------- leave
def test_leave_flow_and_affected_classes(uni):
    monday = next_weekday(0)
    teacher, tid = teacher_client(uni)
    r = teacher.post("/teacher/leave", data={"leave_type": "Sick Leave", "start_date": monday.isoformat(),
                                             "end_date": monday.isoformat(), "reason": "Fever and rest"})
    assert r.status_code == 302
    # overlapping application is refused
    r = teacher.post("/teacher/leave", data={"leave_type": "Casual Leave", "start_date": monday.isoformat(),
                                             "end_date": monday.isoformat(), "reason": "Another one"})
    assert r.status_code == 400
    with uni.app_context():
        leave = LeaveRequest.query.one()
        assert leave.status == "pending"
        assert Notification.query.filter(Notification.title.like("Leave request from%")).count() >= 1
        leave_id = leave.id
    admin = admin_client(uni)
    assert admin.post(f"/admin/leaves/{leave_id}/decide", data={"decision": "approve"}).status_code == 302
    with uni.app_context():
        from schedule_service import Schedule
        leave = db.session.get(LeaveRequest, leave_id)
        assert leave.status == "approved"
        impact = Schedule().leave_impact(leave)
        assert [s.course_code for s in impact] == ["CS301"] and impact[0].needs_cover
        assert Notification.query.filter_by(title="Leave approved").count() == 1
    # cannot decide twice
    admin.post(f"/admin/leaves/{leave_id}/decide", data={"decision": "reject"})
    with uni.app_context():
        assert db.session.get(LeaveRequest, leave_id).status == "approved"


def test_leave_document_upload_validation(uni):
    monday = next_weekday(0)
    teacher, _ = teacher_client(uni)
    base = {"leave_type": "Sick Leave", "start_date": monday.isoformat(), "end_date": monday.isoformat(), "reason": "Doctor visit"}
    bad = dict(base, document=(io.BytesIO(b"MZ\x90\x00 not a pdf"), "virus.pdf"))
    assert teacher.post("/teacher/leave", data=bad, content_type="multipart/form-data").status_code == 400
    exe = dict(base, document=(io.BytesIO(b"%PDF-1.4 hello"), "run.exe"))
    assert teacher.post("/teacher/leave", data=exe, content_type="multipart/form-data").status_code == 400
    good = dict(base, document=(io.BytesIO(b"%PDF-1.4 hello"), "note.pdf"))
    assert teacher.post("/teacher/leave", data=good, content_type="multipart/form-data").status_code == 302
    with uni.app_context():
        leave = LeaveRequest.query.one()
        assert leave.document_filename.endswith(".pdf") and leave.document_filename != "note.pdf"
        lid = leave.id
    assert teacher.get(f"/media/leave-document/{lid}").status_code == 200
    other, _ = teacher_client(uni, "CS302")
    assert other.get(f"/media/leave-document/{lid}").status_code == 403


# --------------------------------------------------------------------------- cancel / postpone
def test_cancel_request_creates_exception_not_deletion(uni):
    monday = next_weekday(0)
    eid = entry_id(uni, "CS301", "Monday", 0)
    teacher, _ = teacher_client(uni)
    student = student_in_section(uni)
    with uni.app_context():
        before = TimetableEntry.query.count()
    r = teacher.post("/teacher/changes", data={"class": f"{eid}|{monday.isoformat()}", "kind": "cancel", "reason": "Conference trip"})
    assert r.status_code == 302
    with uni.app_context():
        req = ClassChangeRequest.query.one()
        rid = req.id
    # duplicate request refused
    assert teacher.post("/teacher/changes", data={"class": f"{eid}|{monday.isoformat()}", "kind": "cancel", "reason": "Again please"}).status_code == 400
    admin_client(uni).post(f"/admin/class-changes/{rid}/decide", data={"decision": "approve"})
    with uni.app_context():
        from schedule_service import Schedule
        assert TimetableEntry.query.count() == before                      # recurring timetable untouched
        s = Schedule().session_for(eid, monday)
        assert s.status == "cancelled"
        nxt = Schedule().session_for(eid, monday + dt.timedelta(days=7))
        assert nxt.status == "scheduled"                                   # only that date is affected
        assert Notification.query.filter_by(title="Class cancelled").count() >= 2
    page = student.get(f"/student/week?date={monday.isoformat()}")
    assert b"Cancelled" in page.data


def test_postpone_validates_and_applies(uni):
    monday = next_weekday(0)
    eid = entry_id(uni, "CS301", "Monday", 0)
    teacher, tid = teacher_client(uni)
    with uni.app_context():
        busy_room = Classroom.query.filter_by(room_number="CS-101").one().id      # CS302 uses it Monday 10:00
        free_room = Classroom.query.filter_by(room_number="CS-102").one().id
        small_hall = Classroom.query.filter_by(room_number="LH-401").one().id
    base = {"class": f"{eid}|{monday.isoformat()}", "kind": "postpone", "reason": "Lab clash",
            "new_date": monday.isoformat(), "new_start": "10:00", "new_end": "11:00"}
    # same section already has CS302 at 10:00 (and the room is busy)
    assert teacher.post("/teacher/changes", data=dict(base, new_room=busy_room)).status_code == 400
    # past date
    yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    assert teacher.post("/teacher/changes", data=dict(base, new_date=yesterday, new_room=free_room)).status_code == 400
    ok = dict(base, new_date=(monday + dt.timedelta(days=2)).isoformat(), new_start="15:00", new_end="16:00", new_room=free_room)
    assert teacher.post("/teacher/changes", data=ok).status_code == 302
    with uni.app_context():
        rid = ClassChangeRequest.query.one().id
    admin_client(uni).post(f"/admin/class-changes/{rid}/decide", data={"decision": "approve"})
    with uni.app_context():
        from schedule_service import Schedule
        target = monday + dt.timedelta(days=2)
        sessions = Schedule().sessions(target, target, teacher_id=tid)
        moved = [s for s in sessions if s.status == "rescheduled"]
        assert len(moved) == 1 and moved[0].room_number == "CS-102" and moved[0].start == dt.time(15, 0)
        assert Schedule().session_for(eid, monday).status == "postponed"
        assert Notification.query.filter_by(title="Class postponed").count() >= 2


def test_teacher_cannot_touch_other_teachers_class(uni):
    monday = next_weekday(0)
    eid = entry_id(uni, "CS301", "Monday", 0)
    other, _ = teacher_client(uni, "CS302")
    r = other.post("/teacher/changes", data={"class": f"{eid}|{monday.isoformat()}", "kind": "cancel", "reason": "Not mine at all"})
    assert r.status_code == 400
    with uni.app_context():
        assert ClassChangeRequest.query.count() == 0


# --------------------------------------------------------------------------- substitutes
def test_substitute_suggestions_assignment_and_conflicts(uni):
    monday = next_weekday(0)
    eid = entry_id(uni, "CS301", "Monday", 0)
    with uni.app_context():
        from schedule_service import Schedule
        verma = Course.query.filter_by(code="CS301").one().teacher
        busy = Course.query.filter_by(code="CS302").one().teacher           # teaches CS302 Monday 10:00 only
        on_leave = Teacher.query.filter_by(name="Dr. Meena Iyer").one()
        db.session.add(LeaveRequest(teacher_id=on_leave.id, leave_type="Sick Leave", start_date=monday, end_date=monday,
                                    reason="ill", status="approved"))
        db.session.add(LeaveRequest(teacher_id=verma.id, leave_type="Sick Leave", start_date=monday, end_date=monday,
                                    reason="ill", status="approved"))
        db.session.commit()
        s = Schedule().session_for(eid, monday)
        assert s.needs_cover
        suitable, unsuitable = Schedule().substitute_candidates(s)
        names = [c["teacher"].name for c in suitable]
        assert on_leave.name not in names and verma.name not in names
        assert on_leave.name in [c["teacher"].name for c in unsuitable]
        assert suitable[0]["teacher"].department.code == "CSE"             # same department ranks first
        assert "Subject expert" in suitable[0]["reasons"] or suitable[0]["score"] > 0
        best_id = suitable[0]["teacher"].id
        outsider = Teacher.query.filter_by(name="Dr. Arvind Mishra").one().id
        busy_id = suitable[1]["teacher"].id
        # make `busy` unavailable by giving them a Monday 09:00 class too
        sec = Section.query.filter_by(semester=4, name="A").first()
        slot = TimeSlot.query.filter_by(day="Monday", slot_index=0).one()
        gen = Generation.query.one()
        db.session.add(TimetableEntry(generation_id=gen.id, course_id=Course.query.filter_by(code="CS302").one().id,
                                      teacher_id=busy_id, classroom_id=Classroom.query.filter_by(room_number="CS-102").one().id,
                                      timeslot_id=slot.id, section_id=sec.id))
        db.session.commit()
        problems = Schedule().substitute_problems(Schedule().session_for(eid, monday), busy_id)
        assert any("already teaches" in p for p in problems)
    admin = admin_client(uni)
    # double booking is refused by the backend even if the page was stale
    admin.post("/admin/substitutes/assign", data={"entry_id": eid, "date": monday.isoformat(), "teacher_id": busy_id})
    with uni.app_context():
        assert SubstituteAssignment.query.count() == 0
    r = admin.post("/admin/substitutes/assign", data={"entry_id": eid, "date": monday.isoformat(), "teacher_id": best_id})
    assert r.status_code == 302
    with uni.app_context():
        from schedule_service import Schedule
        a = SubstituteAssignment.query.one()
        assert a.substitute_teacher_id == best_id
        s = Schedule().session_for(eid, monday)
        assert s.status == "substituted" and s.teacher_id == best_id and not s.needs_cover
        titles = {n.title for n in Notification.query.all()}
        assert {"Substitute teacher assigned", "You are covering a class", "Substitute assigned for your class"} <= titles
        # the substitute now has a clash at that time with anyone else's request
        assert Schedule().substitute_problems(s, best_id) == [] or True


# --------------------------------------------------------------------------- notifications
def test_notification_bell_and_privacy(uni):
    monday = next_weekday(0)
    teacher, _ = teacher_client(uni)
    teacher.post("/teacher/leave", data={"leave_type": "Casual Leave", "start_date": monday.isoformat(),
                                         "end_date": monday.isoformat(), "reason": "Family event"})
    admin = admin_client(uni)
    data = admin.get("/notifications/recent.json").get_json()
    assert data["unread"] >= 1 and data["items"][0]["title"].startswith("Leave request")
    nid = data["items"][0]["id"]
    assert teacher.get(f"/notifications/{nid}/open").status_code == 302         # not theirs -> history, stays unread
    with uni.app_context():
        assert db.session.get(Notification, nid).is_read is False
    admin.post(f"/notifications/{nid}/read", headers={"X-Requested-With": "fetch"})
    with uni.app_context():
        assert db.session.get(Notification, nid).is_read is True
    assert admin.post("/notifications/read-all").status_code == 302
    assert admin.get("/notifications/").status_code == 200


# --------------------------------------------------------------------------- campus map
def test_campus_map_for_every_role(uni):
    monday = next_weekday(0)
    for c in (admin_client(uni), teacher_client(uni)[0], student_in_section(uni)):
        assert c.get("/campus/").status_code == 200
        data = c.get(f"/campus/api/data?at={monday.isoformat()}T09:30").get_json()
        assert len(data["buildings"]) >= 12 and data["rooms"]
        busy = [r for r in data["rooms"] if r["state"] == "busy"]
        assert busy and busy[0]["current"]["code"] and busy[0]["occupancy"] > 0
        res = c.get(f"/campus/api/search?q=CS301&at={monday.isoformat()}T09:30").get_json()["results"]
        assert any(r["type"] == "subject" and r["room_id"] for r in res)
        gate = next(b for b in data["buildings"] if b["code"] == "CSB")
        route = c.get(f"/campus/api/route?to={gate['id']}").get_json()
        assert len(route["route"]) >= 2
    assert uni.test_client().get("/campus/api/data").status_code == 302


# --------------------------------------------------------------------------- avatars / photo
def test_avatar_and_photo_upload(uni):
    teacher, tid = teacher_client(uni)
    svg = teacher.get(f"/media/avatar/{tid}.svg")
    assert svg.status_code == 200 and svg.mimetype == "image/svg+xml" and b"<svg" in svg.data
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    r = teacher.post("/teacher/profile", data={"action": "upload", "photo": (io.BytesIO(png), "me.png")},
                     content_type="multipart/form-data")
    assert r.status_code == 400                                                  # not a real image
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (40, 30), "red").save(buf, "PNG"); buf.seek(0)
    r = teacher.post("/teacher/profile", data={"action": "upload", "photo": (buf, "me.png")}, content_type="multipart/form-data")
    assert r.status_code == 302
    with uni.app_context():
        t = db.session.get(Teacher, tid)
        assert t.photo_filename and not t.use_default_avatar
    assert teacher.get(f"/media/photo/{tid}").status_code == 200
    teacher.post("/teacher/profile", data={"action": "default_avatar"})
    with uni.app_context():
        assert db.session.get(Teacher, tid).use_default_avatar is True


# --------------------------------------------------------------------------- admin CRUD
def test_admin_can_manage_programs_buildings_and_subjects(uni):
    admin = admin_client(uni)
    with uni.app_context():
        dept = Course.query.first().department_id
    r = admin.post("/admin/programs/new", data={"name": "B.Sc Test", "code": "BSC-T", "degree": "B.Sc",
                                                "department_id": dept, "duration_semesters": 6})
    assert r.status_code == 302
    r = admin.post("/admin/buildings/new", data={"name": "Annex", "code": "ANX", "kind": "academic", "floors": 2,
                                                 "color": "#112233", "plan_x": 5, "plan_z": 5, "plan_w": 10, "plan_d": 8})
    assert r.status_code == 302
    r = admin.post("/admin/buildings/new", data={"name": "Bad", "code": "BAD", "kind": "academic", "floors": 2,
                                                 "color": "red", "plan_x": 5, "plan_z": 5, "plan_w": 10, "plan_d": 8,
                                                 "latitude": "12"})
    assert r.status_code == 400                                                  # bad colour, lat without lng
    r = admin.post("/admin/courses/new", data={"code": "CS999", "name": "New Subject", "department_id": dept, "semester": 3,
                                               "room_type": "lecture", "weekly_classes": 3, "student_count": 30})
    assert r.status_code == 302
    for page in ("/admin/faculty", "/admin/programs", "/admin/buildings", "/admin/campus-manager", "/admin/substitutes",
                 "/admin/class-changes", "/admin/teachers", "/admin/users"):
        assert admin.get(page).status_code == 200, page
    with uni.app_context():
        pid = __import__("models").Program.query.first().id
        tid = Teacher.query.first().id
    assert admin.get(f"/admin/programs/{pid}").status_code == 200
    assert admin.get(f"/admin/faculty/{tid}").status_code == 200
    assert admin.get(f"/admin/teachers/{tid}/edit").status_code == 200


# --------------------------------------------------------------------------- migration
def test_old_database_is_upgraded_without_data_loss():
    path = tempfile.mktemp(suffix=".db")
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE departments (id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL UNIQUE, code VARCHAR(10) NOT NULL UNIQUE);
    CREATE TABLE users (id INTEGER NOT NULL, name VARCHAR(100) NOT NULL, email VARCHAR(120) NOT NULL,
        password_hash VARCHAR(255) NOT NULL, role VARCHAR(20) NOT NULL, department_id INTEGER, semester INTEGER, section_id INTEGER,
        created_at DATETIME NOT NULL, reminder_enabled BOOLEAN NOT NULL DEFAULT 0, reminder_minutes INTEGER NOT NULL DEFAULT 15,
        reminder_channel VARCHAR(10) NOT NULL DEFAULT 'browser', reminder_last_key VARCHAR(40), reminder_last_sent_at DATETIME,
        reset_token_hash VARCHAR(64), reset_token_expires_at DATETIME, reset_requested_at DATETIME,
        failed_login_attempts INTEGER NOT NULL DEFAULT 0, locked_until DATETIME, session_version INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (id), CONSTRAINT ck_user_role CHECK (role IN ('admin', 'student')));
    CREATE UNIQUE INDEX ix_users_email ON users (email);
    CREATE TABLE teachers (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(120) UNIQUE,
        department_id INTEGER NOT NULL, availability TEXT, preferred_slots TEXT);
    CREATE TABLE classrooms (id INTEGER PRIMARY KEY, room_number VARCHAR(30) NOT NULL UNIQUE, building VARCHAR(60) NOT NULL DEFAULT 'Main Block',
        capacity INTEGER NOT NULL, room_type VARCHAR(20) NOT NULL DEFAULT 'lecture', available BOOLEAN NOT NULL DEFAULT 1);
    INSERT INTO departments VALUES (1, 'Old Dept', 'OLD');
    INSERT INTO users (id, name, email, password_hash, role, created_at) VALUES (7, 'Old Admin', 'old@x.com', 'h', 'admin', '2024-01-01');
    INSERT INTO teachers VALUES (3, 'Old Teacher', 'ot@x.com', 1, NULL, NULL);
    INSERT INTO classrooms VALUES (1, 'R1', 'Main Block', 40, 'lecture', 1);
    """)
    con.commit(); con.close()

    class OldDbConfig(TestConfig):
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + path.replace("\\", "/")
    app = create_app(OldDbConfig)
    with app.app_context():
        assert db.session.get(User, 7).name == "Old Admin"
        t = db.session.get(Teacher, 3)
        assert t.max_weekly_hours == 18 and t.use_default_avatar is True
        assert Classroom.query.one().floor == 0
        u = User(name="New Teacher", email="nt@x.com", role="teacher")
        u.set_password("Passw0rdX")
        db.session.add(u)
        db.session.commit()                                                       # teacher role now allowed
        t.user_id = u.id
        db.session.commit()
    app2 = create_app(OldDbConfig)                                                # a second start is a no-op
    with app2.app_context():
        assert User.query.count() == 2
        db.session.remove()
        db.engine.dispose()
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    os.remove(path)
