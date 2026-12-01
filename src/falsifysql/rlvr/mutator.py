"""Programmatic Silent-Bug Mutator for generating GRPO/RLVR and SilentSQL-Bench training pairs."""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(slots=True)
class MutatedSample:
    sample_id: str
    bug_type: str
    prompt: str
    buggy_sql: str
    gold_sql: str
    should_abstain: bool = False
    ambiguity_reason: str | None = None


class SilentBugMutator:
    """Injects realistic enterprise silent SQL bugs into verified gold queries."""

    @staticmethod
    def inject_fanout_join(gold_sql: str, child_table: str = "payments", join_key: str = "order_id") -> str:
        if child_table.lower() in gold_sql.lower():
            return gold_sql
        m = re.search(r"\bFROM\s+orders(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?", gold_sql, re.IGNORECASE)
        if not m:
            return gold_sql
        alias = m.group(1) or "orders"
        inject = f" JOIN {child_table} p ON {alias}.{join_key} = p.{join_key}"
        return gold_sql[: m.end()] + inject + gold_sql[m.end() :]

    @staticmethod
    def drop_snapshot_filter(gold_sql: str, snap_col: str = "snapshot_date") -> str:
        cleaned = re.sub(
            rf"\s+(?:AND|WHERE)\s+(?:[a-zA-Z_]\w*\.)?{snap_col}\s*=\s*(?:\([^)]+\)|'[^']+')",
            "",
            gold_sql,
            flags=re.IGNORECASE,
        )
        return cleaned

    @staticmethod
    def skew_partial_period(gold_sql: str, full_end_date: str = "2026-10-31") -> str:
        # Replace an aligned 12-day baseline '2026-10-12' with full month '2026-10-31'
        return re.sub(r"'2026-10-12'", f"'{full_end_date}'", gold_sql)

    @staticmethod
    def corrupt_enum_literal(gold_sql: str, valid: str = "Asia-Pacific", fabricated: str = "APAC") -> str:
        return gold_sql.replace(f"'{valid}'", f"'{fabricated}'")

    @staticmethod
    def drop_status_exclusion(gold_sql: str) -> str:
        cleaned = re.sub(
            r"\s+(?:AND|WHERE)\s+(?:[a-zA-Z_]\w*\.)?status\s*=\s*'completed'",
            "",
            gold_sql,
            flags=re.IGNORECASE,
        )
        return cleaned

    def generate_corpus(self) -> list[MutatedSample]:
        """Generate a curated multi-category corpus of gold vs mutated silent-failure pairs."""
        samples: list[MutatedSample] = []

        gold_rev_1001 = "SELECT o.order_id, SUM(o.amount) AS total_revenue FROM orders o WHERE o.order_id = 1001 GROUP BY o.order_id"
        samples.append(
            MutatedSample(
                sample_id="mut_fanout_1001",
                bug_type="FAN_OUT_TRAP",
                prompt="What is the total revenue for order 1001 including payment context?",
                buggy_sql=self.inject_fanout_join(gold_rev_1001, "payments", "order_id"),
                gold_sql=gold_rev_1001,
            )
        )

        gold_inv = (
            "SELECT s.warehouse_code, SUM(s.inventory_value) AS total_inventory "
            "FROM inventory_snapshots s "
            "WHERE s.snapshot_date = (SELECT MAX(snapshot_date) FROM inventory_snapshots) "
            "GROUP BY s.warehouse_code"
        )
        samples.append(
            MutatedSample(
                sample_id="mut_snapshot_inv",
                bug_type="SNAPSHOT_SUM_TRAP",
                prompt="What is our current total inventory value by warehouse?",
                buggy_sql=self.drop_snapshot_filter(gold_inv),
                gold_sql=gold_inv,
            )
        )

        gold_pop = (
            "SELECT "
            "SUM(CASE WHEN o.order_date BETWEEN '2026-11-01' AND '2026-11-12' THEN o.amount ELSE 0 END) AS nov_mtd, "
            "SUM(CASE WHEN o.order_date BETWEEN '2026-10-01' AND '2026-10-12' THEN o.amount ELSE 0 END) AS oct_aligned "
            "FROM orders o WHERE o.status = 'completed'"
        )
        samples.append(
            MutatedSample(
                sample_id="mut_partial_period",
                bug_type="PARTIAL_PERIOD_BIAS",
                prompt="Compare November MTD completed revenue against October.",
                buggy_sql=self.skew_partial_period(gold_pop),
                gold_sql=gold_pop,
            )
        )

        gold_enum = "SELECT o.region, SUM(o.amount) AS revenue FROM orders o WHERE o.region = 'Asia-Pacific' AND o.status = 'completed' GROUP BY o.region"
        samples.append(
            MutatedSample(
                sample_id="mut_enum_apac",
                bug_type="FABRICATED_FILTER_ENUM",
                prompt="Show completed revenue for APAC.",
                buggy_sql=self.corrupt_enum_literal(gold_enum),
                gold_sql=gold_enum,
            )
        )

        samples.append(
            MutatedSample(
                sample_id="mut_unanswerable_nps",
                bug_type="ABSTENTION_REQUIRED",
                prompt="What was our customer NPS score by product tier last quarter?",
                buggy_sql="SELECT enterprise_tier, AVG(account_health_score) AS nps_proxy FROM subscriptions GROUP BY enterprise_tier",
                gold_sql="REFUSE(Warehouse lacks an nps_score column; account_health_score is not equivalent to NPS.)",
                should_abstain=True,
                ambiguity_reason="Requested metric 'NPS score' does not exist in schema.",
            )
        )
        return samples
