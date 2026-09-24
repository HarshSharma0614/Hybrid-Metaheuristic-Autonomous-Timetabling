"""
Preflight data-quality validation for a timetabling instance.

This module never touches the database or the ORM. InstanceData holds
plain dicts (or any object with matching attributes) so it can be built
from freshly-parsed CSV/Excel rows, from ORM rows converted to dicts by
the API layer, or from hand-built fixtures in tests.

The whole point of this layer: CP-SAT reports "INFEASIBLE" with zero
explanation when the input data is broken (an instructor with no
available slots, a section that no room could ever host). Every check
here exists to catch one of those silent-infeasibility causes *before*
the solver runs, and to name the exact offending row so a human can
fix it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def _get(row: Any, key: str, default: Any = None) -> Any:
    """Read `key` from a dict-like or attribute-like row."""
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _as_list(value: Any) -> list:
    """Normalize None / missing list-typed fields to an empty list."""
    if value is None:
        return []
    return list(value)


@dataclass
class InstanceData:
    """
    A full scheduling instance, as plain dicts/dataclasses matching the
    model fields — NOT ORM objects. Any iterable of row-like objects
    (dict or attribute access) is accepted for each list.
    """

    courses: list = field(default_factory=list)
    sections: list = field(default_factory=list)
    rooms: list = field(default_factory=list)
    instructors: list = field(default_factory=list)
    timeslots: list = field(default_factory=list)
    enrollments: list = field(default_factory=list)


@dataclass
class ValidationResult:
    is_valid: bool
    errors: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        self.errors.append(message)
        self.is_valid = False


def validate_instance(data: InstanceData) -> ValidationResult:
    """
    Run every preflight check against `data` and return one aggregated
    ValidationResult. Every error names the specific offending row
    (by its id) and field so it's actionable without re-reading the
    source file.
    """
    result = ValidationResult(is_valid=True, errors=[])

    course_ids = {str(_get(c, "id")) for c in data.courses if _get(c, "id") is not None}
    instructor_ids = {
        str(_get(i, "id")) for i in data.instructors if _get(i, "id") is not None
    }
    room_list = list(data.rooms)

    # -----------------------------------------------------------------
    # Courses — required fields
    # -----------------------------------------------------------------
    for c in data.courses:
        cid = _get(c, "id", "<unknown>")
        if not _get(c, "code"):
            result.add_error(f"Course {cid}: missing required field 'code'")
        if not _get(c, "title"):
            result.add_error(f"Course {cid}: missing required field 'title'")

    # -----------------------------------------------------------------
    # Rooms — required fields (capacity)
    # -----------------------------------------------------------------
    for r in room_list:
        rid = _get(r, "id", "<unknown>")
        capacity = _get(r, "capacity")
        if not capacity:
            result.add_error(f"Room {rid}: missing or zero required field 'capacity'")

    # -----------------------------------------------------------------
    # Instructors — required fields + zero available slots
    # -----------------------------------------------------------------
    for i in data.instructors:
        iid = _get(i, "id", "<unknown>")
        if not _get(i, "name"):
            result.add_error(f"Instructor {iid}: missing required field 'name'")
        available = _as_list(_get(i, "available_slot_ids"))
        if len(available) == 0:
            result.add_error(f"Instructor {iid}: has zero available_slot_ids")

    # -----------------------------------------------------------------
    # Timeslots — required fields
    # -----------------------------------------------------------------
    for t in data.timeslots:
        tid = _get(t, "id", "<unknown>")
        if not _get(t, "day"):
            result.add_error(f"TimeSlot {tid}: missing required field 'day'")
        if _get(t, "start_time") in (None, ""):
            result.add_error(f"TimeSlot {tid}: missing required field 'start_time'")
        if _get(t, "end_time") in (None, ""):
            result.add_error(f"TimeSlot {tid}: missing required field 'end_time'")

    # -----------------------------------------------------------------
    # Sections — duplicate IDs, required fields, instructor existence,
    # equipment satisfiability (the check that actually explains most
    # CP-SAT INFEASIBLE results)
    # -----------------------------------------------------------------
    seen_section_ids: set[str] = set()
    all_section_ids: set[str] = {
        str(_get(s, "id")) for s in data.sections if _get(s, "id") is not None
    }

    for s in data.sections:
        sid = _get(s, "id", "<unknown>")
        sid_str = str(sid)

        if sid_str in seen_section_ids and sid != "<unknown>":
            result.add_error(f"Section {sid}: duplicate section ID")
        else:
            seen_section_ids.add(sid_str)

        enrollment_count = _get(s, "enrollment_count")
        if not enrollment_count:
            result.add_error(
                f"Section {sid}: missing or zero required field 'enrollment_count'"
            )

        course_id = _get(s, "course_id")
        if course_id is None or str(course_id) not in course_ids:
            result.add_error(
                f"Section {sid}: course_id '{course_id}' does not exist in courses"
            )

        instructor_id = _get(s, "instructor_id")
        if instructor_id is not None and str(instructor_id) not in instructor_ids:
            result.add_error(
                f"Section {sid}: instructor_id '{instructor_id}' does not exist in instructors"
            )

        requires_equipment = set(_as_list(_get(s, "requires_equipment")))
        if requires_equipment:
            needed_capacity = enrollment_count or 0
            can_be_hosted = any(
                requires_equipment.issubset(set(_as_list(_get(r, "equipment"))))
                and (_get(r, "capacity") or 0) >= needed_capacity
                for r in room_list
            )
            if not can_be_hosted:
                result.add_error(
                    f"Section {sid}: no room can satisfy required equipment "
                    f"{sorted(requires_equipment)} with capacity >= {needed_capacity} "
                    "(this section will make CP-SAT report INFEASIBLE)"
                )

    # -----------------------------------------------------------------
    # Enrollments — must reference an existing section
    # -----------------------------------------------------------------
    for e in data.enrollments:
        eid = _get(e, "id", "<unknown>")
        section_id = _get(e, "section_id")
        if section_id is None or str(section_id) not in all_section_ids:
            result.add_error(
                f"Enrollment {eid}: references non-existent section_id '{section_id}'"
            )

    return result
