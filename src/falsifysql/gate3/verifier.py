"""Gate 3 Orchestrator: Causal Refutation Gate."""

from __future__ import annotations

import time

from falsifysql.config import FalsifyConfig
from falsifysql.gate3.causal import CausalRefutationEngine
from falsifysql.models import CausalAssessment, GateFinding, GateStatus, GateVerdict
from falsifysql.warehouse.connector import WarehouseConnector


class Gate3Verifier:
    """Prevents LLM observational-to-causal narration leaks via DoWhy/AIPW refutation."""

    def __init__(self, config: FalsifyConfig) -> None:
        self.config = config
        self.engine = CausalRefutationEngine(config.thresholds)

    def verify(
        self,
        connector: WarehouseConnector,
        prompt: str,
        sql: str,
    ) -> tuple[GateVerdict, CausalAssessment]:
        t0 = time.perf_counter()
        assessment = self.engine.assess(connector, prompt=prompt, sql=sql)
        findings: list[GateFinding] = []

        if not assessment.triggered:
            dt = (time.perf_counter() - t0) * 1000.0
            return (
                GateVerdict(
                    gate_name="Gate3_Causal_Refutation",
                    status=GateStatus.SKIP,
                    latency_ms=round(dt, 3),
                    findings=[],
                    telemetry={"triggered": False},
                ),
                assessment,
            )

        if assessment.refuted:
            findings.append(
                GateFinding(
                    code="CAUSAL_CLAIM_REFUTED",
                    gate="Gate3.DoWhy",
                    severity="high",
                    message=assessment.verdict_summary,
                    suggestion=(
                        "Block causal narration; report strictly as unrefuted observational correlation "
                        "controlled for enterprise_tier and account_health_score."
                    ),
                    metadata={
                        "naive_diff": assessment.naive_diff,
                        "ate_estimate": assessment.ate_estimate,
                        "placebo_pvalue": assessment.placebo_pvalue,
                        "confounder_sensitivity": assessment.confounder_sensitivity,
                    },
                )
            )
            status = GateStatus.FAIL
        else:
            status = GateStatus.PASS

        dt = (time.perf_counter() - t0) * 1000.0
        return (
            GateVerdict(
                gate_name="Gate3_Causal_Refutation",
                status=status,
                latency_ms=round(dt, 3),
                findings=findings,
                telemetry={
                    "triggered": True,
                    "ate_estimate": assessment.ate_estimate,
                    "placebo_pvalue": assessment.placebo_pvalue,
                    "refuted": assessment.refuted,
                },
            ),
            assessment,
        )
