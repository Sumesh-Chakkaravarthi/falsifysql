"""Tests for Gate 3: DoWhy / AIPW Causal Backdoor Estimation & Placebo Refutation."""

from __future__ import annotations

import unittest

from falsifysql.config import FalsifyConfig
from falsifysql.gate3.verifier import Gate3Verifier
from falsifysql.models import GateStatus
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


class TestGate3Causal(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = build_enterprise_demo_db()
        cls.gate3 = Gate3Verifier(FalsifyConfig())

    def test_causal_question_triggers_and_refutes_confounded_churn_claim(self) -> None:
        verdict, assess = self.gate3.verify(
            self.db,
            prompt="Did offering a discount cause lower churn in Q3?",
            sql="SELECT discount_offered, AVG(churned) FROM subscriptions GROUP BY discount_offered",
        )
        self.assertTrue(assess.triggered)
        self.assertTrue(assess.refuted)
        self.assertEqual(verdict.status, GateStatus.FAIL)
        self.assertIsNotNone(assess.naive_diff)
        self.assertIsNotNone(assess.ate_estimate)
        # Confounded naive diff is positive (unhealthy users get discounts & churn more), while true ATE is near 0!
        self.assertGreater(abs(assess.naive_diff - assess.ate_estimate), 0.10)

    def test_non_causal_query_skips_gate3(self) -> None:
        verdict, assess = self.gate3.verify(
            self.db,
            prompt="List total revenue by region.",
            sql="SELECT region, SUM(amount) FROM orders GROUP BY region",
        )
        self.assertFalse(assess.triggered)
        self.assertEqual(verdict.status, GateStatus.SKIP)


if __name__ == "__main__":
    unittest.main()
