"""FastMCP-compatible Dual-Transport Server (stdio JSON-RPC 2.0 + Streamable HTTP /mcp)."""

from __future__ import annotations

import json
import sys
from typing import Any

from falsifysql.gateway.pipeline import FalsifyPipeline

try:
    from fastmcp import FastMCP  # type: ignore

    HAS_FASTMCP = True
except Exception:
    FastMCP = None
    HAS_FASTMCP = False


MCP_TOOLS = [
    {
        "name": "verify_and_execute_sql",
        "description": (
            "Intercept, verify, and execute an AI-generated SQL query through FalsifySQL's 4 neurosymbolic "
            "gates (AST Security, Grain-FD/Fan-Out, Snapshot/Period/Enum, PELT/Conformal/SHAP, DoWhy Causal Refutation, and RLVR Repair)."
        ),
        "annotations": {
            "title": "Verify and Execute SQL",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Candidate SQL query to verify"},
                "prompt": {"type": "string", "description": "Original user natural-language question"},
                "tenant_id": {"type": "string", "description": "Tenant identifier for AST isolation", "default": "acme_corp"},
            },
            "required": ["sql"],
        },
    },
    {
        "name": "profile_warehouse_schema",
        "description": "Inspect live tables, inferred candidate/composite keys, snapshot tables, and empirical 1:N join multiplicities.",
        "annotations": {
            "title": "Profile Warehouse Schema",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "refresh": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "confirm_living_context_rule",
        "description": "Persist an analyst-confirmed metric synonym, regime shift note, or join rule into the Living Context Store.",
        "annotations": {
            "title": "Confirm Living Context Rule",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["regime_break", "synonym", "join_rule"]},
                "rule_key": {"type": "string"},
                "note": {"type": "string"},
                "metric_name": {"type": "string", "default": ""},
                "effective_date": {"type": "string", "default": ""},
            },
            "required": ["kind", "rule_key", "note"],
        },
    },
    {
        "name": "audit_causal_claim",
        "description": "Run DoWhy/AIPW backdoor estimation + placebo & unobserved confounder refutation before making causal claims.",
        "annotations": {
            "title": "Audit Causal Claim",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "sql": {"type": "string", "default": "SELECT discount_offered, AVG(churned) FROM subscriptions GROUP BY discount_offered"},
            },
            "required": ["prompt"],
        },
    },
]


class FalsifyMCPServer:
    """Handles MCP JSON-RPC 2.0 requests over stdio or Streamable HTTP."""

    def __init__(self, pipeline: FalsifyPipeline) -> None:
        self.pipeline = pipeline

    def handle_jsonrpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = payload.get("id")
        method = payload.get("method", "")
        params = payload.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "falsifysql-mcp", "version": "0.2.0"},
                    "capabilities": {"tools": {}},
                },
            }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            try:
                result_obj = self._dispatch_tool(tool_name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result_obj, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown MCP method: {method}"},
        }

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "verify_and_execute_sql":
            report = self.pipeline.run(
                sql=str(args.get("sql", "")),
                prompt=str(args.get("prompt", "")),
                tenant_id=args.get("tenant_id"),
            )
            return report.to_dict()

        if name == "profile_warehouse_schema":
            schema = self.pipeline.refresh_schema() if args.get("refresh") else self.pipeline.schema
            return {
                "tables": {
                    tname: {
                        "row_count": tp.row_count,
                        "primary_key_candidates": tp.primary_key_candidates,
                        "is_snapshot_table": tp.is_snapshot_table,
                        "snapshot_date_column": tp.snapshot_date_column,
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

        if name == "confirm_living_context_rule":
            return self.pipeline.context_store.confirm_rule(
                tenant_id=self.pipeline.config.tenant_id,
                kind=str(args.get("kind", "synonym")),
                rule_key=str(args.get("rule_key", "")),
                note=str(args.get("note", "")),
                metric_name=str(args.get("metric_name", "")),
                effective_date=str(args.get("effective_date", "")),
            )

        if name == "audit_causal_claim":
            _, assess = self.pipeline.gate3.verify(
                self.pipeline.connector,
                prompt=str(args.get("prompt", "")),
                sql=str(args.get("sql", "")),
            )
            from dataclasses import asdict

            return asdict(assess)

        raise ValueError(f"Unknown tool: {name}")

    def serve_stdio(self) -> None:  # pragma: no cover - interactive stdio loop
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                resp = self.handle_jsonrpc(req)
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
            except Exception as exc:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}) + "\n")
                sys.stdout.flush()
