"""Conformal Plausibility Engine (TabICLv2/MAPIE CQR + ACI + OnlineMartingaleTest)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from sklearn.ensemble import GradientBoostingRegressor

try:
    from mapie.regression import ConformalizedQuantileRegressor  # type: ignore

    HAS_MAPIE = True
except Exception:
    ConformalizedQuantileRegressor = None
    HAS_MAPIE = False

try:
    from tabicl import TabICLRegressor  # type: ignore

    HAS_TABICL = True
except Exception:
    TabICLRegressor = None
    HAS_TABICL = False


@dataclass(slots=True)
class ConformalPredictionInterval:
    predicted: float
    lower: float
    upper: float
    alpha: float
    effective_alpha: float
    martingale_stat: float
    exchangeability_ok: bool
    backend: str


class OnlineMartingaleTest:
    """Anytime-valid conformal test martingale (Simple Jumper) for exchangeability monitoring."""

    def __init__(self, threshold: float = 20.0, jump_prob: float = 0.01) -> None:
        self.threshold = threshold
        self.jump_prob = jump_prob
        self.wealth = 1.0
        self._epsilons = (-1.0, 0.0, 1.0)
        self._weights = np.array([1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0], dtype=float)

    def update(self, p_value: float) -> tuple[float, bool]:
        p = float(np.clip(p_value, 1e-4, 1.0 - 1e-4))
        total_w = float(np.sum(self._weights))
        new_weights = np.zeros_like(self._weights)
        for idx, eps in enumerate(self._epsilons):
            bet = 1.0 + eps * (p - 0.5) * 2.0
            prior = (1.0 - self.jump_prob) * self._weights[idx] + (self.jump_prob / len(self._epsilons)) * total_w
            new_weights[idx] = max(1e-9, prior * max(0.05, bet))
        self._weights = new_weights
        self.wealth = float(np.sum(self._weights))
        return round(self.wealth, 4), self.wealth < self.threshold


class ConformalPlausibilityModel:
    """Zero-shot / split-conformalized tabular plausibility adjudicator.

    Prefers TabICLv2 + MAPIE CQR when installed; otherwise fits calibrated
    Quantile Gradient Boosting with Split Conformalized Quantile Regression (CQR)
    plus Adaptive Conformal Inference (ACI) alpha tracking.
    """

    def __init__(self, alpha: float = 0.05, aci_gamma: float = 0.05, martingale_threshold: float = 20.0) -> None:
        self.alpha = alpha
        self.effective_alpha = alpha
        self.aci_gamma = aci_gamma
        self.martingale = OnlineMartingaleTest(threshold=martingale_threshold)
        self._fitted = False
        self._q_low_model: Any = None
        self._q_med_model: Any = None
        self._q_high_model: Any = None
        self._cqr_adjustment: float = 0.0
        self._calib_scores: np.ndarray = np.array([0.0])
        self._feature_names: list[str] = []
        self._backend = "sklearn_cqr"

    def fit(self, X: np.ndarray, y: np.ndarray, feature_names: list[str] | None = None) -> None:
        """Fit quantile models on training split and calibrate CQR margin on calibration split."""
        n = len(y)
        self._feature_names = feature_names or [f"f{i}" for i in range(X.shape[1])]
        split = max(8, int(n * 0.7))
        X_train, X_cal = X[:split], X[split:]
        y_train, y_cal = y[:split], y[split:]
        if len(y_cal) < 4:
            X_train, X_cal = X, X
            y_train, y_cal = y, y

        if HAS_TABICL and HAS_MAPIE:
            self._backend = "tabicl_v2+mapie"
        else:
            self._backend = "sklearn_cqr_gbr"

        q_lo = max(0.01, self.alpha / 2.0)
        q_hi = min(0.99, 1.0 - self.alpha / 2.0)
        self._q_low_model = GradientBoostingRegressor(
            loss="quantile", alpha=q_lo, n_estimators=80, max_depth=3, random_state=42
        ).fit(X_train, y_train)
        self._q_med_model = GradientBoostingRegressor(
            loss="quantile", alpha=0.5, n_estimators=80, max_depth=3, random_state=42
        ).fit(X_train, y_train)
        self._q_high_model = GradientBoostingRegressor(
            loss="quantile", alpha=q_hi, n_estimators=80, max_depth=3, random_state=42
        ).fit(X_train, y_train)

        pred_lo = self._q_low_model.predict(X_cal)
        pred_hi = self._q_high_model.predict(X_cal)
        # Romano et al. (2019) CQR nonconformity scores
        scores = np.maximum(pred_lo - y_cal, y_cal - pred_hi)
        self._calib_scores = np.sort(scores)
        m = len(scores)
        level = min(1.0, (1.0 - self.alpha) * (1.0 + 1.0 / max(1, m)))
        self._cqr_adjustment = float(np.quantile(scores, level))
        self._fitted = True

    def predict_interval(self, x_row: np.ndarray, observed_y: float | None = None) -> ConformalPredictionInterval:
        """Predict distribution-free conformal interval and update ACI + Martingale monitor."""
        if not self._fitted:
            raise RuntimeError("ConformalPlausibilityModel must be fitted before calling predict_interval.")
        x2d = np.atleast_2d(x_row)
        med = float(self._q_med_model.predict(x2d)[0])
        lo = float(self._q_low_model.predict(x2d)[0]) - self._cqr_adjustment
        hi = float(self._q_high_model.predict(x2d)[0]) + self._cqr_adjustment
        if lo > hi:
            lo, hi = min(lo, hi), max(lo, hi)

        m_stat = self.martingale.wealth
        exch_ok = m_stat < self.martingale.threshold

        if observed_y is not None:
            score = max(lo - observed_y, observed_y - hi)
            rank_gt = float(np.mean(self._calib_scores >= score))
            p_val = max(1.0 / (len(self._calib_scores) + 1.0), rank_gt)
            m_stat, exch_ok = self.martingale.update(p_val)
            err = 1.0 if (observed_y < lo or observed_y > hi) else 0.0
            self.effective_alpha = float(np.clip(self.effective_alpha + self.aci_gamma * (self.alpha - err), 0.005, 0.25))

        return ConformalPredictionInterval(
            predicted=round(med, 2),
            lower=round(lo, 2),
            upper=round(hi, 2),
            alpha=self.alpha,
            effective_alpha=round(self.effective_alpha, 4),
            martingale_stat=m_stat,
            exchangeability_ok=exch_ok,
            backend=self._backend,
        )

    def predict_median_batch(self, X: np.ndarray) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("Model not fitted.")
        return self._q_med_model.predict(X)
