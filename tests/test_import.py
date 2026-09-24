"""Tests for CSV / Excel import: templates, preview, confirm, validation, duplicates and safety."""
import io
import os
import re
import time

import pytest
from openpyxl import Workbook

import import_data
from extensions import db
from import_data import KINDS, template_csv
from models import Classroom, Course, Department, Section, Teacher, TimeSlot
from tests.conftest import login

ORDER = ["departments", "timeslots", "teachers", "classrooms", "sections", "courses"]
MODELS = {"departments": Department, "timeslots": TimeSlot, "teachers": Teacher, "classrooms": Classroom,
          "sections": Section, "courses": Course}


@pytest.fixture()
def env(app, tmp_path):
    """(admin client, app) with uploads going to a temporary folder."""
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    admin = app.test_client()
    login(admin, "admin@test.com", "AdminPass1", "admin")
    return admin, app


def count(app, kind):
    with app.app_context():
        return MODELS[kind].query.count()


def upload(client, kind, content, filename="data.csv", mode="skip", follow=True):
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    return client.post(f"/admin/import/{kind}/upload",
                       data={"file": (io.BytesIO(data), filename), "mode": mode},
                       content_type="multipart/form-data", follow_redirects=follow)


def token_of(response):
    return re.search(r'name="token" value="([0-9a-f]{32})"', response.get_data(as_text=True)).group(1)


def confirm(client, kind, token, ext="csv", mode="skip"):
    return client.post(f"/admin/import/{kind}/confirm", data={"token": token, "ext": ext, "mode": mode},
                       follow_redirects=True)


def import_now(client, kind, content, **kw):
    response = upload(client, kind, content, **kw)
    ext = os.path.splitext(kw.get("filename", "data.csv"))[1].lstrip(".")
    return confirm(client, kind, token_of(response), ext=ext, mode=kw.get("mode", "skip"))


def seed_basics(client):
    for kind in ("departments", "timeslots"):
        import_now(client, kind, template_csv(KINDS[kind]))


# ---------------------------------------------------------------- templates
@pytest.mark.parametrize("kind", ORDER)
def test_template_download_matches_the_expected_columns(env, kind):
    admin, _ = env
    response = admin.get(f"/admin/import/{kind}/template.csv")
    assert response.status_code == 200 and response.mimetype == "text/csv"
    assert f"{kind}_template.csv" in response.headers["Content-Disposition"]
    header = response.get_data(as_text=True).splitlines()[0].split(",")
    assert header == KINDS[kind].required + KINDS[kind].optional
    assert len(response.get_data(as_text=True).splitlines()) == 3            # header + two examples


def test_unknown_kind_is_404(env):
    admin, _ = env
    assert admin.get("/admin/import/nonsense/template.csv").status_code == 404
    assert upload(admin, "nonsense", "a\n1", follow=False).status_code == 404


def test_all_six_templates_import_in_order_on_an_empty_database(env):
    """The sample files are themselves valid: importing them all builds a small working college."""
    admin, app = env
    for kind in ORDER:
        response = import_now(admin, kind, template_csv(KINDS[kind]))
        assert b"Import finished" in response.data, kind
    assert [count(app, k) for k in ORDER] == [2, 2, 2, 2, 2, 2]
    with app.app_context():
        assert Course.query.filter_by(code="ME301").one().teacher.name == "Dr. Asha Rao"
        prof = Teacher.query.filter_by(name="Prof. Ravi Kumar").one()
        assert prof.get_availability() is None       # the template slots exist on Monday only, so "Monday to Wednesday" = free all week


# ------------------------------------------------------------ preview / confirm
def test_preview_saves_nothing_and_confirm_saves(env):
    admin, app = env
    response = upload(admin, "departments", "name,code\nMechanical,ME\nCivil,CE\n")
    assert response.status_code == 200 and b"Will be added" in response.data
    assert b"Confirm import" in response.data and count(app, "departments") == 0
    assert admin.get(response.request.path + "?" + response.request.query_string.decode()).status_code == 200
    assert count(app, "departments") == 0                               # viewing the preview again changes nothing
    result = confirm(admin, "departments", token_of(response))
    assert b"2 added, 0 updated, 0 skipped" in result.data and count(app, "departments") == 2


def test_confirm_removes_the_stored_file(env, tmp_path):
    admin, _ = env
    response = upload(admin, "departments", "name,code\nMechanical,ME\n")
    assert len(os.listdir(tmp_path)) == 1
    confirm(admin, "departments", token_of(response))
    assert os.listdir(tmp_path) == []


def test_cancel_discards_the_upload(env, tmp_path):
    admin, app = env
    response = upload(admin, "departments", "name,code\nMechanical,ME\n")
    token = token_of(response)
    result = admin.post("/admin/import/cancel", data={"token": token, "kind": "departments", "ext": "csv"},
                        follow_redirects=True)
    assert b"Import cancelled" in result.data and os.listdir(tmp_path) == [] and count(app, "departments") == 0
    assert b"not valid any more" in confirm(admin, "departments", token).data       # cannot be confirmed later


def test_headers_are_forgiving(env):
    admin, app = env
    import_now(admin, "classrooms", "Room Number , CAPACITY,Room-Type\nR1,60,Lecture\n")
    with app.app_context():
        room = Classroom.query.one()
        assert (room.room_number, room.capacity, room.room_type, room.building) == ("R1", 60, "lecture", "Main Block")


def test_semicolon_csv_and_latin1_encoding(env):
    admin, app = env
    import_now(admin, "departments", "name;code\nJosé Física;JF\n".encode("latin-1"))
    with app.app_context():
        assert Department.query.one().name == "José Física"


def test_excel_upload_with_numbers_stored_as_floats_and_times(env):
    admin, app = env
    seed_basics(admin)
    wb = Workbook()
    ws = wb.active
    ws.append(["room_number", "capacity", "room_type", "available"])
    ws.append(["X-1", 60.0, "lecture", "no"])
    buffer = io.BytesIO()
    wb.save(buffer)
    import_now(admin, "classrooms", buffer.getvalue(), filename="rooms.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.append(["day", "slot_index", "start_time", "end_time"])
    from datetime import time as t
    ws.append(["tue", 0, t(9, 0), t(10, 0)])
    buffer = io.BytesIO()
    wb.save(buffer)
    import_now(admin, "timeslots", buffer.getvalue(), filename="slots.xlsx")
    with app.app_context():
        room = Classroom.query.filter_by(room_number="X-1").one()
        assert room.capacity == 60 and room.available is False
        assert TimeSlot.query.filter_by(day="Tuesday", slot_index=0).one().start_time.hour == 9


# ------------------------------------------------------------ whole-file problems
@pytest.mark.parametrize("content,filename,message", [
    ("name\nOnly name\n", "d.csv", b"Required column(s) missing: code"),
    ("", "d.csv", b"file is empty"),
    ("name,code\nA,B\n", "d.txt", b"Only .csv and .xlsx"),
    ("name,name,code\nA,B,C\n", "d.csv", b"same name"),
])
def test_bad_files_are_rejected_with_a_clear_message(env, content, filename, message):
    admin, app = env
    response = upload(admin, "departments", content, filename=filename)
    assert message in response.data and b"Confirm import" not in response.data
    assert count(app, "departments") == 0


def test_a_fake_excel_file_is_rejected(env):
    admin, _ = env
    assert b"could not be read" in upload(admin, "departments", b"this is not a zip file", filename="x.xlsx").data


def test_no_file_chosen(env):
    admin, _ = env
    response = admin.post("/admin/import/departments/upload", data={}, follow_redirects=True)
    assert b"Choose a .csv or .xlsx file first" in response.data


def test_row_limit(env, monkeypatch):
    admin, _ = env
    monkeypatch.setattr(import_data, "MAX_ROWS", 3)
    response = upload(admin, "departments", "name,code\n" + "\n".join(f"D{i},D{i}" for i in range(5)))
    assert b"limit is 3" in response.data


def test_oversized_upload_is_refused(env):
    admin, _ = env
    response = upload(admin, "departments", b"x" * (6 * 1024 * 1024), follow=False)
    assert response.status_code == 413 and b"File too large" in response.data


def test_extra_columns_are_ignored_with_a_note(env):
    admin, _ = env
    response = upload(admin, "departments", "name,code,favourite_colour\nMech,ME,blue\n")
    assert b"Ignored column" in response.data and b"favourite_colour" in response.data


# ------------------------------------------------------------- row errors
def test_row_errors_are_listed_by_row_number_and_block_everything(env):
    admin, app = env
    response = upload(admin, "classrooms",
                      "room_number,capacity,room_type\nGood-1,50,lecture\nBad-2,zero,lecture\nBad-3,40,spaceship\n,30,lab\n")
    body = response.get_data(as_text=True)
    assert "Row 3" in body and "whole number" in body and "Row 4" in body and "valid room type" in body
    assert "Row 5" in body and "Missing value" in body
    assert "Confirm import" not in body and "Nothing will be imported" in body
    assert count(app, "classrooms") == 0


def test_a_crafted_confirm_still_cannot_import_bad_data(env):
    admin, app = env
    response = upload(admin, "classrooms", "room_number,capacity,room_type\nGood-1,50,lecture\nBad-2,zero,lecture\n")
    result = confirm(admin, "classrooms", token_of(response) if 'name="token"' in response.get_data(as_text=True)
                     else re.search(r"/preview/([0-9a-f]{32})", response.request.path).group(1))
    assert b"Nothing was imported" in result.data and count(app, "classrooms") == 0


def test_duplicate_rows_within_a_file(env):
    admin, _ = env
    body = upload(admin, "departments", "name,code\nMech,ME\nMechanical,me\n").get_data(as_text=True)
    assert "Duplicate of row 2" in body


def test_overlapping_time_slots_inside_one_file_are_caught(env):
    admin, app = env
    body = upload(admin, "timeslots",
                  "day,slot_index,start_time,end_time\nMonday,0,09:00,10:00\nMonday,1,09:30,10:30\n").get_data(as_text=True)
    assert "overlaps" in body and count(app, "timeslots") == 0


def test_unknown_day_and_bad_time(env):
    admin, _ = env
    body = upload(admin, "timeslots",
                  "day,slot_index,start_time,end_time\nFunday,0,09:00,10:00\nMonday,0,noon,10:00\n").get_data(as_text=True)
    assert "not a day" in body and "must be a time" in body


# ------------------------------------------------------------ duplicates
def test_existing_rows_are_skipped_by_default(env):
    admin, app = env
    import_now(admin, "departments", "name,code\nMechanical,ME\n")
    response = import_now(admin, "departments", "name,code\nMechanical Renamed,ME\nCivil,CE\n")
    assert b"1 added, 0 updated, 1 skipped" in response.data
    with app.app_context():
        assert Department.query.filter_by(code="ME").one().name == "Mechanical"


def test_existing_rows_can_be_updated(env):
    admin, app = env
    import_now(admin, "departments", "name,code\nMechanical,ME\n")
    response = import_now(admin, "departments", "name,code\nMechanical Renamed,me\n", mode="update")
    assert b"0 added, 1 updated, 0 skipped" in response.data
    with app.app_context():
        assert Department.query.one().name == "Mechanical Renamed"


def test_update_cannot_steal_another_rows_unique_value(env):
    admin, app = env
    import_now(admin, "departments", "name,code\nMechanical,ME\nCivil,CE\n")
    body = upload(admin, "departments", "name,code\nCivil,ME\n", mode="update").get_data(as_text=True)
    assert "already exists" in body


# --------------------------------------------------------- relationships
def test_teacher_needs_an_existing_department_and_valid_days(env):
    admin, _ = env
    seed_basics(admin)
    body = upload(admin, "teachers", "name,department,available_days\nA,NOPE,\nB,ME,Funday\nC,ME,Monday;Tuesday\n").get_data(as_text=True)
    assert "does not exist" in body and "Unknown day" in body


def test_teacher_days_need_time_slots(env):
    admin, _ = env
    import_now(admin, "departments", "name,code\nMech,ME\n")
    body = upload(admin, "teachers", "name,department,available_days\nA,ME,Monday\n").get_data(as_text=True)
    assert "no time slots on those days" in body


def test_teacher_availability_from_days(env):
    admin, app = env
    seed_basics(admin)
    import_now(admin, "timeslots", "day,slot_index,start_time,end_time\nWednesday,0,09:00,10:00\n")
    import_now(admin, "teachers", "name,email,department,available_days\nDr A,a@x.com,ME,mon; tue\nDr B,b@x.com,ME,\n")
    with app.app_context():
        restricted = Teacher.query.filter_by(email="a@x.com").one()
        days = {db.session.get(TimeSlot, i).day for i in restricted.get_availability()}
        assert days == {"Monday"}                                   # Monday and Tuesday asked; only Monday has slots
        assert Teacher.query.filter_by(email="b@x.com").one().get_availability() is None   # blank = every day


def test_course_teacher_lookup_and_unknown_teacher(env):
    admin, app = env
    seed_basics(admin)
    import_now(admin, "teachers", "name,email,department\nDr A,a@x.com,ME\n")
    body = upload(admin, "courses",
                  "code,name,department,semester,teacher_email,room_type,weekly_classes,students\n"
                  "X1,Ok,ME,3,a@x.com,lecture,3,40\nX2,Bad,ME,3,ghost@x.com,lecture,3,40\n").get_data(as_text=True)
    assert "No teacher has the email" in body
    import_now(admin, "courses", "code,name,department,semester,teacher_email,room_type,weekly_classes,students\n"
                                 "X1,Ok,mechanical engineering,3,A@X.com,lecture,3,40\n")
    with app.app_context():
        course = Course.query.one()
        assert course.teacher.name == "Dr A" and course.department.code == "ME"


def test_course_values_use_the_same_rules_as_the_form(env):
    admin, _ = env
    seed_basics(admin)
    body = upload(admin, "courses",
                  "code,name,department,semester,room_type,weekly_classes,students\n"
                  "X1,A,ME,3,lecture,0,40\nX2,B,ME,99,lecture,3,40\nX3,C,ME,3,lecture,3,-4\n").get_data(as_text=True)
    assert "at least 1" in body and "at most 10" in body and "at least 0" in body


# ------------------------------------------------------ security & access
def test_students_cannot_import(app, tmp_path):
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    student = app.test_client()
    login(student, "student@test.com", "StudentPass1", "student")
    response = upload(student, "departments", "name,code\nA,AA\n", follow=False)
    assert response.status_code == 403 and os.listdir(tmp_path) == []
    assert student.get("/admin/import").status_code == 403


def test_a_token_from_another_session_is_rejected(env):
    admin, app = env
    token = token_of(upload(admin, "departments", "name,code\nMechanical,ME\n"))
    other = app.test_client()
    login(other, "admin@test.com", "AdminPass1", "admin")
    assert b"not valid any more" in confirm(other, "departments", token).data
    assert count(app, "departments") == 0


@pytest.mark.parametrize("token", ["../../etc/passwd", "x" * 32, "", "A" * 32])
def test_path_tricks_in_the_token_are_rejected(env, token):
    admin, _ = env
    assert b"not valid any more" in confirm(admin, "departments", token).data


def test_uploaded_file_name_is_never_used_on_disk(env, tmp_path):
    admin, _ = env
    upload(admin, "departments", "name,code\nA,AA\n", filename="../../evil name.csv")
    assert all(re.fullmatch(r"imp_[0-9a-f]{32}_departments\.csv", n) for n in os.listdir(tmp_path))


def test_old_uploads_are_cleaned_up(env, tmp_path):
    _, app = env
    old, fresh, other = (tmp_path / "imp_old.csv"), (tmp_path / "imp_new.csv"), (tmp_path / "keep.txt")
    for f in (old, fresh, other):
        f.write_text("x")
    long_ago = time.time() - 3 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    import_data.remove_old_uploads(app.config)
    assert not old.exists() and fresh.exists() and other.exists()


def test_import_page_lists_all_kinds(env):
    admin, _ = env
    body = admin.get("/admin/import").get_data(as_text=True)
    for kind in KINDS.values():
        assert kind.label in body and f"/admin/import/{kind.key}/template.csv" in body
