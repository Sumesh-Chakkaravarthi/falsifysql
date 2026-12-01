"""Gate 1 Orchestrator: AST Security, Schema Grounding, Fan-Out, Snapshot-Sum, Partial-Period & Enum Checks."""

from __future__ import annotations

from datetime import date
import difflib
import re
import time

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.security import verify_ast_security
from falsifysql.models import GateFinding, GateStatus, GateVerdict, SchemaProfile
from falsifysql.sql_ast import ParsedSQL, parse_sql
from falsifysql.warehouse.connector import WarehouseConnector

ABBREV_HINTS = {
    "apac": "Asia-Pacific",
    "na": "North America",
    "nam": "North America",
    "emea": "EMEA",
    "latam": "LATAM",
    "us": "United States",
    "uk": "United Kingdom",
}


class Gate1Verifier:
    """Runs zero-LLM deterministic verification over SQL AST and Empirical Schema Profile."""

    def __init__(self, config: FalsifyConfig) -> None:
        self.config = config

    def verify(
        self,
        sql: str,
        schema: SchemaProfile,
        connector: WarehouseConnector,
        prompt: str = "",
    ) -> tuple[GateVerdict, ParsedSQL, str]:
        t0 = time.perf_counter()
        parsed = parse_sql(sql, dialect=connector.dialect)
        findings: list[GateFinding] = []

        # 1. AST Security & Tenant Isolation
        policy = self.config.security
        if policy.enforced_tenant_id is None:
            policy.enforced_tenant_id = self.config.tenant_id
        is_safe, sec_findings, isolated_sql = verify_ast_security(parsed, policy, schema)
        findings.extend(sec_findings)
        if not is_safe:
            dt = (time.perf_counter() - t0) * 1000.0
            return (
                GateVerdict(
                    gate_name="Gate1_AST_Grain_Security",
                    status=GateStatus.FAIL,
                    latency_ms=round(dt, 3),
                    findings=findings,
                    telemetry={"blocked_by_security": True},
                ),
                parsed,
                isolated_sql,
            )

        if parsed.parse_error and parsed.statement_count <= 1:
            findings.append(
                GateFinding(
                    code="SQL_SYNTAX_ERROR",
                    gate="Gate1.Syntax",
                    severity="critical",
                    message=parsed.parse_error,
                )
            )
            dt = (time.perf_counter() - t0) * 1000.0
            return (
                GateVerdict(
                    gate_name="Gate1_AST_Grain_Security",
                    status=GateStatus.FAIL,
                    latency_ms=round(dt, 3),
                    findings=findings,
                ),
                parsed,
                isolated_sql,
            )

        # 2. Schema Grounding & Dry-Run EXPLAIN
        unknown_tables = [
            t.name for t in parsed.tables if not t.is_cte and t.name not in schema.tables
        ]
        if unknown_tables:
            findings.append(
                GateFinding(
                    code="UNKNOWN_TABLE",
                    gate="Gate1.Schema",
                    severity="critical",
                    message=f"Referenced unknown table(s): {', '.join(unknown_tables)}.",
                    suggestion=f"Available tables: {', '.join(sorted(schema.tables.keys()))}.",
                )
            )
        else:
            ok_explain, explain_msg = connector.explain(isolated_sql)
            if not ok_explain:
                findings.append(
                    GateFinding(
                        code="EXPLAIN_DRY_RUN_FAILED",
                        gate="Gate1.Schema",
                        severity="critical",
                        message=f"Warehouse EXPLAIN dry-run failed: {explain_msg}",
                    )
                )

        # 3. Empirical Grain & Fan-Out / Chasm Trap Detection
        alias_map = {t.alias.lower(): t.name for t in parsed.tables}
        for t in parsed.tables:
            alias_map[t.name.lower()] = t.name

        if parsed.joins:
            join_lookup = {
                (e.left_table, e.right_table, e.left_key, e.right_key): e
                for e in schema.join_graph
            }
            for join in parsed.joins:
                lt = join.left_table
                rt = join.right_table
                if not lt or lt not in schema.tables or rt not in schema.tables:
                    continue
                edge = join_lookup.get((lt, rt, join.left_col, join.right_col))
                if edge is None and join.right_col:
                    # Fallback lookup by table pair + key
                    for e in schema.join_graph:
                        if e.left_table == lt and e.right_table == rt and e.left_key == join.left_col:
                            edge = e
                            break

                is_fanout_join = edge is not None and edge.multiplicity in ("1:N", "N:M") and edge.expansion_factor > 1.02
                if not is_fanout_join:
                    continue

                for agg in parsed.aggregates:
                    if agg.distinct:
                        continue
                    if agg.func not in ("SUM", "COUNT", "AVG"):
                        continue
                    agg_table = alias_map.get((agg.table_ref or "").lower()) if agg.table_ref else None
                    # If aggregating column on the 1-side (left) OR COUNT(*) over a 1:N join -> Fan-out!
                    if agg_table == lt or (agg.func == "COUNT" and agg.arg == "*"):
                        findings.append(
                            GateFinding(
                                code="FAN_OUT_TRAP",
                                gate="Gate1.GrainFD",
                                severity="critical",
                                message=(
                                    f"Fan-out / Chasm Trap: {agg.func}({agg.arg}) aggregates parent grain '{lt}' "
                                    f"across a {edge.multiplicity} join to '{rt}' on '{join.left_col}={join.right_col}' "
                                    f"(empirical multiplicity {edge.expansion_factor:.2f}x)."
                                ),
                                suggestion=(
                                    f"Pre-aggregate '{rt}' to '{join.right_col}' inside a CTE before joining, "
                                    f"or aggregate '{lt}' prior to joining '{rt}'."
                                ),
                                metadata={
                                    "parent_table": lt,
                                    "child_table": rt,
                                    "join_key": join.left_col,
                                    "multiplicity": edge.multiplicity,
                                    "expansion_factor": edge.expansion_factor,
                                    "aggregate": f"{agg.func}({agg.arg})",
                                },
                            )
                        )

        # 4. Snapshot-Sum & Temporal Grain Guard
        for tref in parsed.tables:
            tprof = schema.tables.get(tref.name)
            if not tprof or not tprof.is_snapshot_table:
                continue
            snap_col = tprof.snapshot_date_column or "snapshot_date"
            has_sum = any(a.func == "SUM" for a in parsed.aggregates)
            if not has_sum:
                continue
            # Check whether snapshot_date is pinned via equality, MAX subquery, or GROUP BY
            pinned_in_where = bool(
                re.search(
                    rf"\b(?:{re.escape(tref.alias)}\.|{re.escape(tref.name)}\.)?{re.escape(snap_col)}\s*=\s*(?:'|\(\s*SELECT\s+MAX)",
                    parsed.raw_sql,
                    re.IGNORECASE,
                )
            )
            grouped_by_snap = any(snap_col.lower() in g.lower() for g in parsed.group_by_columns)
            if not pinned_in_where and not grouped_by_snap:
                findings.append(
                    GateFinding(
                        code="SNAPSHOT_SUM_TRAP",
                        gate="Gate1.SnapshotGrain",
                        severity="critical",
                        message=(
                            f"Snapshot-Sum Trap: SUM() aggregates periodic snapshot table '{tref.name}' across "
                            f"{tprof.distinct_snapshot_dates} '{snap_col}' partitions without pinning a single snapshot timestamp "
                            f"(risking a ~{tprof.distinct_snapshot_dates}x overcount)."
                        ),
                        suggestion=(
                            f"Filter to a single snapshot (e.g. {tref.alias}.{snap_col} = "
                            f"(SELECT MAX({snap_col}) FROM {tref.name})) or GROUP BY {snap_col}."
                        ),
                        metadata={
                            "table": tref.name,
                            "snapshot_column": snap_col,
                            "distinct_dates": tprof.distinct_snapshot_dates,
                        },
                    )
                )

        # 5. Partial-Period Alignment Guard
        between_windows = [dp for dp in parsed.date_predicates if dp.operator == "BETWEEN" and dp.start_date and dp.end_date]
        if len(between_windows) >= 2:
            spans = []
            for w in between_windows:
                try:
                    d1 = date.fromisoformat(w.start_date)  # type: ignore[arg-type]
                    d2 = date.fromisoformat(w.end_date)  # type: ignore[arg-type]
                    spans.append(((d2 - d1).days + 1, w.start_date, w.end_date))
                except ValueError:
                    pass
            if len(spans) >= 2:
                max_span = max(s[0] for s in spans)
                min_span = min(s[0] for s in spans)
                ratio = min_span / max(1, max_span)
                if ratio < self.config.thresholds.partial_period_ratio_min:
                    findings.append(
                        GateFinding(
                            code="PARTIAL_PERIOD_BIAS",
                            gate="Gate1.TemporalAlignment",
                            severity="high",
                            message=(
                                f"Partial-Period Comparison Bias: comparing a {min_span}-day window against a "
                                f"{max_span}-day window (coverage ratio {ratio:.2f} < {self.config.thresholds.partial_period_ratio_min:.2f}) "
                                "fabricates an artificial period-over-period drop."
                            ),
                            suggestion=f"Align both comparison windows to the same {min_span} elapsed days or normalize to daily run-rate.",
                            metadata={"spans": spans, "ratio": round(ratio, 3)},
                        )
                    )

        # Also catch single-table period comparisons via CASE WHEN ... BETWEEN ... AND ...
        if not between_windows or len(between_windows) == 1:
            case_btws = re.findall(
                r"BETWEEN\s+'(\d{4}-\d{2}-\d{2})'\s+AND\s+'(\d{4}-\d{2}-\d{2})'",
                parsed.raw_sql,
                re.IGNORECASE,
            )
            if len(case_btws) >= 2:
                spans = []
                for s1, s2 in case_btws:
                    try:
                        days = (date.fromisoformat(s2) - date.fromisoformat(s1)).days + 1
                        spans.append((days, s1, s2))
                    except ValueError:
                        pass
                if len(spans) >= 2:
                    max_span = max(s[0] for s in spans)
                    min_span = min(s[0] for s in spans)
                    ratio = min_span / max(1, max_span)
                    if ratio < self.config.thresholds.partial_period_ratio_min:
                        findings.append(
                            GateFinding(
                                code="PARTIAL_PERIOD_BIAS",
                                gate="Gate1.TemporalAlignment",
                                severity="high",
                                message=(
                                    f"Partial-Period Comparison Bias: comparing {min_span} days vs {max_span} days "
                                    f"(ratio {ratio:.2f}) inside period-over-period aggregation."
                                ),
                                suggestion=f"Align prior-period end date to match {min_span} elapsed days.",
                                metadata={"spans": spans, "ratio": round(ratio, 3)},
                            )
                        )

        # 6. Live Enum & Filter-Value Verification
        for lit in parsed.string_literals:
            if lit.column == self.config.security.tenant_column:
                continue
            target_tables = (
                [lit.table_ref]
                if lit.table_ref and lit.table_ref in schema.tables
                else [t.name for t in parsed.tables if not t.is_cte and t.name in schema.tables]
            )
            for tname in target_tables:
                tprof = schema.tables[tname]
                cprof = tprof.columns.get(lit.column)
                if cprof and cprof.low_cardinality_values:
                    if lit.value not in cprof.low_cardinality_values:
                        # Suggest nearest match via abbreviation map or fuzzy matching
                        abbr = ABBREV_HINTS.get(lit.value.lower())
                        best = abbr if (abbr and abbr in cprof.low_cardinality_values) else None
                        if best is None:
                            matches = difflib.get_close_matches(
                                lit.value,
                                cprof.low_cardinality_values,
                                n=1,
                                cutoff=0.35,
                            )
                            if not matches:
                                # Case-insensitive check
                                ci = [v for v in cprof.low_cardinality_values if v.lower() == lit.value.lower()]
                                best = ci[0] if ci else cprof.low_cardinality_values[0]
                            else:
                                best = matches[0]
                        findings.append(
                            GateFinding(
                                code="FABRICATED_FILTER_ENUM",
                                gate="Gate1.EnumGround",
                                severity="high",
                                message=(
                                    f"Fabricated Filter Literal: {tname}.{lit.column} = '{lit.value}' does not exist in live warehouse "
                                    f"(valid values: {cprof.low_cardinality_values})."
                                ),
                                suggestion=f"Replace '{lit.value}' with live warehouse value '{best}'.",
                                metadata={
                                    "table": tname,
                                    "column": lit.column,
                                    "bad_value": lit.value,
                                    "suggested_value": best,
                                    "valid_values": cprof.low_cardinality_values,
                                },
                            )
                        )

        # Check implicit business exclusion if prompt requests net/completed revenue without status filter
        if prompt and any(t.name == "orders" for t in parsed.tables):
            p_low = prompt.lower()
            asks_net_rev = any(k in p_low for k in ("revenue", "sales", "completed", "net", "paid"))
            has_status_filter = any(lit.column.lower() == "status" for lit in parsed.string_literals)
            if asks_net_rev and not has_status_filter and "trial_churned" not in parsed.raw_sql.lower():
                findings.append(
                    GateFinding(
                        code="IMPLICIT_EXCLUSION_DROPPED",
                        gate="Gate1.BusinessContext",
                        severity="medium",
                        message=(
                            "Implicit Exclusion Risk: query aggregates 'orders' without filtering out "
                            "status = 'trial_churned' (present in warehouse orders)."
                        ),
                        suggestion="Add status = 'completed' unless gross/all-status orders were explicitly requested.",
                        metadata={"column": "status", "recommended_value": "completed"},
                    )
                )

        has_critical_or_high = any(f.severity in ("critical", "high") for f in findings)
        has_medium = any(f.severity == "medium" for f in findings)
        status = GateStatus.FAIL if has_critical_or_high else (GateStatus.WARN if has_medium else GateStatus.PASS)

        dt = (time.perf_counter() - t0) * 1000.0
        return (
            GateVerdict(
                gate_name="Gate1_AST_Grain_Security",
                status=status,
                latency_ms=round(dt, 3),
                findings=findings,
                telemetry={
                    "ast_engine": parsed.engine,
                    "tables_touched": [t.name for t in parsed.tables],
                    "joins_analyzed": len(parsed.joins),
                    "aggregates_analyzed": len(parsed.aggregates),
                },
            ),
            parsed,
            isolated_sql,
        )
