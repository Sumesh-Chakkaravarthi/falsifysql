"""FalsifySQL CLI entry point: verify, playground, mcp, bench, pr-guard, train-grpo, profile."""

from __future__ import annotations

import argparse
import json
import sys

from falsifysql.config import FalsifyConfig
from falsifysql.gateway.mcp_server import FalsifyMCPServer
from falsifysql.gateway.pipeline import FalsifyPipeline
from falsifysql.gateway.pr_guard import run_pr_guard
from falsifysql.rlvr.trainer import GRPOTrainConfig, run_grpo_training
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="falsifysql",
        description="FalsifySQL: Neurosymbolic SQL Verification, Conformal Plausibility & RLVR Control Plane",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # verify
    p_ver = sub.add_parser("verify", help="Verify and optionally auto-repair an AI-generated SQL query")
    p_ver.add_argument("--sql", required=True, help="SQL query to verify")
    p_ver.add_argument("--prompt", default="", help="Original user natural-language question")
    p_ver.add_argument("--tenant", default="acme_corp", help="Tenant ID for AST isolation")

    # profile
    sub.add_parser("profile", help="Print empirical Grain-FD schema profile and join multiplicities")

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run FastMCP-compatible verification gateway")
    p_mcp.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    p_mcp.add_argument("--port", type=int, default=8788)

    # playground
    p_play = sub.add_parser("playground", help="Launch interactive FalsifySQL Control Plane & Web Playground")
    p_play.add_argument("--host", default="127.0.0.1")
    p_play.add_argument("--port", type=int, default=8787)

    # pr-guard
    p_pr = sub.add_parser("pr-guard", help="Scan SQL/dbt files for silent traps in CI")
    p_pr.add_argument("path", help="File or directory containing .sql files")

    # train-grpo
    p_tr = sub.add_parser("train-grpo", help="Run or validate Unsloth + TRL GRPO/RLVR training")
    p_tr.add_argument("--dry-run", action="store_true", help="Verify corpus and 4-signal rewards without GPU")

    # bench
    p_bench = sub.add_parser("bench", help="Run SilentSQL-Bench adversarial evaluation suite")
    p_bench.add_argument("--output", default="", help="Optional path to save JSON benchmark report")

    args = parser.parse_args(argv)

    if args.command == "verify":
        db = build_enterprise_demo_db()
        pipe = FalsifyPipeline(db, FalsifyConfig(tenant_id=args.tenant))
        report = pipe.run(sql=args.sql, prompt=args.prompt, tenant_id=args.tenant)
        print(json.dumps(report.to_dict(), indent=2))
        return 0

    if args.command == "profile":
        db = build_enterprise_demo_db()
        pipe = FalsifyPipeline(db)
        schema = pipe.schema
        out = {
            "tables": {
                k: {
                    "row_count": v.row_count,
                    "pk_candidates": v.primary_key_candidates,
                    "is_snapshot": v.is_snapshot_table,
                    "snapshot_col": v.snapshot_date_column,
                }
                for k, v in schema.tables.items()
            },
            "joins": [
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
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "mcp":
        db = build_enterprise_demo_db()
        pipe = FalsifyPipeline(db)
        srv = FalsifyMCPServer(pipe)
        if args.transport == "stdio":
            srv.serve_stdio()
            return 0
        from falsifysql.web.server import create_app

        app = create_app(pipe)
        app.run(host="0.0.0.0", port=args.port, debug=False)
        return 0

    if args.command == "playground":
        from falsifysql.web.server import create_app

        app = create_app()
        print(f"FalsifySQL Control Plane running at http://{args.host}:{args.port}")
        app.run(host=args.host, port=args.port, debug=False)
        return 0

    if args.command == "pr-guard":
        ok, results = run_pr_guard(args.path)
        print(json.dumps({"all_passed": ok, "files": results}, indent=2))
        return 0 if ok else 2

    if args.command == "train-grpo":
        summary = run_grpo_training(GRPOTrainConfig(), dry_run=args.dry_run)
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "bench":
        from pathlib import Path
        import sys as _sys

        bench_dir = Path(__file__).resolve().parents[2] / "benchmarks"
        if str(bench_dir) not in _sys.path:
            _sys.path.insert(0, str(bench_dir))
        from silentsql_bench import evaluate_silentsql_bench  # type: ignore

        summary = evaluate_silentsql_bench()
        print(json.dumps(summary, indent=2))
        if args.output:
            Path(args.output).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
