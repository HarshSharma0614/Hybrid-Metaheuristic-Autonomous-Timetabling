"""
Test helpers for the solver layer.

``load_instance_from_csv`` builds a TimetableInstance directly from the
synthetic CSV files: no database, no ORM, no FastAPI. That keeps solver tests
self-contained and fast, and lets them run independently of stage 1-4 code.
"""
from __future__ import annotations

import csv
from pathlib import Path

from app.solver.types import (
    SolverEnrollment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)

DATA_DIR = Path(__file__).parent.parent.parent / "data"
TINY = DATA_DIR / "synthetic_tiny"
MEDIUM = DATA_DIR / "synthetic_medium"


def _rows(path: Path) -> list[dict]:
    # newline="" + utf-8-sig: the CSVs use CRLF line endings.
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _split(value: str | None) -> list[str]:
    """CSV list cells are ';'-separated (same convention as the importer)."""
    if value is None or value.strip() == "":
        return []
    return [v.strip() for v in value.split(";") if v.strip()]


def load_instance_from_csv(data_dir: Path) -> TimetableInstance:
    # Display-only labels (course codes) so explainer output reads naturally.
    course_codes = {r["id"]: r["code"] for r in _rows(data_dir / "courses.csv")}
    return TimetableInstance(
        sections=[
            SolverSection(
                section_id=r["id"],
                course_id=r["course_id"],
                instructor_id=r["instructor_id"] or "",
                enrollment_count=int(r["enrollment_count"]),
                requires_equipment=_split(r["requires_equipment"]),
                code=course_codes.get(r["course_id"], ""),
            )
            for r in _rows(data_dir / "sections.csv")
        ],
        rooms=[
            SolverRoom(
                room_id=r["id"],
                capacity=int(r["capacity"]),
                equipment=_split(r["equipment"]),
                code=r.get("code", ""),
            )
            for r in _rows(data_dir / "rooms.csv")
        ],
        instructors=[
            SolverInstructor(
                instructor_id=r["id"],
                available_slot_ids=[int(x) for x in _split(r["available_slot_ids"])],
                preferred_slot_ids=[int(x) for x in _split(r["preferred_slot_ids"])],
                name=r.get("name", ""),
            )
            for r in _rows(data_dir / "instructors.csv")
        ],
        timeslots=[
            SolverTimeSlot(
                slot_id=int(r["id"]),
                day=r["day"],
                start_time=r["start_time"],
                end_time=r["end_time"],
            )
            for r in _rows(data_dir / "timeslots.csv")
        ],
        enrollments=[
            SolverEnrollment(student_id=r["student_id"], section_id=r["section_id"])
            for r in _rows(data_dir / "enrollments.csv")
        ],
    )
