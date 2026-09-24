"""
Stage 9 tests -- explainability (solver/explainer.py) and the human-override
endpoint (PATCH /schedules/{id}/override, GET /schedules/{id}/explain/{sid}).

Part 1 is pure-solver (no DB): it runs on the synthetic_tiny CSV instance.
  tiny facts used below:
    rooms        R101 (30, no equipment), R102 (25, none), LAB01 (20, "lab")
    PHY101       needs "lab", 18 students, taught by Prof. Carol Lee
                 (available only in slots 1,2,5,6)
    CSC101/CSC301  both taught by Prof. Alice Smith
    CSC101, CSC201, CSC301 and PHY101 share students with PHY101 / each other
Part 2 goes through the real HTTP API, reusing the import->solve fixtures from
test_schedule_api.py.
"""
import dataclasses
import itertools
import re

import pytest

from app.solver import cp_sat
from app.solver.explainer import explain_assignment, explain_rejection
from app.solver.types import (
    Assignment,
    SolverInstructor,
    SolverRoom,
    SolverSection,
    SolverTimeSlot,
    TimetableInstance,
)
from app.solver.validator import hard_constraint_valid, hard_constraint_violations

from tests.solver_helpers import TINY, load_instance_from_csv

# Re-used (not redefined) so the API tests run on exactly the stage-8 pipeline.
from tests.test_schedule_api import (  # noqa: F401  (fixtures are used by name)
    _auth_headers,
    _token,
    schedule_api_client,
    solved_schedule,
)

# --- ids taken from data/synthetic_tiny (the importer preserves them) -------
CSC101 = "1a2a73ed-562b-0f79-c374-59eef50bea63"   # Prof. Alice Smith
CSC201 = "5be6128e-18c2-6797-6142-ea7d17be3111"   # Prof. Bob Jones
CSC301 = "43b7a3a6-9a8d-ca03-580d-7b71d8f56413"   # Prof. Alice Smith
PHY101 = "759cde66-bacf-b3d0-0b1f-9163ce9ff57f"   # Prof. Carol Lee, needs "lab"
MAT101 = "ec1b8ca1-f91e-1d4c-1ff4-9b7889463e85"   # Prof. Bob Jones
ALICE = "c241330b-01a9-e71f-de8a-774bcf36d58b"
R101 = "b74d0fb1-32e7-0629-8fad-c1a606cb0fb3"
R102 = "6b65a6a4-8b81-48f6-b38a-088ca65ed389"
LAB01 = "47378190-96da-1dac-72ff-5d2a386ecbe0"

_RAW_TAG = re.compile(r"^[A-Z_]{5,}: ")  # a validator line that was not rewritten


@pytest.fixture(scope="module")
def tiny():
    return load_instance_from_csv(TINY)


@pytest.fixture(scope="module")
def tiny_solved(tiny):
    res = cp_sat.solve(tiny, time_limit=30, num_workers=1)
    assert res.feasible, res.message
    assert hard_constraint_valid(res.assignments, tiny)
    return res.assignments


def _of(assignments, section_id) -> Assignment:
    return next(a for a in assignments if a.section_id == section_id)


def _strip_labels(inst: TimetableInstance) -> TimetableInstance:
    """Same instance with every display name removed (ids only)."""
    return TimetableInstance(
        sections=[dataclasses.replace(s, code="") for s in inst.sections],
        rooms=[dataclasses.replace(r, code="") for r in inst.rooms],
        instructors=[dataclasses.replace(i, name="") for i in inst.instructors],
        timeslots=inst.timeslots,
        enrollments=inst.enrollments,
    )


def _replaced(assignments, new: Assignment) -> list[Assignment]:
    return [new if a.section_id == new.section_id else a for a in assignments]


# ===========================================================================
# explain_assignment
# ===========================================================================

def test_explain_lab_section_names_equipment_as_binding_reason(tiny, tiny_solved):
    # Preconditions from the task: exactly one lab room, exactly one lab section.
    assert [r.room_id for r in tiny.rooms if "lab" in r.equipment] == [LAB01]
    assert [s.section_id for s in tiny.sections if "lab" in s.requires_equipment] == [PHY101]

    a = _of(tiny_solved, PHY101)
    assert a.room_id == LAB01  # the only legal room

    text = explain_assignment(a, tiny)

    assert PHY101 in text                      # real section id
    assert "PHY101" in text                    # real course code
    assert "LAB01" in text                     # the room it actually got
    assert "lab" in text.lower() and "equipment" in text.lower()
    assert "only room" in text                 # equipment is the *binding* reason
    assert "R101" in text and "R102" in text   # ...and the rooms it excluded
    assert "lack" in text
    assert "Prof. Carol Lee" in text           # instructor named, not just an id
    assert "Monday" in text or "Tuesday" in text
    # It is not a canned message:
    assert "best available" not in text.lower()


def test_explain_with_full_schedule_adds_occupancy_facts(tiny, tiny_solved):
    a = _of(tiny_solved, PHY101)
    text = explain_assignment(a, tiny, schedule=tiny_solved)
    assert "no other section uses LAB01" in text
    assert "teaches no other section then" in text
    # Carol is available in 4 of the 8 slots -> the other 4 are named as excluded.
    assert "4 timeslots" in text and "Prof. Carol Lee is unavailable" in text


def test_explanation_is_data_driven_not_a_template(tiny, tiny_solved):
    lab_text = explain_assignment(_of(tiny_solved, PHY101), tiny, schedule=tiny_solved)
    plain_text = explain_assignment(_of(tiny_solved, CSC101), tiny, schedule=tiny_solved)

    # A section with no equipment need makes no equipment claim...
    assert "provides the required equipment" not in plain_text
    # ...and each text talks about its own entities, not the other's.
    assert "Prof. Alice Smith" in plain_text and "Prof. Carol Lee" not in plain_text
    assert "Prof. Carol Lee" in lab_text and "Prof. Alice Smith" not in lab_text
    assert CSC101 in plain_text and CSC101 not in lab_text


def test_explanation_falls_back_to_ids_when_no_names(tiny, tiny_solved):
    bare = _strip_labels(tiny)
    text = explain_assignment(_of(tiny_solved, PHY101), bare, schedule=tiny_solved)
    assert PHY101 in text and LAB01 in text
    assert "371ecd7b-27cd-8130-4722-9389571aa876" in text  # Carol's id


def test_explain_reports_timeslots_with_no_fitting_room():
    """The task's example sentence: other slots valid for the instructor, but
    every room that fits was already in use."""
    inst = TimetableInstance(
        sections=[
            SolverSection("S-A", "c1", "I-1", 40, ["projector"], code="CS-101-A"),
            SolverSection("S-B", "c2", "I-2", 10, [], code="MATH-301-A"),
            SolverSection("S-C", "c3", "I-3", 10, [], code="PHYS-201-A"),
        ],
        rooms=[
            SolverRoom("r204", 45, ["projector"], code="Room 204"),
            SolverRoom("r101", 20, [], code="Room 101"),
        ],
        instructors=[
            SolverInstructor("I-1", [1, 2, 3], [1], name="Dr. Sharma"),
            SolverInstructor("I-2", [1, 2, 3], [], name="Dr. Osei"),
            SolverInstructor("I-3", [1, 2, 3], [], name="Dr. Vega"),
        ],
        timeslots=[
            SolverTimeSlot(1, "Monday", "09:00:00", "10:30:00"),
            SolverTimeSlot(2, "Monday", "11:00:00", "12:30:00"),
            SolverTimeSlot(3, "Monday", "13:00:00", "14:30:00"),
        ],
        enrollments=[],
    )
    schedule = [
        Assignment("S-A", 1, "r204"),
        Assignment("S-B", 2, "r204"),   # occupies the only projector room at slot 2
        Assignment("S-C", 3, "r204"),   # ...and at slot 3
    ]
    assert hard_constraint_valid(schedule, inst)

    text = explain_assignment(schedule[0], inst, schedule=schedule)

    assert text.startswith("CS-101-A (section S-A) was assigned Room 204 at Monday 09:00-10:30 because:")
    assert "only room in the instance that fits" in text
    assert "Room 101 (20 seats) was excluded for capacity" in text
    assert "Dr. Sharma" in text
    assert "2 other timeslots" in text
    assert "had no fitting room available" in text
    assert "Monday 11:00-12:30" in text and "Monday 13:00-14:30" in text


def test_explain_flags_a_placement_that_is_not_a_valid_candidate(tiny, tiny_solved):
    # Force PHY101 into a non-lab room, as a human override might.
    bad = Assignment(PHY101, _of(tiny_solved, PHY101).timeslot_id, R101)
    text = explain_assignment(bad, tiny, schedule=_replaced(tiny_solved, bad))
    assert "NOT among the valid candidates" in text
    assert "R101" in text and "lab" in text
    assert "was assigned" not in text  # never claims a rationale it doesn't have


def test_explain_unknown_section_is_reported_not_raised(tiny):
    text = explain_assignment(Assignment("nope", 1, R101), tiny)
    assert "nope" in text and "not part of this timetable" in text


# ===========================================================================
# explain_rejection
# ===========================================================================

def test_rejection_double_booked_instructor_names_instructor_and_section(tiny, tiny_solved):
    csc101 = _of(tiny_solved, CSC101)
    csc301 = _of(tiny_solved, CSC301)
    # Same timeslot as CSC101, but a different room so the ONLY problem is Alice.
    other_room = next(r.room_id for r in tiny.rooms if r.room_id != csc101.room_id)
    proposed = Assignment(CSC301, csc101.timeslot_id, other_room)

    out = explain_rejection(proposed, tiny_solved, tiny)

    assert len(out) == 1, out
    msg = out[0]
    assert "double-book" in msg
    assert "Prof. Alice Smith" in msg
    assert "CSC101" in msg and CSC101 in msg     # the conflicting section
    assert "Monday" in msg or "Tuesday" in msg    # and when


def test_rejection_reports_ids_when_instance_has_no_names(tiny, tiny_solved):
    bare = _strip_labels(tiny)
    csc101 = _of(tiny_solved, CSC101)
    other_room = next(r.room_id for r in bare.rooms if r.room_id != csc101.room_id)
    out = explain_rejection(Assignment(CSC301, csc101.timeslot_id, other_room), tiny_solved, bare)
    assert len(out) == 1
    assert ALICE in out[0] and CSC101 in out[0]


def test_rejection_room_already_taken(tiny, tiny_solved):
    csc101 = _of(tiny_solved, CSC101)
    csc201 = _of(tiny_solved, CSC201)
    # Bob's CSC201 into CSC101's exact (slot, room). Bob is free then and they
    # share a student, so expect a room clash AND a student clash -- nothing else.
    out = explain_rejection(Assignment(CSC201, csc101.timeslot_id, csc101.room_id), tiny_solved, tiny)
    room_code = next(r.code for r in tiny.rooms if r.room_id == csc101.room_id)
    assert any(m.startswith(f"{room_code} is already assigned to CSC101") for m in out), out
    assert len(out) == 2, out  # the room clash + the shared-student clash, nothing else
    assert all(not _RAW_TAG.match(m) for m in out)


def test_rejection_each_violation_category_is_rewritten(tiny, tiny_solved):
    csc101 = _of(tiny_solved, CSC101)
    phy = _of(tiny_solved, PHY101)
    csc201 = _of(tiny_solved, CSC201)

    cases = {
        # PHY101 (needs lab) into a room without it -> EQUIPMENT
        "EQUIPMENT": (Assignment(PHY101, phy.timeslot_id, R101), ["needs lab equipment", "R101"]),
        # Carol is only free in slots 1,2,5,6 -> INSTRUCTOR_UNAVAILABLE at slot 3
        "UNAVAILABLE": (Assignment(PHY101, 3, LAB01), ["Prof. Carol Lee is not available at Monday 13:00-14:30"]),
        # CSC101 into PHY101's slot: they share students -> STUDENT_CONFLICT
        "STUDENT": (
            Assignment(CSC101, phy.timeslot_id, R101),
            ["CSC101", "PHY101", "share student", "could not attend both"],
        ),
        "UNKNOWN_ROOM": (Assignment(CSC201, csc201.timeslot_id, "no-such-room"), ["Room no-such-room does not exist"]),
        "UNKNOWN_SLOT": (Assignment(CSC201, 999, csc201.room_id), ["Timeslot 999 does not exist"]),
    }
    for name, (proposed, needles) in cases.items():
        out = explain_rejection(proposed, tiny_solved, tiny)
        joined = " | ".join(out)
        assert out, f"{name}: expected a warning"
        assert all(not _RAW_TAG.match(m) for m in out), f"{name}: raw validator text leaked: {out}"
        for needle in needles:
            assert needle in joined, f"{name}: {needle!r} not in {joined!r}"


def test_rejection_capacity():
    inst = TimetableInstance(
        sections=[SolverSection("S1", "c", "", 30, [], code="BIO-100")],
        rooms=[SolverRoom("big", 50, [], code="Hall"), SolverRoom("small", 5, [], code="Closet")],
        instructors=[],
        timeslots=[SolverTimeSlot(1, "Friday", "09:00:00", "10:00:00")],
        enrollments=[],
    )
    out = explain_rejection(Assignment("S1", 1, "small"), [Assignment("S1", 1, "big")], inst)
    assert out == ["Closet seats only 5, but BIO-100 (section S1) has 30 enrolled students."]


def test_rejection_empty_for_noop_and_for_every_clean_override(tiny, tiny_solved):
    # A no-op override causes nothing.
    for a in tiny_solved:
        assert explain_rejection(a, tiny_solved, tiny) == []

    # Exhaustive agreement with the independent validator: an override yields
    # an empty list exactly when the resulting schedule is hard-constraint
    # valid, and every non-empty result is fully rewritten into prose.
    clean = dirty = 0
    for sec, slot, room in itertools.product(
        [s.section_id for s in tiny.sections],
        [t.slot_id for t in tiny.timeslots],
        [r.room_id for r in tiny.rooms],
    ):
        proposed = Assignment(sec, slot, room)
        out = explain_rejection(proposed, tiny_solved, tiny)
        valid = hard_constraint_valid(_replaced(tiny_solved, proposed), tiny)
        assert (out == []) == valid, (proposed, out)
        assert all(not _RAW_TAG.match(m) for m in out), out
        clean += valid
        dirty += not valid
    # The sweep must exercise both outcomes or it proves nothing.
    assert clean > 0 and dirty > 0


def test_rejection_does_not_blame_override_for_preexisting_violations(tiny, tiny_solved):
    # Corrupt the schedule first: Bob's two sections at the same time.
    csc201 = _of(tiny_solved, CSC201)
    mat101 = _of(tiny_solved, MAT101)
    spare_room = next(r.room_id for r in tiny.rooms if r.room_id not in (csc201.room_id, mat101.room_id))
    broken = _replaced(tiny_solved, Assignment(MAT101, csc201.timeslot_id, spare_room))
    baseline = hard_constraint_violations(broken, tiny)
    assert baseline, "test setup: the starting schedule must already be invalid"

    # Now a harmless move of an unrelated section (CSC101) that adds nothing new.
    for slot, room in itertools.product([t.slot_id for t in tiny.timeslots], [r.room_id for r in tiny.rooms]):
        proposed = Assignment(CSC101, slot, room)
        after = hard_constraint_violations(_replaced(broken, proposed), tiny)
        if sorted(after) == sorted(baseline):
            assert explain_rejection(proposed, broken, tiny) == []
            return
    pytest.fail("test setup: found no neutral move for CSC101")


# ===========================================================================
# API
# ===========================================================================

async def _latest_assignments(ac, token, schedule_id) -> list[dict]:
    resp = await ac.get(f"/api/v1/schedules/{schedule_id}", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    return resp.json()["latest_version"]["assignments"]


async def _versions(ac, token, schedule_id) -> list[dict]:
    resp = await ac.get(f"/api/v1/schedules/{schedule_id}/versions", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    return resp.json()  # newest first


async def _override_audit(ac, token) -> list[dict]:
    resp = await ac.get(
        "/api/v1/audit", params={"entity_type": "schedule_version"}, headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    return [e for e in resp.json() if e["action"] == "assignment.override"]


async def test_api_explain_returns_specific_explanation(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule

    resp = await ac.get(
        f"/api/v1/schedules/{schedule_id}/explain/{PHY101}", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["section_id"] == PHY101
    assert PHY101 in body["explanation"]
    # Built from the DB, so names come through from the real rows:
    assert "PHY101" in body["explanation"] and "LAB01" in body["explanation"]
    assert "Prof. Carol Lee" in body["explanation"]
    assert "lab" in body["explanation"].lower() and "equipment" in body["explanation"].lower()


async def test_api_explain_permissions_and_404s(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    _token_dept, schedule_id = solved_schedule
    viewer = await _token(ac, "viewer")

    # viewers may read explanations
    ok = await ac.get(f"/api/v1/schedules/{schedule_id}/explain/{CSC101}", headers=_auth_headers(viewer))
    assert ok.status_code == 200, ok.text

    missing_section = await ac.get(
        f"/api/v1/schedules/{schedule_id}/explain/not-a-section", headers=_auth_headers(viewer)
    )
    assert missing_section.status_code == 404

    missing_schedule = await ac.get(
        "/api/v1/schedules/00000000-0000-0000-0000-000000000000/explain/" + CSC101,
        headers=_auth_headers(viewer),
    )
    assert missing_schedule.status_code == 404


async def test_api_override_with_warnings_creates_version_and_audit(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule
    before = await _latest_assignments(ac, token, schedule_id)
    old_csc301 = next(a for a in before if a["section_id"] == CSC301)
    csc101 = next(a for a in before if a["section_id"] == CSC101)
    other_room = next(r for r in (R101, R102, LAB01) if r != csc101["room_id"])

    # Prof. Alice teaches both: this puts her in two places at once.
    resp = await ac.patch(
        f"/api/v1/schedules/{schedule_id}/override",
        json={
            "section_id": CSC301,
            "new_timeslot_id": csc101["timeslot_id"],
            "new_room_id": other_room,
            "reason": "Dept head wants both algorithms sessions back to back",
        },
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] is True
    assert len(body["constraint_warnings"]) == 1
    assert "Prof. Alice Smith" in body["constraint_warnings"][0]
    assert CSC101 in body["constraint_warnings"][0]

    # A new version exists, the old one is untouched.
    versions = await _versions(ac, token, schedule_id)
    assert [v["version_number"] for v in versions] == [2, 1]
    v2, v1 = versions
    new_csc301 = next(a for a in v2["assignments"] if a["section_id"] == CSC301)
    assert (new_csc301["timeslot_id"], new_csc301["room_id"]) == (csc101["timeslot_id"], other_room)
    assert next(a for a in v1["assignments"] if a["section_id"] == CSC301) == old_csc301
    others_v1 = {a["section_id"]: a for a in v1["assignments"] if a["section_id"] != CSC301}
    others_v2 = {a["section_id"]: a for a in v2["assignments"] if a["section_id"] != CSC301}
    assert others_v1 == others_v2
    assert v2["hard_violations"] == 1 and v1["hard_violations"] == 0
    assert v2["soft_penalty"] is not None

    # GET /schedules/{id} now serves the override as the latest version.
    detail = await _latest_assignments(ac, token, schedule_id)
    assert next(a for a in detail if a["section_id"] == CSC301) == new_csc301

    # Audit trail records it, including the knowingly-broken constraint.
    entries = await _override_audit(ac, token)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["entity_id"] == v2["id"]
    assert entry["old_value"] == old_csc301
    assert entry["new_value"]["section_id"] == CSC301
    assert entry["new_value"]["timeslot_id"] == csc101["timeslot_id"]
    assert entry["new_value"]["room_id"] == other_room
    assert entry["new_value"]["reason"] == "Dept head wants both algorithms sessions back to back"
    assert entry["new_value"]["constraint_warnings"] == body["constraint_warnings"]
    assert entry["user_id"] is not None

    # And the explanation endpoint now tells the truth about the forced state.
    resp = await ac.get(
        f"/api/v1/schedules/{schedule_id}/explain/{CSC301}", headers=_auth_headers(token)
    )
    assert resp.status_code == 200, resp.text
    assert "NOT among the valid candidates" in resp.json()["explanation"]


async def test_api_clean_override_has_no_warnings(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule
    before = await _latest_assignments(ac, token, schedule_id)
    current = [Assignment(**a) for a in before]
    tiny = load_instance_from_csv(TINY)

    # Find a genuinely valid alternative for some section, using the validator.
    move = None
    for a in current:
        for slot, room in itertools.product([t.slot_id for t in tiny.timeslots], [r.room_id for r in tiny.rooms]):
            if (slot, room) == (a.timeslot_id, a.room_id):
                continue
            cand = Assignment(a.section_id, slot, room)
            if hard_constraint_valid(_replaced(current, cand), tiny):
                move = cand
                break
        if move:
            break
    assert move is not None, "test setup: tiny has no clean single-section move"

    resp = await ac.patch(
        f"/api/v1/schedules/{schedule_id}/override",
        json={
            "section_id": move.section_id,
            "new_timeslot_id": move.timeslot_id,
            "new_room_id": move.room_id,
            "reason": "Instructor request",
        },
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"accepted": True, "constraint_warnings": []}

    versions = await _versions(ac, token, schedule_id)
    assert [v["version_number"] for v in versions] == [2, 1]
    assert versions[0]["hard_violations"] == 0

    entries = await _override_audit(ac, token)
    assert len(entries) == 1
    assert "constraint_warnings" not in entries[0]["new_value"]
    assert entries[0]["new_value"]["reason"] == "Instructor request"


async def test_api_successive_overrides_increment_version(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule
    for expected_version, room in ((2, R102), (3, R101)):
        # PHY101 into a non-lab room, twice: each is a fresh, audited version.
        before = await _latest_assignments(ac, token, schedule_id)
        phy = next(a for a in before if a["section_id"] == PHY101)
        resp = await ac.patch(
            f"/api/v1/schedules/{schedule_id}/override",
            json={
                "section_id": PHY101,
                "new_timeslot_id": phy["timeslot_id"],
                "new_room_id": room,
                "reason": f"attempt {expected_version}",
            },
            headers=_auth_headers(token),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["accepted"] is True
        assert any("lab" in w for w in resp.json()["constraint_warnings"])
        assert (await _versions(ac, token, schedule_id))[0]["version_number"] == expected_version
    assert len(await _override_audit(ac, token)) == 2


async def test_api_override_rejects_viewer_and_dangling_references(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule
    viewer = await _token(ac, "viewer")
    a = (await _latest_assignments(ac, token, schedule_id))[0]
    good = {
        "section_id": a["section_id"],
        "new_timeslot_id": a["timeslot_id"],
        "new_room_id": a["room_id"],
        "reason": "x",
    }
    url = f"/api/v1/schedules/{schedule_id}/override"

    assert (await ac.patch(url, json=good, headers=_auth_headers(viewer))).status_code == 403
    assert (await ac.patch(url, json={**good, "section_id": "ghost"}, headers=_auth_headers(token))).status_code == 404
    assert (await ac.patch(url, json={**good, "new_timeslot_id": 9999}, headers=_auth_headers(token))).status_code == 422
    assert (await ac.patch(url, json={**good, "new_room_id": "ghost"}, headers=_auth_headers(token))).status_code == 422
    assert (await ac.patch(url, json={**good, "reason": ""}, headers=_auth_headers(token))).status_code == 422
    assert (
        await ac.patch(
            "/api/v1/schedules/00000000-0000-0000-0000-000000000000/override",
            json=good,
            headers=_auth_headers(token),
        )
    ).status_code == 404

    # None of the rejected requests left a trace.
    assert [v["version_number"] for v in await _versions(ac, token, schedule_id)] == [1]
    assert await _override_audit(ac, token) == []


async def test_api_override_of_archived_schedule_is_refused(schedule_api_client, solved_schedule):
    ac, _ = schedule_api_client
    token, schedule_id = solved_schedule
    admin = await _token(ac, "superadmin")
    assert (
        await ac.delete(f"/api/v1/schedules/{schedule_id}", headers=_auth_headers(admin))
    ).status_code == 204

    a = (await _latest_assignments(ac, token, schedule_id))[0]
    resp = await ac.patch(
        f"/api/v1/schedules/{schedule_id}/override",
        json={
            "section_id": a["section_id"],
            "new_timeslot_id": a["timeslot_id"],
            "new_room_id": a["room_id"],
            "reason": "x",
        },
        headers=_auth_headers(token),
    )
    assert resp.status_code == 409
    assert len(await _versions(ac, token, schedule_id)) == 1
