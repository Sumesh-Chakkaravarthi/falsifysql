"""Tests for Layer 4: Silent-Bug Mutator, Counterexample Micro-DB, 4-Signal Reward, and RLVR Repair."""

from __future__ import annotations

import unittest

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.gate1.verifier import Gate1Verifier
from falsifysql.rlvr.mutator import SilentBugMutator
from falsifysql.rlvr.repair import RLVRRepairEngine
from falsifysql.rlvr.reward import RLVRRewardEvaluator
from falsifysql.rlvr.trainer import GRPOTrainConfig, run_grpo_training
from falsifysql.sql_ast import parse_sql
from falsifysql.warehouse.counterexample import build_counterexample_db, verify_against_counterexample
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


class TestRLVRAndCounterexample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = build_enterprise_demo_db()
        cls.ce = build_counterexample_db(cls.db)
        cls.schema = EmpiricalSchemaProfiler().profile(cls.db)
        cls.cfg = FalsifyConfig()
        cls.gate1 = Gate1Verifier(cls.cfg)
        cls.repair = RLVRRepairEngine(cls.cfg)
        cls.reward = RLVRRewardEvaluator(cls.cfg)

    def test_counterexample_exposes_fanout_and_verifies_cte_repair(self) -> None:
        bad_sql = "SELECT o.order_id, SUM(o.amount) AS rev FROM orders o JOIN payments p ON o.order_id = p.order_id WHERE o.order_id = 1001 GROUP BY o.order_id"
        verdict, parsed, _ = self.gate1.verify(bad_sql, self.schema, self.db)
        rep = self.repair.repair("Order 1001 revenue", bad_sql, parsed, verdict.findings, self.schema, self.db)
        self.assertTrue(rep.succeeded)
        self.assertIsNotNone(rep.repaired_sql)
        self.assertTrue(rep.counterexample_check is not None and rep.counterexample_check.inflation_exposed)
        self.assertTrue(rep.counterexample_check.invariant_preserved)
        rows = self.db.query(rep.repaired_sql)
        self.assertEqual(rows[0]["rev"], 150.0)

    def test_mutator_and_4signal_reward_separate_gold_from_buggy(self) -> None:
        mutator = SilentBugMutator()
        samples = mutator.generate_corpus()
        self.assertGreaterEqual(len(samples), 5)
        for s in samples:
            r_gold, _ = self.reward.score_rollout(
                s.gold_sql, s.gold_sql, self.schema, self.db, self.ce, prompt=s.prompt, should_abstain=s.should_abstain
            )
            r_bug, _ = self.reward.score_rollout(
                s.buggy_sql, s.gold_sql, self.schema, self.db, self.ce, prompt=s.prompt, should_abstain=s.should_abstain
            )
            self.assertGreater(r_gold, r_bug, f"Gold reward did not beat buggy for {s.sample_id}")

    def test_grpo_dry_run_validates_pipeline(self) -> None:
        summary = run_grpo_training(GRPOTrainConfig(), dry_run=True)
        self.assertEqual(summary["mode"], "dry_run_verified")
        self.assertGreater(summary["mean_gold_reward"], summary["mean_buggy_reward"])


if __name__ == "__main__":
    unittest.main()
