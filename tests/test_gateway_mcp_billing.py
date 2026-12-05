"""Tests for Layer 5: FalsifyPipeline, FastMCP JSON-RPC Server, Living Context Store, Billing, PR Guard & Web UI."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from falsifysql.gateway.mcp_server import FalsifyMCPServer
from falsifysql.gateway.pipeline import FalsifyPipeline
from falsifysql.gateway.pr_guard import run_pr_guard
from falsifysql.models import VerdictAction
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db
from falsifysql.web.server import create_app


class TestGatewayMCPBillingAndWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = build_enterprise_demo_db()
        cls.pipe = FalsifyPipeline(cls.db)
        cls.mcp = FalsifyMCPServer(cls.pipe)
        cls.app = create_app(cls.pipe)
        cls.client = cls.app.test_client()

    def test_end_to_end_pipeline_repairs_snapshot_sum_and_records_billing(self) -> None:
        sql = "SELECT warehouse_code, SUM(inventory_value) AS inv FROM inventory_snapshots GROUP BY warehouse_code"
        rep = self.pipe.run(sql=sql, prompt="Current inventory value by warehouse")
        self.assertEqual(rep.action, VerdictAction.REPAIRED)
        self.assertIsNotNone(rep.receipt)
        self.assertGreater(rep.raw_vs_verified_delta["inflation_multiplier"], 50.0)
        summary = self.pipe.billing.ledger.summary("acme_corp", self.pipe.config.billing_tier)
        self.assertGreaterEqual(summary["verified_queries_used"], 1)

    def test_mcp_jsonrpc_list_and_verify_tool(self) -> None:
        list_resp = self.mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = list_resp["result"]["tools"]
        self.assertEqual(len(tools), 4)
        required_hints = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        for tool in tools:
            ann = tool.get("annotations")
            self.assertIsInstance(ann, dict, f"{tool['name']} missing annotations")
            for hint in required_hints:
                self.assertIn(hint, ann, f"{tool['name']} missing {hint}")
                self.assertIsInstance(ann[hint], bool, f"{tool['name']}.{hint} must be bool")

        call_resp = self.mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "verify_and_execute_sql",
                    "arguments": {
                        "sql": "SELECT o.order_id, SUM(o.amount) AS rev FROM orders o JOIN payments p ON o.order_id = p.order_id WHERE o.order_id = 1001 GROUP BY o.order_id",
                        "prompt": "Order 1001 revenue",
                    },
                },
            }
        )
        self.assertFalse(call_resp["result"]["isError"])
        self.assertIn("REPAIRED", call_resp["result"]["content"][0]["text"])

    def test_mcp_profile_warehouse_schema_tool(self) -> None:
        resp = self.mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "profile_warehouse_schema",
                    "arguments": {"refresh": False},
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        text = resp["result"]["content"][0]["text"]
        self.assertIn("orders", text)
        self.assertIn("join_graph", text)

    def test_mcp_confirm_living_context_rule_tool(self) -> None:
        resp = self.mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "confirm_living_context_rule",
                    "arguments": {
                        "kind": "synonym",
                        "rule_key": "MQL",
                        "note": "MQL maps to leads.is_qualified = 1",
                        "metric_name": "qualified_leads",
                        "effective_date": "2026-10-15",
                    },
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        self.assertIn("MQL", resp["result"]["content"][0]["text"])

    def test_mcp_audit_causal_claim_tool(self) -> None:
        resp = self.mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "audit_causal_claim",
                    "arguments": {
                        "prompt": "Did offering a discount cause lower churn in Q3?",
                        "sql": "SELECT discount_offered, AVG(churned) FROM subscriptions GROUP BY discount_offered",
                    },
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        text = resp["result"]["content"][0]["text"]
        self.assertIn('"refuted": true', text)

    def test_pr_guard_catches_bad_sql_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad_model.sql"
            bad.write_text("SELECT o.region, SUM(o.amount) FROM orders o JOIN payments p ON o.order_id = p.order_id GROUP BY o.region", encoding="utf-8")
            ok, results = run_pr_guard(td)
            self.assertFalse(ok)
            self.assertEqual(results[0]["status"], "FAIL")

    def test_web_playground_endpoints(self) -> None:
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/api/presets").status_code, 200)
        self.assertEqual(self.client.get("/api/schema").status_code, 200)
        v_resp = self.client.post(
            "/api/verify",
            json={"sql": "SELECT region, SUM(amount) FROM orders WHERE region = 'APAC' GROUP BY region", "prompt": "APAC revenue"},
        )
        self.assertEqual(v_resp.status_code, 200)
        data = v_resp.get_json()
        self.assertEqual(data["action"], "REPAIRED")


if __name__ == "__main__":
    unittest.main()
