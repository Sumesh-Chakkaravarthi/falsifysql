"""Configuration dataclasses for FalsifySQL gates, security policy, and SaaS billing."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence


class BillingTier(str, Enum):
    """Open-core and paid B2B SaaS metering tiers."""

    OPEN_CORE = "open_core"
    STARTER = "starter"
    TEAM = "team"
    AUDIT = "audit"


@dataclass(slots=True)
class SecurityPolicy:
    """AST-level security and multi-tenancy isolation controls for Gate 1."""

    allow_statements: tuple[str, ...] = ("SELECT", "WITH")
    blocked_udfs: tuple[str, ...] = (
        "pg_sleep",
        "pg_read_file",
        "pg_ls_dir",
        "dblink",
        "lo_import",
        "lo_export",
        "copy_to_program",
        "query_to_xml",
        "xmltable",
        "load_extension",
        "attach_database",
    )
    tenant_column: str = "tenant_id"
    enforced_tenant_id: str | None = None
    max_ast_depth: int = 24
    max_joins: int = 12
    read_only: bool = True


@dataclass(slots=True)
class GateThresholds:
    """Calibration and detection thresholds across Gates 1–4."""

    uniqueness_key_threshold: float = 0.995
    low_cardinality_limit: int = 32
    enum_fuzzy_cutoff: float = 0.62
    partial_period_ratio_min: float = 0.75
    pelt_penalty: float = 4.5
    pelt_min_segment: int = 5
    conformal_alpha: float = 0.05
    aci_gamma: float = 0.05
    martingale_threshold: float = 20.0
    placebo_pvalue_cutoff: float = 0.15
    confounder_sensitivity_cutoff: float = 0.35
    enable_auto_repair: bool = True
    max_repair_attempts: int = 2


@dataclass(slots=True)
class FalsifyConfig:
    """Top-level configuration for the FalsifySQL gateway."""

    tenant_id: str = "acme_corp"
    billing_tier: BillingTier = BillingTier.TEAM
    security: SecurityPolicy = field(default_factory=SecurityPolicy)
    thresholds: GateThresholds = field(default_factory=GateThresholds)
    vllm_endpoint: str | None = None
    vllm_model: str = "Qwen/Qwen3-8B"
    stripe_api_key: str | None = None
    stripe_meter_event_name: str = "falsifysql_verified_query"
    context_db_path: str = ":memory:"
    reference_tables_for_tenant: Sequence[str] = (
        "orders",
        "order_items",
        "payments",
        "inventory_snapshots",
        "leads",
        "subscriptions",
    )
