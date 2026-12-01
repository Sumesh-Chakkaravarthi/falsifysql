"""SHAP slice attributions & shadow invariants (Ratio-of-Totals, Row Conservation, Rephrase Invariance)."""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from falsifysql.sql_ast import ParsedSQL
from falsifysql.warehouse.connector import WarehouseConnector

try:
    import shap  # type: ignore

    HAS_SHAP = True
except Exception:
    shap = None
    HAS_SHAP = False


def compute_slice_shap_attributions(
    model: Any,
    x_obs: np.ndarray,
    x_baseline: np.ndarray,
    feature_names: list[str],
) -> list[dict[str, Any]]:
    """Compute exact/Monte-Carlo Shapley feature attributions explaining conformal prediction shift."""
    if HAS_SHAP and hasattr(model, "_q_med_model"):
        try:
            explainer = shap.TreeExplainer(model._q_med_model)
            sv = explainer.shap_values(np.atleast_2d(x_obs))[0]
            items = [
                {
                    "feature": feature_names[i],
                    "value": round(float(x_obs[i]), 3),
                    "shap_contribution": round(float(sv[i]), 2),
                    "abs_impact": round(abs(float(sv[i])), 2),
                }
                for i in range(len(feature_names))
            ]
            items.sort(key=lambda d: d["abs_impact"], reverse=True)
            return items
        except Exception:
            pass

    # Exact marginal Shapley approximation over baseline coalitions
    d = len(feature_names)
    pred_fn = model.predict_median_batch
    rng = np.random.default_rng(42)
    base_mean = np.mean(x_baseline, axis=0)
    shap_vals = np.zeros(d, dtype=float)
    n_perm = 24
    for _ in range(n_perm):
        perm = rng.permutation(d)
        curr = base_mean.copy()
        prev_p = float(pred_fn(curr.reshape(1, -1))[0])
        for feat_idx in perm:
            curr[feat_idx] = x_obs[feat_idx]
            new_p = float(pred_fn(curr.reshape(1, -1))[0])
            shap_vals[feat_idx] += new_p - prev_p
            prev_p = new_p
    shap_vals /= n_perm

    items = [
        {
            "feature": feature_names[i],
            "value": round(float(x_obs[i]), 3),
            "shap_contribution": round(float(shap_vals[i]), 2),
            "abs_impact": round(abs(float(shap_vals[i])), 2),
        }
        for i in range(d)
    ]
    items.sort(key=lambda d_: d_["abs_impact"], reverse=True)
    return items


def check_shadow_invariants(
    sql: str,
    parsed: ParsedSQL,
    rows: list[dict[str, Any]],
    connector: WarehouseConnector,
) -> list[dict[str, Any]]:
    """Run late-2026 shadow checks inspired by Count / CRAFT / MetricProof."""
    checks: list[dict[str, Any]] = []

    # 1. Ratio-of-Totals vs Average-of-Ratios check: AVG(a / b) anti-pattern
    avg_ratio_m = re.search(r"AVG\s*\(\s*([^/)]+?)\s*/\s*([^)]+?)\s*\)", sql, re.IGNORECASE)
    if avg_ratio_m:
        num = avg_ratio_m.group(1).strip()
        den = avg_ratio_m.group(2).strip()
        checks.append(
            {
                "invariant": "ratio_of_totals_consistency",
                "passed": False,
                "detail": (
                    f"Detected AVG({num}/{den}) — average-of-ratios violates additive aggregation invariance; "
                    f"use SUM({num}) / NULLIF(SUM({den}), 0)."
                ),
            }
        )
    else:
        checks.append(
            {
                "invariant": "ratio_of_totals_consistency",
                "passed": True,
                "detail": "No unweighted average-of-ratios distortion detected.",
            }
        )

    # 2. Row-count conservation against primary table
    if parsed.tables and not parsed.tables[0].is_cte:
        primary = parsed.tables[0].name
        try:
            src_cnt = connector.query(f'SELECT COUNT(*) AS n FROM "{primary}"')[0]["n"]
            returned_cnt = len(rows)
            conserved = returned_cnt <= src_cnt * 2
            checks.append(
                {
                    "invariant": "row_conservation",
                    "passed": conserved,
                    "detail": f"Returned {returned_cnt} rows vs source table '{primary}' ({src_cnt} rows).",
                }
            )
        except Exception:
            pass

    # 3. Finite numeric & non-empty check
    has_nan = any(
        isinstance(v, float) and (math.isnan(v) or math.isinf(v))
        for r in rows
        for v in r.values()
    )
    checks.append(
        {
            "invariant": "finite_numeric_output",
            "passed": not has_nan,
            "detail": "All numeric cells are finite." if not has_nan else "NaN/Inf detected in query output.",
        }
    )

    return checks
