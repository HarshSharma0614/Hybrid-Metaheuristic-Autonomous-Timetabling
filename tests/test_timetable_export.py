"""Tests for the timetable grid, the student timetable page, Excel export and analytics."""
import io
import json
import re
from dataclasses import replace

import pytest
from openpyxl import load_workbook

import routes.admin_preview as preview
from export_excel import KINDS, build_workbook, safe_filename, safe_sheet_title, write_text
from extensions import db
from models import (Classroom, Course, Department, Generation, Section, Teacher, TimetableEntry, User)
from tests.conftest import _make_app, login, run_generation_now
from timetable_view import (Card, build_grid, completed_runs, filter_cards, load_cards,
                            mark_conflicts)


def clients(app):
    """Separate logged-in clients (the shared fixtures would all be the same client)."""
    admin, student, anonymous = app.test_client(), app.test_client(), app.test_client()
    login(admin, "admin@test.com", "AdminPass1", "admin")
    login(student, "student@test.com", "StudentPass1", "student")
    return admin, student, anonymous


def workbook(response):
    return load_workbook(io.BytesIO(response.data))


def give_student_a_section(app, semester=3, name="A"):
    with app.app_context():
        section = Section.query.filter_by(semester=semester, name=name).order_by(Section.id).first()
        student = User.query.filter_by(email="student@test.com").one()
        student.department_id, student.semester, student.section_id = section.department_id, semester, section.id
        db.session.commit()
        return section.id, section.label


# ------------------------------------------------------------ cards & grid
def test_cards_cover_every_class(generated_app):
    with generated_app.app_context():
        cards = load_cards(1)
        assert len(cards) == 58 and not any(c.conflict for c in cards)
        assert {c.color for c in cards} <= set(range(6))
        assert len({c.department_code for c in cards}) == 2       # CSE and ECE teach; MATH only lends teachers


def test_filters_narrow_the_cards(generated_app):
    with generated_app.app_context():
        cards = load_cards(1)
        section = Section.query.filter_by(semester=3, name="A").order_by(Section.id).first()
        assert {c.section_id for c in filter_cards(cards, section_id=section.id)} == {section.id}
        teacher_id = cards[0].teacher_id
        assert all(c.teacher_id == teacher_id for c in filter_cards(cards, teacher_id=teacher_id))
        assert all(c.semester == 5 for c in filter_cards(cards, semester=5))
        assert filter_cards(cards, q="discrete") and all("discrete" in c.search_text
                                                          for c in filter_cards(cards, q="DISCRETE"))
        assert filter_cards(cards, q="no-such-thing") == []
        assert len(filter_cards(cards)) == 58                        # no filters = everything


def test_grid_places_each_card_in_its_own_cell(generated_app):
    with generated_app.app_context():
        cards = load_cards(1)
        grid = build_grid(cards)
        assert grid["days"] == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
        assert [p["index"] for p in grid["periods"]] == [0, 1, 2, 3, 4, 5]
        placed = 0
        for period in grid["periods"]:
            for day, cell in period["cells"].items():
                for card in cell:
                    assert (card.day, card.period) == (day, period["index"])
                    placed += 1
        assert placed == 58
        assert sum(len(v) for v in grid["agenda"].values()) == 58
        for day_cards in grid["agenda"].values():
            assert [c.period for c in day_cards] == sorted(c.period for c in day_cards)


def test_grid_shows_empty_periods_too(generated_app):
    with generated_app.app_context():
        grid = build_grid([])
        assert len(grid["periods"]) == 6 and not grid["has_classes"]


def make_card(**changes):
    base = dict(entry_id=1, course_id=1, course_code="C1", course_name="One", teacher_id=1, teacher_name="T",
                teacher_email="", room_id=1, room_number="R1", room_type="lecture", section_id=1,
                section_label="S1", department_id=1, department_code="D", semester=1, slot_id=1,
                day="Monday", period=0, start="09:00", end="10:00")
    base.update(changes)
    return Card(**base)


def test_clashes_are_detected_for_teacher_room_and_section():
    teacher = [make_card(entry_id=1), make_card(entry_id=2, room_id=2, section_id=2)]
    room = [make_card(entry_id=1), make_card(entry_id=2, teacher_id=2, section_id=2)]
    section = [make_card(entry_id=1), make_card(entry_id=2, teacher_id=2, room_id=2)]
    clear = [make_card(entry_id=1), make_card(entry_id=2, teacher_id=2, room_id=2, section_id=2, slot_id=2)]
    for cards in (teacher, room, section):
        assert mark_conflicts(cards) == 2 and all(c.conflict for c in cards)
    assert mark_conflicts(clear) == 0 and not any(c.conflict for c in clear)
    assert "CLASH" in make_card(conflict=True).tooltip


# ------------------------------------------------------- admin pages: access
ADMIN_URLS = ["/admin/timetable", "/admin/exports", "/admin/exports/download?kind=university&run=1",
              "/admin/analytics", "/admin/import", "/admin/import/courses/template.csv"]


@pytest.mark.parametrize("url", ADMIN_URLS)
def test_new_admin_pages_are_admin_only(generated_app, url):
    admin, student, anonymous = clients(generated_app)
    assert admin.get(url).status_code == 200
    assert student.get(url).status_code == 403
    assert anonymous.get(url).status_code == 302


# --------------------------------------------------------- admin timetable
def test_timetable_opens_on_one_section(generated_admin):
    body = generated_admin.get("/admin/timetable").get_data(as_text=True)
    match = re.search(r"Showing (\d+) of (\d+) classes", body)
    assert match and int(match.group(2)) == 58 and 0 < int(match.group(1)) < 58
    assert "data-print" in body and "Export this section to Excel" in body


def test_timetable_show_all_and_filters(generated_admin):
    def shown(url):
        return int(re.search(r"Showing (\d+) of", generated_admin.get(url).get_data(as_text=True)).group(1))
    assert shown("/admin/timetable?section=&q=") == 58
    assert shown("/admin/timetable?section=&semester=5") < 58
    assert shown("/admin/timetable?section=&q=lab") < shown("/admin/timetable?section=&q=")
    assert shown("/admin/timetable?section=&q=zzzz") == 0
    assert b"No classes match these filters" in generated_admin.get("/admin/timetable?section=&q=zzzz").data


def test_timetable_export_button_follows_the_filter(generated_admin, generated_app):
    with generated_app.app_context():
        teacher_id = Teacher.query.first().id
    body = generated_admin.get(f"/admin/timetable?teacher={teacher_id}").get_data(as_text=True)
    assert f"kind=teacher&amp;id={teacher_id}" in body
    assert "kind=university" in generated_admin.get("/admin/timetable?section=").get_data(as_text=True)


def test_timetable_needs_a_completed_run(demo_admin):
    assert b"No timetable yet" in demo_admin.get("/admin/timetable").data


def test_unknown_run_is_404(generated_admin):
    assert generated_admin.get("/admin/timetable?run=999").status_code == 404


def test_timetable_warns_after_data_changes(generated_admin, generated_app):
    with generated_app.app_context():
        db.session.get(Classroom, TimetableEntry.query.first().classroom_id).available = False
        db.session.commit()
    generated_admin.post("/admin/generations/1/validate")
    body = generated_admin.get("/admin/timetable?section=").get_data(as_text=True)
    assert "breaks" in body and "rule(s)" in body


def test_run_selector_lists_runs(generated_admin, generated_app):
    run_generation_now(generated_app, seed=8)
    body = generated_admin.get("/admin/timetable?run=1&section=").get_data(as_text=True)
    assert "Run #1" in body and "Run #2" in body
    with generated_app.app_context():
        assert [r.id for r in completed_runs()] == [2, 1]


# --------------------------------------------------------------- export
@pytest.fixture()
def targets(generated_app):
    with generated_app.app_context():
        return {"department": Department.query.filter_by(code="CSE").one().id,
                "teacher": Teacher.query.filter_by(name="Dr. Anita Sharma").one().id,
                "room": TimetableEntry.query.first().classroom_id,
                "section": Section.query.filter_by(semester=3, name="A").order_by(Section.id).first().id}


def rows_in(ws):
    return [r for r in ws.iter_rows(min_row=2, values_only=True) if any(r)]


def test_university_export(generated_admin):
    response = generated_admin.get("/admin/exports/download?kind=university&run=1")
    assert response.status_code == 200 and "spreadsheetml" in response.content_type
    assert "attachment" in response.headers["Content-Disposition"] and "run1" in response.headers["Content-Disposition"]
    wb = workbook(response)
    assert wb.sheetnames[:2] == ["Overview", "Classes"] and len(wb.sheetnames) == 7      # + 5 sections
    assert len(rows_in(wb["Classes"])) == 58
    overview = {r[0]: r[1] for r in wb["Overview"].iter_rows(min_row=3, values_only=True) if r[0]}
    assert overview["Run number"] == "#1" and overview["Hard-constraint violations"] == 0
    assert overview["Classes in this file"] == 58 and overview["Scope"] == "Whole university"


@pytest.mark.parametrize("kind", ["department", "teacher", "room", "section"])
def test_targeted_exports_contain_only_their_classes(generated_admin, generated_app, targets, kind):
    response = generated_admin.get(f"/admin/exports/download?kind={kind}&id={targets[kind]}&run=1")
    assert response.status_code == 200
    wb = workbook(response)
    rows = rows_in(wb["Classes"])
    with generated_app.app_context():
        cards = load_cards(1)
        expected = {"department": lambda c: c.department_id == targets["department"],
                    "teacher": lambda c: c.teacher_id == targets["teacher"],
                    "room": lambda c: c.room_id == targets["room"],
                    "section": lambda c: c.section_id == targets["section"]}[kind]
        assert len(rows) == sum(1 for c in cards if expected(c))
    assert len(rows) > 0 and wb["Overview"]["B3"].value.startswith(kind.capitalize() + ":")


def test_grid_sheet_layout_and_style(generated_admin, targets):
    wb = workbook(generated_admin.get(f"/admin/exports/download?kind=section&id={targets['section']}&run=1"))
    ws = wb[wb.sheetnames[2]]
    assert [c.value for c in ws[3]] == ["Time", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    assert ws.max_row == 3 + 6 and ws.freeze_panes == "B4"
    filled = [c for row in ws.iter_rows(min_row=4, min_col=2) for c in row if c.value]
    assert filled and all(c.border.left.style == "thin" and c.alignment.wrap_text for c in filled)
    assert all(c.fill.fgColor.rgb not in (None, "00000000") for c in filled)
    assert ws.page_setup.orientation == "landscape"
    classes = wb["Classes"]
    assert classes.auto_filter.ref and classes.freeze_panes == "A2"
    assert all(classes.column_dimensions[col].width for col in "ABCDEFGHIJKL")


def test_export_survives_formula_injection(generated_app, targets):
    with generated_app.app_context():
        Course.query.filter_by(code="CS301").one().name = '=HYPERLINK("http://evil.example","click")'
        Teacher.query.filter_by(name="Prof. Rahul Verma").one().name = "@SUM(1+1)"
        db.session.commit()
    admin = clients(generated_app)[0]
    for kind in ("university", "section"):
        wb = workbook(admin.get(f"/admin/exports/download?kind={kind}&id={targets['section']}&run=1"))
        for ws in wb:
            for row in ws.iter_rows():
                for cell in row:
                    assert cell.data_type != "f", f"formula in {ws.title}!{cell.coordinate}"
    assert any("HYPERLINK" in str(c.value) for row in wb["Classes"].iter_rows() for c in row if c.value)


def test_write_text_never_makes_a_formula():
    from openpyxl import Workbook
    cell = Workbook().active["A1"]
    write_text(cell, "=1+1")
    assert cell.data_type == "s" and cell.value == "=1+1"


def test_sheet_titles_are_valid_and_unique():
    used = set()
    a = safe_sheet_title("CSE/Sem*3?[A]:x", used)
    b = safe_sheet_title("CSE/Sem*3?[A]:x", used)
    long = safe_sheet_title("x" * 60, used)
    assert not re.search(r"[\[\]:*?/\\]", a) and a != b and len(long) == 31
    assert safe_sheet_title("", used)
    assert safe_filename("Dr. Rao / Room 5") == "Dr._Rao_Room_5"


def test_unknown_export_requests_are_404(generated_admin):
    for url in ["/admin/exports/download?kind=nonsense&run=1", "/admin/exports/download?kind=teacher&id=9999&run=1",
                "/admin/exports/download?kind=teacher&run=1", "/admin/exports/download?kind=university&run=99",
                "/admin/exports/download?kind=university"]:
        assert generated_admin.get(url).status_code == 404


def test_export_failure_shows_a_message(generated_admin, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(preview, "build_workbook", boom)
    response = generated_admin.get("/admin/exports/download?kind=university&run=1", follow_redirects=True)
    assert b"could not be created" in response.data


def test_export_page_lists_every_kind(generated_admin):
    body = generated_admin.get("/admin/exports").get_data(as_text=True)
    for word in ("Whole university", "Department", "Teacher", "Classroom", "Student section"):
        assert word in body


def test_export_without_timetable(demo_admin):
    assert b"Nothing to export yet" in demo_admin.get("/admin/exports").data


def test_build_workbook_rejects_unknown_kind(generated_app):
    with generated_app.app_context():
        with pytest.raises(ValueError):
            build_workbook("galaxy", db.session.get(Generation, 1), [])
    assert set(KINDS) == {"university", "department", "teacher", "room", "section"}


# ------------------------------------------------------ student timetable
def test_student_sees_own_section_first(generated_app):
    _, label = give_student_a_section(generated_app)
    student = clients(generated_app)[1]
    body = student.get("/student/timetable").get_data(as_text=True)
    assert label in body and "classes a week" in body and "Download Excel" in body and "data-print" in body
    assert "CS301" in body and "EC301" not in body


def test_student_can_pick_another_section_and_search(generated_app):
    give_student_a_section(generated_app)
    student = clients(generated_app)[1]
    with generated_app.app_context():
        other = Section.query.filter_by(semester=5, name="A").first()
        dept, sem, sid, label = other.department_id, other.semester, other.id, other.label
    body = student.get(f"/student/timetable?department_id={dept}&semester={sem}&section_id={sid}").get_data(as_text=True)
    assert label in body and "CS501" in body
    searched = student.get(f"/student/timetable?department_id={dept}&semester={sem}&section_id={sid}&q=networks").get_data(as_text=True)
    assert "CS502" in searched and "CS501" not in searched
    assert "No classes match your search" in student.get(
        f"/student/timetable?department_id={dept}&semester={sem}&section_id={sid}&q=zzzz").get_data(as_text=True)


def test_student_without_section_is_asked_to_choose(generated_app):
    student = clients(generated_app)[1]
    assert b"Choose a section" in student.get("/student/timetable").data


def test_student_sees_nothing_before_a_timetable_is_published(demo_app):
    student = clients(demo_app)[1]
    assert b"No timetable has been published yet" in student.get("/student/timetable").data


def test_student_download_is_a_section_workbook(generated_app):
    sid, label = give_student_a_section(generated_app)
    student = clients(generated_app)[1]
    response = student.get("/student/timetable/download")
    assert response.status_code == 200 and "spreadsheetml" in response.content_type
    wb = workbook(response)
    assert wb.sheetnames[2].startswith("CSE Sem 3") and len(rows_in(wb["Classes"])) > 0
    assert all(r[0] == label for r in rows_in(wb["Classes"]))


def test_student_download_needs_a_section(generated_app):
    student = clients(generated_app)[1]
    response = student.get("/student/timetable/download", follow_redirects=True)
    assert b"Choose a section" in response.data


def test_student_cannot_use_admin_exports_or_hidden_runs(generated_app):
    student = clients(generated_app)[1]
    assert student.get("/admin/exports/download?kind=university&run=1").status_code == 403
    give_student_a_section(generated_app)
    with generated_app.app_context():
        db.session.get(Generation, 1).hard_constraint_violations = 3          # no longer valid
        db.session.commit()
    assert b"No timetable has been published yet" in student.get("/student/timetable").data
    assert student.get("/student/timetable/download", follow_redirects=True).status_code == 200


def test_student_download_failure_is_reported(generated_app, monkeypatch):
    give_student_a_section(generated_app)
    student = clients(generated_app)[1]
    monkeypatch.setattr(preview, "build_workbook", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert b"could not be created" in student.get("/student/timetable/download", follow_redirects=True).data


def test_student_pages_forbidden_for_admins_and_anonymous(generated_app):
    admin, _, anonymous = clients(generated_app)
    for url in ("/student/timetable", "/student/timetable/download"):
        assert admin.get(url).status_code == 403 and anonymous.get(url).status_code == 302


# ------------------------------------------------------------- analytics
def analytics_data(response):
    return json.loads(re.search(r'id="analytics-data">(.*?)</script>', response.get_data(as_text=True), re.S).group(1))


def test_analytics_numbers_match_the_stored_timetable(generated_admin, generated_app):
    response = generated_admin.get("/admin/analytics")
    assert response.status_code == 200 and b"chart.umd.min.js" in response.data
    data = analytics_data(response)
    assert data["total_classes"] == 58 and data["slot_count"] == 30
    assert sum(t["classes"] for t in data["teachers"]) == 58
    assert sum(d["classes"] for d in data["departments"]) == 58
    assert sum(d["classes"] for d in data["days"]) == 58 and len(data["days"]) == 5
    assert sum(r["classes"] for r in data["rooms"]) == 58 and len(data["rooms"]) == 10
    with generated_app.app_context():
        cards = load_cards(1)
        busiest = max(data["rooms"], key=lambda r: r["classes"])
        assert busiest["classes"] == sum(1 for c in cards if c.room_number == busiest["label"])
        assert busiest["percent"] == round(100 * busiest["classes"] / 30, 1)
        assert all(0 <= r["percent"] <= 100 for r in data["rooms"])
        gen = db.session.get(Generation, 1)
    penalty = data["penalties"]
    assert sum(p["after"] for p in penalty) == pytest.approx(gen.soft_constraint_score)
    assert sum(p["before"] for p in penalty) > sum(p["after"] for p in penalty)
    assert data["status_counts"] == {"completed": 1}
    assert data["history"][0]["score"] == pytest.approx(gen.soft_constraint_score)
    timing = data["timings"][0]
    assert timing["total"] == gen.runtime_seconds and timing["cpsat"] >= 0 and timing["other"] >= 0


def test_analytics_history_covers_all_run_kinds():
    app = _make_app(__import__("config").TestConfig)
    from demo_data import load_demo_data
    with app.app_context():
        load_demo_data(infeasible=True)
    run_generation_now(app)                                            # infeasible run
    with app.app_context():
        from demo_data import DEPARTMENTS  # noqa: F401
        db.session.add(Generation(status="failed", message="x", runtime_seconds=1.5))
        db.session.commit()
    admin = clients(app)[0]
    body = admin.get("/admin/analytics")
    data = analytics_data(body)
    assert data["status_counts"] == {"infeasible": 1, "failed": 1}
    assert data["has_timetable"] is False and "rooms" not in data
    assert all(h["score"] is None for h in data["history"])
    assert b"chart-history" in body.data and b"chart-rooms" not in body.data


def test_analytics_empty_state(app):
    admin = clients(app)[0]
    assert b"No data to analyse yet" in admin.get("/admin/analytics").data


def test_analytics_run_selector(generated_admin, generated_app):
    run_generation_now(generated_app, sa_iterations=0, seed=3)
    assert generated_admin.get("/admin/analytics?run=1").status_code == 200
    data = analytics_data(generated_admin.get("/admin/analytics?run=2"))
    assert "penalties" in data and len(data["history"]) == 2
    assert generated_admin.get("/admin/analytics?run=99").status_code == 404
