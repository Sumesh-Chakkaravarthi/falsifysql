"""Counterexample Micro-DB synthesizer & execution equivalence verifier.

Inspired by SQLoom (Nov 2026): rewards in Text-to-SQL RL get hacked when a buggy
query happens to return the right scalar on a clean or 1:1 synthetic table.
This module clones the target database and programmatically mutates it:
  - Duplicates child join rows in 1:N tables (e.g., splitting payments / adding items)
  - Appends extra snapshot_date partitions with repeated entity SKUs
so any hidden fan-out or snapshot-sum bug immediately explodes numerically.
"""

from __future__ import annotations

from typing import Any

from falsifysql.models import CounterexampleCheck
from falsifysql.warehouse.connector import SQLiteConnector


def build_counterexample_db(base: SQLiteConnector) -> SQLiteConnector:
    """Clone base DB and inject adversarial 1:N multiplicities and extra snapshot dates."""
    ce = base.clone_to_memory()
    tables = set(ce.list_tables())

    if "payments" in tables:
        # Duplicate existing payment rows with shifted PKs to expose unguarded SUM(orders.amount) joins
        ce.conn.execute(
            """
            INSERT INTO payments (payment_id, tenant_id, order_id, installment_no, paid_amount, payment_method)
            SELECT payment_id + 100000, tenant_id, order_id, installment_no + 10, paid_amount, payment_method
            FROM payments
            WHERE order_id <= 1050
            """
        )

    if "order_items" in tables:
        ce.conn.execute(
            """
            INSERT INTO order_items (item_id, tenant_id, order_id, sku, quantity, line_price)
            SELECT item_id + 100000, tenant_id, order_id, sku, quantity, line_price
            FROM order_items
            WHERE order_id <= 1050
            """
        )

    if "inventory_snapshots" in tables:
        # Add 2 synthetic future snapshot dates repeating the same inventory stock
        ce.conn.execute(
            """
            INSERT INTO inventory_snapshots (snapshot_id, tenant_id, snapshot_date, warehouse_code, sku, units_on_hand, inventory_value)
            SELECT snapshot_id + 100000, tenant_id, '2026-11-13', warehouse_code, sku, units_on_hand, inventory_value
            FROM inventory_snapshots
            WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM inventory_snapshots)
            """
        )
        ce.conn.execute(
            """
            INSERT INTO inventory_snapshots (snapshot_id, tenant_id, snapshot_date, warehouse_code, sku, units_on_hand, inventory_value)
            SELECT snapshot_id + 200000, tenant_id, '2026-11-14', warehouse_code, sku, units_on_hand, inventory_value
            FROM inventory_snapshots
            WHERE snapshot_date = '2026-11-12'
            """
        )

    ce.conn.commit()
    return ce


def _first_numeric(rows: list[dict[str, Any]]) -> float | None:
    if not rows:
        return None
    total = 0.0
    found = False
    for row in rows:
        for k, val in row.items():
            kl = k.lower()
            if kl == "id" or kl.endswith("_id") or "date" in kl:
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                total += float(val)
                found = True
    return total if found else None


def verify_against_counterexample(
    base: SQLiteConnector,
    original_sql: str,
    repaired_sql: str,
    counterexample: SQLiteConnector | None = None,
) -> CounterexampleCheck:
    """Execute original and repaired SQL against both Base DB and Counterexample Micro-DB."""
    ce = counterexample or build_counterexample_db(base)

    try:
        base_orig = base.query(original_sql, read_only=True)
    except Exception:
        base_orig = []
    try:
        ce_orig = ce.query(original_sql, read_only=True)
    except Exception:
        ce_orig = []

    try:
        base_rep = base.query(repaired_sql, read_only=True)
    except Exception:
        base_rep = []
    try:
        ce_rep = ce.query(repaired_sql, read_only=True)
    except Exception:
        ce_rep = []

    v_base_orig = _first_numeric(base_orig)
    v_ce_orig = _first_numeric(ce_orig)
    v_base_rep = _first_numeric(base_rep)
    v_ce_rep = _first_numeric(ce_rep)

    inflation_exposed = False
    if v_base_orig is not None and v_ce_orig is not None and abs(v_ce_orig - v_base_orig) > 1e-6 * max(1.0, abs(v_base_orig)):
        inflation_exposed = True

    invariant_preserved = False
    if base_rep and ce_rep:
        if v_base_rep is not None and v_ce_rep is not None:
            # Repaired parent-grain totals or latest-snapshot totals should stay invariant
            # (or reflect only legitimate latest snapshot without multi-day summation explosion).
            invariant_preserved = len(base_rep) > 0 and abs(v_ce_rep - v_base_rep) <= 0.03 * max(1.0, abs(v_base_rep))
        else:
            invariant_preserved = len(base_rep) == len(ce_rep)

    if inflation_exposed and invariant_preserved:
        expl = (
            f"Counterexample Micro-DB exposed silent inflation in original SQL "
            f"({v_base_orig:,.2f} -> {v_ce_orig:,.2f}), while repaired SQL stayed grain-invariant "
            f"({v_base_rep:,.2f} vs {v_ce_rep:,.2f})."
            if (v_base_orig is not None and v_ce_orig is not None and v_base_rep is not None and v_ce_rep is not None)
            else "Counterexample Micro-DB verified repaired query stability."
        )
    elif invariant_preserved:
        expl = "Repaired query passes Base DB and Counterexample Micro-DB invariance checks."
    else:
        expl = "Counterexample Micro-DB verification completed with non-invariant numeric delta."

    return CounterexampleCheck(
        base_original_rows=base_orig[:12],
        base_repaired_rows=base_rep[:12],
        counterexample_original_rows=ce_orig[:12],
        counterexample_repaired_rows=ce_rep[:12],
        inflation_exposed=inflation_exposed,
        invariant_preserved=invariant_preserved,
        explanation=expl,
    )
