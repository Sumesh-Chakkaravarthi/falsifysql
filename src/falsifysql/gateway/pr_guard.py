"""GitHub Actions CI PR Guard for scanning .sql and dbt model files before merge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.gate1.verifier import Gate1Verifier
from falsifysql.models import GateStatus
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


def run_pr_guard(target_path: str | Path) -> tuple[bool, list[dict[str, Any]]]:
    """Scan SQL files under target_path and fail on Gate 1 silent-failure traps."""
    root = Path(target_path)
    sql_files = [root] if root.is_file() else sorted(root.rglob("*.sql"))
    db = build_enterprise_demo_db()
    schema = EmpiricalSchemaProfiler().profile(db)
    gate1 = Gate1Verifier(FalsifyConfig())

    results: list[dict[str, Any]] = []
    all_passed = True
    for sf in sql_files:
        text = sf.read_text(encoding="utf-8")
        verdict, _, _ = gate1.verify(text, schema=schema, connector=db, prompt="")
        passed = verdict.status != GateStatus.FAIL
        if not passed:
            all_passed = False
        results.append(
            {
                "file": str(sf),
                "status": verdict.status.value,
                "findings": [
                    {"code": f.code, "severity": f.severity, "message": f.message, "suggestion": f.suggestion}
                    for f in verdict.findings
                ],
            }
        )
    return all_passed, results
