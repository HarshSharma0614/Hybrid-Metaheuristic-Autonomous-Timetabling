"""
tests/test_ml_pipeline.py - Comprehensive NON-TRAINING unit & integration tests
for the ML Data Center, adaptive preprocessing, OULAD leakage guards, readiness
gates, safe inference fallbacks, solver soft/capacity guards, and web permissions.

IMPORTANT: Zero real model training (`model.fit()` on real datasets or `ml.cli train`)
is executed here, and zero artifacts are ever written to `ml/artifacts/`.
"""
import io
import json
import zipfile
from datetime import time as dtime
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
import pytest

from extensions import db
from models import (
    Course,
    Department,
    Generation,
    MLDatasetBatch,
    Section,
    Teacher,
    TeacherSlotFeedback,
    TimeSlot,
    User,
)
from tests.conftest import login, run_generation_now

from ml.data.cleaning import clean_for_task
from ml.data.ingestion import (
    IngestionError,
    extract_zip_safely,
    ingest_upload_batch,
    load_dataframe,
    validate_file_content,
)
from ml.data.joins import detect_cardinality, propose_join_candidates, safe_merge_frames
from ml.data.oulad import build_oulad_early_features, verify_no_future_leakage
from ml.data.readiness import (
    compute_model_fingerprint,
    evaluate_batch_files_separately,
    evaluate_model_readiness,
    full_readiness_report,
    hash_file_content,
    load_task_dataframe_from_batch,
    write_batch_manifest,
)
from ml.data.schemas import detect_pii_columns, suggest_column_mappings
from ml.evaluation.metrics import chronological_or_group_split
from ml.features.pipelines import (
    SENSITIVE_DEMOGRAPHIC_FEATURES,
    prepare_feature_frame,
    select_available_features,
    validate_inference_schema,
)
from ml.services.attendance import forecast_session_attendance
from ml.services.enrollment import build_historical_enrolment_lookup, preview_enrollment_forecasts
from ml.services.registry import load_trained_artifact
from ml.services.teacher_preference import compute_teacher_slot_context, score_teacher_slots
from ml.training import trainer as ml_trainer
from solver.cp_sat_solver import solve
from solver.objective import evaluate, load_weights
from solver.problem import (
    Assignment,
    CourseInfo,
    Problem,
    Requirement,
    RoomInfo,
    SectionInfo,
    SlotInfo,
    TeacherInfo,
    apply_ml_planning,
)
from solver.simulated_annealing import anneal
from solver.validator import validate


# ==================================================================== helpers
def _make_xlsx_bytes(sheets: dict) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_zip_bytes(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


class _StubRegressor:
    def __init__(self, value):
        self.value = value

    def predict(self, X):
        return [self.value for _ in range(len(X))]


class _StubClassifier:
    def __init__(self, prob_preferred):
        self.prob = prob_preferred

    def predict_proba(self, X):
        return np.array([[1.0 - self.prob, self.prob] for _ in range(len(X))], dtype=float)


# ==================================================================== 1. Ingestion & Security
def test_ingestion_mixed_formats_and_leading_zeros(tmp_path):
    csv_bytes = "course_code;academic_year;term;actual_enrolled\n00123;2024-25;Fall;58\n00456;2024-25;Fall;42\n".encode("utf-8-sig")
    tsv_bytes = b"course_code\tacademic_year\tterm\tactual_enrolled\n00789\t2024-25\tSpring\t61\n"
    json_bytes = json.dumps([
        {"course_code": "00999", "academic_year": "2024-25", "term": "Fall", "actual_enrolled": 50}
    ]).encode("utf-8")
    xlsx_bytes = _make_xlsx_bytes({
        "Summary": [["note"], ["ignore"]],
        "EnrollmentData": [
            ["course_code", "academic_year", "term", "actual_enrolled"],
            ["00101", "2024-25", "Fall", 45],
        ],
    })
    zip_bytes = _make_zip_bytes({
        "nested/spring.csv": b"course_code,academic_year,term,actual_enrolled\n00202,2024-25,Spring,39\n"
    })

    res = ingest_upload_batch(
        [
            ("enr_semi.csv", csv_bytes),
            ("enr_tab.tsv", tsv_bytes),
            ("enr.json", json_bytes),
            ("enr.xlsx", xlsx_bytes),
            ("bundle.zip", zip_bytes),
        ],
        batch_uid="batch_mixed",
        storage_root=tmp_path,
    )
    assert res["valid_count"] == 5
    assert res["invalid_count"] == 0

    # Verify leading zeros preserved in semicolon CSV
    csv_meta = next(f for f in res["files"] if f["original_filename"] == "enr_semi.csv")
    df_csv, _ = load_dataframe(Path(csv_meta["stored_path"]), "csv")
    assert df_csv["course_code"].tolist() == ["00123", "00456"]

    # Verify multi-sheet Excel switching works and preserves leading zeros
    xl_meta = next(f for f in res["files"] if f["original_filename"] == "enr.xlsx")
    assert len(xl_meta["profile"]["sheets"]) == 2
    df_sheet2, _ = load_dataframe(Path(xl_meta["stored_path"]), "xlsx", sheet_name="EnrollmentData")
    assert df_sheet2["course_code"].tolist() == ["00101"]


def test_security_rejects_disguised_files_and_zip_slip(tmp_path):
    pdf_bytes = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    exe_bytes = b"MZ" + b"\x00" * 32

    with pytest.raises(IngestionError):
        validate_file_content("fake.csv", pdf_bytes)
    with pytest.raises(IngestionError):
        validate_file_content("fake.xlsx", png_bytes)
    with pytest.raises(IngestionError):
        validate_file_content("malware.exe", exe_bytes)

    bad_zip = _make_zip_bytes({
        "../../escape.csv": b"a,b\n1,2\n",
        "good.csv": b"course_code,academic_year,term,actual_enrolled\nCS101,2024-25,Fall,40\n",
    })
    valid, rejected = extract_zip_safely(bad_zip)
    assert len(valid) == 1
    assert any("traversal" in r["reason"].lower() for r in rejected)

    # Fault-isolated batch: 1 invalid PDF + 1 valid CSV -> valid CSV still inspected
    batch = ingest_upload_batch(
        [
            ("report.csv", pdf_bytes),
            ("real.csv", b"course_code,academic_year,term,actual_enrolled\nCS101,2024-25,Fall,45\n"),
        ],
        batch_uid="batch_fault_iso",
        storage_root=tmp_path,
    )
    assert batch["valid_count"] == 1
    assert batch["invalid_count"] == 1
    assert "static" not in str(Path(batch["raw_dir"]).resolve()).lower()


# ==================================================================== 2. Mapping & PII
def test_column_mapping_suggestions_ambiguity_and_pii_redaction(tmp_path):
    cols = ["subject_code", "academic_year", "term", "student_count", "Student_Name", "Email_Address", "Phone_No"]
    pii = detect_pii_columns(cols)
    pii_names = {item["column"] for item in pii}
    assert "Student_Name" in pii_names
    assert "Email_Address" in pii_names
    assert "Phone_No" in pii_names

    sugg = suggest_column_mappings("enrollment", cols)
    assert sugg["fields"]["course_code"]["source_column"] == "subject_code"
    assert sugg["fields"]["actual_enrolled"]["source_column"] == "student_count"

    # Competing target headers must be flagged ambiguous (not silently guessed)
    amb_cols = ["enrolled", "student_count", "course_code", "term"]
    sugg_amb = suggest_column_mappings("enrollment", amb_cols)
    assert "actual_enrolled" in sugg_amb["ambiguous_fields"]

    # Redacted preview in ingestion profile
    raw_csv = b"course_code,student_name,email,actual_enrolled\nCS101,Alice Sharma,alice@uni.edu,44\n"
    res = ingest_upload_batch([("pii.csv", raw_csv)], "batch_pii", storage_root=tmp_path)
    sample = res["files"][0]["profile"]["preview_rows"][0]
    assert sample["student_name"] == "[REDACTED_PII]"
    assert sample["email"] == "[REDACTED_PII]"
    assert sample["course_code"] == "CS101"


# ==================================================================== 3. Multi-File Joins
def test_multifile_joins_cardinality_and_m2m_block():
    left = pd.DataFrame({
        "course_code": ["CS101", "CS102", "CS101"],
        "term": ["Fall", "Fall", "Spring"],
        "actual_enrolled": [50, 40, 55],
    })
    right_unique = pd.DataFrame({
        "course_code": ["CS101", "CS102"],
        "department_code": ["CSE", "CSE"],
        "credits": [4, 3],
    })
    proposals = propose_join_candidates([("enr.csv", left), ("courses.csv", right_unique)])
    assert proposals and proposals[0]["cardinality"] == "N:1"

    merged, stats = safe_merge_frames(left, right_unique, "course_code", "course_code", how="left")
    assert len(merged) == 3
    assert stats["cardinality"] == "N:1"
    assert "department_code" in merged.columns

    # M:N join blocked unless explicitly allowed
    right_dup = pd.DataFrame({
        "course_code": ["CS101", "CS101", "CS102", "CS102"],
        "tag": ["core", "lab", "core", "elective"],
    })
    cstats = detect_cardinality(left, right_dup, "course_code", "course_code")
    assert cstats["cardinality"] == "M:N"
    assert cstats["blocks_auto_join"] is True
    with pytest.raises(ValueError, match="(?i)many-to-many"):
        safe_merge_frames(left, right_dup, "course_code", "course_code", allow_many_to_many=False)

    # Zero-overlap join rejected
    disjoint = pd.DataFrame({"course_code": ["BIO999"], "department_code": ["BIO"]})
    with pytest.raises(ValueError, match="(?i)zero overlapping"):
        safe_merge_frames(left, disjoint, "course_code", "course_code")


# ==================================================================== 4. Cleaning & Target Rules
def test_cleaning_never_imputes_targets_and_enforces_domain_rules():
    # Enrollment: missing target & negative target excluded
    df_enr = pd.DataFrame({
        "course_code": ["CS101", "CS102", "CS103", "CS101"],
        "academic_year": ["2024-25", "2024-25", "2024-25", "2024-25"],
        "term": ["Fall", "Fall", "Fall", "Fall"],
        "actual_enrolled": ["50", None, "-5", "50"],
    })
    cleaned, rep = clean_for_task(df_enr, "enrollment")
    assert len(cleaned) == 1
    assert rep["dropped_rows"] >= 2

    # Attendance: unverified & present > enrolled & bad date excluded
    df_att = pd.DataFrame({
        "session_date": ["2025-02-10", "2025-02-11", "2025-02-12", "not-a-date"],
        "course_code": ["CS101", "CS101", "CS101", "CS101"],
        "period_index": [1, 2, 3, 4],
        "enrolled_count": [60, 60, 60, 60],
        "present_count": [52, 75, 50, 48],
        "verification_status": ["verified", "verified", "unverified", "verified"],
    })
    cleaned_att, rep_att = clean_for_task(df_att, "attendance")
    assert len(cleaned_att) == 1
    assert int(cleaned_att.iloc[0]["present_count"]) == 52
    assert rep_att["dropped_rows"] == 3


# ==================================================================== 5. OULAD Leakage Prevention
def test_oulad_early_window_excludes_future_events_and_leakage_columns(tmp_path):
    oulad_dir = tmp_path / "oulad"
    oulad_dir.mkdir()

    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "gender": "F",
         "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35",
         "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Pass"},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "gender": "M",
         "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35",
         "num_of_prev_attempts": 1, "studied_credits": 60, "disability": "N", "final_result": "Withdrawn"},
    ]).to_csv(oulad_dir / "studentInfo.csv", index=False)

    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "date_registration": -10, "date_unregistration": ""},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "date_registration": -5, "date_unregistration": 45},
    ]).to_csv(oulad_dir / "studentRegistration.csv", index=False)

    # Day 15 click MUST be counted; day 45 click MUST be excluded at cutoff_days=30
    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10, "date": 15, "sum_click": 20},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10, "date": 45, "sum_click": 999},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "id_site": 10, "date": 10, "sum_click": 5},
    ]).to_csv(oulad_dir / "studentVle.csv", index=False)

    pd.DataFrame([
        {"id_assessment": 100, "id_student": 1, "date_submitted": 20, "is_banked": 0, "score": 80},
        {"id_assessment": 101, "id_student": 1, "date_submitted": 60, "is_banked": 0, "score": 10},
    ]).to_csv(oulad_dir / "studentAssessment.csv", index=False)

    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_assessment": 100, "assessment_type": "TMA", "date": 25, "weight": 20},
        {"code_module": "AAA", "code_presentation": "2013J", "id_assessment": 101, "assessment_type": "TMA", "date": 65, "weight": 30},
    ]).to_csv(oulad_dir / "assessments.csv", index=False)

    df, meta = build_oulad_early_features(oulad_dir=oulad_dir, cutoff_days=30, vle_chunksize=2)
    verify_no_future_leakage(meta["feature_columns"], meta["max_vle_date_used"], cutoff_days=30)
    assert "final_result" not in meta["feature_columns"]
    assert "date_unregistration" not in meta["feature_columns"]

    s1 = df[df["id_student"] == "1"].iloc[0]
    assert int(s1["early_total_clicks"]) == 20  # day-45 999 clicks strictly excluded
    assert int(s1["early_assessments_submitted"]) == 1  # day-60 submission strictly excluded
    assert float(s1["early_mean_assessment_score"]) == 80.0
    assert int(s1["is_withdrawn"]) == 0
    assert int(df[df["id_student"] == "2"].iloc[0]["is_withdrawn"]) == 1

    # Leakage assertion must raise if forbidden column or future day is injected
    with pytest.raises(ValueError, match="(?i)leakage"):
        verify_no_future_leakage(meta["feature_columns"] + ["date_unregistration"], 20.0, cutoff_days=30)
    with pytest.raises(ValueError, match="(?i)temporal leakage"):
        verify_no_future_leakage(meta["feature_columns"], 45.0, cutoff_days=30)


# ==================================================================== 6. Readiness Gates & Fault-Isolated CLI
def test_readiness_gates_and_stale_detection(tmp_path):
    manifests_dir = tmp_path / "manifests"
    uploads_root = tmp_path / "uploads"
    artifacts_dir = tmp_path / "artifacts"
    empty_inst = tmp_path / "inst"

    # 1. NO_DATA (isolated with empty institutional and synthetic directories)
    empty_syn = tmp_path / "no_syn"
    card = evaluate_model_readiness(
        "enrollment", manifests_dir=manifests_dir, uploads_root=uploads_root,
        institutional_dir=empty_inst, synthetic_dir=empty_syn, artifacts_dir=artifacts_dir,
    )
    assert card["status"] == "NO_DATA"
    assert card["eligible_to_train"] is False

    # 2. NEEDS_COLUMN_MAPPING (uploaded but unconfirmed)
    # 45 unique (course_code, academic_year, term) rows across 15 courses x 3 terms
    rows = [f"CS{100 + (i // 3)},2024-25,Term{i % 3},{40 + (i % 20)}" for i in range(45)]
    csv_bytes = ("course_code,academic_year,term,actual_enrolled\n" + "\n".join(rows) + "\n").encode()
    ing = ingest_upload_batch([("enr.csv", csv_bytes)], "b_enr", storage_root=uploads_root)
    manifest = {
        "batch_uid": "b_enr",
        "intended_tasks": ["enrollment"],
        "fingerprint": ing["fingerprint"],
        "files": ing["files"],
        "mappings": {},
        "join_config": {},
    }
    write_batch_manifest("b_enr", manifest, manifests_dir=manifests_dir)
    card2 = evaluate_model_readiness(
        "enrollment", manifests_dir=manifests_dir, uploads_root=uploads_root,
        institutional_dir=empty_inst, artifacts_dir=artifacts_dir,
    )
    assert card2["status"] == "NEEDS_COLUMN_MAPPING"
    assert card2["eligible_to_train"] is False

    # 3. READY_WITH_WARNINGS (45 rows >= pilot 30, < reliable 100)
    manifest["mappings"]["enrollment"] = {
        "confirmed": True,
        "columns": {
            "course_code": "course_code",
            "academic_year": "academic_year",
            "term": "term",
            "actual_enrolled": "actual_enrolled",
        },
    }
    write_batch_manifest("b_enr", manifest, manifests_dir=manifests_dir)
    card3 = evaluate_model_readiness(
        "enrollment", manifests_dir=manifests_dir, uploads_root=uploads_root,
        institutional_dir=empty_inst, artifacts_dir=artifacts_dir,
    )
    assert card3["status"] == "READY_WITH_WARNINGS"
    assert card3["eligible_to_train"] is True

    # 4. RETRAINING_REQUIRED when an existing artifact has an older data fingerprint
    (artifacts_dir / "enrollment").mkdir(parents=True)
    (artifacts_dir / "enrollment" / "metadata.json").write_text(
        json.dumps({
            "model_key": "enrollment",
            "model_version": "enr-v1",
            "data_fingerprint": "old_hash_000",
            "reliability_status": "EXPERIMENTAL_LOW_CONFIDENCE",
            "metrics": {"mae": 2.5},
        }),
        encoding="utf-8",
    )
    card4 = evaluate_model_readiness(
        "enrollment", manifests_dir=manifests_dir, uploads_root=uploads_root,
        institutional_dir=empty_inst, artifacts_dir=artifacts_dir,
    )
    assert card4["status"] == "RETRAINING_REQUIRED"
    assert card4["training_status"] == "RETRAINING_REQUIRED"
    assert card4["is_stale"] is True


def test_train_all_ready_skips_unready_without_calling_real_training(tmp_path, monkeypatch):
    seen = []

    def _mock_train(model_key, **kwargs):
        seen.append(model_key)
        if model_key == "student-risk":
            return {"model_key": model_key, "status": "TRAINED", "trained": True}
        return {"model_key": model_key, "status": "NO_DATA", "trained": False, "reason": "No data uploaded."}

    monkeypatch.setattr(ml_trainer, "train_model", _mock_train)
    # Empty directories -> every model is NO_DATA -> all skipped cleanly
    summary = ml_trainer.train_all_ready(artifacts_dir=tmp_path / "empty_artifacts")
    assert len(seen) == 4
    assert summary["trained"] == ["student-risk"]
    assert len(summary["skipped"]) == 3
    assert summary["failed"] == []


# ==================================================================== 7. Artifact Loader & Inference Guards
def test_artifact_loader_handles_missing_corrupt_and_schema_mismatch(tmp_path):
    # Missing
    est, meta, err = load_trained_artifact("enrollment", artifacts_dir=tmp_path)
    assert est is None
    assert "no trained" in (err or "").lower()

    # Corrupt metadata
    edir = tmp_path / "enrollment"
    edir.mkdir()
    (edir / "metadata.json").write_text("{broken json", encoding="utf-8")
    (edir / "model.joblib").write_bytes(b"not-a-joblib")
    est2, meta2, err2 = load_trained_artifact("enrollment", artifacts_dir=tmp_path)
    assert est2 is None
    assert "corrupt" in (err2 or "").lower()

    # Schema compatibility check: validate_inference_schema(expected_features, available_columns)
    ok, miss = validate_inference_schema(["course_code", "semester"], ["course_code"])
    assert ok is False
    assert miss == ["semester"]


def test_enrollment_inference_guards_floor_buffer_allocation_and_override(monkeypatch):
    problem = Problem()
    problem.courses[1] = CourseInfo(1, "CS101", "Intro CS", 1, 1, 1, "lecture", 3, 20)
    problem.sections[10] = SectionInfo(10, "CSE Sem 1 - A", 1, 1, 30)
    problem.sections[11] = SectionInfo(11, "CSE Sem 1 - B", 1, 1, 60)
    problem.requirements = [
        Requirement(1, 10, 3, students=30),
        Requirement(1, 11, 3, students=60),
    ]

    # Case 1: Disabled -> falls back to confirmed registrations
    res_off = preview_enrollment_forecasts(problem, enabled=False)
    assert res_off["ml_used"] is False
    assert res_off["planned_map"][(1, 10)] == 30
    assert res_off["planned_map"][(1, 11)] == 60

    # Case 2: Course-level stub predicting 120 total -> proportionally allocated (40 & 80) + 10% buffer (44 & 88), NOT duplicated as 120 each!
    stub_tuple = (
        _StubRegressor(120.0),
        {
            "model_version": "enr-stub",
            "granularity": "course",
            "numeric_features": ["semester"],
            "categorical_features": ["course_code"],
            "reliability_status": "VALIDATED",
        },
        None,
    )
    monkeypatch.setattr("ml.services.enrollment.load_trained_artifact", lambda *a, **kw: stub_tuple)
    res_on = preview_enrollment_forecasts(problem, enabled=True, buffer_pct=10.0)
    assert res_on["ml_used"] is True
    assert res_on["planned_map"][(1, 10)] == 44
    assert res_on["planned_map"][(1, 11)] == 88

    # Case 3: Negative prediction -> floored at confirmed registration (never negative, never < confirmed)
    neg_tuple = (
        _StubRegressor(-15.0),
        {
            "model_version": "enr-neg",
            "granularity": "section",
            "numeric_features": [],
            "categorical_features": ["course_code"],
        },
        None,
    )
    monkeypatch.setattr("ml.services.enrollment.load_trained_artifact", lambda *a, **kw: neg_tuple)
    res_neg = preview_enrollment_forecasts(problem, enabled=True, buffer_pct=10.0, overrides={(1, 10): 5})
    assert res_neg["planned_map"][(1, 10)] == 30  # override 5 still floored by confirmed 30
    assert res_neg["planned_map"][(1, 11)] == 60


def test_teacher_preference_is_soft_only_and_never_breaks_hard_rules(monkeypatch):
    problem = Problem()
    problem.slots[1] = SlotInfo(1, "Monday", 1, "09:00", "10:00", 60)
    problem.slots[2] = SlotInfo(2, "Monday", 2, "10:00", "11:00", 60)
    problem.rooms[1] = RoomInfo(1, "R101", 60, "lecture", True)
    # Teacher is ONLY available in slot 1 (hard rule!), even if ML dislikes slot 1
    problem.teachers[1] = TeacherInfo(1, "Dr. Rao", frozenset({1}), frozenset(), 12)
    problem.courses[1] = CourseInfo(1, "CS101", "CS", 1, 1, 1, "lecture", 1, 40)
    problem.sections[1] = SectionInfo(1, "CSE 1-A", 1, 1, 40)
    problem.requirements = [Requirement(1, 1, 1, students=40)]

    stub_tp = (
        _StubClassifier(0.2),  # 0.8 soft penalty
        {
            "model_version": "tp-stub",
            "numeric_features": ["period_index"],
            "categorical_features": ["day_of_week"],
        },
        None,
    )
    monkeypatch.setattr("ml.services.teacher_preference.load_trained_artifact", lambda *a, **kw: stub_tp)

    audit = apply_ml_planning(problem, {"use_ml_teacher_pref": True})
    assert audit["teacher_preference"]["ml_used"] is True
    assert problem.ml_teacher_slot_penalties[(1, 1)] == pytest.approx(0.8, abs=1e-4)

    weights = {
        "teacher_preference": 10, "student_gaps": 0, "balanced_days": 0,
        "early_late": 0, "teacher_idle": 0, "room_changes": 0, "weekly_spread": 0,
    }
    initial = [Assignment(1, 1, 1, 1, 1)]
    score = evaluate(problem, initial, weights)
    assert score.raw["teacher_preference"] == pytest.approx(0.8, abs=1e-4)

    # Simulated annealing must NOT move teacher into unavailable slot 2
    res = anneal(problem, initial, weights, iterations=200, time_limit=2, seed=7)
    violations, _ = validate(problem, res.assignments)
    assert violations == []
    assert res.assignments[0].slot_id == 1


def test_attendance_forecast_never_reduces_room_capacity_below_enrolled(monkeypatch):
    stub_att = (
        _StubRegressor(18.0),  # predicts only 18 students present out of 65 enrolled
        {
            "model_version": "att-stub",
            "numeric_features": ["enrolled_count"],
            "categorical_features": ["course_code"],
        },
        None,
    )
    monkeypatch.setattr("ml.services.attendance.load_trained_artifact", lambda *a, **kw: stub_att)

    res = forecast_session_attendance(
        enrolled_count=65,
        session_features={"course_code": "CS101", "section_label": "CSE 1-A"},
        enabled=True,
    )
    assert res["ml_used"] is True
    assert res["predicted_present"] == 18.0
    assert res["required_room_capacity"] == 65  # HARD INVARIANT: >= enrolled_count


# ==================================================================== 8. Web Permissions, Workflows & Audit
def test_ml_routes_enforce_admin_only_permissions(app, client, student_client):
    # Anonymous blocked (302 login redirect or 403 forbidden)
    assert client.get("/admin/ml").status_code in (302, 403)
    assert client.get("/admin/ml/datasets").status_code in (302, 403)

    # Student gets 403
    assert student_client.get("/admin/ml").status_code == 403
    assert student_client.get("/admin/ml/datasets").status_code == 403
    assert student_client.get("/admin/ml/readiness.json").status_code == 403
    assert student_client.post("/admin/ml/datasets/upload").status_code == 403

    # Teacher also gets 403 on admin ML routes
    with app.app_context():
        tu = User(name="Prof Meera", email="meera@test.com", role="teacher")
        tu.set_password("TeacherPass1")
        db.session.add(tu)
        db.session.commit()
    tclient = app.test_client()
    login(tclient, "meera@test.com", "TeacherPass1", "teacher")
    assert tclient.get("/admin/ml").status_code == 403
    assert tclient.get("/admin/ml/datasets").status_code == 403


def test_admin_ml_upload_map_validate_delete_and_templates(app, admin_client, tmp_path):
    app.config["ML_PRIVATE_UPLOADS_DIR"] = str(tmp_path / "uploads")
    app.config["ML_MANIFESTS_DIR"] = str(tmp_path / "manifests")
    app.config["ML_ARTIFACTS_DIR"] = str(tmp_path / "artifacts")

    # Dashboard & Data Center render cleanly without sklearn installed
    r_center = admin_client.get("/admin/ml")
    assert r_center.status_code == 200
    assert b"ML Intelligence Center" in r_center.data

    r_ds = admin_client.get("/admin/ml/datasets")
    assert r_ds.status_code == 200

    # Template download works & blocks traversal
    r_tpl = admin_client.get("/admin/ml/templates/enrollment_history_template.csv")
    assert r_tpl.status_code == 200
    assert b"actual_enrolled" in r_tpl.data
    assert admin_client.get("/admin/ml/templates/../../config.py").status_code == 404

    # Upload mixed valid CSV + invalid PDF in one batch (12 unique courses)
    csv_rows = "\n".join(
        f"CS{100 + i},2024-25,Fall,{40 + i}" for i in range(12)
    )
    csv_payload = f"SubjCode,AcadYr,Sem,Headcount\n{csv_rows}\n".encode("utf-8")
    pdf_payload = b"%PDF-1.4\nbad"

    r_up = admin_client.post(
        "/admin/ml/datasets/upload",
        data={
            "title": "Test Enrolment Batch",
            "intended_task": "enrollment",
            "files": [
                (io.BytesIO(csv_payload), "enrolment_custom.csv"),
                (io.BytesIO(pdf_payload), "bad_doc.csv"),
            ],
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_up.status_code == 200
    assert b"Test Enrolment Batch" in r_up.data

    with app.app_context():
        batch = MLDatasetBatch.query.first()
        assert batch is not None
        batch_uid = batch.batch_uid
        assert len(batch.files) == 2

    # Confirm custom column mapping
    r_map = admin_client.post(
        f"/admin/ml/datasets/{batch_uid}/mapping",
        data={
            "task": "enrollment",
            "map_course_code": "SubjCode",
            "map_academic_year": "AcadYr",
            "map_term": "Sem",
            "map_actual_enrolled": "Headcount",
        },
        follow_redirects=True,
    )
    assert r_map.status_code == 200
    assert b"12" in r_map.data

    # Readiness JSON reflects uploaded valid rows
    r_json = admin_client.get("/admin/ml/readiness.json")
    assert r_json.status_code == 200
    payload = json.loads(r_json.data.decode("utf-8"))
    assert payload["models"]["enrollment"]["row_count"] == 12
    assert payload["models"]["enrollment"]["status"] == "INSUFFICIENT_DATA"

    # Toggle ML flags
    r_flags = admin_client.post(
        "/admin/ml/flags",
        data={"ml_enrollment_enabled": "1", "ml_enrollment_buffer_pct": "15"},
        follow_redirects=True,
    )
    assert r_flags.status_code == 200

    # Delete batch & verify private raw files are removed
    raw_batch_dir = tmp_path / "uploads" / batch_uid
    assert raw_batch_dir.exists()
    r_del = admin_client.post(f"/admin/ml/datasets/{batch_uid}/delete", follow_redirects=True)
    assert r_del.status_code == 200
    assert not raw_batch_dir.exists()


def test_teacher_slot_feedback_portal_saves_pseudonymous_rows(app):
    with app.app_context():
        dept = Department(name="Computer Science", code="CSE")
        db.session.add(dept)
        db.session.flush()
        u = User(name="Dr. Anita", email="anita@test.com", role="teacher")
        u.set_password("TeacherPass1")
        db.session.add(u)
        db.session.flush()
        teacher = Teacher(name="Dr. Anita", email="anita@test.com", department_id=dept.id, max_weekly_hours=16, user_id=u.id)
        s1 = TimeSlot(day="Monday", slot_index=1, start_time=dtime(9, 0), end_time=dtime(10, 0))
        s2 = TimeSlot(day="Monday", slot_index=2, start_time=dtime(10, 0), end_time=dtime(11, 0))
        db.session.add_all([teacher, s1, s2])
        db.session.commit()
        s1_id, s2_id = s1.id, s2.id

    tclient = app.test_client()
    login(tclient, "anita@test.com", "TeacherPass1", "teacher")

    assert tclient.get("/teacher/slot-feedback").status_code == 200
    r_post = tclient.post(
        "/teacher/slot-feedback",
        data={
            "academic_year": "2025-26",
            "term": "Odd",
            f"pref_{s1_id}": "1",
            f"rating_{s1_id}": "5",
            f"pref_{s2_id}": "0",
            f"rating_{s2_id}": "2",
            "consent_acknowledged": "1",
        },
        follow_redirects=True,
    )
    assert r_post.status_code == 200
    with app.app_context():
        rows = TeacherSlotFeedback.query.all()
        assert len(rows) == 2
        assert all(r.teacher_ref.startswith("TCH-") for r in rows)
        assert all("Anita" not in r.teacher_ref for r in rows)
        assert all(r.consent_acknowledged for r in rows)


def test_generation_records_ml_audit_and_preserves_zero_hard_violations(demo_app):
    gen_id = run_generation_now(demo_app)
    with demo_app.app_context():
        gen = db.session.get(Generation, gen_id)
        assert gen.status == "completed"
        assert gen.hard_constraint_violations == 0
        rep = gen.get_report()
        assert "ml" in rep
        assert rep["ml"]["enrollment"]["ml_used"] is False
        assert rep["ml"]["teacher_preference"]["ml_used"] is False


# ==================================================================== 9. P0 Fix Verification Tests
def test_p0_fix1_separate_mode_never_concatenates_and_merge_validates_schema(tmp_path):
    f1 = b"course_code,academic_year,term,actual_enrolled\nCS101,2023-24,Fall,50\nCS102,2023-24,Fall,45\n"
    f2_same = b"course_code,academic_year,term,actual_enrolled\nCS101,2024-25,Spring,55\nCS102,2024-25,Spring,48\n"
    f2_diff = b"course_code,academic_year,term,actual_enrolled,department_code\nCS101,2024-25,Spring,55,CSE\n"

    # Case A: Separate mode (default) -> MUST NOT concatenate & MUST generate per-file reports
    ing = ingest_upload_batch([("term1.csv", f1), ("term2.csv", f2_same)], "b_sep", storage_root=tmp_path)
    manifest = {
        "batch_uid": "b_sep",
        "intended_tasks": ["enrollment"],
        "fingerprint": ing["fingerprint"],
        "files": ing["files"],
        "mappings": {"enrollment": {"confirmed": True, "columns": {
            "course_code": "course_code", "academic_year": "academic_year",
            "term": "term", "actual_enrolled": "actual_enrolled",
        }}},
        "join_config": {"enrollment": {"mode": "separate"}},
    }
    df_sep, rep_sep = load_task_dataframe_from_batch(manifest, "enrollment", uploads_root=tmp_path)
    assert df_sep is None
    assert rep_sep["source_info"]["mode"] == "separate"
    assert len(rep_sep["per_file_reports"]) == 2
    assert {r["dataset_name"] for r in rep_sep["per_file_reports"]} == {"term1.csv", "term2.csv"}
    assert all(r["valid_rows"] == 2 for r in rep_sep["per_file_reports"])

    # Case B: Merge without explicit confirmation -> MUST be rejected
    manifest["join_config"]["enrollment"] = {"mode": "merge_append", "confirmed": False}
    df_unconf, rep_unconf = load_task_dataframe_from_batch(manifest, "enrollment", uploads_root=tmp_path)
    assert df_unconf is None
    assert rep_unconf.get("requires_confirmation") is True

    # Case C: Confirmed merge with identical canonical schemas -> succeeds
    manifest["join_config"]["enrollment"] = {"mode": "merge_append", "merge_type": "append", "confirmed": True}
    df_merged, rep_merged = load_task_dataframe_from_batch(manifest, "enrollment", uploads_root=tmp_path)
    assert df_merged is not None
    assert len(df_merged) == 4
    assert rep_merged["source_info"]["mode"] == "merged_identical_schema"

    # Case D: Confirmed merge with differing canonical schemas -> REJECTED!
    ing_diff = ingest_upload_batch([("term1.csv", f1), ("term2_extra.csv", f2_diff)], "b_diff", storage_root=tmp_path)
    manifest_diff = {
        "batch_uid": "b_diff",
        "intended_tasks": ["enrollment"],
        "fingerprint": ing_diff["fingerprint"],
        "files": ing_diff["files"],
        "mappings": {},
        "join_config": {"enrollment": {"mode": "merge_append", "merge_type": "append", "confirmed": True}},
    }
    df_rej, rep_rej = load_task_dataframe_from_batch(manifest_diff, "enrollment", uploads_root=tmp_path)
    assert df_rej is None
    assert rep_rej["source_info"]["mode"] == "merge_rejected"
    assert any("schema" in e.lower() for e in rep_rej["errors"])


def test_p0_fix2_oulad_multichunk_global_unique_days_sites_and_14day_cap(tmp_path):
    oulad_dir = tmp_path / "oulad_chunks"
    oulad_dir.mkdir()

    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "gender": "F",
         "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35",
         "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Pass"},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "gender": "M",
         "region": "West", "highest_education": "HE", "imd_band": "20-30%", "age_band": "35-55",
         "num_of_prev_attempts": 1, "studied_credits": 60, "disability": "Y", "final_result": "Withdrawn"},
    ]).to_csv(oulad_dir / "studentInfo.csv", index=False)

    pd.DataFrame([
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "date_registration": -12, "date_unregistration": ""},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "date_registration": -5, "date_unregistration": 40},
    ]).to_csv(oulad_dir / "studentRegistration.csv", index=False)

    # Deliberately spread DUPLICATE (student=1, day) & (student=1, site) across MANY tiny chunks (chunksize=2)
    # Plus pre-course negative days (-5, -1), ALL inclusive days 0..14 (15 days), and future days 15, 25!
    vle_rows = [
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10, "date": -5, "sum_click": 4},
        {"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10, "date": -1, "sum_click": 3},
    ]
    for d in range(0, 15):  # days 0..14 inclusive = 15 distinct days
        vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10 + (d % 3), "date": d, "sum_click": 2})
        # Add duplicate day & duplicate site that will land in LATER chunks!
        vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 10 + (d % 3), "date": d, "sum_click": 1})
    # Future rows after cutoff=14 must be excluded
    vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 99, "date": 15, "sum_click": 500})
    vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 1, "id_site": 98, "date": 25, "sum_click": 500})
    # Student 2: duplicate day=2, site=20 across separate chunks
    vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "id_site": 20, "date": 2, "sum_click": 5})
    vle_rows.append({"code_module": "AAA", "code_presentation": "2013J", "id_student": 2, "id_site": 20, "date": 2, "sum_click": 7})
    pd.DataFrame(vle_rows).to_csv(oulad_dir / "studentVle.csv", index=False)

    df, meta = build_oulad_early_features(oulad_dir=oulad_dir, cutoff_days=14, vle_chunksize=2)
    s1 = df[df["id_student"] == "1"].iloc[0]
    s2 = df[df["id_student"] == "2"].iloc[0]

    # Exact global uniqueness across chunks:
    assert int(s1["early_active_days"]) == 15  # days 0..14 inclusive, NEVER 30 and NEVER > 15!
    assert int(s1["early_unique_sites"]) == 3  # sites {10, 11, 12}, NEVER summed across chunks!
    assert int(s1["early_total_clicks"]) == 45  # 15 * (2 + 1)
    assert int(s1["pre_course_clicks"]) == 7    # 4 + 3 (days -5, -1 tracked separately)
    assert int(s2["early_active_days"]) == 1    # day 2 appears twice in separate chunks -> still 1!
    assert int(s2["early_unique_sites"]) == 1   # site 20 appears twice -> still 1!
    assert int(df["early_active_days"].max()) <= 15


def test_p0_fix3_sensitive_demographic_features_excluded_from_models_but_raw_intact(tmp_path):
    raw_df = pd.DataFrame({
        "code_module": ["AAA", "BBB"],
        "code_presentation": ["2013J", "2014J"],
        "gender": ["F", "M"],
        "region": ["East", "West"],
        "highest_education": ["HE", "A Level"],
        "imd_band": ["10-20%", "50-60%"],
        "age_band": ["0-35", "35-55"],
        "disability": ["N", "Y"],
        "early_total_clicks": [25.0, 10.0],
        "early_active_days": [5.0, 2.0],
    })
    selected = select_available_features(raw_df, "student-risk")
    for attr in SENSITIVE_DEMOGRAPHIC_FEATURES:
        assert attr not in selected["feature_names"]
        assert attr in selected["excluded_sensitive_features"]
        # Raw source DataFrame was NOT modified/deleted
        assert attr in raw_df.columns

    # Attempting to pass any sensitive attribute into prepare_feature_frame MUST raise ValueError
    for attr in ("gender", "region", "highest_education", "imd_band", "age_band", "disability"):
        with pytest.raises(ValueError, match="(?i)forbidden"):
            prepare_feature_frame(raw_df, [], [attr])

    # Inference schema validator also rejects any artifact requesting a sensitive feature
    ok, missing = validate_inference_schema(["early_total_clicks", "gender"], ["early_total_clicks", "gender"])
    assert ok is False
    assert "FORBIDDEN:gender" in missing


def test_p0_fix4_stale_artifact_rejected_and_preserved_for_rollback(tmp_path):
    edir = tmp_path / "enrollment"
    edir.mkdir()
    model_file = edir / "model.joblib"
    model_file.write_bytes(b"valid-model-backup-bytes")
    (edir / "metadata.json").write_text(
        json.dumps({
            "model_key": "enrollment",
            "model_version": "enr-v1",
            "feature_names": ["course_code", "semester"],
            "numeric_features": ["semester"],
            "categorical_features": ["course_code"],
            "data_fingerprint": "old_fp_111",
            "artifact_file": "model.joblib",
        }),
        encoding="utf-8",
    )

    est, meta, err = load_trained_artifact(
        "enrollment",
        available_input_columns=["course_code", "semester"],
        artifacts_dir=tmp_path,
        current_data_fingerprint="new_fp_222",
        check_staleness=True,
    )
    assert est is None
    assert "RETRAINING_REQUIRED" in (err or "")
    assert meta["is_stale"] is True
    # Last valid model file MUST still exist on disk for rollback
    assert model_file.exists()

    # Stale artifact must NEVER influence timetable generation
    problem = Problem()
    problem.courses[1] = CourseInfo(1, "CS101", "CS", 1, 1, 1, "lecture", 1, 35)
    problem.sections[1] = SectionInfo(1, "CSE 1-A", 1, 1, 35)
    problem.requirements = [Requirement(1, 1, 1, students=35)]
    audit = apply_ml_planning(problem, {"use_ml_enrollment": True, "artifacts_dir": tmp_path})
    assert audit["enrollment"]["ml_used"] is False
    assert problem.requirements[0].students == 35


def test_enrollment_never_substitutes_current_confirmed_for_historical_lags(monkeypatch):
    captured = {}

    class _CapturingRegressor:
        def predict(self, X):
            captured["X"] = X.copy()
            return [80.0 for _ in range(len(X))]

    problem = Problem()
    problem.courses[1] = CourseInfo(1, "CS101", "Intro CS", 1, 1, 1, "lecture", 2, 42)
    problem.sections[1] = SectionInfo(1, "CSE 1-A", 1, 1, 42)
    problem.requirements = [Requirement(1, 1, 2, students=42)]

    stub = (
        _CapturingRegressor(),
        {
            "model_version": "enr-cap",
            "granularity": "section",
            "numeric_features": ["semester", "previous_offering_enrolled", "previous_year_enrolled"],
            "categorical_features": ["course_code"],
            "data_fingerprint": "fp1",
        },
        None,
    )
    monkeypatch.setattr("ml.services.enrollment.load_trained_artifact", lambda *a, **kw: stub)

    # 1. With NO historical records: historical lags MUST be NaN, NEVER 42!
    preview_enrollment_forecasts(problem, enabled=True, history_df=pd.DataFrame())
    assert pd.isna(captured["X"].iloc[0]["previous_offering_enrolled"])
    assert pd.isna(captured["X"].iloc[0]["previous_year_enrolled"])

    # 2. With REAL historical records: lags come from actual past terms (55, 68), NOT current 42!
    hist = pd.DataFrame([
        {"course_code": "CS101", "academic_year": "2023-24", "term": "Fall", "actual_enrolled": 55},
        {"course_code": "CS101", "academic_year": "2024-25", "term": "Fall", "actual_enrolled": 68},
    ])
    preview_enrollment_forecasts(problem, enabled=True, history_df=hist)
    assert float(captured["X"].iloc[0]["previous_offering_enrolled"]) == 68.0
    assert float(captured["X"].iloc[0]["previous_year_enrolled"]) == 55.0


def test_teacher_preference_split_and_actual_slot_context():
    # Teacher-aware group holdout (no teacher scattered across train & test)
    rows = []
    for t in range(10):
        for p in range(1, 6):
            rows.append({
                "teacher_ref": f"TCH-{t:02d}",
                "day_of_week": "Monday",
                "period_index": p,
                "preference_label": 1 if p <= 2 else 0,
            })
    df_tp = pd.DataFrame(rows)
    tr_idx, te_idx, info = chronological_or_group_split(df_tp, "teacher-preference", test_ratio=0.2, seed=42)
    assert info["method"] == "teacher_group_holdout"
    train_teachers = set(df_tp.loc[tr_idx, "teacher_ref"])
    test_teachers = set(df_tp.loc[te_idx, "teacher_ref"])
    assert train_teachers.isdisjoint(test_teachers)

    # Actual slot context calculation (NO silent 0.0 when schedule unavailable; exact count when available)
    problem = Problem()
    problem.slots[1] = SlotInfo(1, "Monday", 1, "09:00", "10:00", 60)
    problem.slots[2] = SlotInfo(2, "Monday", 2, "10:00", "11:00", 60)
    problem.slots[3] = SlotInfo(3, "Monday", 3, "11:00", "12:00", 60)
    problem.courses[1] = CourseInfo(1, "CS101", "Lab", 1, 1, 1, "lab", 2, 30)

    static_ctx = compute_teacher_slot_context(problem, teacher_id=1, slot_id=3, assignments=None)
    assert static_ctx["course_type"] == "lab"
    assert pd.isna(static_ctx["daily_hours_before"])
    assert pd.isna(static_ctx["consecutive_classes_before"])

    sched = [Assignment(1, 1, 1, 1, 1), Assignment(1, 1, 1, 1, 2)]
    live_ctx = compute_teacher_slot_context(problem, teacher_id=1, slot_id=3, assignments=sched)
    assert live_ctx["daily_hours_before"] == 2.0
    assert live_ctx["consecutive_classes_before"] == 2.0


def test_classification_cv_guard_handles_tiny_minority_class_safely():
    # Normal minority class >= 2 -> StratifiedKFold
    c1 = ml_trainer.choose_cv_strategy("classification", [0, 0, 0, 0, 1, 1, 1], n_train=7, seed=42)
    assert c1["usable"] is True
    assert c1["strategy"] == "StratifiedKFold"
    assert c1["n_splits"] <= 3

    # Minority class == 1 -> MUST NOT crash StratifiedKFold; falls back cleanly with recorded reason
    c2 = ml_trainer.choose_cv_strategy("classification", [0, 0, 0, 0, 0, 1], n_train=6, seed=42)
    assert c2["usable"] is True
    assert c2["strategy"] == "KFold_unstratified_fallback"
    assert "minority class has only 1" in c2["cv_notes"].lower()

    # Single class -> refuses to invent metrics
    c3 = ml_trainer.choose_cv_strategy("classification", [0, 0, 0, 0, 0], n_train=5, seed=42)
    assert c3["usable"] is False
    assert c3["strategy"] == "cannot_evaluate_single_class"


def test_end_to_end_ml_predictions_change_scheduling_decisions_safely(monkeypatch):
    # 1. Enrolment ML ON forces CP-SAT to pick the 80-seat room instead of the 45-seat room!
    def _build_enr_problem():
        p = Problem()
        p.slots[1] = SlotInfo(1, "Monday", 1, "09:00", "10:00", 60)
        p.rooms[1] = RoomInfo(1, "Small-45", 45, "lecture", True)
        p.rooms[2] = RoomInfo(2, "Large-80", 80, "lecture", True)
        p.teachers[1] = TeacherInfo(1, "Prof. K", None, frozenset(), 10)
        p.courses[1] = CourseInfo(1, "CS201", "Algorithms", 1, 2, 1, "lecture", 1, 40)
        p.sections[1] = SectionInfo(1, "CSE 2-A", 1, 2, 40)
        p.requirements = [Requirement(1, 1, 1, students=40)]
        return p

    # ML OFF -> 40 students fits in Small-45
    p_off = _build_enr_problem()
    apply_ml_planning(p_off, {"use_ml_enrollment": False})
    assert p_off.requirements[0].students == 40

    # ML ON predicting 60 + 10% buffer = 66 students -> MUST pick Large-80 (Small-45 disallowed by hard Rule 5!)
    p_on = _build_enr_problem()
    stub_enr = (
        _StubRegressor(60.0),
        {"model_version": "enr-live", "granularity": "section", "numeric_features": [], "categorical_features": ["course_code"]},
        None,
    )
    monkeypatch.setattr("ml.services.enrollment.load_trained_artifact", lambda *a, **kw: stub_enr)
    apply_ml_planning(p_on, {"use_ml_enrollment": True, "enrollment_buffer_pct": 10.0})
    assert p_on.requirements[0].students == 66
    res = solve(p_on, time_limit=5, seed=42, workers=1)
    assert res.outcome == "solved"
    assert res.assignments[0].room_id == 2  # Large-80 chosen!
    violations, _ = validate(p_on, res.assignments)
    assert violations == []

    # 2. Teacher Preference ML ON steers Simulated Annealing to slot 2 (ML-preferred) over slot 1
    p_tp = Problem()
    p_tp.slots[1] = SlotInfo(1, "Monday", 1, "09:00", "10:00", 60)
    p_tp.slots[2] = SlotInfo(2, "Monday", 2, "10:00", "11:00", 60)
    p_tp.slots[3] = SlotInfo(3, "Tuesday", 1, "09:00", "10:00", 60)
    p_tp.rooms[1] = RoomInfo(1, "R101", 60, "lecture", True)
    p_tp.teachers[1] = TeacherInfo(1, "Dr. Rao", None, frozenset(), 12)
    p_tp.courses[1] = CourseInfo(1, "CS101", "CS", 1, 1, 1, "lecture", 1, 40)
    p_tp.courses[2] = CourseInfo(2, "CS102", "DS", 1, 1, 1, "lecture", 1, 40)
    p_tp.sections[1] = SectionInfo(1, "CSE 1-A", 1, 1, 40)
    p_tp.requirements = [Requirement(1, 1, 1, students=40), Requirement(2, 1, 1, students=40)]

    class _SlotAwareClassifier:
        def predict_proba(self, X):
            # Strongly prefer period_index == 2 (0.95), dislike period_index == 1 (0.05)
            out = []
            for p_idx in X["period_index"].tolist():
                prob = 0.95 if int(p_idx) == 2 else 0.05
                out.append([1.0 - prob, prob])
            return np.array(out, dtype=float)

    stub_tp = (
        _SlotAwareClassifier(),
        {"model_version": "tp-live", "numeric_features": ["period_index"], "categorical_features": ["day_of_week"]},
        None,
    )
    monkeypatch.setattr("ml.services.teacher_preference.load_trained_artifact", lambda *a, **kw: stub_tp)
    apply_ml_planning(p_tp, {"use_ml_teacher_pref": True})

    weights = {
        "teacher_preference": 20, "student_gaps": 0, "balanced_days": 0,
        "early_late": 0, "teacher_idle": 0, "room_changes": 0, "weekly_spread": 0,
    }
    initial = [Assignment(1, 1, 1, 1, 1), Assignment(2, 1, 1, 1, 3)]  # both start in disliked period 1
    annealed = anneal(p_tp, initial, weights, iterations=400, time_limit=3, seed=42)
    assert annealed.final_cost < annealed.initial_cost
    assert any(a.slot_id == 2 for a in annealed.assignments)
    v_tp, _ = validate(p_tp, annealed.assignments)
    assert v_tp == []


def test_ml_dashboard_renders_genuine_metrics_confusion_matrix_importance_and_stale_banner(app, admin_client, tmp_path):
    art_dir = tmp_path / "artifacts"
    sr_dir = art_dir / "student-risk"
    sr_dir.mkdir(parents=True)
    # Create a tiny valid PNG for chart serving verification (in tmp_path ONLY, never ml/artifacts!)
    from PIL import Image
    Image.new("RGB", (20, 20), color=(155, 47, 0)).save(sr_dir / "confusion_matrix.png")
    (sr_dir / "metadata.json").write_text(
        json.dumps({
            "model_key": "student-risk",
            "model_version": "sr-test-v1",
            "selected_algorithm": "RandomForestClassifier",
            "created_at": "2026-12-04T12:00:00+00:00",
            "data_fingerprint": "outdated_fp_xyz",
            "reliability_status": "VALIDATED",
            "feature_names": ["early_total_clicks", "early_active_days"],
            "metrics": {"f1": 0.7821, "roc_auc": 0.8412, "confusion_matrix": [[420, 35], [60, 185]]},
            "feature_importance": [{"feature": "early_total_clicks", "importance": 0.62}],
            "plots": {"confusion_matrix": str(sr_dir / "confusion_matrix.png")},
            "cv_report": {"strategy": "StratifiedKFold", "n_splits": 5},
        }),
        encoding="utf-8",
    )

    app.config["ML_ARTIFACTS_DIR"] = str(art_dir)
    app.config["ML_MANIFESTS_DIR"] = str(tmp_path / "manifests")
    app.config["ML_PRIVATE_UPLOADS_DIR"] = str(tmp_path / "uploads")

    r = admin_client.get("/admin/ml")
    assert r.status_code == 200
    assert b"RandomForestClassifier" in r.data
    assert b"RETRAINING_REQUIRED" in r.data
    assert b"Confusion Matrix" in r.data
    assert b"Top Feature Importance" in r.data
    assert b"early_total_clicks" in r.data

    # Plot route serves allowed PNG and blocks traversal
    assert admin_client.get("/admin/ml/plots/student-risk/confusion_matrix.png").status_code == 200
    assert admin_client.get("/admin/ml/plots/student-risk/../../config.py").status_code == 404


    # 10. All-4-Models Unified READY_TO_TRAIN & SYNTHETIC_DATA Source Tests
def test_all_four_models_discovered_and_ready_to_train_with_synthetic_source_label(tmp_path):
    # Default readiness check (zero extra flags) validates OULAD + all 3 supplied synthetic CSVs
    rep = full_readiness_report(
        manifests_dir=tmp_path / "no_manifests",
        institutional_dir=tmp_path / "no_inst",
        artifacts_dir=tmp_path / "empty_arts",
    )
    assert rep["summary"]["ready_count"] == 4
    assert rep["summary"]["trained_count"] == 0
    assert rep["summary"]["synthetic_source_count"] == 3
    assert rep["summary"]["public_source_count"] == 1

    sr = rep["models"]["student-risk"]
    assert sr["status"] == "READY_TO_TRAIN"
    assert sr["eligible_to_train"] is True
    assert sr["data_provenance"] == "PUBLIC_OULAD"
    assert sr["row_count"] == 32593

    enr = rep["models"]["enrollment"]
    assert enr["status"] == "READY_TO_TRAIN"
    assert enr["eligible_to_train"] is True
    assert enr["data_provenance"] == "SYNTHETIC_DATA"
    assert enr["source_type"] == "SYNTHETIC_DATA"
    assert enr["row_count"] == 540

    tp = rep["models"]["teacher-preference"]
    assert tp["status"] == "READY_TO_TRAIN"
    assert tp["eligible_to_train"] is True
    assert tp["data_provenance"] == "SYNTHETIC_DATA"
    assert tp["source_type"] == "SYNTHETIC_DATA"
    assert tp["row_count"] == 7200

    att = rep["models"]["attendance"]
    assert att["status"] == "READY_TO_TRAIN"
    assert att["eligible_to_train"] is True
    assert att["data_provenance"] == "SYNTHETIC_DATA"
    assert att["source_type"] == "SYNTHETIC_DATA"
    assert att["row_count"] == 1080
    assert att["validation_summary"]["verification_status_values"] == ["synthetic"]

    # Optional real_only mode excludes supplied synthetic CSVs cleanly
    real_only = full_readiness_report(
        mode="real_only",
        manifests_dir=tmp_path / "no_manifests",
        institutional_dir=tmp_path / "no_inst",
        artifacts_dir=tmp_path / "empty_arts",
    )
    assert real_only["models"]["enrollment"]["status"] == "NO_DATA"
    assert real_only["models"]["teacher-preference"]["status"] == "NO_DATA"
    assert real_only["models"]["attendance"]["status"] == "NO_DATA"
    assert real_only["models"]["student-risk"]["status"] == "READY_TO_TRAIN"


def test_synthetic_attendance_preserves_synthetic_status_and_blocks_mixing():
    syn_df = pd.DataFrame([
        {
            "session_date": "2024-09-04", "course_code": "CSE110", "period_index": 1,
            "enrolled_count": 50, "present_count": 42, "verification_status": "synthetic",
            "data_provenance": "SYNTHETIC_DEMO_ONLY",
        }
    ])
    # Strict real-only clean rejects synthetic rows
    c_real, r_real = clean_for_task(syn_df, "attendance", allow_synthetic=False)
    assert len(c_real) == 0
    assert any("SYNTHETIC_DATA" in e for e in r_real["errors"])

    # Standard synthetic clean accepts verification_status='synthetic' WITHOUT relabelling 'verified'
    c_syn, r_syn = clean_for_task(syn_df, "attendance", allow_synthetic=True)
    assert len(c_syn) == 1
    assert c_syn.iloc[0]["verification_status"] == "synthetic"
    assert r_syn["data_provenance"] == "SYNTHETIC_DATA"

    # Mixing verified and synthetic rows in the same dataset is refused
    mixed_df = pd.concat([
        syn_df.drop(columns=["data_provenance"]),
        pd.DataFrame([{
            "session_date": "2024-09-05", "course_code": "CSE110", "period_index": 2,
            "enrolled_count": 50, "present_count": 45, "verification_status": "verified",
        }]),
    ], ignore_index=True)
    c_mix, r_mix = clean_for_task(mixed_df, "attendance", allow_synthetic=True)
    assert len(c_mix) == 0
    assert any("mix" in e.lower() for e in r_mix["errors"])


def test_optional_strict_institutional_guard_blocks_synthetic_when_requested(tmp_path):
    enr_dir = tmp_path / "enrollment"
    enr_dir.mkdir(parents=True)
    (enr_dir / "model.joblib").write_bytes(b"stub")
    (enr_dir / "metadata.json").write_text(
        json.dumps({
            "model_key": "enrollment",
            "model_version": "enr-v1",
            "data_provenance": "SYNTHETIC_DATA",
            "synthetic_only": True,
            "feature_names": ["course_code", "semester"],
            "data_fingerprint": "fp-1",
            "artifact_file": "model.joblib",
        }),
        encoding="utf-8",
    )

    # When strict institutional-real mode is requested, SYNTHETIC_DATA is blocked cleanly
    est, meta, err = load_trained_artifact(
        "enrollment",
        available_input_columns=["course_code", "semester"],
        artifacts_dir=tmp_path,
        current_data_fingerprint="fp-1",
        require_institutional_real=True,
    )
    assert est is None
    assert "PROVENANCE_BLOCKED" in (err or "")
    assert meta["blocked_by_provenance"] is True


def test_content_fingerprint_changes_on_byte_mapping_exclusion_or_cutoff_edit(tmp_path):
    f = tmp_path / "sample.csv"
    f.write_text("course_code,term,actual_enrolled\nCS101,Odd,50\n", encoding="utf-8")
    h1 = hash_file_content(f)
    fp1 = compute_model_fingerprint("enrollment", {"sample.csv": h1}, "INSTITUTIONAL_REAL", mapping={"course_code": "course_code"})

    # Same file size, 1 byte changed (50 -> 51) -> hash & fingerprint MUST change!
    f.write_text("course_code,term,actual_enrolled\nCS101,Odd,51\n", encoding="utf-8")
    h2 = hash_file_content(f)
    assert h1 != h2
    fp2 = compute_model_fingerprint("enrollment", {"sample.csv": h2}, "INSTITUTIONAL_REAL", mapping={"course_code": "course_code"})
    assert fp1 != fp2

    fp_map = compute_model_fingerprint("enrollment", {"sample.csv": h1}, "INSTITUTIONAL_REAL", mapping={"course_code": "subj"})
    fp_exc = compute_model_fingerprint("enrollment", {"sample.csv": h1}, "INSTITUTIONAL_REAL", excluded_columns=["notes"])
    assert fp_map != fp1
    assert fp_exc != fp1

    fp_cut14 = compute_model_fingerprint("student-risk", {"studentInfo.csv": "abc"}, "PUBLIC_OULAD", cutoff_days=14)
    fp_cut30 = compute_model_fingerprint("student-risk", {"studentInfo.csv": "abc"}, "PUBLIC_OULAD", cutoff_days=30)
    assert fp_cut14 != fp_cut30


def test_teacher_preference_cold_start_fallback_for_unseen_teacher(monkeypatch):
    seen_refs = []

    class _RefCapturingClassifier:
        def predict_proba(self, X):
            seen_refs.extend(X["teacher_ref"].tolist())
            return np.array([[0.4, 0.6] for _ in range(len(X))], dtype=float)

    problem = Problem()
    problem.slots[1] = SlotInfo(1, "Monday", 1, "09:00", "10:00", 60)
    problem.teachers[999] = TeacherInfo(999, "New Unseen Teacher", None, frozenset(), 12)
    problem.courses[1] = CourseInfo(1, "CS101", "CS", 1, 1, 999, "lecture", 1, 40)

    stub = (
        _RefCapturingClassifier(),
        {
            "model_version": "tp-syn",
            "data_provenance": "SYNTHETIC_DATA",
            "synthetic_only": True,
            "numeric_features": ["period_index"],
            "categorical_features": ["teacher_ref", "day_of_week"],
            "trained_teacher_refs": ["TCH-69d97fc3d3"],
        },
        None,
    )
    monkeypatch.setattr("ml.services.teacher_preference.load_trained_artifact", lambda *a, **kw: stub)

    res = score_teacher_slots(problem, enabled=True)
    assert res["ml_used"] is True
    assert seen_refs == ["Unknown"]
    assert res["teacher_mapping_warning"] is not None


def test_single_train_bat_command_and_smoke_test_preview_never_publishes(demo_app, demo_admin, tmp_path):
    root = Path(__file__).resolve().parent.parent
    train_bat = (root / "train_ml.bat").read_text(encoding="utf-8")
    check_bat = (root / "check_ml_data.bat").read_text(encoding="utf-8")
    assert "--all-ready" in train_bat
    assert "ml.cli train" in train_bat
    assert "ml.cli readiness" in check_bat

    demo_app.config["ML_ARTIFACTS_DIR"] = str(tmp_path / "empty_arts")
    with demo_app.app_context():
        before_gens = Generation.query.count()

    r_get = demo_admin.get("/admin/ml/demo-preview")
    assert r_get.status_code == 200

    r_post = demo_admin.post("/admin/ml/demo-preview")
    assert r_post.status_code == 200
    assert b"In-Memory Only" in r_post.data

    with demo_app.app_context():
        after_gens = Generation.query.count()
    assert after_gens == before_gens


