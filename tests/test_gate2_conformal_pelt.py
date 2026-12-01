"""Tests for Gate 2: PELT changepoints, Conformal Plausibility (CQR/ACI/Martingale), SHAP & Invariants."""

from __future__ import annotations

import unittest

import numpy as np

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.gate2.changepoint import detect_pelt_changepoints
from falsifysql.gate2.conformal import ConformalPlausibilityModel, OnlineMartingaleTest
from falsifysql.gate2.verifier import Gate2Verifier
from falsifysql.gateway.context_store import LivingContextStore
from falsifysql.models import GateStatus
from falsifysql.sql_ast import parse_sql
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


class TestGate2ConformalAndPELT(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = build_enterprise_demo_db()
        cls.schema = EmpiricalSchemaProfiler().profile(cls.db)
        cls.ctx = LivingContextStore()
        cls.gate2 = Gate2Verifier(FalsifyConfig(), context_store=cls.ctx)

    def test_pelt_detects_step_regime_break_and_links_context(self) -> None:
        sql = "SELECT created_date, SUM(is_qualified) AS mqls FROM leads GROUP BY created_date ORDER BY created_date"
        rows = self.db.query(sql)
        verdict, plaus = self.gate2.verify(sql, parse_sql(sql), rows, self.schema, self.db, prompt="Why did leads drop?")
        self.assertEqual(verdict.status, GateStatus.FAIL)
        self.assertTrue(len(plaus.regime_alerts) >= 1)
        alert = plaus.regime_alerts[0]
        self.assertIn("2026-10", alert.changepoint_date)
        self.assertIsNotNone(alert.context_note)

    def test_conformal_cqr_coverage_and_martingale(self) -> None:
        rng = np.random.default_rng(7)
        X = rng.uniform(0, 10, size=(120, 2))
        y = 20.0 + 3.0 * X[:, 0] - 1.5 * X[:, 1] + rng.normal(0, 1.5, size=120)
        model = ConformalPlausibilityModel(alpha=0.10)
        model.fit(X[:80], y[:80], feature_names=["x0", "x1"])

        covered = 0
        for i in range(80, 120):
            pred = model.predict_interval(X[i], observed_y=float(y[i]))
            if pred.lower <= y[i] <= pred.upper:
                covered += 1
        self.assertGreaterEqual(covered / 40.0, 0.80)

        m = OnlineMartingaleTest(threshold=20.0)
        stat, ok = m.update(0.5)
        self.assertTrue(ok)
        self.assertGreater(stat, 0.0)

    def test_conformal_flags_inflated_snapshot_total(self) -> None:
        sql = "SELECT warehouse_code, SUM(inventory_value) AS total_inv FROM inventory_snapshots GROUP BY warehouse_code"
        rows = self.db.query(sql)
        verdict, plaus = self.gate2.verify(sql, parse_sql(sql), rows, self.schema, self.db)
        self.assertFalse(plaus.is_plausible)
        self.assertEqual(verdict.status, GateStatus.FAIL)

    def test_shadow_invariant_catches_avg_of_ratios(self) -> None:
        sql = "SELECT region, AVG(amount / customer_id) AS bad_ratio FROM orders GROUP BY region"
        rows = self.db.query(sql)
        verdict, plaus = self.gate2.verify(sql, parse_sql(sql), rows, self.schema, self.db)
        codes = {f.code for f in verdict.findings}
        self.assertIn("SHADOW_INVARIANT_VIOLATION", codes)
        self.assertTrue(any(not i["passed"] and i["invariant"] == "ratio_of_totals_consistency" for i in plaus.invariants_checked))


if __name__ == "__main__":
    unittest.main()
