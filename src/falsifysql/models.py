"""Typed domain models for FalsifySQL verification gates, repairs, and audit receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class GateStatus(str, Enum):
    """Execution outcome of an individual verification gate."""

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


class VerdictAction(str, Enum):
    """Final gateway disposition returned to the AI data agent."""

    VERIFIED = "VERIFIED"
    REPAIRED = "REPAIRED"
    REFUSED = "REFUSED"
    BLOCKED = "BLOCKED"


@dataclass(slots=True)
class ColumnProfile:
    """Empirical column statistics collected by the schema profiler."""

    name: str
    dtype: str
    row_count: int
    distinct_count: int
    null_count: int
    uniqueness_ratio: float
    is_candidate_key: bool
    is_date_like: bool = False
    low_cardinality_values: list[str] = field(default_factory=list)
    min_value: Any = None
    max_value: Any = None


@dataclass(slots=True)
class TableProfile:
    """Empirical table profile including inferred grain and snapshot signature."""

    name: str
    row_count: int
    columns: dict[str, ColumnProfile] = field(default_factory=dict)
    primary_key_candidates: list[str] = field(default_factory=list)
    composite_key_candidates: list[tuple[str, ...]] = field(default_factory=list)
    is_snapshot_table: bool = False
    snapshot_date_column: str | None = None
    entity_key_column: str | None = None
    distinct_snapshot_dates: int = 0


@dataclass(slots=True)
class JoinMultiplicity:
    """Inferred empirical join cardinality between two tables."""

    left_table: str
    right_table: str
    left_key: str
    right_key: str
    multiplicity: str  # "1:1", "1:N", "N:1", "N:M"
    expansion_factor: float


@dataclass(slots=True)
class SchemaProfile:
    """Complete empirical schema & Grain-FD profile for a database."""

    tables: dict[str, TableProfile] = field(default_factory=dict)
    join_graph: list[JoinMultiplicity] = field(default_factory=list)
    profiled_at_utc: str = ""


@dataclass(slots=True)
class GateFinding:
    """Structured diagnostic finding emitted by any falsification gate."""

    code: str
    gate: str
    severity: str  # "critical", "high", "medium", "info"
    message: str
    suggestion: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GateVerdict:
    """Structured output of a single falsification gate."""

    gate_name: str
    status: GateStatus
    latency_ms: float
    findings: list[GateFinding] = field(default_factory=list)
    telemetry: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RegimeBreakAlert:
    """Detected statistical regime shift from PELT + Living Context Store."""

    metric_name: str
    changepoint_index: int
    changepoint_date: str
    magnitude_pct: float
    before_mean: float
    after_mean: float
    context_note: str | None = None
    source_commit: str | None = None


@dataclass(slots=True)
class PlausibilityAssessment:
    """Conformal prediction & SHAP slice attribution output from Gate 2."""

    observed_value: float | None
    predicted_value: float | None
    lower_bound: float | None
    upper_bound: float | None
    alpha: float
    coverage_target: float
    is_plausible: bool
    martingale_stat: float
    exchangeability_ok: bool
    shap_attributions: list[dict[str, Any]] = field(default_factory=list)
    invariants_checked: list[dict[str, Any]] = field(default_factory=list)
    regime_alerts: list[RegimeBreakAlert] = field(default_factory=list)
    series_points: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CausalAssessment:
    """Causal DAG + estimator + placebo/confounder refutation output from Gate 3."""

    triggered: bool
    treatment: str | None = None
    outcome: str | None = None
    confounders: list[str] = field(default_factory=list)
    ate_estimate: float | None = None
    naive_diff: float | None = None
    placebo_effect: float | None = None
    placebo_pvalue: float | None = None
    confounder_sensitivity: float | None = None
    refuted: bool = False
    verdict_summary: str = ""


@dataclass(slots=True)
class CounterexampleCheck:
    """Result of executing original vs repaired SQL on Base DB and Counterexample Micro-DB."""

    base_original_rows: list[dict[str, Any]] = field(default_factory=list)
    base_repaired_rows: list[dict[str, Any]] = field(default_factory=list)
    counterexample_original_rows: list[dict[str, Any]] = field(default_factory=list)
    counterexample_repaired_rows: list[dict[str, Any]] = field(default_factory=list)
    inflation_exposed: bool = False
    invariant_preserved: bool = False
    explanation: str = ""


@dataclass(slots=True)
class RepairResult:
    """Output of the RLVR / neurosymbolic SQL repair and abstention model."""

    attempted: bool
    succeeded: bool
    abstained: bool
    abstention_reason: str | None = None
    repaired_sql: str | None = None
    repair_strategy: str = "none"
    model_id: str = "falsifysql-neurosymbolic-qwen3-8b-rlvr"
    reward_score: float = 0.0
    reward_breakdown: dict[str, float] = field(default_factory=dict)
    counterexample_check: CounterexampleCheck | None = None
    latency_ms: float = 0.0


@dataclass(slots=True)
class AuditReceipt:
    """Signed, verifiable execution & billing audit receipt attached to every response."""

    receipt_id: str
    timestamp_utc: str
    tenant_id: str
    action: VerdictAction
    original_sql: str
    executed_sql: str | None
    total_latency_ms: float
    meter_units: int = 1
    billing_tier: str = "team"
    checksum_sha256: str = ""


@dataclass(slots=True)
class FalsificationReport:
    """Full end-to-end verification report returned by the FalsifySQL gateway."""

    action: VerdictAction
    prompt: str
    original_sql: str
    final_sql: str | None
    isolated_sql: str | None
    rows: list[dict[str, Any]] = field(default_factory=list)
    gate_verdicts: list[GateVerdict] = field(default_factory=list)
    plausibility: PlausibilityAssessment | None = None
    causal: CausalAssessment | None = None
    repair: RepairResult | None = None
    receipt: AuditReceipt | None = None
    explanation: str = ""
    raw_vs_verified_delta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report into JSON-safe dictionaries."""
        from dataclasses import asdict

        def _convert(obj: Any) -> Any:
            if isinstance(obj, Enum):
                return obj.value
            if isinstance(obj, dict):
                return {k: _convert(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [_convert(x) for x in obj]
            return obj

        return _convert(asdict(self))
