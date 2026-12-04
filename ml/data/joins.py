"""
ml/data/joins.py - Safe multi-file join discovery, cardinality checking,
previewing, and merging.

Rules enforced (Revision 2.7):
- Never merge unrelated files merely because they have a similarly named column.
- Compute actual key overlap and cardinality (1:1, 1:N, N:1, M:N).
- Detect and block/warn on many-to-many (M:N) row expansion unless the admin
  explicitly resolves it.
- Support keeping files separate when joining is unnecessary.
"""
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from ml.data.schemas import normalize_col


def _clean_key_series(series: pd.Series) -> pd.Series:
    return series.dropna().astype(str).str.strip()


def detect_cardinality(left: pd.DataFrame, right: pd.DataFrame, left_key: str, right_key: str) -> Dict:
    """Inspect join key uniqueness, overlap, cardinality, and estimated output row count."""
    ls = _clean_key_series(left[left_key])
    rs = _clean_key_series(right[right_key])

    l_unique = ls.is_unique
    r_unique = rs.is_unique
    if l_unique and r_unique:
        card = "1:1"
    elif l_unique and not r_unique:
        card = "1:N"
    elif not l_unique and r_unique:
        card = "N:1"
    else:
        card = "M:N"

    l_set = set(ls.unique())
    r_set = set(rs.unique())
    overlap = l_set & r_set
    overlap_pct_left = round(100.0 * len(overlap) / max(1, len(l_set)), 1)
    overlap_pct_right = round(100.0 * len(overlap) / max(1, len(r_set)), 1)

    # Estimate inner-join row count without actually materialising a huge Cartesian blow-up
    l_counts = ls.value_counts()
    r_counts = rs.value_counts()
    est_inner_rows = int(sum(int(l_counts[k]) * int(r_counts[k]) for k in overlap))
    max_input = max(len(left), len(right), 1)
    expansion_ratio = round(est_inner_rows / max_input, 2)

    is_dangerous_m2m = card == "M:N" and (expansion_ratio > 1.5 or est_inner_rows > max_input * 2)
    return {
        "left_key": left_key,
        "right_key": right_key,
        "cardinality": card,
        "left_rows": int(len(left)),
        "right_rows": int(len(right)),
        "left_unique_keys": len(l_set),
        "right_unique_keys": len(r_set),
        "overlap_keys": len(overlap),
        "overlap_pct_left": overlap_pct_left,
        "overlap_pct_right": overlap_pct_right,
        "estimated_inner_rows": est_inner_rows,
        "expansion_ratio": expansion_ratio,
        "blocks_auto_join": bool(card == "M:N"),
        "is_dangerous_m2m": bool(is_dangerous_m2m),
    }


def propose_join_candidates(
    named_frames: Sequence[Tuple[str, pd.DataFrame]],
    min_overlap_pct: float = 10.0,
) -> List[Dict]:
    """Propose candidate joins across uploaded files based on normalized column names AND real key overlap."""
    proposals = []
    for i in range(len(named_frames)):
        lname, ldf = named_frames[i]
        lnorm = {normalize_col(c): c for c in ldf.columns}
        for j in range(i + 1, len(named_frames)):
            rname, rdf = named_frames[j]
            rnorm = {normalize_col(c): c for c in rdf.columns}
            shared = set(lnorm) & set(rnorm)
            for key_norm in sorted(shared):
                lcol, rcol = lnorm[key_norm], rnorm[key_norm]
                stats = detect_cardinality(ldf, rdf, lcol, rcol)
                if stats["overlap_keys"] == 0:
                    continue
                if max(stats["overlap_pct_left"], stats["overlap_pct_right"]) < min_overlap_pct:
                    continue
                warning = None
                if stats["cardinality"] == "M:N":
                    warning = (
                        f"Many-to-many join detected on '{lcol}' (estimated {stats['estimated_inner_rows']} rows, "
                        f"{stats['expansion_ratio']}x expansion). Deduplicate keys or confirm explicitly before merging."
                    )
                proposals.append({
                    "left_file": lname,
                    "right_file": rname,
                    "recommended_how": "left" if stats["cardinality"] in ("1:1", "N:1") else "inner",
                    "warning": warning,
                    **stats,
                })
    proposals.sort(key=lambda p: (-p["overlap_keys"], p["blocks_auto_join"]))
    return proposals


def safe_merge_frames(
    left: pd.DataFrame,
    right: pd.DataFrame,
    left_key: str,
    right_key: str,
    how: str = "left",
    allow_many_to_many: bool = False,
) -> Tuple[pd.DataFrame, Dict]:
    """
    Merge two DataFrames safely after verifying cardinality.
    Blocks M:N expansion unless `allow_many_to_many=True` is explicitly confirmed.
    """
    if how not in ("left", "inner", "outer"):
        raise ValueError(f"Unsupported join type '{how}'. Use 'left', 'inner', or 'outer'.")
    if left_key not in left.columns or right_key not in right.columns:
        raise ValueError(f"Join key missing: left='{left_key}', right='{right_key}'.")

    stats = detect_cardinality(left, right, left_key, right_key)
    if stats["overlap_keys"] == 0:
        raise ValueError(
            f"Zero overlapping key values between '{left_key}' and '{right_key}'. "
            "Refusing to merge unrelated tables."
        )
    if stats["cardinality"] == "M:N" and not allow_many_to_many:
        raise ValueError(
            f"Blocked many-to-many (M:N) join on '{left_key}'='{right_key}' "
            f"(would expand to ~{stats['estimated_inner_rows']} rows). "
            "Deduplicate keys or explicitly confirm M:N resolution."
        )

    lcopy = left.copy()
    rcopy = right.copy()
    lcopy["_join_key_norm"] = lcopy[left_key].astype(str).str.strip()
    rcopy["_join_key_norm"] = rcopy[right_key].astype(str).str.strip()

    # Avoid colliding duplicate columns except the join key
    overlap_cols = [c for c in rcopy.columns if c in lcopy.columns and c != "_join_key_norm"]
    if overlap_cols:
        rcopy = rcopy.rename(columns={c: f"{c}_right" for c in overlap_cols})

    merged = pd.merge(lcopy, rcopy, on="_join_key_norm", how=how)
    merged = merged.drop(columns=["_join_key_norm"])
    stats["merged_rows"] = int(len(merged))
    stats["how"] = how
    return merged, stats
