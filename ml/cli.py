"""
ml/cli.py - Local command-line interface for dataset inspection, validation,
readiness reporting, preprocessing, training, evaluation, and status display.

All four models (Student Risk from OULAD + Enrolment, Teacher Preference,
Attendance from supplied SYNTHETIC_DATA or uploaded INSTITUTIONAL_REAL) report
READY_TO_TRAIN once they pass schema, validation, and sufficiency checks, and
can be trained in one local command:

    python -m ml.cli readiness
    python -m ml.cli train --all-ready
    python -m ml.cli evaluate --model <model_key>
"""
import argparse
import json
import sys
from typing import Optional

import pandas as pd

from ml.config import MODEL_KEYS, OULAD_DEFAULT_CUTOFF_DAYS, RANDOM_SEED
from ml.data.readiness import (
    full_readiness_report,
    load_all_manifests,
    load_artifact_metadata,
)


def _mode_from_args(args) -> str:
    if getattr(args, "real_only", False):
        return "real_only"
    if getattr(args, "demo", False):
        return "demo"
    return "default"


def _load_db_teacher_feedback() -> Optional[pd.DataFrame]:
    """Read pseudonymous TeacherSlotFeedback rows from SQLite if available."""
    try:
        from app import create_app
        from models import TeacherSlotFeedback

        app = create_app()
        with app.app_context():
            rows = TeacherSlotFeedback.query.all()
            if not rows:
                return None
            return pd.DataFrame([
                {
                    "feedback_id": str(r.id),
                    "teacher_ref": r.teacher_ref,
                    "academic_year": r.academic_year,
                    "term": r.term,
                    "day_of_week": r.day_of_week,
                    "period_index": r.period_index,
                    "start_minute": r.start_minute,
                    "preference_label": r.preference_label,
                    "preference_rating": r.preference_rating,
                    "feedback_source": r.feedback_source,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ])
    except Exception:
        return None


def cmd_inspect_uploads(_args) -> int:
    manifests = load_all_manifests()
    if not manifests:
        print("No admin dataset upload batches found in datasets/uploads_manifest/.")
        print("Supplied datasets in datasets/raw/oulad/ and datasets/synthetic/ will be discovered automatically.")
        return 0
    print(f"Found {len(manifests)} upload batch(es):\n")
    for m in manifests:
        print(f"- Batch {m['batch_uid']} | {m.get('title')} | status={m.get('status')} | tasks={m.get('intended_tasks')}")
        for f in m.get("files", []):
            print(f"    * {f['original_filename']} ({f['file_format']}, {f['row_count']} rows x {f['col_count']} cols) -> {f['status']}")
            if f.get("error_message"):
                print(f"      Error: {f['error_message']}")
    return 0


def cmd_readiness(args) -> int:
    mode = _mode_from_args(args)
    fb = None if mode == "demo" else _load_db_teacher_feedback()
    cutoff = getattr(args, "cutoff_days", OULAD_DEFAULT_CUTOFF_DAYS)
    report = full_readiness_report(mode=mode, cutoff_days=cutoff, db_feedback_df=fb)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, default=str))
        return 0

    print("=" * 78)
    print("University Timetabler — ML Data Readiness Report")
    print("=" * 78)
    for key, card in report["models"].items():
        print(f"\n[{key}] {card['title']}")
        print(f"  Status           : {card['status']} (code={card['code_status']}, training={card['training_status']})")
        print(f"  Source Provenance: {card['data_provenance']} ({card['row_count']} valid rows, {card['dropped_rows']} dropped)")
        if card.get("dataset_files"):
            print(f"  Dataset Files    : {', '.join(card['dataset_files'][:4])}{' ...' if len(card['dataset_files']) > 4 else ''}")
        if card.get("term_coverage"):
            print(f"  Term Coverage    : {card['term_coverage']}")
        if card.get("date_range"):
            print(f"  Date Range       : {card['date_range']}")
        if card.get("class_counts"):
            print(f"  Class Balance    : {card['class_counts']}")
        print(f"  Eligible to train: {'YES' if card['eligible_to_train'] else 'NO'}")
        for w in card["warnings"]:
            print(f"  Note             : {w}")
        for a in card["alerts"]:
            print(f"  Alert            : {a}")
        if card["next_action"]:
            print(f"  Next action      : {card['next_action']}")
    print("\nSummary:", report["summary"])
    return 0


def cmd_validate_data(args) -> int:
    return cmd_readiness(args)


def cmd_preprocess(args) -> int:
    from ml.training.trainer import preprocess_model_data

    mode = _mode_from_args(args)
    fb = None if mode == "demo" else _load_db_teacher_feedback()
    targets = list(MODEL_KEYS) if args.all else [args.model]
    any_ok = False
    for key in targets:
        res = preprocess_model_data(key, cutoff_days=args.cutoff_days, db_feedback_df=fb, mode=mode)
        print(f"[{key}] {res['status']} (source={res.get('data_provenance')}): {res.get('output_csv') or res.get('reason')}")
        if res["status"] == "PROCESSED":
            any_ok = True
    return 0 if any_ok else 2


def cmd_train(args) -> int:
    from ml.training.trainer import train_all_ready, train_model

    mode = _mode_from_args(args)
    print("=" * 78)
    print("University Timetabler — Local ML Training Runner")
    print("Artifact Root : ml/artifacts/<model_key>/")
    print(f"Mode          : {mode} (real institutional uploads prioritised; supplied SYNTHETIC_DATA & PUBLIC_OULAD eligible)")
    print("=" * 78)

    fb = None if mode == "demo" else _load_db_teacher_feedback()
    allow_syn = (mode != "real_only")
    if args.all_ready:
        summary = train_all_ready(
            cutoff_days=args.cutoff_days,
            seed=args.seed,
            db_feedback_df=fb,
            mode=mode,
            allow_synthetic=allow_syn,
        )
        print("\n=== train --all-ready Summary ===")
        print("TRAINED :", summary["trained"] or "None")
        for s in summary["skipped"]:
            print(f"SKIPPED [{s['model_key']}] ({s['status']}): {s['reason']}")
        for f in summary["failed"]:
            print(f"FAILED  [{f['model_key']}]: {f['error']}")
        if summary["failed"]:
            return 1
        return 0 if summary["trained"] else 2

    res = train_model(
        args.model,
        cutoff_days=args.cutoff_days,
        seed=args.seed,
        db_feedback_df=fb,
        mode=mode,
        allow_synthetic=allow_syn,
    )
    if not res.get("trained"):
        print(f"[{args.model}] Cannot train ({res.get('status')}): {res.get('reason')}", file=sys.stderr)
        return 2
    meta = res["metadata"]
    print(f"[{args.model}] Trained successfully!")
    print(f"  Source      : {meta['data_provenance']}")
    print(f"  Version     : {meta['model_version']}")
    print(f"  Algorithm   : {meta['selected_algorithm']}")
    print(f"  Reliability : {meta['reliability_status']}")
    print(f"  Metrics     : {json.dumps(meta['metrics'])}")
    print(f"  Baseline    : {json.dumps(meta['baseline_metrics'])}")
    return 0


def cmd_evaluate(args) -> int:
    mode = _mode_from_args(args)
    meta = load_artifact_metadata(args.model, mode=mode)
    if not meta or meta.get("corrupt"):
        print(
            f"No valid trained artifact found for '{args.model}'. Run: python -m ml.cli train --model {args.model}",
            file=sys.stderr,
        )
        return 2
    print(f"=== Evaluation Report: {args.model} ({meta.get('model_version')}) ===")
    print(f"Source      : {meta.get('data_provenance')}")
    print(f"Algorithm   : {meta.get('selected_algorithm')}")
    print(f"Split       : {json.dumps(meta.get('split_info'))}")
    print(f"Reliability : {meta.get('reliability_status')}")
    print(f"Test Metrics: {json.dumps(meta.get('metrics'), indent=2)}")
    print(f"Baseline    : {json.dumps(meta.get('baseline_metrics'), indent=2)}")
    if meta.get("feature_importance"):
        print(f"Top Features: {json.dumps(meta.get('feature_importance')[:6], indent=2)}")
    if meta.get("plots"):
        print(f"Saved Plots : {json.dumps(meta.get('plots'), indent=2)}")
    if meta.get("warnings"):
        print("Notes:")
        for w in meta["warnings"]:
            print(f"  - {w}")
    return 0


def cmd_status(args) -> int:
    return cmd_readiness(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m ml.cli", description="University Timetabler Local ML CLI")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("inspect-uploads", help="List admin-uploaded dataset batches and inspected files")

    for name, htext in (
        ("validate-data", "Validate datasets and check per-model readiness"),
        ("readiness", "Show per-model readiness report"),
        ("status", "Show model status, readiness, and saved evaluation metrics"),
    ):
        sp = sub.add_parser(name, help=htext)
        sp.add_argument("--demo", action="store_true", help="Inspect supplied datasets explicitly")
        sp.add_argument("--real-only", action="store_true", help="Exclude supplied synthetic datasets and check real uploads only")
        sp.add_argument("--cutoff-days", type=int, default=OULAD_DEFAULT_CUTOFF_DAYS)
        sp.add_argument("--json", action="store_true", help="Print JSON output")

    sp_pre = sub.add_parser("preprocess", help="Build processed feature tables without training models")
    grp_p = sp_pre.add_mutually_exclusive_group(required=True)
    grp_p.add_argument("--all", action="store_true", help="Preprocess all eligible models")
    grp_p.add_argument("--model", choices=MODEL_KEYS, help="Preprocess a single model")
    sp_pre.add_argument("--demo", action="store_true")
    sp_pre.add_argument("--real-only", action="store_true")
    sp_pre.add_argument("--cutoff-days", type=int, default=OULAD_DEFAULT_CUTOFF_DAYS)

    sp_tr = sub.add_parser("train", help="Train eligible ML model(s) locally")
    grp_t = sp_tr.add_mutually_exclusive_group(required=True)
    grp_t.add_argument("--model", choices=MODEL_KEYS, help="Train a single model")
    grp_t.add_argument("--all-ready", action="store_true", help="Train all READY_TO_TRAIN models in one command")
    sp_tr.add_argument("--demo", action="store_true")
    sp_tr.add_argument("--allow-synthetic", action="store_true")
    sp_tr.add_argument("--real-only", action="store_true", help="Restrict training strictly to real institutional uploads")
    sp_tr.add_argument("--cutoff-days", type=int, default=OULAD_DEFAULT_CUTOFF_DAYS)
    sp_tr.add_argument("--seed", type=int, default=RANDOM_SEED)

    sp_ev = sub.add_parser("evaluate", help="Display saved evaluation metrics and plots for a trained model")
    sp_ev.add_argument("--model", choices=MODEL_KEYS, required=True)
    sp_ev.add_argument("--demo", action="store_true")

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "inspect-uploads": cmd_inspect_uploads,
        "validate-data": cmd_validate_data,
        "readiness": cmd_readiness,
        "status": cmd_status,
        "preprocess": cmd_preprocess,
        "train": cmd_train,
        "evaluate": cmd_evaluate,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
