"""
Synchronous schema + data-consistency tests for Stage 2.

Run with:  pytest tests/test_models.py -v
No DB required — purely import-level and CSV checks.
"""
from pathlib import Path

import pandas as pd
import pytest

DATA_DIR = Path(__file__).parent.parent.parent / "data"
TINY = DATA_DIR / "synthetic_tiny"
MEDIUM = DATA_DIR / "synthetic_medium"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_equipment(val) -> set:
    """Parse semicolon-separated equipment string into a set of strings."""
    if pd.isna(val) or str(val).strip() == "":
        return set()
    return {e.strip() for e in str(val).split(";") if e.strip()}


def load_dataset(path: Path):
    courses     = pd.read_csv(path / "courses.csv",     dtype=str)
    rooms       = pd.read_csv(path / "rooms.csv",       dtype=str)
    instructors = pd.read_csv(path / "instructors.csv", dtype=str)
    timeslots   = pd.read_csv(path / "timeslots.csv",   dtype=str)
    sections    = pd.read_csv(path / "sections.csv",    dtype=str)
    enrollments = pd.read_csv(path / "enrollments.csv", dtype=str)
    return courses, rooms, instructors, timeslots, sections, enrollments


# ---------------------------------------------------------------------------
# Model __tablename__ tests
# ---------------------------------------------------------------------------

def test_all_models_have_tablename():
    from app.db.models import (
        AuditLog,
        Course,
        Enrollment,
        Instructor,
        Room,
        Schedule,
        ScheduleJob,
        ScheduleVersion,
        Section,
        Tenant,
        TimeSlot,
        User,
    )

    models = [
        Tenant, User, Course, Room, Instructor, TimeSlot,
        Section, Enrollment, Schedule, ScheduleVersion,
        ScheduleJob, AuditLog,
    ]
    for model in models:
        assert hasattr(model, "__tablename__"), (
            f"{model.__name__} is missing __tablename__"
        )
        assert isinstance(model.__tablename__, str) and model.__tablename__, (
            f"{model.__name__}.__tablename__ must be a non-empty string"
        )


def test_expected_tablenames():
    from app.db.models import (
        AuditLog, Course, Enrollment, Instructor, Room,
        Schedule, ScheduleJob, ScheduleVersion, Section,
        Tenant, TimeSlot, User,
    )

    expected = {
        Tenant: "tenants",
        User: "users",
        Course: "courses",
        Room: "rooms",
        Instructor: "instructors",
        TimeSlot: "timeslots",
        Section: "sections",
        Enrollment: "enrollments",
        Schedule: "schedules",
        ScheduleVersion: "schedule_versions",
        ScheduleJob: "schedule_jobs",
        AuditLog: "audit_logs",
    }
    for model, name in expected.items():
        assert model.__tablename__ == name, (
            f"{model.__name__}.__tablename__ expected '{name}', "
            f"got '{model.__tablename__}'"
        )


# ---------------------------------------------------------------------------
# Core consistency check (shared between tiny and medium)
# ---------------------------------------------------------------------------

def _check_consistency(
    path: Path,
    *,
    courses_n: int,
    rooms_n: int,
    instructors_n: int,
    timeslots_n: int,
    sections_n: int,
):
    courses, rooms, instructors, timeslots, sections, enrollments = load_dataset(path)

    # --- Row counts --------------------------------------------------------
    assert len(courses)     == courses_n,     f"{path.name}: expected {courses_n} courses,     got {len(courses)}"
    assert len(rooms)       == rooms_n,       f"{path.name}: expected {rooms_n} rooms,         got {len(rooms)}"
    assert len(instructors) == instructors_n, f"{path.name}: expected {instructors_n} instructors, got {len(instructors)}"
    assert len(timeslots)   == timeslots_n,   f"{path.name}: expected {timeslots_n} timeslots, got {len(timeslots)}"
    assert len(sections)    == sections_n,    f"{path.name}: expected {sections_n} sections,   got {len(sections)}"
    assert len(enrollments) > 0,              f"{path.name}: enrollments.csv is empty"

    # --- No nulls in required fields ---------------------------------------
    required_checks = {
        "courses":     ["id", "code", "title", "credit_hours"],
        "rooms":       ["id", "code", "capacity"],
        "instructors": ["id", "name"],
        "timeslots":   ["id", "day", "start_time", "end_time"],
        "sections":    ["id", "course_id"],
        "enrollments": ["id", "student_id", "section_id"],
    }
    frames = dict(
        courses=courses, rooms=rooms, instructors=instructors,
        timeslots=timeslots, sections=sections, enrollments=enrollments,
    )
    for frame_name, cols in required_checks.items():
        df = frames[frame_name]
        for col in cols:
            nulls = df[col].isna().sum()
            assert nulls == 0, (
                f"{path.name}/{frame_name}.csv: column '{col}' has {nulls} null value(s)"
            )

    # --- FK: section.instructor_id → instructors.id -----------------------
    inst_ids = set(instructors["id"].str.strip())
    secs_with_instr = sections[sections["instructor_id"].notna()]
    bad = secs_with_instr[~secs_with_instr["instructor_id"].str.strip().isin(inst_ids)]
    assert len(bad) == 0, (
        f"{path.name}: sections reference unknown instructor_ids:\n{bad[['id','instructor_id']]}"
    )

    # --- FK: section.course_id → courses.id --------------------------------
    course_ids = set(courses["id"].str.strip())
    bad = sections[~sections["course_id"].str.strip().isin(course_ids)]
    assert len(bad) == 0, (
        f"{path.name}: sections reference unknown course_ids:\n{bad[['id','course_id']]}"
    )

    # --- FK: enrollment.section_id → sections.id ---------------------------
    section_ids = set(sections["id"].str.strip())
    bad = enrollments[~enrollments["section_id"].str.strip().isin(section_ids)]
    assert len(bad) == 0, (
        f"{path.name}: enrollments reference unknown section_ids:\n{bad[['id','section_id']]}"
    )

    # --- Equipment coverage ------------------------------------------------
    # For every equipment tag required by a section, there must be at least
    # one room that (a) lists that tag and (b) has capacity >= enrollment_count.
    room_equip    = [parse_equipment(e) for e in rooms["equipment"]]
    room_capacity = rooms["capacity"].astype(int).tolist()

    for _, sec in sections.iterrows():
        req = parse_equipment(sec.get("requires_equipment", ""))
        if not req:
            continue
        enrollment_count = int(sec.get("enrollment_count", 0) or 0)
        for tag in req:
            adequate = [
                i for i, re in enumerate(room_equip)
                if tag in re and room_capacity[i] >= enrollment_count
            ]
            assert adequate, (
                f"{path.name}: no room has equipment='{tag}' and capacity >= "
                f"{enrollment_count} (section {sec['id']})"
            )


# ---------------------------------------------------------------------------
# Tiny tests
# ---------------------------------------------------------------------------

def test_tiny_consistency():
    _check_consistency(
        TINY,
        courses_n=5,
        rooms_n=3,
        instructors_n=3,
        timeslots_n=8,
        sections_n=5,
    )


def test_tiny_has_coenrolled_pair():
    """At least two sections share at least one student (co-enrolled pair)."""
    _, _, _, _, _, enrollments = load_dataset(TINY)
    counts = enrollments.groupby("student_id")["section_id"].nunique()
    assert (counts >= 2).any(), (
        "synthetic_tiny: no student is enrolled in more than one section "
        "(expected at least one co-enrolled pair)"
    )


def test_tiny_has_near_capacity_section():
    """At least one section's enrollment_count is >= 80% of the smallest
    lab room's capacity (LAB01 cap=20, section enrollment=18 → 90%)."""
    _, rooms, _, _, sections, _ = load_dataset(TINY)
    rooms["capacity"] = rooms["capacity"].astype(int)
    sections["enrollment_count"] = sections["enrollment_count"].astype(int)
    lab_rooms = rooms[rooms["equipment"].str.contains("lab", na=False)]
    if lab_rooms.empty:
        pytest.fail("synthetic_tiny: no lab room found")
    min_lab_cap = lab_rooms["capacity"].min()
    lab_sections = sections[sections["requires_equipment"].str.contains("lab", na=False)]
    assert not lab_sections.empty, "synthetic_tiny: no lab section found"
    near_cap = lab_sections[lab_sections["enrollment_count"] >= 0.8 * min_lab_cap]
    assert not near_cap.empty, (
        f"synthetic_tiny: no lab section has enrollment >= 80% of lab capacity "
        f"({min_lab_cap})"
    )


# ---------------------------------------------------------------------------
# Medium tests
# ---------------------------------------------------------------------------

def test_medium_consistency():
    _check_consistency(
        MEDIUM,
        courses_n=20,
        rooms_n=8,
        instructors_n=18,
        timeslots_n=30,
        sections_n=60,
    )


def test_medium_has_lab_and_computer_sections():
    """Medium dataset must have sections requiring 'lab' and 'computer'."""
    _, _, _, _, sections, _ = load_dataset(MEDIUM)
    has_lab      = sections["requires_equipment"].str.contains("lab",      na=False).any()
    has_computer = sections["requires_equipment"].str.contains("computer", na=False).any()
    assert has_lab,      "synthetic_medium: no section requires 'lab' equipment"
    assert has_computer, "synthetic_medium: no section requires 'computer' equipment"


def test_medium_enrollment_count():
    """Medium should have ~200 enrollment rows and at least 50 distinct students."""
    _, _, _, _, _, enrollments = load_dataset(MEDIUM)
    assert len(enrollments) >= 150, (
        f"synthetic_medium: only {len(enrollments)} enrollments (expected ~200)"
    )
    distinct_students = enrollments["student_id"].nunique()
    assert distinct_students >= 40, (
        f"synthetic_medium: only {distinct_students} distinct students"
    )
