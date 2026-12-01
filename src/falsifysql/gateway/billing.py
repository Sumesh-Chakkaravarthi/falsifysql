"""Stripe Billing Meters integration and local SaaS usage ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import uuid
from typing import Any

from falsifysql.config import BillingTier

try:
    import stripe  # type: ignore

    HAS_STRIPE = True
except Exception:
    stripe = None
    HAS_STRIPE = False


TIER_PRICING = {
    BillingTier.OPEN_CORE: {"monthly_base_usd": 0.0, "included_queries": 9999999, "overage_per_query_usd": 0.0},
    BillingTier.STARTER: {"monthly_base_usd": 29.0, "included_queries": 5000, "overage_per_query_usd": 0.005},
    BillingTier.TEAM: {"monthly_base_usd": 149.0, "included_queries": 25000, "overage_per_query_usd": 0.004},
    BillingTier.AUDIT: {"monthly_base_usd": 750.0, "included_queries": 100000, "overage_per_query_usd": 0.0},
}


@dataclass(slots=True)
class MeterEvent:
    event_id: str
    tenant_id: str
    tier: str
    units: int
    action: str
    timestamp_utc: str
    stripe_synced: bool = False


class BillingLedger:
    """Tracks verified query volume and projected B2B SaaS revenue per tenant."""

    def __init__(self) -> None:
        self.events: list[MeterEvent] = []
        self.tenant_counts: dict[str, int] = {}

    def record(self, tenant_id: str, tier: BillingTier, units: int, action: str, stripe_synced: bool = False) -> MeterEvent:
        evt = MeterEvent(
            event_id="mtr_" + uuid.uuid4().hex[:12],
            tenant_id=tenant_id,
            tier=tier.value,
            units=units,
            action=action,
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            stripe_synced=stripe_synced,
        )
        self.events.append(evt)
        self.tenant_counts[tenant_id] = self.tenant_counts.get(tenant_id, 0) + units
        return evt

    def summary(self, tenant_id: str, tier: BillingTier) -> dict[str, Any]:
        used = self.tenant_counts.get(tenant_id, 0)
        plan = TIER_PRICING[tier]
        overage_units = max(0, used - int(plan["included_queries"]))
        overage_usd = round(overage_units * float(plan["overage_per_query_usd"]), 4)
        total_est = round(float(plan["monthly_base_usd"]) + overage_usd, 2)
        return {
            "tenant_id": tenant_id,
            "tier": tier.value,
            "monthly_base_usd": plan["monthly_base_usd"],
            "included_queries": plan["included_queries"],
            "verified_queries_used": used,
            "overage_queries": overage_units,
            "overage_usd": overage_usd,
            "estimated_monthly_bill_usd": total_est,
            "recent_events": [
                {
                    "event_id": e.event_id,
                    "units": e.units,
                    "action": e.action,
                    "stripe_synced": e.stripe_synced,
                    "timestamp_utc": e.timestamp_utc,
                }
                for e in self.events[-8:]
            ],
        }


class StripeBillingMeter:
    """Emits usage events to Stripe Billing Meters API when configured, plus local ledger."""

    def __init__(self, api_key: str | None = None, event_name: str = "falsifysql_verified_query") -> None:
        self.api_key = api_key
        self.event_name = event_name
        self.ledger = BillingLedger()

    def emit_verified_query(
        self,
        tenant_id: str,
        tier: BillingTier,
        action: str,
        units: int = 1,
        stripe_customer_id: str | None = None,
    ) -> MeterEvent:
        synced = False
        if self.api_key and HAS_STRIPE and stripe_customer_id and tier != BillingTier.OPEN_CORE:
            try:
                stripe.api_key = self.api_key
                stripe.billing.MeterEvent.create(
                    event_name=self.event_name,
                    payload={
                        "value": str(units),
                        "stripe_customer_id": stripe_customer_id,
                    },
                )
                synced = True
            except Exception:
                synced = False
        return self.ledger.record(
            tenant_id=tenant_id,
            tier=tier,
            units=units,
            action=action,
            stripe_synced=synced,
        )
