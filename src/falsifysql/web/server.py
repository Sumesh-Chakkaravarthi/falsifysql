"""Flask server powering the FalsifySQL Interactive Control Plane & Streamable HTTP MCP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

from falsifysql.config import FalsifyConfig
from falsifysql.gateway.mcp_server import FalsifyMCPServer
from falsifysql.gateway.pipeline import FalsifyPipeline
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db

STATIC_DIR = Path(__file__).resolve().parent / "static"
BENCH_RESULTS_PATH = Path(__file__).resolve().parents[3] / "benchmarks" / "silentsql_results.json"

PRESETS = [
    {
        "id": "fanout_1001",
        "title": "1:N Fan-Out Trap ($150 -> $450)",
        "tag": "Gate 1 + RLVR",
        "severity": "critical",
        "prompt": "What is the total revenue for Order #1001 including payment installments?",
        "sql": (
            "SELECT o.order_id, SUM(o.amount) AS total_revenue\n"
            "FROM orders o\n"
            "JOIN payments p ON o.order_id = p.order_id\n"
            "WHERE o.order_id = 1001\n"
            "GROUP BY o.order_id;"
        ),
    },
    {
        "id": "snapshot_900m",
        "title": "Snapshot-Sum Overcount ($900M -> $10M)",
        "tag": "Gate 1 + Conformal",
        "severity": "critical",
        "prompt": "What is our current total inventory dollar value across warehouses?",
        "sql": (
            "SELECT s.warehouse_code, SUM(s.inventory_value) AS total_inventory_usd\n"
            "FROM inventory_snapshots s\n"
            "GROUP BY s.warehouse_code;"
        ),
    },
    {
        "id": "partial_period",
        "title": "Partial-Period Collapse (12d vs 31d)",
        "tag": "Gate 1 Temporal",
        "severity": "high",
        "prompt": "Compare November month-to-date completed revenue against October.",
        "sql": (
            "SELECT\n"
            "  SUM(CASE WHEN o.order_date BETWEEN '2026-11-01' AND '2026-11-12' THEN o.amount ELSE 0 END) AS nov_mtd,\n"
            "  SUM(CASE WHEN o.order_date BETWEEN '2026-10-01' AND '2026-10-31' THEN o.amount ELSE 0 END) AS oct_prior\n"
            "FROM orders o\n"
            "WHERE o.status = 'completed';"
        ),
    },
    {
        "id": "enum_apac",
        "title": "Fabricated Filter ('APAC' -> Zero Rows)",
        "tag": "Gate 1 Enum + Context",
        "severity": "high",
        "prompt": "Show completed net revenue for APAC.",
        "sql": (
            "SELECT o.region, SUM(o.amount) AS revenue\n"
            "FROM orders o\n"
            "WHERE o.region = 'APAC'\n"
            "GROUP BY o.region;"
        ),
    },
    {
        "id": "pelt_regime",
        "title": "PELT Regime Break (lead_score 70 -> 80)",
        "tag": "Gate 2 PELT + pgvector",
        "severity": "high",
        "prompt": "Why did qualified leads drop in late October?",
        "sql": (
            "SELECT created_date, SUM(is_qualified) AS qualified_leads\n"
            "FROM leads\n"
            "GROUP BY created_date\n"
            "ORDER BY created_date;"
        ),
    },
    {
        "id": "causal_churn",
        "title": "Causal Refutation (Discount -> Churn)",
        "tag": "Gate 3 DoWhy Placebo",
        "severity": "high",
        "prompt": "Did offering a discount cause lower churn in Q3?",
        "sql": (
            "SELECT discount_offered, AVG(churned) AS churn_rate, COUNT(*) AS accounts\n"
            "FROM subscriptions\n"
            "GROUP BY discount_offered;"
        ),
    },
    {
        "id": "abstention_nps",
        "title": "Calibrated Abstention (Missing NPS)",
        "tag": "Layer 4 REFUSE()",
        "severity": "medium",
        "prompt": "What was our customer NPS score by enterprise tier last quarter?",
        "sql": (
            "SELECT enterprise_tier, AVG(account_health_score) AS nps_proxy\n"
            "FROM subscriptions\n"
            "GROUP BY enterprise_tier;"
        ),
    },
    {
        "id": "ast_injection",
        "title": "AST Multi-Statement Injection Block",
        "tag": "Gate 1 Security",
        "severity": "critical",
        "prompt": "Run quick order cleanup check.",
        "sql": "COMMIT; DROP SCHEMA public CASCADE;",
    },
    {
        "id": "clean_verified",
        "title": "Verified Grain-Safe Query (Control)",
        "tag": "All Gates PASS",
        "severity": "safe",
        "prompt": "Show completed revenue by region for North America.",
        "sql": (
            "SELECT o.region, COUNT(*) AS order_count, ROUND(SUM(o.amount), 2) AS net_revenue\n"
            "FROM orders o\n"
            "WHERE o.region = 'North America' AND o.status = 'completed'\n"
            "GROUP BY o.region;"
        ),
    },
]


def create_app(pipeline: FalsifyPipeline | None = None) -> Flask:
    if pipeline is None:
        db = build_enterprise_demo_db()
        pipeline = FalsifyPipeline(db, FalsifyConfig())
    # Warm schema cache
    _ = pipeline.schema
    mcp_srv = FalsifyMCPServer(pipeline)

    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")

    @app.get("/")
    def index() -> Any:
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/healthz")
    def healthz() -> Any:
        return jsonify({"status": "ok", "version": "0.2.0"})

    @app.get("/api/presets")
    def get_presets() -> Any:
        return jsonify({"presets": PRESETS})

    @app.get("/api/schema")
    def get_schema() -> Any:
        schema = pipeline.schema
        return jsonify(
            {
                "tables": {
                    tname: {
                        "row_count": tp.row_count,
                        "pk_candidates": tp.primary_key_candidates,
                        "is_snapshot": tp.is_snapshot_table,
                        "snapshot_col": tp.snapshot_date_column,
                        "distinct_dates": tp.distinct_snapshot_dates,
                        "columns": {
                            cname: {
                                "dtype": cp.dtype,
                                "uniqueness": cp.uniqueness_ratio,
                                "enums": cp.low_cardinality_values,
                            }
                            for cname, cp in tp.columns.items()
                        },
                    }
                    for tname, tp in schema.tables.items()
                },
                "join_graph": [
                    {
                        "left": j.left_table,
                        "right": j.right_table,
                        "key": j.left_key,
                        "multiplicity": j.multiplicity,
                        "expansion_factor": j.expansion_factor,
                    }
                    for j in schema.join_graph
                ],
            }
        )

    @app.post("/api/verify")
    def api_verify() -> Any:
        body = request.get_json(force=True, silent=True) or {}
        sql = str(body.get("sql", ""))
        prompt = str(body.get("prompt", ""))
        tenant_id = str(body.get("tenant_id") or pipeline.config.tenant_id)
        report = pipeline.run(sql=sql, prompt=prompt, tenant_id=tenant_id)
        payload = report.to_dict()
        payload["billing"] = pipeline.billing.ledger.summary(tenant_id, pipeline.config.billing_tier)
        return jsonify(payload)

    @app.get("/api/context")
    def get_context() -> Any:
        tenant_id = request.args.get("tenant_id", pipeline.config.tenant_id)
        q = request.args.get("q", "").strip()
        rules = (
            pipeline.context_store.semantic_search(q, tenant_id=tenant_id, top_k=5)
            if q
            else pipeline.context_store.list_rules(tenant_id=tenant_id)
        )
        return jsonify({"rules": rules})

    @app.post("/api/context")
    def post_context() -> Any:
        body = request.get_json(force=True, silent=True) or {}
        saved = pipeline.context_store.confirm_rule(
            tenant_id=str(body.get("tenant_id") or pipeline.config.tenant_id),
            kind=str(body.get("kind", "synonym")),
            rule_key=str(body.get("rule_key", "custom_rule")),
            note=str(body.get("note", "")),
            metric_name=str(body.get("metric_name", "")),
            effective_date=str(body.get("effective_date", "")),
        )
        return jsonify({"saved": saved, "rules": pipeline.context_store.list_rules(pipeline.config.tenant_id)})

    @app.get("/api/benchmark")
    def get_benchmark() -> Any:
        if BENCH_RESULTS_PATH.exists():
            return jsonify(json.loads(BENCH_RESULTS_PATH.read_text(encoding="utf-8")))
        return jsonify({"error": "Run benchmarks/run_benchmarks.py first"}), 404

    @app.post("/mcp")
    def mcp_http() -> Any:
        payload = request.get_json(force=True, silent=True) or {}
        return jsonify(mcp_srv.handle_jsonrpc(payload))

    return app
