"""
Stage 12 tests -- warm-start re-optimization.

Two layers, mirroring the stage brief:

1. Solver-only (no DB): ``build_disruption_instance`` + ``cp_sat.solve``
   exercised directly against synthetic_tiny / synthetic_medium, exactly
   like test_solver_engine.py. Covers isolation, correctness of the
   combined result, the deliberately-impossible-disruption case, and the
   5x speedup requirement.
2. DB + background function: ``resolve_timetable_bg()`` called directly
   (sync, like stage 7's test_job_pipeline.py) against a throwaway
   file-backed SQLite DB, with a hand-built ScheduleJob/ScheduleVersion
   pair -- no HTTP layer needed since we're not exercising RBAC or routing
   here, just the function's DB read/write contract.
"""
from __future__ import annotations

import dataclasses
import os
import tempfile
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.db.base import Base
from app.db.models import AuditLog, Schedule, ScheduleJob, ScheduleVersion, Tenant
from app.solver import cp_sat
from app.solver.reoptimize import build_disruption_instance
from app.solver.types import (
    Assignment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from app.solver.validator import hard_constraint_valid
from app.tasks import solver_tasks

from tests.solver_helpers import MEDIUM, TINY, load_instance_from_csv

TIME_LIMIT = 30
WORKERS = 4


@pytest.fixture(scope="module")
def tiny() -> TimetableInstance:
    return load_instance_from_csv(TINY)


@pytest.fixture(scope="module")
def medium() -> TimetableInstance:
    return load_instance_from_csv(MEDIUM)


@pytest.fixture(scope="module")
def tiny_base_result(tiny: TimetableInstance) -> cp_sat.CPSATResult:
    result = cp_sat.solve(tiny, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert result.feasible, result.message
    return result


# ---------------------------------------------------------------------------
# 1. build_disruption_instance isolates exactly the disrupted sections
# ---------------------------------------------------------------------------

def test_build_disruption_instance_isolates_one_section(tiny, tiny_base_result):
    base_assignments = tiny_base_result.assignments
    target_sid = tiny.sections[0].section_id

    reduced, fixed_assignments = build_disruption_instance(base_assignments, [target_sid], tiny)

    assert [s.section_id for s in reduced.sections] == [target_sid]
    assert all(a.section_id != target_sid for a in fixed_assignments)
    # Every other base assignment survives untouched as "fixed".
    assert len(fixed_assignments) == len(base_assignments) - 1
    other_ids = {a.section_id for a in base_assignments if a.section_id != target_sid}
    assert {a.section_id for a in fixed_assignments} == other_ids


def test_build_disruption_instance_carries_rooms_and_timeslots_unchanged(tiny, tiny_base_result):
    reduced, _ = build_disruption_instance(
        tiny_base_result.assignments, [tiny.sections[0].section_id], tiny
    )
    assert {r.room_id for r in reduced.rooms} == {r.room_id for r in tiny.rooms}
    assert {t.slot_id for t in reduced.timeslots} == {t.slot_id for t in tiny.timeslots}


# ---------------------------------------------------------------------------
# 2. Re-solving the disrupted section only: fixed sections stay byte-for-byte
#    identical, the disrupted one gets rescheduled, and the combined result
#    is hard-constraint valid against the FULL original instance.
# ---------------------------------------------------------------------------

def test_disrupted_section_rescheduled_fixed_untouched_and_valid(tiny, tiny_base_result):
    base_assignments = tiny_base_result.assignments
    target_sid = tiny.sections[-1].section_id  # last section, arbitrary pick

    reduced, fixed_assignments = build_disruption_instance(base_assignments, [target_sid], tiny)

    result = cp_sat.solve(reduced, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert result.feasible, result.message
    assert {a.section_id for a in result.assignments} == {target_sid}

    combined = fixed_assignments + result.assignments
    assert len(combined) == len(base_assignments)

    # Fixed sections: byte-for-byte identical to the base assignment.
    base_by_sid = {a.section_id: a for a in base_assignments}
    for a in fixed_assignments:
        assert a == base_by_sid[a.section_id]

    assert hard_constraint_valid(combined, tiny)


# ---------------------------------------------------------------------------
# 3. A deliberately impossible disruption fails cleanly and names the
#    section -- never hangs, never raises.
# ---------------------------------------------------------------------------

def test_impossible_disruption_reported_infeasible():
    # Hand-built micro instance: one instructor with exactly one available
    # slot, shared by two sections. secA (fixed) already occupies the only
    # room at the only slot the instructor is ever free, so secB
    # (disrupted) has zero legal (timeslot, room) once secA is fixed.
    instance = TimetableInstance(
        sections=[
            SolverSection(
                section_id="secA", course_id="c1", instructor_id="instX", enrollment_count=5
            ),
            SolverSection(
                section_id="secB", course_id="c1", instructor_id="instX", enrollment_count=5
            ),
        ],
        rooms=[SolverRoom(room_id="r1", capacity=10)],
        instructors=[SolverInstructor(instructor_id="instX", available_slot_ids=[100])],
        timeslots=[SolverTimeSlot(slot_id=100, day="Mon", start_time="09:00:00", end_time="10:00:00")],
        enrollments=[],
    )
    base_assignments = [Assignment(section_id="secA", timeslot_id=100, room_id="r1")]

    reduced, fixed_assignments = build_disruption_instance(base_assignments, ["secB"], instance)
    assert fixed_assignments == base_assignments

    result = cp_sat.solve(reduced, time_limit=5, num_workers=0)

    assert not result.feasible
    assert "secB" in result.message


# ---------------------------------------------------------------------------
# 4. Speedup: re-solving 1 of 60 sections should be dramatically faster
#    than a full re-solve on synthetic_medium.
# ---------------------------------------------------------------------------

def test_disruption_resolve_is_at_least_5x_faster_on_medium(medium):
    full_result = cp_sat.solve(medium, time_limit=TIME_LIMIT, num_workers=WORKERS)
    assert full_result.feasible, full_result.message
    full_solve_time = full_result.solve_time_seconds

    target_sid = medium.sections[0].section_id
    reduced, fixed_assignments = build_disruption_instance(
        full_result.assignments, [target_sid], medium
    )

    start = time.perf_counter()
    resolve_result = cp_sat.solve(reduced, time_limit=TIME_LIMIT, num_workers=WORKERS)
    resolve_time = time.perf_counter() - start

    assert resolve_result.feasible, resolve_result.message
    combined = fixed_assignments + resolve_result.assignments
    assert hard_constraint_valid(combined, medium)

    assert resolve_time < full_solve_time / 5, (
        f"disruption re-solve ({resolve_time:.4f}s) was not >=5x faster than "
        f"a full re-solve ({full_solve_time:.4f}s) on synthetic_medium"
    )


# ---------------------------------------------------------------------------
# 5. resolve_timetable_bg(), called directly against a throwaway sync
#    SQLite DB (stage 7 style) -- no HTTP layer needed since we're testing
#    the function's DB contract, not routing/RBAC.
# ---------------------------------------------------------------------------

@pytest.fixture
def sync_db(monkeypatch):
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.remove(db_path)

    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    monkeypatch.setattr(solver_tasks, "SyncSessionLocal", SessionLocal)

    try:
        yield SessionLocal
    finally:
        engine.dispose()
        if os.path.exists(db_path):
            os.remove(db_path)


def _seed_job(
    db,
    *,
    instance: TimetableInstance,
    base_assignments: list[Assignment],
    disrupted_section_ids: list[str],
) -> tuple[uuid.UUID, uuid.UUID]:
    """Insert a Tenant/Schedule/ScheduleVersion/ScheduleJob and return
    (job_id, schedule_id) -- the minimum rows resolve_timetable_bg() needs."""
    tenant = Tenant(id=uuid.uuid4(), name="Demo", slug=f"demo-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    db.flush()

    schedule = Schedule(id=uuid.uuid4(), tenant_id=tenant.id, name="Base schedule", status="draft")
    db.add(schedule)
    db.flush()

    base_version = ScheduleVersion(
        id=uuid.uuid4(),
        schedule_id=schedule.id,
        tenant_id=tenant.id,
        version_number=1,
        assignments=[dataclasses.asdict(a) for a in base_assignments],
        soft_penalty=0.0,
        hard_violations=0,
    )
    db.add(base_version)
    db.flush()

    job = ScheduleJob(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        status="queued",
        input_snapshot=dataclasses.asdict(instance),
        weight_config={
            "disrupted_section_ids": disrupted_section_ids,
            "reason": "test disruption",
            "penalty_weights": {},
        },
        base_schedule_id=base_version.id,
    )
    db.add(job)
    db.commit()

    return job.id, schedule.id


def test_resolve_timetable_direct_call_reoptimizes_only_disrupted(sync_db, tiny, tiny_base_result):
    target_sid = tiny.sections[-1].section_id
    base_assignments = tiny_base_result.assignments

    with sync_db() as db:
        job_id, schedule_id = _seed_job(
            db,
            instance=tiny,
            base_assignments=base_assignments,
            disrupted_section_ids=[target_sid],
        )

    solver_tasks.resolve_timetable_bg(str(job_id))

    with sync_db() as db:
        job = db.get(ScheduleJob, job_id)
        assert job.status == "done", job.error_message
        assert job.result_schedule_id is not None

        version = db.get(ScheduleVersion, job.result_schedule_id)
        assert version.schedule_id == schedule_id
        assert version.version_number == 2
        assert version.hard_violations == 0

        new_assignments = [Assignment(**a) for a in version.assignments]
        base_by_sid = {a.section_id: a for a in base_assignments}

        # Every section except the disrupted one is byte-for-byte identical.
        for a in new_assignments:
            if a.section_id != target_sid:
                assert a == base_by_sid[a.section_id]

        assert any(a.section_id == target_sid for a in new_assignments)
        assert hard_constraint_valid(new_assignments, tiny)

        audit_rows = (
            db.query(AuditLog).filter(AuditLog.action == "job.resolve_completed").all()
        )
        assert len(audit_rows) == 1
        assert audit_rows[0].new_value["result_schedule_id"] == str(version.id)


def test_resolve_timetable_impossible_disruption_fails_job(sync_db):
    instance = TimetableInstance(
        sections=[
            SolverSection(
                section_id="secA", course_id="c1", instructor_id="instX", enrollment_count=5
            ),
            SolverSection(
                section_id="secB", course_id="c1", instructor_id="instX", enrollment_count=5
            ),
        ],
        rooms=[SolverRoom(room_id="r1", capacity=10)],
        instructors=[SolverInstructor(instructor_id="instX", available_slot_ids=[100])],
        timeslots=[SolverTimeSlot(slot_id=100, day="Mon", start_time="09:00:00", end_time="10:00:00")],
        enrollments=[],
    )
    base_assignments = [Assignment(section_id="secA", timeslot_id=100, room_id="r1")]

    with sync_db() as db:
        job_id, _ = _seed_job(
            db,
            instance=instance,
            base_assignments=base_assignments,
            disrupted_section_ids=["secB"],
        )

    solver_tasks.resolve_timetable_bg(str(job_id))

    with sync_db() as db:
        job = db.get(ScheduleJob, job_id)
        assert job.status == "failed"
        assert job.error_message is not None
        assert "secB" in job.error_message
        assert job.result_schedule_id is None
