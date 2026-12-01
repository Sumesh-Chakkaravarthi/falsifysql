"""PELT offline changepoint detection (with ruptures v1.1.10 adapter + exact DP fallback)."""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np

from falsifysql.models import RegimeBreakAlert

try:
    import ruptures as rpt  # type: ignore

    HAS_RUPTURES = True
except Exception:
    rpt = None
    HAS_RUPTURES = False


def _exact_pelt_l2(values: np.ndarray, penalty: float, min_size: int = 5) -> list[int]:
    """Pruned Exact Linear Time (PELT) L2 changepoint solver on standardized series."""
    n = len(values)
    if n < 2 * min_size:
        return []

    std = float(np.std(values))
    if std < 1e-9:
        return []
    z = (values - float(np.mean(values))) / std

    # Prefix sums for O(1) segment L2 cost evaluation
    csum = np.concatenate(([0.0], np.cumsum(z)))
    csum2 = np.concatenate(([0.0], np.cumsum(z * z)))

    def seg_cost(s: int, e: int) -> float:
        length = e - s
        if length <= 0:
            return 0.0
        s1 = csum[e] - csum[s]
        s2 = csum2[e] - csum2[s]
        return float(s2 - (s1 * s1) / length)

    F = np.full(n + 1, math.inf)
    F[0] = -penalty
    prev_cp = np.zeros(n + 1, dtype=int)
    candidates = [0]

    for t in range(min_size, n + 1):
        best_val = math.inf
        best_s = 0
        next_candidates: list[int] = []
        for s in candidates:
            if t - s < min_size:
                next_candidates.append(s)
                continue
            c = seg_cost(s, t)
            val = F[s] + c + penalty
            if val < best_val:
                best_val = val
                best_s = s
            # Pruning inequality: F(s) + C(s, t) <= F(t) holds for future t' >= t
            if F[s] + c <= best_val:
                next_candidates.append(s)
        F[t] = best_val
        prev_cp[t] = best_s
        if t >= min_size:
            next_candidates.append(t)
        candidates = next_candidates

    # Backtrack changepoints
    cps: list[int] = []
    idx = n
    while idx > 0:
        p = int(prev_cp[idx])
        if p > 0:
            cps.append(p)
        idx = p
    cps.sort()
    return cps


def detect_pelt_changepoints(
    dates: Sequence[str],
    values: Sequence[float],
    metric_name: str = "metric",
    penalty: float = 8.0,
    min_size: int = 5,
    context_store: Any = None,
) -> list[RegimeBreakAlert]:
    """Detect structural level/variance shifts in a time series using PELT."""
    if len(values) < 2 * min_size:
        return []

    arr = np.asarray(values, dtype=float)
    if HAS_RUPTURES:
        try:
            std = float(np.std(arr)) or 1.0
            normed = ((arr - float(np.mean(arr))) / std).reshape(-1, 1)
            algo = rpt.Pelt(model="l2", min_size=min_size, jump=1).fit(normed)
            bkps = [b for b in algo.predict(pen=penalty) if b < len(arr)]
        except Exception:
            bkps = _exact_pelt_l2(arr, penalty=penalty, min_size=min_size)
    else:
        bkps = _exact_pelt_l2(arr, penalty=penalty, min_size=min_size)

    alerts: list[RegimeBreakAlert] = []
    boundaries = [0] + bkps + [len(arr)]
    for i, cp in enumerate(bkps):
        left_start = boundaries[i]
        right_end = boundaries[i + 2]
        before_mean = float(np.mean(arr[left_start:cp]))
        after_mean = float(np.mean(arr[cp:right_end]))
        denom = abs(before_mean) if abs(before_mean) > 1e-9 else 1.0
        mag_pct = ((after_mean - before_mean) / denom) * 100.0
        if abs(mag_pct) < 8.0:
            continue
        cp_date = dates[cp] if cp < len(dates) else str(cp)

        note = None
        commit = None
        if context_store is not None:
            ctx = context_store.lookup_regime_context(metric_name=metric_name, around_date=cp_date)
            if ctx:
                note = ctx.get("note")
                commit = ctx.get("source_commit")

        alerts.append(
            RegimeBreakAlert(
                metric_name=metric_name,
                changepoint_index=cp,
                changepoint_date=cp_date,
                magnitude_pct=round(mag_pct, 2),
                before_mean=round(before_mean, 3),
                after_mean=round(after_mean, 3),
                context_note=note,
                source_commit=commit,
            )
        )
    return alerts
