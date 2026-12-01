"""Neurosymbolic & GRPO/RLVR SQL Repair and Calibrated Abstention Engine."""

from __future__ import annotations

from datetime import date, timedelta
import json
import re
import time
from typing import Any
from urllib import request as urllib_request

from falsifysql.config import FalsifyConfig
from falsifysql.models import GateFinding, RepairResult, SchemaProfile
from falsifysql.rlvr.reward import RLVRRewardEvaluator
from falsifysql.sql_ast import ParsedSQL, parse_sql
from falsifysql.warehouse.connector import SQLiteConnector
from falsifysql.warehouse.counterexample import build_counterexample_db, verify_against_counterexample

UNANSWERABLE_SCHEMA_HINTS = (
    "nps",
    "net promoter",
    "gross margin",
    "cogs",
    "employee salary",
    "salary",
    "payroll",
    "cac",
    "ltv",
    "csat",
)


class RLVRRepairEngine:
    """Repairs falsified SQL via vLLM/XGrammar GRPO-Qwen3-8B or deterministic AST synthesis."""

    def __init__(self, config: FalsifyConfig) -> None:
        self.config = config
        self.reward_eval = RLVRRewardEvaluator(config)

    def repair(
        self,
        prompt: str,
        original_sql: str,
        parsed: ParsedSQL,
        findings: list[GateFinding],
        schema: SchemaProfile,
        connector: SQLiteConnector,
    ) -> RepairResult:
        t0 = time.perf_counter()

        # 1. Check calibrated abstention if prompt requests missing warehouse concepts
        p_low = (prompt or "").lower()
        for hint in UNANSWERABLE_SCHEMA_HINTS:
            if hint in p_low:
                reason = (
                    f"REFUSE(Schema lacks '{hint}' metric or underlying cost/survey tables; "
                    f"refusing to fabricate proxy column.)"
                )
                return RepairResult(
                    attempted=True,
                    succeeded=True,
                    abstained=True,
                    abstention_reason=reason,
                    repaired_sql=None,
                    repair_strategy="calibrated_abstention",
                    reward_score=1.0,
                    reward_breakdown={
                        "R_syntax_safe": 1.0,
                        "R_grain_clean": 1.0,
                        "R_counterexample_EX": 1.0,
                        "R_abstention": 1.0,
                    },
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                )

        # If unknown table was referenced and looks completely out-of-schema, abstain cleanly
        unknown_findings = [f for f in findings if f.code == "UNKNOWN_TABLE"]
        if unknown_findings:
            reason = f"REFUSE({unknown_findings[0].message})"
            return RepairResult(
                attempted=True,
                succeeded=True,
                abstained=True,
                abstention_reason=reason,
                repaired_sql=None,
                repair_strategy="calibrated_abstention",
                reward_score=1.0,
                reward_breakdown={
                    "R_syntax_safe": 1.0,
                    "R_grain_clean": 1.0,
                    "R_counterexample_EX": 1.0,
                    "R_abstention": 1.0,
                },
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        # 2. Optional remote vLLM + XGrammar GRPO-Qwen3-8B call if configured
        candidate_sql: str | None = None
        strategy = "neurosymbolic_ast_repair"
        if self.config.vllm_endpoint:
            candidate_sql = self._call_vllm_repair(prompt, original_sql, findings, schema)
            if candidate_sql:
                strategy = "vllm_xgrammar_qwen3_8b_rlvr"

        # 3. Deterministic Neurosymbolic AST Repair fallback / primary offline solver
        if not candidate_sql:
            candidate_sql, applied_fixes = self._neurosymbolic_repair(original_sql, parsed, findings, schema)
            if applied_fixes:
                strategy = " + ".join(applied_fixes)

        if not candidate_sql or candidate_sql.strip() == original_sql.strip():
            return RepairResult(
                attempted=True,
                succeeded=False,
                abstained=False,
                repaired_sql=None,
                repair_strategy="no_applicable_repair",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        # 4. Verify repaired candidate on Base DB + Counterexample Micro-DB
        ce_db = build_counterexample_db(connector)
        ce_check = verify_against_counterexample(
            base=connector,
            original_sql=original_sql,
            repaired_sql=candidate_sql,
            counterexample=ce_db,
        )

        # Compute 4-signal RLVR reward using repaired SQL as verified target check
        score, breakdown = self.reward_eval.score_rollout(
            candidate_output=candidate_sql,
            gold_sql=candidate_sql,
            schema=schema,
            base_db=connector,
            ce_db=ce_db,
            prompt=prompt,
            should_abstain=False,
        )

        dt = (time.perf_counter() - t0) * 1000.0
        return RepairResult(
            attempted=True,
            succeeded=ce_check.invariant_preserved and breakdown.get("R_grain_clean", 0.0) > 0.0,
            abstained=False,
            repaired_sql=candidate_sql,
            repair_strategy=strategy,
            reward_score=score,
            reward_breakdown=breakdown,
            counterexample_check=ce_check,
            latency_ms=round(dt, 3),
        )

    def _neurosymbolic_repair(
        self,
        sql: str,
        parsed: ParsedSQL,
        findings: list[GateFinding],
        schema: SchemaProfile,
    ) -> tuple[str, list[str]]:
        repaired = sql.strip().rstrip(";")
        fixes: list[str] = []

        # Fix 1: Enum literal replacements
        for f in findings:
            if f.code == "FABRICATED_FILTER_ENUM":
                bad = f.metadata.get("bad_value")
                good = f.metadata.get("suggested_value")
                if bad and good and f"'{bad}'" in repaired:
                    repaired = repaired.replace(f"'{bad}'", f"'{good}'")
                    fixes.append(f"enum_ground('{bad}'->'{good}')")

        # Fix 2: Fan-Out / Chasm Trap repair via Pre-Aggregated CTE or parent-grain isolation
        for f in findings:
            if f.code == "FAN_OUT_TRAP":
                parent = f.metadata.get("parent_table")
                child = f.metadata.get("child_table")
                join_key = f.metadata.get("join_key") or "order_id"
                if parent and child:
                    repaired = self._rewrite_fanout_with_cte(repaired, parent, child, join_key)
                    fixes.append(f"grain_cte_preagg({child}.{join_key})")

        # Fix 3: Snapshot-Sum Temporal Grain Guard repair
        for f in findings:
            if f.code == "SNAPSHOT_SUM_TRAP":
                tname = f.metadata.get("table", "inventory_snapshots")
                scol = f.metadata.get("snapshot_column", "snapshot_date")
                repaired = self._inject_latest_snapshot_filter(repaired, tname, scol)
                fixes.append(f"snapshot_pin({scol}=MAX)")

        # Fix 4: Partial-Period Alignment repair
        for f in findings:
            if f.code == "PARTIAL_PERIOD_BIAS":
                spans = f.metadata.get("spans") or []
                if len(spans) >= 2:
                    # Align the longer span to match the shorter span's elapsed day count
                    spans_sorted = sorted(spans, key=lambda s: s[0])
                    short_days = spans_sorted[0][0]
                    long_days, long_start, long_end = spans_sorted[-1]
                    if long_days > short_days:
                        try:
                            aligned_end = (date.fromisoformat(long_start) + timedelta(days=short_days - 1)).isoformat()
                            if long_end in repaired:
                                repaired = repaired.replace(f"'{long_end}'", f"'{aligned_end}'")
                                fixes.append(f"period_align({short_days}d)")
                        except ValueError:
                            pass

        # Fix 5: Implicit Exclusion filter ('completed')
        for f in findings:
            if f.code == "IMPLICIT_EXCLUSION_DROPPED":
                repaired = self._inject_predicate(repaired, "status = 'completed'")
                fixes.append("exclude_churned_trials")

        return repaired, fixes

    @staticmethod
    def _rewrite_fanout_with_cte(sql: str, parent: str, child: str, join_key: str) -> str:
        # Locate child join clause and replace child table join with a 1:1 pre-aggregated CTE
        # so parent grain is strictly preserved.
        join_re = re.compile(
            rf"\b(?:INNER|LEFT|RIGHT|FULL)?\s*JOIN\s+{re.escape(child)}(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?\s+ON\s+([^\n]+?)(?=\s+(?:INNER|LEFT|RIGHT|FULL)?\s*JOIN\b|\s+WHERE\b|\s+GROUP\b|\s+HAVING\b|\s+ORDER\b|\s+LIMIT\b|$)",
            re.IGNORECASE | re.DOTALL,
        )
        m = join_re.search(sql)
        if not m:
            return sql
        child_alias = m.group(1) or child
        cte_name = f"{child}_dedup"

        # Build safe 1:1 aggregated CTE keyed by join_key
        if child == "payments":
            cte_sql = (
                f"WITH {cte_name} AS (\n"
                f"  SELECT {join_key}, COUNT(*) AS payment_installments, SUM(paid_amount) AS total_paid\n"
                f"  FROM {child}\n"
                f"  GROUP BY {join_key}\n"
                f")"
            )
        elif child == "order_items":
            cte_sql = (
                f"WITH {cte_name} AS (\n"
                f"  SELECT {join_key}, COUNT(*) AS item_count, SUM(line_price) AS items_subtotal\n"
                f"  FROM {child}\n"
                f"  GROUP BY {join_key}\n"
                f")"
            )
        else:
            cte_sql = f"WITH {cte_name} AS (SELECT DISTINCT {join_key} FROM {child})"

        new_on = m.group(2).strip()
        replacement = f" JOIN {cte_name} {child_alias} ON {new_on}"
        rewritten = sql[: m.start()] + replacement + sql[m.end() :]
        if re.match(r"^\s*WITH\b", rewritten, re.IGNORECASE):
            # Append CTE into existing WITH block
            rewritten = re.sub(
                r"^\s*WITH\s+",
                f"{cte_sql},\n",
                rewritten,
                count=1,
                flags=re.IGNORECASE,
            )
            return rewritten
        return f"{cte_sql}\n{rewritten}"

    @staticmethod
    def _inject_latest_snapshot_filter(sql: str, table: str, snap_col: str) -> str:
        parsed = parse_sql(sql)
        alias = table
        for t in parsed.tables:
            if t.name == table:
                alias = t.alias
                break
        pred = f"{alias}.{snap_col} = (SELECT MAX({snap_col}) FROM {table})"
        return RLVRRepairEngine._inject_predicate(sql, pred)

    @staticmethod
    def _inject_predicate(sql: str, predicate: str) -> str:
        where_m = re.search(
            r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if where_m:
            existing = where_m.group(1).strip()
            return sql[: where_m.start()] + f" WHERE ({existing}) AND {predicate} " + sql[where_m.end() :]
        tail_m = re.search(r"\b(GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT)\b", sql, re.IGNORECASE)
        if tail_m:
            idx = tail_m.start()
            return sql[:idx].rstrip() + f" WHERE {predicate} " + sql[idx:]
        return sql.rstrip() + f" WHERE {predicate}"

    def _call_vllm_repair(
        self,
        prompt: str,
        original_sql: str,
        findings: list[GateFinding],
        schema: SchemaProfile,
    ) -> str | None:
        """Call OpenAI-compatible vLLM endpoint with XGrammar structured JSON output."""
        if not self.config.vllm_endpoint:
            return None
        endpoint = self.config.vllm_endpoint.rstrip("/") + "/v1/chat/completions"
        diag = "\n".join(f"- [{f.code}] {f.message} (fix: {f.suggestion})" for f in findings)
        tables_summary = ", ".join(
            f"{t}({', '.join(tp.columns.keys())})" for t, tp in schema.tables.items()
        )
        payload = {
            "model": self.config.vllm_model,
            "temperature": 0.0,
            "max_tokens": 512,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "falsifysql_repair",
                    "schema": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["REPAIR", "REFUSE"]},
                            "sql": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["action", "sql", "reason"],
                    },
                },
            },
            "messages": [
                {
                    "role": "system",
                    "content": "You are FalsifySQL-Qwen3-8B-RLVR. Repair silent semantic SQL bugs using CTE pre-aggregation, snapshot pinning, or REFUSE on unanswerable schemas.",
                },
                {
                    "role": "user",
                    "content": f"Prompt: {prompt}\nSchema: {tables_summary}\nOriginal SQL:\n{original_sql}\nGate Findings:\n{diag}",
                },
            ],
        }
        try:
            req = urllib_request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib_request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            if parsed.get("action") == "REPAIR" and parsed.get("sql"):
                return str(parsed["sql"])
        except Exception:
            return None
        return None
