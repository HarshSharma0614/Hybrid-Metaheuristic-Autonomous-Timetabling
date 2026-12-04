"""
ml/training/trainer.py - Controlled AutoML-style local trainer for all 4 ML models.

IMPORTANT:
- This module is invoked ONLY by the owner via `python -m ml.cli train ...`.
- Never called from Flask routes, upload handlers, app startup, or background jobs.
- Selects candidate algorithms & bounded hyperparameters on validation folds only
  (never chooses a model on the held-out test set).
- Always compares against a simple baseline (`DummyRegressor` / `DummyClassifier`).
- Persists artifact (`model.joblib`) + rich `metadata.json` + evaluation plots.
"""
import json
import platform
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from ml.config import (
    ARTIFACTS_DIR,
    MODEL_KEYS,
    MODEL_META,
    OULAD_DEFAULT_CUTOFF_DAYS,
    PREPROCESSING_VERSION,
    PROCESSED_DIR,
    PROVENANCE_INSTITUTIONAL_REAL,
    PROVENANCE_PUBLIC_EXTERNAL,
    PROVENANCE_SYNTHETIC_DEMO,
    RANDOM_SEED,
    TUNING_BUDGET,
    resolve_artifacts_root,
)
from ml.data.oulad import build_oulad_early_features
from ml.data.readiness import (
    evaluate_model_readiness,
    resolve_institutional_data,
    resolve_synthetic_demo_data,
)
from ml.evaluation.metrics import (
    chronological_or_group_split,
    classification_metrics,
    regression_metrics,
    save_classification_plots,
    save_regression_plots,
)
from ml.features.pipelines import (
    build_sklearn_preprocessor,
    prepare_feature_frame,
    select_available_features,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_training_dataset(
    model_key: str,
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    db_feedback_df: Optional[pd.DataFrame] = None,
    mode: str = "default",
    synthetic_dir: Optional[Path] = None,
) -> Tuple[pd.DataFrame, str, Dict]:
    if model_key == "student-risk":
        df, meta = build_oulad_early_features(cutoff_days=cutoff_days)
        meta["data_provenance"] = PROVENANCE_PUBLIC_EXTERNAL
        meta["synthetic_only"] = False
        meta["external_domain_validation_required"] = True
        return df, "is_withdrawn", meta

    if mode == "demo":
        df, rep = resolve_synthetic_demo_data(model_key, synthetic_dir=synthetic_dir)
    else:
        df, rep = resolve_institutional_data(
            model_key,
            db_feedback_df=db_feedback_df,
            synthetic_dir=synthetic_dir,
            include_supplied_synthetic=(mode != "real_only"),
        )
    if df is None or len(df) == 0:
        raise ValueError(f"No valid training rows found for model '{model_key}'.")
    target = MODEL_META[model_key]["target"]
    return df, target, rep


def preprocess_model_data(
    model_key: str,
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    processed_dir: Optional[Path] = None,
    db_feedback_df: Optional[pd.DataFrame] = None,
    mode: str = "default",
    synthetic_dir: Optional[Path] = None,
) -> Dict:
    """
    Build and save cleaned/engineered feature table into datasets/processed/
    WITHOUT fitting any ML model.
    """
    mode_norm = str(mode).strip().lower()
    readiness = evaluate_model_readiness(
        model_key,
        mode=mode_norm,
        cutoff_days=cutoff_days,
        synthetic_dir=synthetic_dir,
        db_feedback_df=db_feedback_df,
    )
    if not readiness["eligible_to_train"]:
        return {
            "model_key": model_key,
            "mode": mode_norm,
            "status": "SKIPPED",
            "reason": "; ".join(readiness["alerts"]) or f"Model status is {readiness['status']}.",
        }

    df, target_col, source_meta = _load_training_dataset(
        model_key,
        cutoff_days=cutoff_days,
        db_feedback_df=db_feedback_df,
        mode=mode_norm,
        synthetic_dir=synthetic_dir,
    )
    feat_info = select_available_features(df, model_key)

    pdir = Path(processed_dir) if processed_dir else PROCESSED_DIR
    pdir.mkdir(parents=True, exist_ok=True)
    out_csv = pdir / f"{model_key}_features.csv"
    keep_cols = list(dict.fromkeys(feat_info["feature_names"] + [target_col]))
    df[keep_cols].to_csv(out_csv, index=False)

    meta_out = {
        "model_key": model_key,
        "mode": mode_norm,
        "data_provenance": readiness["data_provenance"],
        "source_type": readiness["source_type"],
        "synthetic_only": readiness["synthetic_only"],
        "processed_at": _now_iso(),
        "preprocessing_version": PREPROCESSING_VERSION,
        "rows": int(len(df)),
        "target": target_col,
        "numeric_features": feat_info["numeric"],
        "categorical_features": feat_info["categorical"],
        "dropped_features": feat_info["dropped_features"],
        "excluded_sensitive_features": feat_info.get("excluded_sensitive_features", []),
        "data_fingerprint": readiness["data_fingerprint"],
        "source_meta": source_meta,
    }
    (pdir / f"{model_key}_meta.json").write_text(json.dumps(meta_out, indent=2, default=str), encoding="utf-8")
    return {
        "model_key": model_key,
        "mode": mode_norm,
        "data_provenance": readiness["data_provenance"],
        "status": "PROCESSED",
        "output_csv": str(out_csv),
        "rows": int(len(df)),
        "features": len(feat_info["feature_names"]),
    }


def _candidate_estimators(task_type: str, n_train: int, seed: int):
    """Controlled candidate algorithm & bounded hyperparameter menu adapting to dataset size."""
    from sklearn.dummy import DummyClassifier, DummyRegressor
    from sklearn.ensemble import (
        GradientBoostingRegressor,
        HistGradientBoostingClassifier,
        HistGradientBoostingRegressor,
        RandomForestClassifier,
        RandomForestRegressor,
    )
    from sklearn.linear_model import LogisticRegression, Ridge

    small = n_train < TUNING_BUDGET["small_dataset_threshold"]
    if task_type == "regression":
        baseline = ("DummyRegressor", DummyRegressor(strategy="median"), {})
        candidates = [
            ("Ridge", Ridge(random_state=seed), {"model__alpha": [0.5, 1.0, 5.0, 10.0]}),
            ("RandomForestRegressor", RandomForestRegressor(random_state=seed, n_jobs=TUNING_BUDGET["n_jobs"]),
             {"model__n_estimators": [60, 120] if small else [100, 180],
              "model__max_depth": [4, 8] if small else [6, 12, None],
              "model__min_samples_leaf": [3, 5] if small else [2, 5]}),
        ]
        if not small:
            candidates.append(
                ("HistGradientBoostingRegressor", HistGradientBoostingRegressor(random_state=seed),
                 {"model__max_depth": [4, 6], "model__learning_rate": [0.05, 0.1], "model__max_iter": [100, 180]})
            )
        else:
            candidates.append(
                ("GradientBoostingRegressor", GradientBoostingRegressor(random_state=seed),
                 {"model__max_depth": [2, 3], "model__n_estimators": [60, 100], "model__learning_rate": [0.05, 0.1]})
            )
        return baseline, candidates

    # Classification
    baseline = ("DummyClassifier", DummyClassifier(strategy="most_frequent"), {})
    candidates = [
        ("LogisticRegression", LogisticRegression(max_iter=1000, class_weight="balanced", random_state=seed),
         {"model__C": [0.25, 1.0, 4.0]}),
        ("RandomForestClassifier", RandomForestClassifier(class_weight="balanced", random_state=seed, n_jobs=TUNING_BUDGET["n_jobs"]),
         {"model__n_estimators": [80, 140] if small else [120, 200],
          "model__max_depth": [5, 10] if small else [8, 16, None],
          "model__min_samples_leaf": [3, 5] if small else [2, 5]}),
    ]
    if not small:
        candidates.append(
            ("HistGradientBoostingClassifier", HistGradientBoostingClassifier(random_state=seed),
             {"model__max_depth": [4, 8], "model__learning_rate": [0.05, 0.1], "model__max_iter": [120, 200]})
        )
    return baseline, candidates


def choose_cv_strategy(task_type: str, y_train, n_train: int, seed: int) -> Dict:
    """
    Safely select cross-validation folds by inspecting minimum class frequencies
    and sample size.

    Section 4 guarantees:
    - Never crashes StratifiedKFold when a minority class has < 2 samples.
    - Uses stratification ONLY when mathematically possible (`min_class >= 2`).
    - Provides a documented safe fallback (`KFold` or `no_cv_insufficient_samples`)
      when stratification or CV is not possible, and records the exact reason.
    - Never invents CV performance metrics when CV cannot run reliably.
    """
    desired_splits = min(TUNING_BUDGET["max_cv_splits"], max(2, n_train // 25))
    if task_type == "classification":
        counts = pd.Series(y_train).value_counts().to_dict()
        if len(counts) < 2:
            return {
                "usable": False,
                "cv": None,
                "strategy": "cannot_evaluate_single_class",
                "n_splits": 0,
                "min_class_count": int(min(counts.values())) if counts else 0,
                "class_counts": {str(k): int(v) for k, v in counts.items()},
                "cv_notes": "Training split contains fewer than 2 target classes; cannot train or cross-validate reliably.",
            }
        min_class = int(min(counts.values()))
        if min_class >= 2:
            n_splits = max(2, min(desired_splits, min_class))
            try:
                from sklearn.model_selection import StratifiedKFold
                cv_obj = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
            except ImportError:
                cv_obj = None
            return {
                "usable": True,
                "cv": cv_obj,
                "strategy": "StratifiedKFold",
                "n_splits": n_splits,
                "min_class_count": min_class,
                "class_counts": {str(k): int(v) for k, v in counts.items()},
                "cv_notes": f"Stratified {n_splits}-fold CV (minority class has {min_class} samples).",
            }
        # min_class == 1 -> Stratification is mathematically impossible!
        if n_train >= 4:
            n_splits = min(2, n_train // 2)
            try:
                from sklearn.model_selection import KFold
                cv_obj = KFold(n_splits=n_splits, shuffle=True, random_state=seed)
            except ImportError:
                cv_obj = None
            return {
                "usable": True,
                "cv": cv_obj,
                "strategy": "KFold_unstratified_fallback",
                "n_splits": n_splits,
                "min_class_count": min_class,
                "class_counts": {str(k): int(v) for k, v in counts.items()},
                "cv_notes": (
                    f"Stratified CV disabled because minority class has only {min_class} sample(s); "
                    f"fell back to unstratified {n_splits}-fold KFold. Collect more minority-class examples."
                ),
            }
        return {
            "usable": False,
            "cv": None,
            "strategy": "no_cv_insufficient_samples",
            "n_splits": 0,
            "min_class_count": min_class,
            "class_counts": {str(k): int(v) for k, v in counts.items()},
            "cv_notes": (
                f"Cross-validation impossible (n_train={n_train}, min_class={min_class}); "
                "cannot evaluate reliably without inventing metrics."
            ),
        }

    # Regression
    if n_train < 4:
        return {
            "usable": False,
            "cv": None,
            "strategy": "no_cv_insufficient_samples",
            "n_splits": 0,
            "min_class_count": None,
            "class_counts": None,
            "cv_notes": f"Too few regression training rows ({n_train}) for cross-validation.",
        }
    n_splits = max(2, min(desired_splits, n_train // 2))
    try:
        from sklearn.model_selection import KFold
        cv_obj = KFold(n_splits=n_splits, shuffle=True, random_state=seed)
    except ImportError:
        cv_obj = None
    return {
        "usable": True,
        "cv": cv_obj,
        "strategy": "KFold",
        "n_splits": n_splits,
        "min_class_count": None,
        "class_counts": None,
        "cv_notes": f"Standard {n_splits}-fold KFold regression CV.",
    }


def _extract_feature_importance(pipeline, top_k: int = 12) -> List[Dict]:
    """Extract genuine top feature importances from a fitted sklearn Pipeline (tree or linear)."""
    try:
        prep = pipeline.named_steps.get("prep")
        model = pipeline.named_steps.get("model")
        if prep is None or model is None:
            return []
        names = list(prep.get_feature_names_out())
        if hasattr(model, "feature_importances_"):
            raw = np.asarray(model.feature_importances_, dtype=float)
        elif hasattr(model, "coef_"):
            coef = np.asarray(model.coef_, dtype=float)
            raw = np.abs(coef[0] if coef.ndim > 1 else coef)
        else:
            return []
        if len(raw) != len(names) or float(raw.sum()) <= 0:
            return []
        norm = raw / float(raw.sum())
        order = np.argsort(norm)[::-1][:top_k]
        return [
            {"feature": str(names[i]).replace("num__", "").replace("cat__", ""), "importance": round(float(norm[i]), 4)}
            for i in order
            if float(norm[i]) > 0
        ]
    except Exception:
        return []


def train_model(
    model_key: str,
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    seed: int = RANDOM_SEED,
    artifacts_dir: Optional[Path] = None,
    db_feedback_df: Optional[pd.DataFrame] = None,
    mode: str = "default",
    allow_synthetic: bool = True,
    synthetic_dir: Optional[Path] = None,
) -> Dict:
    """
    Train, tune (bounded CV on training split only), evaluate on held-out test split,
    and persist one ML model into `ml/artifacts/<model_key>/` with full source provenance
    (`PUBLIC_OULAD`, `SYNTHETIC_DATA`, or `INSTITUTIONAL_REAL`), metrics, and plots.
    """
    eff_mode = "real_only" if (str(mode).strip().lower() == "real_only" or not allow_synthetic) else str(mode).strip().lower()
    try:
        import joblib
        import sklearn
        from sklearn.model_selection import GridSearchCV
        from sklearn.pipeline import Pipeline
    except ImportError as exc:
        raise ImportError(
            "Training requires scikit-learn and joblib. Run: pip install -r requirements.txt"
        ) from exc

    readiness = evaluate_model_readiness(
        model_key,
        mode=eff_mode,
        cutoff_days=cutoff_days,
        artifacts_dir=artifacts_dir,
        synthetic_dir=synthetic_dir,
        db_feedback_df=db_feedback_df,
        include_supplied_synthetic=(eff_mode != "real_only"),
    )
    if eff_mode == "real_only" and (readiness.get("synthetic_only") or readiness.get("data_provenance") == PROVENANCE_SYNTHETIC_DEMO):
        return {
            "model_key": model_key,
            "mode": eff_mode,
            "status": "PROVENANCE_BLOCKED",
            "trained": False,
            "reason": "Strict real-only training rejects SYNTHETIC_DATA records.",
        }
    if not readiness["eligible_to_train"]:
        return {
            "model_key": model_key,
            "mode": eff_mode,
            "status": readiness["status"],
            "trained": False,
            "reason": "; ".join(readiness["alerts"]) or f"Not eligible (status={readiness['status']}).",
        }

    df, target_col, source_meta = _load_training_dataset(
        model_key,
        cutoff_days=cutoff_days,
        db_feedback_df=db_feedback_df,
        mode=eff_mode,
        synthetic_dir=synthetic_dir,
    )
    feat_info = select_available_features(df, model_key)
    if not feat_info["feature_names"]:
        return {
            "model_key": model_key,
            "status": "FAILED_WITH_EXPLANATION",
            "trained": False,
            "reason": "No usable input feature columns remain after excluding missing/forbidden columns.",
        }

    train_idx, test_idx, split_info = chronological_or_group_split(df, model_key, test_ratio=0.2, seed=seed)
    X_train = prepare_feature_frame(df.loc[train_idx], feat_info["numeric"], feat_info["categorical"])
    X_test = prepare_feature_frame(df.loc[test_idx], feat_info["numeric"], feat_info["categorical"])
    y_train = df.loc[train_idx, target_col].values
    y_test = df.loc[test_idx, target_col].values

    task_type = MODEL_META[model_key]["task_type"]
    if task_type == "classification" and len(np.unique(y_train)) < 2:
        return {
            "model_key": model_key,
            "status": "INSUFFICIENT_DATA",
            "trained": False,
            "reason": "Training split contains fewer than 2 target classes; cannot train classifier honestly.",
        }

    baseline_spec, candidate_specs = _candidate_estimators(task_type, len(X_train), seed)

    # 1. Fit baseline on training split and score on test split
    base_name, base_est, _ = baseline_spec
    base_pipe = Pipeline([
        ("prep", build_sklearn_preprocessor(feat_info["numeric"], feat_info["categorical"], dense_output=True)),
        ("model", base_est),
    ])
    base_pipe.fit(X_train, y_train)
    base_pred = base_pipe.predict(X_test)
    if task_type == "regression":
        baseline_metrics = regression_metrics(y_test, base_pred)
        # For enrollment, also compute naive previous-offering lag baseline when available
        if model_key == "enrollment" and "previous_offering_enrolled" in X_test.columns:
            lag_vals = pd.to_numeric(X_test["previous_offering_enrolled"], errors="coerce")
            valid_lag = lag_vals.notna()
            if int(valid_lag.sum()) >= 5:
                lag_m = regression_metrics(np.asarray(y_test)[valid_lag.values], lag_vals[valid_lag].values)
                baseline_metrics["previous_offering_baseline_mae"] = lag_m["mae"]
                baseline_metrics["previous_offering_baseline_rmse"] = lag_m["rmse"]
        scoring = "neg_mean_absolute_error"
    else:
        base_prob = base_pipe.predict_proba(X_test)[:, 1] if hasattr(base_pipe, "predict_proba") else None
        baseline_metrics = classification_metrics(y_test, base_pred, base_prob)
        scoring = "f1"

    # 2. Select best candidate using safe CV strictly on X_train / y_train (NEVER on test set!)
    cv_info = choose_cv_strategy(task_type, y_train, len(X_train), seed)
    if not cv_info["usable"] or cv_info["cv"] is None:
        return {
            "model_key": model_key,
            "status": "INSUFFICIENT_DATA",
            "trained": False,
            "reason": cv_info["cv_notes"],
            "cv_info": {k: v for k, v in cv_info.items() if k != "cv"},
        }
    cv = cv_info["cv"]

    best_cv_score = -float("inf")
    best_name = None
    best_params = None
    best_estimator = None
    candidate_leaderboard = []

    for cname, est, grid in candidate_specs:
        pipe = Pipeline([
            ("prep", build_sklearn_preprocessor(feat_info["numeric"], feat_info["categorical"], dense_output=True)),
            ("model", est),
        ])
        search = GridSearchCV(pipe, param_grid=grid, cv=cv, scoring=scoring, n_jobs=TUNING_BUDGET["n_jobs"], refit=True)
        search.fit(X_train, y_train)
        score_val = float(search.best_score_)
        candidate_leaderboard.append({
            "algorithm": cname,
            "cv_score": round(score_val, 4),
            "best_params": search.best_params_,
        })
        if score_val > best_cv_score:
            best_cv_score = score_val
            best_name = cname
            best_params = search.best_params_
            best_estimator = search.best_estimator_

    # 3. Single honest evaluation on held-out test split
    test_pred = best_estimator.predict(X_test)
    if task_type == "regression":
        test_pred = np.clip(test_pred, 0.0, None)
        test_metrics = regression_metrics(y_test, test_pred)
        beats_baseline = test_metrics["mae"] <= baseline_metrics["mae"]
    else:
        test_prob = best_estimator.predict_proba(X_test)[:, 1] if hasattr(best_estimator, "predict_proba") else None
        test_metrics = classification_metrics(y_test, test_pred, test_prob)
        beats_baseline = (test_metrics["f1"] >= baseline_metrics["f1"])

    warnings = list(readiness.get("warnings") or [])
    if cv_info["strategy"] != ("StratifiedKFold" if task_type == "classification" else "KFold"):
        warnings.append(cv_info["cv_notes"])
    if not beats_baseline:
        warnings.append("Selected model did not outperform the simple baseline on held-out test data; review features or add more data.")

    reliability = "VALIDATED"
    if (
        readiness.get("reliability_status") == "EXPERIMENTAL_LOW_CONFIDENCE"
        or len(X_test) < 20
        or not beats_baseline
        or cv_info["strategy"] == "KFold_unstratified_fallback"
    ):
        reliability = "EXPERIMENTAL_LOW_CONFIDENCE"

    # 4. Preserve previous valid artifact for rollback, then save into ml/artifacts/<model_key>/
    root_for_mode = resolve_artifacts_root(mode=eff_mode, artifacts_dir=artifacts_dir)
    adir = root_for_mode / model_key
    adir.mkdir(parents=True, exist_ok=True)
    model_path = adir / "model.joblib"
    meta_path = adir / "metadata.json"
    if model_path.exists() and meta_path.exists():
        rb_dir = adir / "rollback"
        rb_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(model_path, rb_dir / "model.joblib")
        shutil.copy2(meta_path, rb_dir / "metadata.json")
    joblib.dump(best_estimator, model_path)
    feature_importance = _extract_feature_importance(best_estimator)

    plots = (
        save_regression_plots(y_test, test_pred, adir, MODEL_META[model_key]["title"])
        if task_type == "regression"
        else save_classification_plots(y_test, test_pred, test_prob, adir, MODEL_META[model_key]["title"])
    )

    provenance = readiness["data_provenance"]
    is_synthetic = provenance == PROVENANCE_SYNTHETIC_DEMO
    is_public_ext = provenance == PROVENANCE_PUBLIC_EXTERNAL
    trained_status = "TRAINED"
    prod_eligible = bool(provenance == PROVENANCE_INSTITUTIONAL_REAL and reliability == "VALIDATED")
    ext_val_req = bool(is_public_ext)

    trained_teacher_refs = (
        sorted(df["teacher_ref"].dropna().astype(str).unique().tolist())
        if model_key == "teacher-preference" and "teacher_ref" in df.columns
        else None
    )

    version_tag = f"{model_key}-v{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    metadata = {
        "model_key": model_key,
        "mode": eff_mode,
        "model_version": version_tag,
        "title": MODEL_META[model_key]["title"],
        "task_type": task_type,
        "target": target_col,
        "selected_algorithm": best_name,
        "selected_params": best_params,
        "baseline_algorithm": base_name,
        "candidate_leaderboard": candidate_leaderboard,
        "feature_names": feat_info["feature_names"],
        "numeric_features": feat_info["numeric"],
        "categorical_features": feat_info["categorical"],
        "dropped_features": feat_info["dropped_features"],
        "excluded_sensitive_features": feat_info.get("excluded_sensitive_features", []),
        "feature_importance": feature_importance,
        "cv_report": {k: v for k, v in cv_info.items() if k != "cv"},
        "granularity": source_meta.get("granularity"),
        "source_type": readiness["source_type"],
        "data_provenance": provenance,
        "synthetic_only": bool(is_synthetic),
        "external_domain_validation_required": bool(ext_val_req),
        "production_eligible": bool(prod_eligible),
        "dataset_files": readiness.get("dataset_files", []),
        "term_coverage": readiness.get("term_coverage"),
        "date_range": readiness.get("date_range"),
        "class_counts": readiness.get("class_counts"),
        "trained_teacher_refs": trained_teacher_refs,
        "source_attribution": source_meta.get("source_attribution", readiness["source_type"]),
        "dataset_rows": int(len(df)),
        "train_rows": int(len(X_train)),
        "test_rows": int(len(X_test)),
        "training_cutoff_days": cutoff_days if model_key == "student-risk" else None,
        "split_info": split_info,
        "metrics": test_metrics,
        "baseline_metrics": baseline_metrics,
        "beats_baseline": bool(beats_baseline),
        "training_status": trained_status,
        "reliability_status": reliability,
        "warnings": warnings,
        "plots": plots,
        "random_seed": seed,
        "preprocessing_version": PREPROCESSING_VERSION,
        "data_fingerprint": readiness["data_fingerprint"],
        "python_version": platform.python_version(),
        "sklearn_version": getattr(sklearn, "__version__", "unknown"),
        "pandas_version": pd.__version__,
        "created_at": _now_iso(),
        "artifact_file": "model.joblib",
    }
    meta_path.write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")

    # For OULAD student-risk, also save aggregate module/presentation risk summary (no student IDs!)
    if model_key == "student-risk" and test_prob is not None:
        agg_df = df.loc[test_idx, ["code_module", "code_presentation"]].copy()
        agg_df["risk_prob"] = test_prob
        agg_df["high_risk"] = (agg_df["risk_prob"] >= 0.5).astype(int)
        summary = (
            agg_df.groupby(["code_module", "code_presentation"], as_index=False)
            .agg(
                students=("risk_prob", "count"),
                high_risk_count=("high_risk", "sum"),
                mean_risk_score=("risk_prob", "mean"),
            )
        )
        summary["high_risk_pct"] = (100.0 * summary["high_risk_count"] / summary["students"].clip(lower=1)).round(1)
        summary["mean_risk_score"] = summary["mean_risk_score"].round(4)
        (adir / "aggregate_risk_summary.json").write_text(
            json.dumps({
                "generated_at": _now_iso(),
                "cutoff_days": cutoff_days,
                "model_version": version_tag,
                "data_provenance": PROVENANCE_PUBLIC_EXTERNAL,
                "external_domain_validation_required": True,
                "production_eligible": False,
                "disclaimer": (
                    "Online VLE withdrawal risk estimates from public Open University OULAD (CC BY 4.0); "
                    "external domain validation required; academic support signal only, never physical attendance or punitive."
                ),
                "groups": summary.to_dict(orient="records"),
            }, indent=2),
            encoding="utf-8",
        )

    return {"model_key": model_key, "mode": eff_mode, "status": trained_status, "trained": True, "metadata": metadata}


def train_all_ready(
    cutoff_days: int = OULAD_DEFAULT_CUTOFF_DAYS,
    seed: int = RANDOM_SEED,
    artifacts_dir: Optional[Path] = None,
    db_feedback_df: Optional[pd.DataFrame] = None,
    mode: str = "default",
    allow_synthetic: bool = True,
    synthetic_dir: Optional[Path] = None,
) -> Dict:
    """
    Fault-isolated batch training: trains every READY_TO_TRAIN model independently
    (all 4 models: OULAD + the 3 SYNTHETIC_DATA models or real institutional uploads),
    skips ineligible models with exact reasons, preserves successful artifacts if any
    model fails, and writes `training_run_log.json`.
    """
    eff_mode = "real_only" if (str(mode).strip().lower() == "real_only" or not allow_synthetic) else str(mode).strip().lower()
    summary = {"mode": eff_mode, "started_at": _now_iso(), "trained": [], "skipped": [], "failed": [], "results": {}}
    for key in MODEL_KEYS:
        try:
            res = train_model(
                key,
                cutoff_days=cutoff_days,
                seed=seed,
                artifacts_dir=artifacts_dir,
                db_feedback_df=db_feedback_df,
                mode=eff_mode,
                allow_synthetic=(eff_mode != "real_only"),
                synthetic_dir=synthetic_dir,
            )
            summary["results"][key] = res
            if res.get("trained"):
                summary["trained"].append(key)
            else:
                summary["skipped"].append({"model_key": key, "status": res.get("status"), "reason": res.get("reason")})
        except Exception as exc:
            summary["failed"].append({"model_key": key, "error": str(exc)})
            summary["results"][key] = {"model_key": key, "mode": eff_mode, "status": "FAILED_WITH_EXPLANATION", "trained": False, "reason": str(exc)}
    summary["finished_at"] = _now_iso()

    if summary["trained"] or summary["failed"]:
        try:
            root_for_mode = resolve_artifacts_root(mode=eff_mode, artifacts_dir=artifacts_dir)
            root_for_mode.mkdir(parents=True, exist_ok=True)
            log_summary = {
                "mode": summary["mode"],
                "started_at": summary["started_at"],
                "finished_at": summary["finished_at"],
                "trained": summary["trained"],
                "skipped": summary["skipped"],
                "failed": summary["failed"],
            }
            (root_for_mode / "training_run_log.json").write_text(json.dumps(log_summary, indent=2), encoding="utf-8")
        except Exception:
            pass
    return summary
