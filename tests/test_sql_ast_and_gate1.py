"""Tests for SQL AST parser, security isolation, and Gate 1 deterministic checks."""

from __future__ import annotations

import unittest

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.gate1.verifier import Gate1Verifier
from falsifysql.models import GateStatus
from falsifysql.sql_ast import inject_tenant_isolation, parse_sql, split_statements
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


class TestSQLASTAndGate1(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = build_enterprise_demo_db()
        cls.schema = EmpiricalSchemaProfiler().profile(cls.db)
        cls.gate1 = Gate1Verifier(FalsifyConfig())

    def test_multi_statement_injection_blocked(self) -> None:
        stmts = split_statements("SELECT ';'; COMMIT; DROP SCHEMA public CASCADE;")
        self.assertEqual(len(stmts), 3)
        verdict, _, _ = self.gate1.verify(
            "COMMIT; DROP SCHEMA public CASCADE;",
            schema=self.schema,
            connector=self.db,
        )
        self.assertEqual(verdict.status, GateStatus.FAIL)
        self.assertTrue(verdict.telemetry.get("blocked_by_security"))

    def test_blocked_udf_rejected(self) -> None:
        verdict, _, _ = self.gate1.verify(
            "SELECT pg_sleep(5), order_id FROM orders",
            schema=self.schema,
            connector=self.db,
        )
        self.assertEqual(verdict.status, GateStatus.FAIL)
        codes = {f.code for f in verdict.findings}
        self.assertIn("BLOCKED_UDF_CALL", codes)

    def test_tenant_isolation_injected_into_ast(self) -> None:
        sql = "SELECT o.region, SUM(o.amount) FROM orders o GROUP BY o.region"
        isolated = inject_tenant_isolation(
            sql,
            tenant_id="acme_corp",
            table_columns={"orders": {"order_id", "tenant_id", "region", "amount"}},
        )
        self.assertIn("o.tenant_id = 'acme_corp'", isolated)

    def test_fanout_trap_detected_on_orders_payments_join(self) -> None:
        sql = (
            "SELECT o.order_id, SUM(o.amount) AS rev "
            "FROM orders o JOIN payments p ON o.order_id = p.order_id "
            "WHERE o.order_id = 1001 GROUP BY o.order_id"
        )
        verdict, _, _ = self.gate1.verify(sql, schema=self.schema, connector=self.db)
        self.assertEqual(verdict.status, GateStatus.FAIL)
        codes = {f.code for f in verdict.findings}
        self.assertIn("FAN_OUT_TRAP", codes)

    def test_snapshot_sum_trap_detected(self) -> None:
        sql = "SELECT s.warehouse_code, SUM(s.inventory_value) FROM inventory_snapshots s GROUP BY s.warehouse_code"
        verdict, _, _ = self.gate1.verify(sql, schema=self.schema, connector=self.db)
        self.assertEqual(verdict.status, GateStatus.FAIL)
        codes = {f.code for f in verdict.findings}
        self.assertIn("SNAPSHOT_SUM_TRAP", codes)

    def test_partial_period_bias_detected(self) -> None:
        sql = (
            "SELECT SUM(CASE WHEN o.order_date BETWEEN '2026-11-01' AND '2026-11-12' THEN o.amount ELSE 0 END) AS mtd, "
            "SUM(CASE WHEN o.order_date BETWEEN '2026-10-01' AND '2026-10-31' THEN o.amount ELSE 0 END) AS oct "
            "FROM orders o WHERE o.status = 'completed'"
        )
        verdict, _, _ = self.gate1.verify(sql, schema=self.schema, connector=self.db)
        self.assertEqual(verdict.status, GateStatus.FAIL)
        codes = {f.code for f in verdict.findings}
        self.assertIn("PARTIAL_PERIOD_BIAS", codes)

    def test_fabricated_enum_literal_detected_and_suggested(self) -> None:
        sql = "SELECT o.region, SUM(o.amount) FROM orders o WHERE o.region = 'APAC' GROUP BY o.region"
        verdict, _, _ = self.gate1.verify(sql, schema=self.schema, connector=self.db)
        self.assertEqual(verdict.status, GateStatus.FAIL)
        enum_findings = [f for f in verdict.findings if f.code == "FABRICATED_FILTER_ENUM"]
        self.assertEqual(len(enum_findings), 1)
        self.assertEqual(enum_findings[0].metadata["suggested_value"], "Asia-Pacific")

    def test_clean_query_passes_gate1(self) -> None:
        sql = "SELECT o.region, SUM(o.amount) FROM orders o WHERE o.region = 'North America' AND o.status = 'completed' GROUP BY o.region"
        verdict, parsed, _ = self.gate1.verify(sql, schema=self.schema, connector=self.db, prompt="Revenue in North America")
        self.assertEqual(verdict.status, GateStatus.PASS)
        self.assertEqual(parsed.statement_type, "SELECT")


if __name__ == "__main__":
    unittest.main()
