"""End-to-end FalsifySQL Neurosymbolic Verification & RLVR Repair Pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import time
from typing import Any
import uuid

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.gate1.verifier import Gate1Verifier
from falsifysql.gate2.verifier import Gate2Verifier
from falsifysql.gate3.verifier import Gate3Verifier
from falsifysql.gateway.billing import StripeBillingMeter
from falsifysql.gateway.context_store import LivingContextStore
from falsifysql.models import (
    AuditReceipt,
    FalsificationReport,
    GateStatus,
    RepairResult,
    SchemaProfile,
    VerdictAction,
)
from falsifysql.rlvr.repair import RLVRRepairEngine, UNANSWERABLE_SCHEMA_HINTS
from falsifysql.sql_ast import inject_tenant_isolation, parse_sql
from falsifysql.warehouse.connector import SQLiteConnector


class FalsifyPipeline:
    """Runs Gates 1–4 + Living Context + Stripe Metering on every AI data-agent query."""

    def __init__(
        self,
        connector: SQLiteConnector,
        config: FalsifyConfig | None = None,
        context_store: LivingContextStore | None = None,
        billing_meter: StripeBillingMeter | None = None,
    ) -> None:
        self.connector = connector
        self.config = config or FalsifyConfig()
        self.context_store = context_store or LivingContextStore(self.config.context_db_path)
        self.billing = billing_meter or StripeBillingMeter(
            api_key=self.config.stripe_api_key,
            event_name=self.config.stripe_meter_event_name,
        )
        self.profiler = EmpiricalSchemaProfiler(self.config.thresholds)
        self._schema: SchemaProfile | None = None
        self.gate1 = Gate1Verifier(self.config)
        self.gate2 = Gate2Verifier(self.config, context_store=self.context_store)
        self.gate3 = Gate3Verifier(self.config)
        self.repair_engine = RLVRRepairEngine(self.config)

    @property
    def schema(self) -> SchemaProfile:
        if self._schema is None:
            self._schema = self.profiler.profile(self.connector)
        return self._schema

    def refresh_schema(self) -> SchemaProfile:
        self._schema = self.profiler.profile(self.connector)
        return self._schema

    def run(self, sql: str, prompt: str = "", tenant_id: str | None = None) -> FalsificationReport:
        t_start = time.perf_counter()
        active_tenant = tenant_id or self.config.tenant_id
        self.config.security.enforced_tenant_id = active_tenant

        # Gate 1: AST Security, Grounding, Grain-FD, Snapshot, Partial-Period, Enum
        g1_verdict, parsed, isolated_sql = self.gate1.verify(
            sql=sql,
            schema=self.schema,
            connector=self.connector,
            prompt=prompt,
        )
        verdicts = [g1_verdict]

        # If blocked by AST security (injection, DDL/DML, disallowed UDF) -> hard BLOCKED
        if g1_verdict.telemetry.get("blocked_by_security"):
            total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
            receipt = self._make_receipt(active_tenant, VerdictAction.BLOCKED, sql, None, total_ms)
            self.billing.emit_verified_query(active_tenant, self.config.billing_tier, VerdictAction.BLOCKED.value)
            return FalsificationReport(
                action=VerdictAction.BLOCKED,
                prompt=prompt,
                original_sql=sql,
                final_sql=None,
                isolated_sql=None,
                rows=[],
                gate_verdicts=verdicts,
                receipt=receipt,
                explanation=g1_verdict.findings[0].message if g1_verdict.findings else "Blocked by AST Security Gate.",
            )

        # Capture unverified raw result for side-by-side audit comparison (read-only!)
        raw_rows: list[dict[str, Any]] = []
        if not parsed.parse_error:
            try:
                raw_rows = self.connector.query(isolated_sql, read_only=True)
            except Exception:
                raw_rows = []

        # Gate 3 Causal check (run early if causal question so narration guards apply cleanly)
        g3_verdict, causal_assess = self.gate3.verify(self.connector, prompt=prompt, sql=sql)

        repair_result: RepairResult | None = None
        final_sql = isolated_sql
        action = VerdictAction.VERIFIED
        executed_rows = raw_rows

        # Gate 1 failed -> invoke Layer 4 RLVR / Neurosymbolic Repair & Counterexample Sandbox
        if g1_verdict.status == GateStatus.FAIL and self.config.thresholds.enable_auto_repair:
            repair_result = self.repair_engine.repair(
                prompt=prompt,
                original_sql=sql,
                parsed=parsed,
                findings=g1_verdict.findings,
                schema=self.schema,
                connector=self.connector,
            )
            if repair_result.abstained:
                verdicts.append(g3_verdict)
                total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
                receipt = self._make_receipt(active_tenant, VerdictAction.REFUSED, sql, None, total_ms)
                self.billing.emit_verified_query(active_tenant, self.config.billing_tier, VerdictAction.REFUSED.value)
                return FalsificationReport(
                    action=VerdictAction.REFUSED,
                    prompt=prompt,
                    original_sql=sql,
                    final_sql=None,
                    isolated_sql=isolated_sql,
                    rows=[],
                    gate_verdicts=verdicts,
                    causal=causal_assess,
                    repair=repair_result,
                    receipt=receipt,
                    explanation=repair_result.abstention_reason or "Calibrated abstention triggered.",
                )
            if repair_result.succeeded and repair_result.repaired_sql:
                table_cols = {tname: set(tp.columns.keys()) for tname, tp in self.schema.tables.items()}
                final_sql = inject_tenant_isolation(
                    repair_result.repaired_sql,
                    tenant_id=active_tenant,
                    tenant_column=self.config.security.tenant_column,
                    table_columns=table_cols,
                )
                try:
                    executed_rows = self.connector.query(final_sql, read_only=True)
                    action = VerdictAction.REPAIRED
                except Exception:
                    executed_rows = raw_rows
            else:
                action = VerdictAction.BLOCKED

        # Check unanswerable prompt even if Gate 1 didn't fail (e.g., proxy column hallucination)
        if repair_result is None and self.config.thresholds.enable_auto_repair:
            p_low = (prompt or "").lower()
            if any(h in p_low for h in UNANSWERABLE_SCHEMA_HINTS):
                repair_result = self.repair_engine.repair(
                    prompt=prompt,
                    original_sql=sql,
                    parsed=parsed,
                    findings=g1_verdict.findings,
                    schema=self.schema,
                    connector=self.connector,
                )
                if repair_result.abstained:
                    verdicts.append(g3_verdict)
                    total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
                    receipt = self._make_receipt(active_tenant, VerdictAction.REFUSED, sql, None, total_ms)
                    self.billing.emit_verified_query(active_tenant, self.config.billing_tier, VerdictAction.REFUSED.value)
                    return FalsificationReport(
                        action=VerdictAction.REFUSED,
                        prompt=prompt,
                        original_sql=sql,
                        final_sql=None,
                        isolated_sql=isolated_sql,
                        rows=[],
                        gate_verdicts=verdicts,
                        causal=causal_assess,
                        repair=repair_result,
                        receipt=receipt,
                        explanation=repair_result.abstention_reason or "Calibrated abstention.",
                    )

        # Gate 2: PELT Regime Break, Conformal Plausibility, SHAP & Invariants on final result
        final_parsed = parse_sql(final_sql, dialect=self.connector.dialect)
        g2_verdict, plausibility = self.gate2.verify(
            sql=final_sql,
            parsed=final_parsed,
            rows=executed_rows,
            schema=self.schema,
            connector=self.connector,
            prompt=prompt,
        )
        verdicts.append(g2_verdict)
        verdicts.append(g3_verdict)

        # Build Raw vs Verified delta summary
        raw_scalar = _first_scalar(raw_rows)
        ver_scalar = _first_scalar(executed_rows)
        delta_info: dict[str, Any] = {
            "raw_scalar": raw_scalar,
            "verified_scalar": ver_scalar,
            "raw_row_count": len(raw_rows),
            "verified_row_count": len(executed_rows),
        }
        if raw_scalar is not None and ver_scalar is not None and abs(raw_scalar - ver_scalar) > 1e-6:
            ratio = raw_scalar / ver_scalar if abs(ver_scalar) > 1e-9 else None
            delta_info["inflation_prevented"] = round(raw_scalar - ver_scalar, 2)
            delta_info["inflation_multiplier"] = round(ratio, 2) if ratio is not None else None

        # Human-readable executive audit explanation
        notes: list[str] = []
        if action == VerdictAction.REPAIRED and repair_result:
            notes.append(f"Auto-repaired via {repair_result.repair_strategy}.")
        if g2_verdict.findings:
            notes.extend(f.message for f in g2_verdict.findings)
        if g3_verdict.status == GateStatus.FAIL and causal_assess.verdict_summary:
            notes.append(causal_assess.verdict_summary)
        if not notes:
            notes.append("All active FalsifySQL gates passed with verified grain and conformal plausibility.")

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 3)
        receipt = self._make_receipt(active_tenant, action, sql, final_sql, total_ms)
        self.billing.emit_verified_query(active_tenant, self.config.billing_tier, action.value)

        return FalsificationReport(
            action=action,
            prompt=prompt,
            original_sql=sql,
            final_sql=final_sql,
            isolated_sql=isolated_sql,
            rows=executed_rows[:50],
            gate_verdicts=verdicts,
            plausibility=plausibility,
            causal=causal_assess,
            repair=repair_result,
            receipt=receipt,
            explanation=" ".join(notes),
            raw_vs_verified_delta=delta_info,
        )

    def _make_receipt(
        self,
        tenant_id: str,
        action: VerdictAction,
        original_sql: str,
        executed_sql: str | None,
        total_ms: float,
    ) -> AuditReceipt:
        rid = "rcpt_" + uuid.uuid4().hex[:12]
        ts = datetime.now(timezone.utc).isoformat()
        digest = hashlib.sha256(
            f"{rid}|{tenant_id}|{action.value}|{original_sql}|{executed_sql or ''}".encode("utf-8")
        ).hexdigest()
        return AuditReceipt(
            receipt_id=rid,
            timestamp_utc=ts,
            tenant_id=tenant_id,
            action=action,
            original_sql=original_sql,
            executed_sql=executed_sql,
            total_latency_ms=total_ms,
            meter_units=1,
            billing_tier=self.config.billing_tier.value,
            checksum_sha256=digest,
        )


def _first_scalar(rows: list[dict[str, Any]]) -> float | None:
    if not rows:
        return None
    for row in rows:
        for k, v in row.items():
            if "id" in k.lower() or "date" in k.lower():
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
    return None
