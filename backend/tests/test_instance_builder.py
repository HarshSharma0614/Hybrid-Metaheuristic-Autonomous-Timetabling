"""
Tests for app.solver.instance_builder.build_instance (the ORM -> solver bridge).

Uses the shared in-memory SQLite ``db_session`` fixture. The synthetic_tiny
CSVs are loaded into ORM rows, and the built instance must equal the one
produced directly from the CSVs (modulo ordering).
"""
from __future__ import annotations

import uuid
from datetime import datetime

from app.db.models import Course, Enrollment, Instructor, Room, Section, Tenant, TimeSlot
from app.solver.cp_sat import solve
from app.solver.instance_builder import build_instance
from app.solver.types import TimetableInstance
from app.solver.validator import hard_constraint_violations

from tests.solver_helpers import TINY, _rows, _split, load_instance_from_csv


def _t(value: str):
    return datetime.strptime(value, "%H:%M:%S").time()


async def _load_tiny_into_db(db, tenant_id: uuid.UUID) -> None:
    db.add(Tenant(id=tenant_id, name="T", slug=f"t-{tenant_id}"))
    for r in _rows(TINY / "courses.csv"):
        db.add(Course(id=uuid.UUID(r["id"]), tenant_id=tenant_id, code=r["code"],
                      title=r["title"], credit_hours=int(r["credit_hours"])))
    for r in _rows(TINY / "rooms.csv"):
        db.add(Room(id=uuid.UUID(r["id"]), tenant_id=tenant_id, code=r["code"],
                    capacity=int(r["capacity"]), equipment=_split(r["equipment"]),
                    building=r["building"]))
    for r in _rows(TINY / "instructors.csv"):
        db.add(Instructor(id=uuid.UUID(r["id"]), tenant_id=tenant_id, name=r["name"],
                          email=r["email"],
                          available_slot_ids=[int(x) for x in _split(r["available_slot_ids"])],
                          preferred_slot_ids=[int(x) for x in _split(r["preferred_slot_ids"])]))
    for r in _rows(TINY / "timeslots.csv"):
        db.add(TimeSlot(id=int(r["id"]), tenant_id=tenant_id, day=r["day"],
                        start_time=_t(r["start_time"]), end_time=_t(r["end_time"])))
    for r in _rows(TINY / "sections.csv"):
        db.add(Section(id=uuid.UUID(r["id"]), tenant_id=tenant_id,
                       course_id=uuid.UUID(r["course_id"]),
                       instructor_id=uuid.UUID(r["instructor_id"]) if r["instructor_id"] else None,
                       enrollment_count=int(r["enrollment_count"]),
                       requires_equipment=_split(r["requires_equipment"])))
    for r in _rows(TINY / "enrollments.csv"):
        db.add(Enrollment(id=uuid.UUID(r["id"]), tenant_id=tenant_id,
                          student_id=r["student_id"], section_id=uuid.UUID(r["section_id"])))
    await db.flush()


def _normalised(inst: TimetableInstance) -> dict:
    """Order-insensitive comparable form."""
    return {
        "sections": sorted((s.section_id, s.course_id, s.instructor_id, s.enrollment_count,
                            tuple(s.requires_equipment)) for s in inst.sections),
        "rooms": sorted((r.room_id, r.capacity, tuple(r.equipment)) for r in inst.rooms),
        "instructors": sorted(
            (i.instructor_id, tuple(i.available_slot_ids), tuple(i.preferred_slot_ids))
            for i in inst.instructors
        ),
        "timeslots": sorted((t.slot_id, t.day, t.start_time, t.end_time) for t in inst.timeslots),
        "enrollments": sorted((e.student_id, e.section_id) for e in inst.enrollments),
    }


async def test_build_instance_matches_csv_instance(db_session):
    tenant_id = uuid.uuid4()
    await _load_tiny_into_db(db_session, tenant_id)

    built = await build_instance(db_session, tenant_id)
    expected = load_instance_from_csv(TINY)

    assert _normalised(built) == _normalised(expected)
    # ids are plain strings / ints, not UUID or ORM objects
    assert all(isinstance(s.section_id, str) for s in built.sections)
    assert all(isinstance(t.slot_id, int) for t in built.timeslots)


async def test_build_instance_is_deterministic(db_session):
    tenant_id = uuid.uuid4()
    await _load_tiny_into_db(db_session, tenant_id)
    assert await build_instance(db_session, tenant_id) == await build_instance(db_session, tenant_id)


async def test_build_instance_is_tenant_scoped(db_session):
    mine, other = uuid.uuid4(), uuid.uuid4()
    await _load_tiny_into_db(db_session, mine)

    # A second tenant with its own rows that must never leak into `mine`.
    db_session.add(Tenant(id=other, name="O", slug=f"o-{other}"))
    foreign_course, foreign_section = uuid.uuid4(), uuid.uuid4()
    db_session.add(Course(id=foreign_course, tenant_id=other, code="X1", title="X"))
    db_session.add(Room(id=uuid.uuid4(), tenant_id=other, code="XR", capacity=99, equipment=[]))
    db_session.add(TimeSlot(id=100, tenant_id=other, day="Friday",
                            start_time=_t("08:00:00"), end_time=_t("09:00:00")))
    db_session.add(Section(id=foreign_section, tenant_id=other, course_id=foreign_course,
                           instructor_id=None, enrollment_count=5, requires_equipment=[]))
    db_session.add(Enrollment(id=uuid.uuid4(), tenant_id=other, student_id="FOREIGN",
                              section_id=foreign_section))
    await db_session.flush()

    built = await build_instance(db_session, mine)
    assert _normalised(built) == _normalised(load_instance_from_csv(TINY))
    assert str(foreign_section) not in {s.section_id for s in built.sections}
    assert 100 not in {t.slot_id for t in built.timeslots}
    assert "FOREIGN" not in {e.student_id for e in built.enrollments}

    theirs = await build_instance(db_session, other)
    assert [s.section_id for s in theirs.sections] == [str(foreign_section)]


async def test_null_columns_map_to_solver_defaults(db_session):
    tenant_id = uuid.uuid4()
    course_id, section_id = uuid.uuid4(), uuid.uuid4()
    db_session.add(Tenant(id=tenant_id, name="T", slug=f"t-{tenant_id}"))
    db_session.add(Course(id=course_id, tenant_id=tenant_id, code="C", title="C"))
    db_session.add(Section(id=section_id, tenant_id=tenant_id, course_id=course_id,
                           instructor_id=None, enrollment_count=None, requires_equipment=None))
    await db_session.flush()

    built = await build_instance(db_session, tenant_id)
    (s,) = built.sections
    assert (s.instructor_id, s.enrollment_count, s.requires_equipment) == ("", 0, [])


async def test_db_built_instance_solves_with_zero_violations(db_session):
    tenant_id = uuid.uuid4()
    await _load_tiny_into_db(db_session, tenant_id)
    built = await build_instance(db_session, tenant_id)

    res = solve(built, time_limit=30, num_workers=2)
    assert res.feasible is True
    assert len(res.assignments) == len(built.sections)
    assert hard_constraint_violations(res.assignments, built) == []
