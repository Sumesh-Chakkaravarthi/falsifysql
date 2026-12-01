"""CI gate test asserting SilentSQL-Bench 260-task performance and zero false-positive blocks."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

BENCH_DIR = Path(__file__).resolve().parents[1] / "benchmarks"
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from silentsql_bench import evaluate_silentsql_bench  # noqa: E402


class TestSilentSQLBench(unittest.TestCase):
    def test_silentsql_bench_meets_production_slo(self) -> None:
        res = evaluate_silentsql_bench()
        full = res["systems"]["falsifysql_full_pipeline"]
        raw = res["systems"]["raw_unguarded_sql"]
        self.assertEqual(res["total_adversarial_tasks"], 260)
        self.assertGreaterEqual(full["business_truth_rate"], 0.98)
        self.assertLessEqual(full["false_success_rate"], 0.02)
        self.assertEqual(res["clean_control_pass_rate"], 1.0)
        self.assertGreater(raw["false_success_rate"], 0.85)


if __name__ == "__main__":
    unittest.main()
