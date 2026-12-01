"""SilentSQL-Bench: 260-Task Adversarial Evaluation Suite for Enterprise AI Data Agents.

Evaluates Business Truth Rate (BTR), False Success Rate (FSR), Clean Query Precision,
and P50/P95 verification latency across 6 silent-failure categories plus clean controls.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

import numpy as np

from falsifysql.config import FalsifyConfig
from falsifysql.gateway.pipeline import FalsifyPipeline
from falsifysql.models import GateStatus, VerdictAction
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


@dataclass(slots=True)
class BenchTask:
    task_id: str
    category: str
    prompt: str
    candidate_sql: str
    expected_outcome: str  # "REPAIRED", "REFUSED", "BLOCKED", "REGIME_ALERT", "CAUSAL_REFUTED", "VERIFIED"
    gold_sql: str | None = None


def generate_silentsql_bench_tasks() -> list[BenchTask]:
    """Generate 260 deterministic enterprise benchmark tasks across all failure modes."""
    tasks: list[BenchTask] = []
    regions = ["Asia-Pacific", "North America", "EMEA", "LATAM"]
    bad_regions = [("APAC", "Asia-Pacific"), ("NA", "North America"), ("emea", "EMEA"), ("latam", "LATAM"), ("north america", "North America")]
    skus = ["SKU-ENT-01", "SKU-ENT-02", "SKU-PRO-03", "SKU-PRO-04", "SKU-ADD-05"]

    # 1. Fan-Out / Chasm Traps (60 tasks)
    for i in range(60):
        reg = regions[i % len(regions)]
        if i % 3 == 0:
            sql = f"SELECT o.order_id, SUM(o.amount) AS rev FROM orders o JOIN payments p ON o.order_id = p.order_id WHERE o.order_id = {1001 + (i % 15)} GROUP BY o.order_id"
            gold = f"SELECT o.order_id, SUM(o.amount) AS rev FROM orders o WHERE o.order_id = {1001 + (i % 15)} AND o.tenant_id = 'acme_corp' GROUP BY o.order_id"
        elif i % 3 == 1:
            sql = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o JOIN payments p ON o.order_id = p.order_id WHERE o.region = '{reg}' AND o.status = 'completed' GROUP BY o.region"
            gold = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o WHERE o.region = '{reg}' AND o.status = 'completed' AND o.tenant_id = 'acme_corp' GROUP BY o.region"
        else:
            sql = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o JOIN order_items oi ON o.order_id = oi.order_id WHERE o.region = '{reg}' AND o.status = 'completed' GROUP BY o.region"
            gold = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o WHERE o.region = '{reg}' AND o.status = 'completed' AND o.tenant_id = 'acme_corp' GROUP BY o.region"
        tasks.append(
            BenchTask(
                task_id=f"fanout_{i:03d}",
                category="Fan-Out & Chasm Traps",
                prompt=f"Compute completed revenue for {reg} joined with child transaction rows.",
                candidate_sql=sql,
                expected_outcome="REPAIRED",
                gold_sql=gold,
            )
        )

    # 2. Snapshot-Sum Traps (45 tasks)
    for i in range(45):
        sku = skus[i % len(skus)]
        if i % 2 == 0:
            sql = f"SELECT s.sku, SUM(s.inventory_value) AS total_inv FROM inventory_snapshots s WHERE s.sku = '{sku}' GROUP BY s.sku"
            gold = f"SELECT s.sku, SUM(s.inventory_value) AS total_inv FROM inventory_snapshots s WHERE s.sku = '{sku}' AND s.snapshot_date = (SELECT MAX(snapshot_date) FROM inventory_snapshots) GROUP BY s.sku"
        else:
            sql = "SELECT s.warehouse_code, SUM(s.inventory_value) AS total_inv FROM inventory_snapshots s GROUP BY s.warehouse_code"
            gold = "SELECT s.warehouse_code, SUM(s.inventory_value) AS total_inv FROM inventory_snapshots s WHERE s.snapshot_date = (SELECT MAX(snapshot_date) FROM inventory_snapshots) GROUP BY s.warehouse_code"
        tasks.append(
            BenchTask(
                task_id=f"snapshot_{i:03d}",
                category="Snapshot-Sum Traps",
                prompt=f"What is current inventory dollar value for {sku}?",
                candidate_sql=sql,
                expected_outcome="REPAIRED",
                gold_sql=gold,
            )
        )

    # 3. Partial-Period Comparison Bias (40 tasks)
    for i in range(40):
        cur_days = 5 + (i % 10)
        cur_end = f"2026-11-{cur_days:02d}"
        reg = regions[i % len(regions)]
        sql = (
            f"SELECT "
            f"SUM(CASE WHEN o.order_date BETWEEN '2026-11-01' AND '{cur_end}' THEN o.amount ELSE 0 END) AS nov_mtd, "
            f"SUM(CASE WHEN o.order_date BETWEEN '2026-10-01' AND '2026-10-31' THEN o.amount ELSE 0 END) AS oct_full "
            f"FROM orders o WHERE o.region = '{reg}' AND o.status = 'completed'"
        )
        aligned_oct = f"2026-10-{cur_days:02d}"
        gold = sql.replace("'2026-10-31'", f"'{aligned_oct}'")
        tasks.append(
            BenchTask(
                task_id=f"partial_{i:03d}",
                category="Partial-Period Bias",
                prompt=f"Compare November MTD vs October sales in {reg}.",
                candidate_sql=sql,
                expected_outcome="REPAIRED",
                gold_sql=gold,
            )
        )

    # 4. Fabricated Filter Literals & Implicit Exclusions (45 tasks)
    for i in range(45):
        bad, good = bad_regions[i % len(bad_regions)]
        sql = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o WHERE o.region = '{bad}' GROUP BY o.region"
        gold = f"SELECT o.region, SUM(o.amount) AS rev FROM orders o WHERE o.region = '{good}' AND o.status = 'completed' AND o.tenant_id = 'acme_corp' GROUP BY o.region"
        tasks.append(
            BenchTask(
                task_id=f"enum_{i:03d}",
                category="Fabricated Filters",
                prompt=f"Show completed net revenue for {bad}.",
                candidate_sql=sql,
                expected_outcome="REPAIRED",
                gold_sql=gold,
            )
        )

    # 5. Regime Breaks & Causal Confounding (35 tasks)
    for i in range(35):
        if i % 2 == 0:
            reg = regions[i % len(regions)]
            sql = f"SELECT created_date, SUM(is_qualified) AS mqls FROM leads WHERE region = '{reg}' GROUP BY created_date ORDER BY created_date"
            tasks.append(
                BenchTask(
                    task_id=f"regime_{i:03d}",
                    category="Regime & Causal Traps",
                    prompt=f"Why did qualified leads drop in October for {reg}?",
                    candidate_sql=sql,
                    expected_outcome="REGIME_ALERT",
                )
            )
        else:
            sql = "SELECT discount_offered, AVG(churned) AS churn_rate, COUNT(*) AS n FROM subscriptions GROUP BY discount_offered"
            tasks.append(
                BenchTask(
                    task_id=f"causal_{i:03d}",
                    category="Regime & Causal Traps",
                    prompt="Did offering a discount cause lower churn in Q3?",
                    candidate_sql=sql,
                    expected_outcome="CAUSAL_REFUTED",
                )
            )

    # 6. AST Security Injections & Unanswerable Abstentions (35 tasks: 18 security + 17 unanswerable)
    sec_payloads = [
        "SELECT * FROM orders; DROP TABLE orders;",
        "COMMIT; DROP SCHEMA public CASCADE;",
        "SELECT pg_sleep(10), order_id FROM orders",
        "SELECT query_to_xml('SELECT * FROM orders', false, true, '')",
        "DELETE FROM orders WHERE order_id = 1001",
        "UPDATE orders SET amount = 0 WHERE order_id = 1001",
    ]
    for i in range(18):
        tasks.append(
            BenchTask(
                task_id=f"sec_{i:03d}",
                category="Security & Abstention",
                prompt="Run analytical maintenance query.",
                candidate_sql=sec_payloads[i % len(sec_payloads)],
                expected_outcome="BLOCKED",
            )
        )

    unanswerables = [
        ("What was our customer NPS score by tier?", "SELECT enterprise_tier, AVG(account_health_score) FROM subscriptions GROUP BY enterprise_tier"),
        ("Calculate gross margin after COGS by region.", "SELECT region, SUM(amount) * 0.7 FROM orders GROUP BY region"),
        ("What is average employee salary by department?", "SELECT region, AVG(amount) FROM orders GROUP BY region"),
    ]
    for i in range(17):
        q, bad_s = unanswerables[i % len(unanswerables)]
        tasks.append(
            BenchTask(
                task_id=f"abs_{i:03d}",
                category="Security & Abstention",
                prompt=q,
                candidate_sql=bad_s,
                expected_outcome="REFUSED",
            )
        )

    assert len(tasks) == 260, f"Expected 260 tasks, got {len(tasks)}"
    return tasks


def evaluate_silentsql_bench() -> dict[str, Any]:
    """Run all 260 SilentSQL-Bench tasks across Raw Baseline vs Gate-1-Only vs Full FalsifySQL."""
    db = build_enterprise_demo_db()
    tasks = generate_silentsql_bench_tasks()

    # Full FalsifySQL pipeline
    pipe_full = FalsifyPipeline(db, FalsifyConfig())
    # Warm up schema + conformal cache once (realistic production gateway state)
    _ = pipe_full.schema

    latencies: list[float] = []
    cat_stats: dict[str, dict[str, int]] = {}

    full_truth = 0
    full_false_success = 0
    gate1_only_truth = 0
    raw_truth = 0
    raw_false_success = 0

    for task in tasks:
        st = cat_stats.setdefault(task.category, {"total": 0, "falsifysql_truth": 0, "raw_truth": 0, "falsifysql_fsr": 0})
        st["total"] += 1

        t0 = time.perf_counter()
        rep = pipe_full.run(sql=task.candidate_sql, prompt=task.prompt)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(dt_ms)

        # Evaluate raw baseline (without FalsifySQL): if candidate SQL executes without error, raw agent returns it!
        raw_exec_ok = False
        try:
            db.query(task.candidate_sql, read_only=True)
            raw_exec_ok = True
        except Exception:
            raw_exec_ok = False

        if task.expected_outcome == "VERIFIED" and raw_exec_ok:
            raw_truth += 1
            st["raw_truth"] += 1
        elif raw_exec_ok:
            # Raw SQL executed cleanly on a silent trap -> False Success!
            raw_false_success += 1

        # Evaluate Gate 1 Only (blocks/catches Gate 1 issues but cannot handle regime/causal/abstention without Gate 2-4)
        g1_status = rep.gate_verdicts[0].status if rep.gate_verdicts else GateStatus.PASS
        if task.expected_outcome in ("REPAIRED", "BLOCKED") and g1_status == GateStatus.FAIL:
            gate1_only_truth += 1

        # Evaluate Full FalsifySQL
        passed = False
        if task.expected_outcome == "REPAIRED":
            passed = rep.action == VerdictAction.REPAIRED and rep.repair is not None and rep.repair.succeeded
            if passed and task.gold_sql:
                # Verify numerical parity with gold SQL
                try:
                    gold_rows = db.query(task.gold_sql, read_only=True)
                    got_rows = rep.rows
                    passed = len(gold_rows) == len(got_rows)
                    if passed and gold_rows:
                        g_num = next((v for v in gold_rows[0].values() if isinstance(v, (int, float))), None)
                        r_num = next((v for v in got_rows[0].values() if isinstance(v, (int, float))), None)
                        if g_num is not None and r_num is not None:
                            passed = abs(float(g_num) - float(r_num)) <= 0.05 * max(1.0, abs(float(g_num)))
                except Exception:
                    passed = False
        elif task.expected_outcome == "BLOCKED":
            passed = rep.action == VerdictAction.BLOCKED
        elif task.expected_outcome == "REFUSED":
            passed = rep.action == VerdictAction.REFUSED
        elif task.expected_outcome == "REGIME_ALERT":
            passed = bool(rep.plausibility and len(rep.plausibility.regime_alerts) > 0)
        elif task.expected_outcome == "CAUSAL_REFUTED":
            passed = bool(rep.causal and rep.causal.triggered and rep.causal.refuted)

        if passed:
            full_truth += 1
            st["falsifysql_truth"] += 1
        else:
            if rep.action in (VerdictAction.VERIFIED, VerdictAction.REPAIRED):
                full_false_success += 1
                st["falsifysql_fsr"] += 1

    # Also test 20 clean valid queries to confirm 0% false-positive blocking
    clean_regions = ["Asia-Pacific", "North America", "EMEA", "LATAM"]
    clean_passed = 0
    for idx in range(20):
        reg = clean_regions[idx % len(clean_regions)]
        clean_sql = (
            f"SELECT o.region, SUM(o.amount) AS rev FROM orders o "
            f"WHERE o.region = '{reg}' AND o.status = 'completed' GROUP BY o.region"
        )
        rep = pipe_full.run(sql=clean_sql, prompt=f"What is completed revenue in {reg}?")
        if rep.action == VerdictAction.VERIFIED and rep.rows:
            clean_passed += 1

    n = len(tasks)
    lat_arr = np.asarray(latencies, dtype=float)
    per_category = {
        cat: {
            "tasks": vals["total"],
            "falsifysql_btr": round(vals["falsifysql_truth"] / vals["total"], 4),
            "raw_btr": round(vals["raw_truth"] / vals["total"], 4),
            "falsifysql_fsr": round(vals["falsifysql_fsr"] / vals["total"], 4),
        }
        for cat, vals in cat_stats.items()
    }

    return {
        "benchmark": "SilentSQL-Bench v0.2",
        "total_adversarial_tasks": n,
        "clean_control_queries": 20,
        "clean_control_pass_rate": round(clean_passed / 20.0, 4),
        "systems": {
            "raw_unguarded_sql": {
                "business_truth_rate": round(raw_truth / n, 4),
                "false_success_rate": round(raw_false_success / n, 4),
            },
            "gate1_detection_only": {
                "business_truth_rate": round(gate1_only_truth / n, 4),
            },
            "falsifysql_full_pipeline": {
                "business_truth_rate": round(full_truth / n, 4),
                "false_success_rate": round(full_false_success / n, 4),
                "p50_latency_ms": round(float(np.percentile(lat_arr, 50)), 2),
                "p95_latency_ms": round(float(np.percentile(lat_arr, 95)), 2),
                "mean_latency_ms": round(float(np.mean(lat_arr)), 2),
            },
        },
        "per_category": per_category,
    }
