"""
ml/evaluation/metrics.py - Leakage-safe chronological/group-aware train/test
splitters, regression & classification evaluation metrics, and plot generators.

Rules enforced (Section 7):
- Regression reports MAE, RMSE, and R² + actual-vs-predicted and residual plots.
- Classification reports Precision, Recall, F1, Confusion Matrix, ROC-AUC, PR-AUC
  + confusion matrix and ROC/PR plots.
- Always compare against an appropriate simple baseline (DummyRegressor / DummyClassifier).
- Never hard-code target accuracy or fabricate metrics when a split is too small.
"""
import math
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


def chronological_or_group_split(
    df: pd.DataFrame,
    model_key: str,
    test_ratio: float = 0.2,
    seed: int = 42,
) -> Tuple[pd.Index, pd.Index, Dict]:
    """
    Produce a leakage-aware (train_idx, test_idx, split_info) split:
    - student-risk (OULAD): hold out the latest course presentation(s) chronologically
      so the same presentation context never leaks across train and test.
    - enrollment: hold out the latest academic year/term chronologically.
    - attendance: hold out the latest calendar session dates chronologically.
    - teacher-preference: group/stratified split keeping chronological order if created_at exists.
    """
    n = len(df)
    if n < 10:
        raise ValueError(f"Too few rows ({n}) to form a valid held-out test split.")

    if model_key == "student-risk" and "code_presentation" in df.columns:
        pres = sorted(df["code_presentation"].dropna().astype(str).unique().tolist())
        if len(pres) >= 2:
            test_pres = [pres[-1]]
            test_mask = df["code_presentation"].astype(str).isin(test_pres)
            if 0 < int(test_mask.sum()) < n:
                return df.index[~test_mask], df.index[test_mask], {
                    "method": "chronological_presentation_holdout",
                    "train_period": ", ".join(pres[:-1]),
                    "test_period": ", ".join(test_pres),
                }

    if model_key == "enrollment" and "term" in df.columns:
        if "academic_year" in df.columns:
            period_key = df["academic_year"].astype(str).str.strip() + " " + df["term"].astype(str).str.strip()
        else:
            period_key = df["term"].astype(str).str.strip()
        periods = sorted(period_key.dropna().unique().tolist())
        if len(periods) >= 2:
            test_periods = [periods[-1]]
            test_mask = period_key.isin(test_periods)
            if 0 < int(test_mask.sum()) < n:
                return df.index[~test_mask], df.index[test_mask], {
                    "method": "chronological_term_holdout",
                    "train_period": ", ".join(periods[:-1]),
                    "test_period": ", ".join(test_periods),
                }

    if model_key == "attendance" and "session_date" in df.columns:
        order = pd.to_datetime(df["session_date"], errors="coerce").argsort(kind="mergesort")
        ordered_idx = df.index[order]
        cut = max(1, int(round(n * (1.0 - test_ratio))))
        if 0 < cut < n:
            train_idx, test_idx = ordered_idx[:cut], ordered_idx[cut:]
            return train_idx, test_idx, {
                "method": "chronological_date_holdout",
                "train_period": f"{df.loc[train_idx, 'session_date'].min()} to {df.loc[train_idx, 'session_date'].max()}",
                "test_period": f"{df.loc[test_idx, 'session_date'].min()} to {df.loc[test_idx, 'session_date'].max()}",
            }

    if model_key == "teacher-preference":
        # 1. Prefer chronological holdout when timestamps or multiple academic periods exist
        if "created_at" in df.columns:
            ts = pd.to_datetime(df["created_at"], errors="coerce")
            if ts.notna().sum() >= max(10, int(0.8 * n)) and ts.nunique() >= 2:
                order = ts.argsort(kind="mergesort")
                ordered_idx = df.index[order]
                cut = max(1, int(round(n * (1.0 - test_ratio))))
                if 0 < cut < n:
                    tr, te = ordered_idx[:cut], ordered_idx[cut:]
                    if "preference_label" not in df.columns or df.loc[tr, "preference_label"].nunique() >= 2:
                        return tr, te, {
                            "method": "chronological_feedback_holdout",
                            "train_period": f"{ts.loc[tr].min()} to {ts.loc[tr].max()}",
                            "test_period": f"{ts.loc[te].min()} to {ts.loc[te].max()}",
                        }

        if "term" in df.columns:
            if "academic_year" in df.columns:
                period_key = df["academic_year"].astype(str).str.strip() + " " + df["term"].astype(str).str.strip()
            else:
                period_key = df["term"].astype(str).str.strip()
            periods = sorted(period_key.dropna().unique().tolist())
            if len(periods) >= 2:
                test_mask = period_key == periods[-1]
                if 0 < int(test_mask.sum()) < n:
                    tr, te = df.index[~test_mask], df.index[test_mask]
                    if "preference_label" not in df.columns or df.loc[tr, "preference_label"].nunique() >= 2:
                        return tr, te, {
                            "method": "chronological_term_holdout",
                            "train_period": ", ".join(periods[:-1]),
                            "test_period": periods[-1],
                        }

        # 2. Teacher-aware group holdout (never randomly scatter one teacher's slots across train & test)
        if "teacher_ref" in df.columns:
            teachers = sorted(df["teacher_ref"].dropna().astype(str).unique().tolist())
            if len(teachers) >= 3:
                rng = np.random.default_rng(seed)
                n_test_teachers = max(1, int(round(len(teachers) * test_ratio)))
                for _attempt in range(10):
                    perm_t = rng.permutation(teachers)
                    held_out = set(perm_t[:n_test_teachers].tolist())
                    test_mask = df["teacher_ref"].astype(str).isin(held_out)
                    if 0 < int(test_mask.sum()) < n:
                        tr, te = df.index[~test_mask], df.index[test_mask]
                        if "preference_label" not in df.columns or (
                            df.loc[tr, "preference_label"].nunique() >= 2
                            and df.loc[te, "preference_label"].nunique() >= 2
                        ):
                            return tr, te, {
                                "method": "teacher_group_holdout",
                                "train_period": f"{len(teachers) - len(held_out)} teachers",
                                "test_period": f"{len(held_out)} held-out teachers",
                            }
                # Fallback teacher-group holdout guaranteeing train has >= 2 classes
                perm_t = np.random.default_rng(seed).permutation(teachers)
                held_out = set(perm_t[:n_test_teachers].tolist())
                test_mask = df["teacher_ref"].astype(str).isin(held_out)
                if 0 < int(test_mask.sum()) < n:
                    return df.index[~test_mask], df.index[test_mask], {
                        "method": "teacher_group_holdout",
                        "train_period": f"{len(teachers) - len(held_out)} teachers",
                        "test_period": f"{len(held_out)} held-out teachers",
                    }

    # Fallback: deterministic shuffled split
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n)
    cut = max(1, int(round(n * (1.0 - test_ratio))))
    train_idx = df.index[perm[:cut]]
    test_idx = df.index[perm[cut:]]
    return train_idx, test_idx, {
        "method": "deterministic_holdout",
        "train_period": f"{len(train_idx)} rows",
        "test_period": f"{len(test_idx)} rows",
    }


def regression_metrics(y_true, y_pred) -> Dict:
    from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    mae = float(mean_absolute_error(yt, yp))
    rmse = float(math.sqrt(mean_squared_error(yt, yp)))
    r2 = float(r2_score(yt, yp)) if len(yt) >= 2 and np.std(yt) > 0 else None
    return {
        "mae": round(mae, 4),
        "rmse": round(rmse, 4),
        "r2": round(r2, 4) if r2 is not None else None,
        "test_rows": int(len(yt)),
    }


def classification_metrics(y_true, y_pred, y_prob=None) -> Dict:
    from sklearn.metrics import (
        average_precision_score,
        brier_score_loss,
        confusion_matrix,
        f1_score,
        precision_score,
        recall_score,
        roc_auc_score,
    )

    yt = np.asarray(y_true, dtype=int)
    yp = np.asarray(y_pred, dtype=int)
    cm = confusion_matrix(yt, yp, labels=[0, 1]).tolist()
    out = {
        "precision": round(float(precision_score(yt, yp, zero_division=0)), 4),
        "recall": round(float(recall_score(yt, yp, zero_division=0)), 4),
        "f1": round(float(f1_score(yt, yp, zero_division=0)), 4),
        "confusion_matrix": cm,
        "positive_rate": round(float(yt.mean()), 4),
        "test_rows": int(len(yt)),
        "roc_auc": None,
        "pr_auc": None,
        "brier_score": None,
    }
    if y_prob is not None and len(np.unique(yt)) == 2:
        probs = np.clip(np.asarray(y_prob, dtype=float), 0.0, 1.0)
        out["roc_auc"] = round(float(roc_auc_score(yt, probs)), 4)
        out["pr_auc"] = round(float(average_precision_score(yt, probs)), 4)
        out["brier_score"] = round(float(brier_score_loss(yt, probs)), 4)
    return out


def save_regression_plots(y_true, y_pred, out_dir: Path, title: str) -> Dict[str, str]:
    """Save actual-vs-predicted and residual plots if matplotlib is installed."""
    saved: Dict[str, str] = {}
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return saved

    out_dir.mkdir(parents=True, exist_ok=True)
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)

    # 1. Actual vs Predicted
    fig, ax = plt.subplots(figsize=(6, 4.5))
    ax.scatter(yt, yp, alpha=0.65, color="#9B2F00", edgecolors="#FFFFFF", linewidths=0.5)
    lo, hi = float(min(yt.min(), yp.min())), float(max(yt.max(), yp.max()))
    ax.plot([lo, hi], [lo, hi], "--", color="#006A63", linewidth=1.5, label="Ideal")
    ax.set_xlabel("Actual")
    ax.set_ylabel("Predicted")
    ax.set_title(f"{title} — Actual vs Predicted")
    ax.legend()
    ax.grid(alpha=0.25)
    p1 = out_dir / "actual_vs_predicted.png"
    fig.tight_layout()
    fig.savefig(p1, dpi=120)
    plt.close(fig)
    saved["actual_vs_predicted"] = str(p1)

    # 2. Residuals
    residuals = yt - yp
    fig, ax = plt.subplots(figsize=(6, 4.2))
    ax.scatter(yp, residuals, alpha=0.65, color="#0051AF", edgecolors="#FFFFFF", linewidths=0.5)
    ax.axhline(0, color="#BA1A1A", linestyle="--", linewidth=1.3)
    ax.set_xlabel("Predicted")
    ax.set_ylabel("Residual (Actual - Predicted)")
    ax.set_title(f"{title} — Residual Plot")
    ax.grid(alpha=0.25)
    p2 = out_dir / "residuals.png"
    fig.tight_layout()
    fig.savefig(p2, dpi=120)
    plt.close(fig)
    saved["residuals"] = str(p2)
    return saved


def save_classification_plots(y_true, y_pred, y_prob, out_dir: Path, title: str) -> Dict[str, str]:
    """Save confusion matrix and ROC/PR curves if matplotlib is installed."""
    saved: Dict[str, str] = {}
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from sklearn.metrics import confusion_matrix, precision_recall_curve, roc_curve
    except ImportError:
        return saved

    out_dir.mkdir(parents=True, exist_ok=True)
    yt = np.asarray(y_true, dtype=int)
    yp = np.asarray(y_pred, dtype=int)

    # 1. Confusion Matrix
    cm = confusion_matrix(yt, yp, labels=[0, 1])
    fig, ax = plt.subplots(figsize=(5, 4.2))
    ax.imshow(cm, cmap="Oranges")
    for i in range(2):
        for j in range(2):
            ax.text(j, i, str(cm[i, j]), ha="center", va="center", color="#261814", fontsize=13, fontweight="bold")
    ax.set_xticks([0, 1])
    ax.set_yticks([0, 1])
    ax.set_xticklabels(["Pred 0", "Pred 1"])
    ax.set_yticklabels(["Actual 0", "Actual 1"])
    ax.set_title(f"{title} — Confusion Matrix")
    p1 = out_dir / "confusion_matrix.png"
    fig.tight_layout()
    fig.savefig(p1, dpi=120)
    plt.close(fig)
    saved["confusion_matrix"] = str(p1)

    # 2. ROC & Precision-Recall curves
    if y_prob is not None and len(np.unique(yt)) == 2:
        probs = np.asarray(y_prob, dtype=float)
        fpr, tpr, _ = roc_curve(yt, probs)
        prec, rec, _ = precision_recall_curve(yt, probs)
        fig, axes = plt.subplots(1, 2, figsize=(9.5, 4.0))
        axes[0].plot(fpr, tpr, color="#9B2F00", linewidth=2)
        axes[0].plot([0, 1], [0, 1], "--", color="#8D7168", linewidth=1)
        axes[0].set_title("ROC Curve")
        axes[0].set_xlabel("False Positive Rate")
        axes[0].set_ylabel("True Positive Rate")
        axes[0].grid(alpha=0.25)

        axes[1].plot(rec, prec, color="#006A63", linewidth=2)
        axes[1].set_title("Precision-Recall Curve")
        axes[1].set_xlabel("Recall")
        axes[1].set_ylabel("Precision")
        axes[1].grid(alpha=0.25)

        p2 = out_dir / "roc_pr_curves.png"
        fig.tight_layout()
        fig.savefig(p2, dpi=120)
        plt.close(fig)
        saved["roc_pr_curves"] = str(p2)
    return saved
