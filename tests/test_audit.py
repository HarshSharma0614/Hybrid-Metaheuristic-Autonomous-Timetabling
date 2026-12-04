"""Tests for the audit log: models/models.py AuditLog, audit.py, routes/admin_audit.py,
and the recording hooks wired into routes/crud.py, routes/admin_data.py and import_data.py."""
from datetime import time

from extensions import db
from models import AuditLog, Classroom, Department, Teacher, TimeSlot
from tests.conftest import login


# ---------------------------------------------------------------- access control
def test_audit_page_is_admin_only(app):
    # admin_client/student_client/client all cache the SAME underlying test client per test,
    # so two different logins in one test need their own clients (see test_timetable_export.py).
    admin, student, anonymous = app.test_client(), app.test_client(), app.test_client()
    login(admin, "admin@test.com", "AdminPass1", "admin")
    login(student, "student@test.com", "StudentPass1", "student")
    assert admin.get("/admin/audit").status_code == 200
    assert student.get("/admin/audit").status_code == 403
    assert anonymous.get("/admin/audit").status_code == 302


def test_audit_page_empty_state(admin_client):
    body = admin_client.get("/admin/audit").get_data(as_text=True)
    assert "No changes recorded yet" in body


# ---------------------------------------------------------------- generic CRUD hook
def test_creating_something_is_logged(admin_client, app):
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    with app.app_context():
        rows = AuditLog.query.filter_by(entity_type="departments", action="create").all()
        assert len(rows) == 1
        assert rows[0].entity_label == "CE (Civil Engineering)"
        assert rows[0].actor_email == "admin@test.com"
        assert rows[0].source == "form"


def test_editing_something_is_logged_with_the_changed_field(admin_client, app):
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    with app.app_context():
        dept = Department.query.filter_by(code="CE").one()
        dept_id = dept.id
    admin_client.post(f"/admin/departments/{dept_id}/edit", data={"name": "Civil Engg.", "code": "CE"})
    with app.app_context():
        row = (AuditLog.query.filter_by(entity_type="departments", action="update")
              .order_by(AuditLog.id.desc()).first())
        assert row is not None
        assert row.field == "Department name"
        assert row.old_value == "Civil Engineering" and row.new_value == "Civil Engg."


def test_deleting_something_is_logged(admin_client, app):
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    with app.app_context():
        dept_id = Department.query.filter_by(code="CE").one().id
    admin_client.post(f"/admin/departments/{dept_id}/delete")
    with app.app_context():
        row = AuditLog.query.filter_by(entity_type="departments", action="delete").first()
        assert row is not None
        assert row.entity_label == "CE (Civil Engineering)"
        assert row.entity_id == dept_id


def test_a_failed_save_is_not_logged(admin_client, app):
    """Duplicate code -> the form re-shows with an error; nothing changed, so nothing is logged."""
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    admin_client.post("/admin/departments/new", data={"name": "Another Dept", "code": "CE"})
    with app.app_context():
        assert AuditLog.query.filter_by(entity_type="departments", action="create").count() == 1


def test_only_the_new_department_creates_a_row_no_stray_update(admin_client, app):
    with app.app_context():
        before = AuditLog.query.count()
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    with app.app_context():
        assert AuditLog.query.count() == before + 1


# ---------------------------------------------------------------- teacher availability / room capacity
def _add_department(client):
    client.post("/admin/departments/new", data={"name": "Computer Science", "code": "CSE"})


def test_teacher_availability_change_is_readable(admin_client, app):
    _add_department(admin_client)
    with app.app_context():
        dept_id = Department.query.filter_by(code="CSE").one().id
        for i in range(3):
            db.session.add(TimeSlot(day="Monday", slot_index=i, start_time=time(9 + i, 0), end_time=time(10 + i, 0)))
        db.session.commit()
        slot_ids = [s.id for s in TimeSlot.query.order_by(TimeSlot.slot_index).all()]

    admin_client.post("/admin/teachers/new", data={
        "name": "Dr. Rao", "email": "rao@test.com", "department_id": dept_id,
        "availability": [str(i) for i in slot_ids], "preferred": [],
    })
    with app.app_context():
        teacher_id = Teacher.query.filter_by(email="rao@test.com").one().id

    # Restrict availability down to one slot.
    admin_client.post(f"/admin/teachers/{teacher_id}/edit", data={
        "name": "Dr. Rao", "email": "rao@test.com", "department_id": dept_id,
        "availability": [str(slot_ids[0])], "preferred": [],
    })
    with app.app_context():
        row = (AuditLog.query.filter_by(entity_type="teachers", action="update")
              .order_by(AuditLog.id.desc()).first())
        assert row is not None
        assert row.field == "Available slots"
        assert row.old_value == "All slots"
        assert row.new_value == "1 of 3 slots"


def test_deleting_a_slot_logs_the_cascade_to_teacher_availability(admin_client, app):
    # Two slots, and the teacher is available for only one of them - otherwise "all slots
    # ticked" is stored as unrestricted (None), and deleting a slot has nothing to cascade.
    _add_department(admin_client)
    with app.app_context():
        dept_id = Department.query.filter_by(code="CSE").one().id
        db.session.add(TimeSlot(day="Monday", slot_index=0, start_time=time(9, 0), end_time=time(10, 0)))
        db.session.add(TimeSlot(day="Monday", slot_index=1, start_time=time(10, 0), end_time=time(11, 0)))
        db.session.commit()
        slots = TimeSlot.query.order_by(TimeSlot.slot_index).all()
        slot_id, slot_label = slots[0].id, slots[0].label

    admin_client.post("/admin/teachers/new", data={
        "name": "Dr. Rao", "email": "rao@test.com", "department_id": dept_id,
        "availability": [str(slot_id)], "preferred": [],
    })
    with app.app_context():
        assert Teacher.query.filter_by(email="rao@test.com").one().get_availability() == [slot_id]

    admin_client.post(f"/admin/timeslots/{slot_id}/delete")

    with app.app_context():
        row = AuditLog.query.filter_by(entity_type="teachers", source="cascade").first()
        assert row is not None
        assert row.field == "availability"
        assert row.old_value == slot_label


def test_room_capacity_change_is_logged(admin_client, app):
    admin_client.post("/admin/classrooms/new", data={
        "room_number": "LH-101", "building": "Main Block", "capacity": "60",
        "room_type": "lecture", "available": "1",
    })
    with app.app_context():
        room_id = Classroom.query.filter_by(room_number="LH-101").one().id
    admin_client.post(f"/admin/classrooms/{room_id}/edit", data={
        "room_number": "LH-101", "building": "Main Block", "capacity": "90",
        "room_type": "lecture", "available": "1",
    })
    with app.app_context():
        row = (AuditLog.query.filter_by(entity_type="classrooms", action="update")
              .order_by(AuditLog.id.desc()).first())
        assert row is not None
        assert row.field == "Seats"
        assert row.old_value == "60" and row.new_value == "90"


def test_password_is_never_recorded(admin_client, app):
    admin_client.post("/admin/users/new", data={
        "name": "New Admin", "email": "newadmin@test.com", "role": "admin",
        "password": "SuperSecret1",
    })
    with app.app_context():
        row = AuditLog.query.filter_by(entity_type="users", action="create").first()
        assert row is not None
        assert "SuperSecret1" not in (row.summary or "")
        assert "SuperSecret1" not in (row.details or "")
        assert "SuperSecret1" not in (row.old_value or "")
        assert "SuperSecret1" not in (row.new_value or "")


# ---------------------------------------------------------------- filters
def test_audit_page_filters_by_entity_and_action(admin_client):
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    admin_client.post("/admin/classrooms/new", data={
        "room_number": "LH-1", "building": "Main", "capacity": "50", "room_type": "lecture", "available": "1"})

    body = admin_client.get("/admin/audit?entity_type=departments").get_data(as_text=True)
    assert "CE" in body and "LH-1" not in body

    body = admin_client.get("/admin/audit?entity_type=classrooms").get_data(as_text=True)
    assert "LH-1" in body and "Civil Engineering" not in body

    body = admin_client.get("/admin/audit?action=delete").get_data(as_text=True)
    assert "No changes recorded yet" in body


def test_audit_page_search(admin_client):
    admin_client.post("/admin/departments/new", data={"name": "Civil Engineering", "code": "CE"})
    body = admin_client.get("/admin/audit?q=Civil").get_data(as_text=True)
    assert "Civil Engineering" in body
    body = admin_client.get("/admin/audit?q=zzz-nothing-matches").get_data(as_text=True)
    assert "No changes recorded yet" in body


# ---------------------------------------------------------------- audit.py unit-ish tests
def test_record_without_a_signed_in_user_is_attributed_to_system(app):
    from audit import record
    with app.app_context():
        record("create", "form", "departments", "Test Dept")
        db.session.commit()
        row = AuditLog.query.order_by(AuditLog.id.desc()).first()
        assert row.actor_name == "System"
        assert row.actor_id is None


def test_record_changes_does_nothing_when_nothing_changed(app):
    from audit import record_changes
    with app.app_context():
        before = AuditLog.query.count()
        changed = record_changes("form", "departments", "CSE", {"Name": "CSE"}, {"Name": "CSE"})
        assert changed == []
        assert AuditLog.query.count() == before
