"""Runner for SilentSQL-Bench that writes verified JSON + Markdown benchmark reports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "benchmarks"))

from silentsql_bench import evaluate_silentsql_bench  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SilentSQL-Bench 260-task suite")
    parser.add_argument("--assert-btr-min", type=float, default=0.0)
    parser.add_argument("--out-json", default=str(ROOT / "benchmarks" / "silentsql_results.json"))
    args = parser.parse_args()

    res = evaluate_silentsql_bench()
    Path(args.out_json).write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res, indent=2))

    btr = res["systems"]["falsifysql_full_pipeline"]["business_truth_rate"]
    if btr < args.assert_btr_min:
        print(f"FAIL: BTR {btr:.4f} < required {args.assert_btr_min:.4f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
