"""Empirical Schema and Functional-Dependency (Grain-FD) Profiler."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from falsifysql.config import GateThresholds
from falsifysql.models import ColumnProfile, JoinMultiplicity, SchemaProfile, TableProfile
from falsifysql.warehouse.connector import WarehouseConnector


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class EmpiricalSchemaProfiler:
    """Profiles tables, candidate keys, empirical join cardinalities, snapshot grains, and enums."""

    def __init__(self, thresholds: GateThresholds | None = None) -> None:
        self.thresholds = thresholds or GateThresholds()

    def profile(self, connector: WarehouseConnector, include_tables: list[str] | None = None) -> SchemaProfile:
        table_names = include_tables or connector.list_tables()
        tables: dict[str, TableProfile] = {}

        for tname in table_names:
            tprof = self._profile_table(connector, tname)
            tables[tname] = tprof

        join_graph = self._infer_join_graph(connector, tables)
        return SchemaProfile(
            tables=tables,
            join_graph=join_graph,
            profiled_at_utc=datetime.now(timezone.utc).isoformat(),
        )

    def _profile_table(self, connector: WarehouseConnector, tname: str) -> TableProfile:
        qt = _quote_ident(tname)
        cnt_rows = connector.query(f"SELECT COUNT(*) AS n FROM {qt}")
        row_count = int(cnt_rows[0]["n"]) if cnt_rows else 0

        col_defs = connector.list_columns(tname)
        columns: dict[str, ColumnProfile] = {}
        pk_candidates: list[str] = []

        for cname, dtype in col_defs:
            qc = _quote_ident(cname)
            stats = connector.query(
                f"SELECT COUNT(DISTINCT {qc}) AS d_cnt, "
                f"SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END) AS null_cnt, "
                f"MIN({qc}) AS min_v, MAX({qc}) AS max_v "
                f"FROM {qt}"
            )[0]
            d_cnt = int(stats["d_cnt"] or 0)
            null_cnt = int(stats["null_cnt"] or 0)
            uniq_ratio = (d_cnt / row_count) if row_count > 0 else 0.0
            is_cand_key = (
                row_count > 0
                and null_cnt == 0
                and uniq_ratio >= self.thresholds.uniqueness_key_threshold
            )
            if is_cand_key:
                pk_candidates.append(cname)

            low_vals: list[str] = []
            is_text = "TEXT" in dtype.upper() or "CHAR" in dtype.upper() or "STR" in dtype.upper()
            is_date = "date" in cname.lower() or "time" in cname.lower() or "month" in cname.lower()
            if is_text and not is_date and 0 < d_cnt <= self.thresholds.low_cardinality_limit:
                val_rows = connector.query(
                    f"SELECT DISTINCT {qc} AS v FROM {qt} WHERE {qc} IS NOT NULL ORDER BY {qc}"
                )
                low_vals = [str(r["v"]) for r in val_rows]

            columns[cname] = ColumnProfile(
                name=cname,
                dtype=dtype,
                row_count=row_count,
                distinct_count=d_cnt,
                null_count=null_cnt,
                uniqueness_ratio=round(uniq_ratio, 6),
                is_candidate_key=is_cand_key,
                is_date_like=is_date,
                low_cardinality_values=low_vals,
                min_value=stats["min_v"],
                max_value=stats["max_v"],
            )

        # Detect periodic snapshot tables: (snapshot_date / as_of_date, entity_key)
        is_snapshot = False
        snap_date_col: str | None = None
        entity_col: str | None = None
        distinct_snap_dates = 0
        composite_keys: list[tuple[str, ...]] = []

        date_cols = [
            c
            for c, cp in columns.items()
            if cp.is_date_like and ("snapshot" in c.lower() or "as_of" in c.lower())
        ]
        if not date_cols:
            date_cols = [c for c, cp in columns.items() if cp.is_date_like]

        entity_candidates = [
            c
            for c, cp in columns.items()
            if not cp.is_date_like
            and c not in pk_candidates
            and ("sku" in c.lower() or "account" in c.lower() or "product" in c.lower() or "entity" in c.lower())
        ]

        if date_cols and row_count > 0:
            dcol = date_cols[0]
            d_distinct = columns[dcol].distinct_count
            if ("snapshot" in tname.lower() or "snapshot" in dcol.lower() or "as_of" in dcol.lower()) and d_distinct > 1:
                is_snapshot = True
                snap_date_col = dcol
                distinct_snap_dates = d_distinct
                if entity_candidates:
                    entity_col = entity_candidates[0]
                    composite_keys.append((dcol, entity_col))

        return TableProfile(
            name=tname,
            row_count=row_count,
            columns=columns,
            primary_key_candidates=pk_candidates,
            composite_key_candidates=composite_keys,
            is_snapshot_table=is_snapshot,
            snapshot_date_column=snap_date_col,
            entity_key_column=entity_col,
            distinct_snapshot_dates=distinct_snap_dates,
        )

    def _infer_join_graph(
        self,
        connector: WarehouseConnector,
        tables: dict[str, TableProfile],
    ) -> list[JoinMultiplicity]:
        edges: list[JoinMultiplicity] = []
        table_names = list(tables.keys())
        for i, left_name in enumerate(table_names):
            left_prof = tables[left_name]
            for right_name in table_names[i + 1 :]:
                right_prof = tables[right_name]
                shared_keys = [
                    col
                    for col in left_prof.columns
                    if col in right_prof.columns and (col.endswith("_id") or col in ("sku", "customer_id", "order_id"))
                ]
                for key in shared_keys:
                    if key == "tenant_id":
                        continue
                    l_col = left_prof.columns[key]
                    r_col = right_prof.columns[key]
                    l_uniq = l_col.is_candidate_key
                    r_uniq = r_col.is_candidate_key

                    # Empirical expansion factor = avg right rows per matched left key
                    l_ratio = (left_prof.row_count / max(1, l_col.distinct_count))
                    r_ratio = (right_prof.row_count / max(1, r_col.distinct_count))

                    if l_uniq and r_uniq:
                        mult_lr, mult_rl = "1:1", "1:1"
                    elif l_uniq and not r_uniq:
                        mult_lr, mult_rl = "1:N", "N:1"
                    elif not l_uniq and r_uniq:
                        mult_lr, mult_rl = "N:1", "1:N"
                    else:
                        mult_lr, mult_rl = "N:M", "N:M"

                    edges.append(
                        JoinMultiplicity(
                            left_table=left_name,
                            right_table=right_name,
                            left_key=key,
                            right_key=key,
                            multiplicity=mult_lr,
                            expansion_factor=round(r_ratio, 3),
                        )
                    )
                    edges.append(
                        JoinMultiplicity(
                            left_table=right_name,
                            right_table=left_name,
                            left_key=key,
                            right_key=key,
                            multiplicity=mult_rl,
                            expansion_factor=round(l_ratio, 3),
                        )
                    )
        return edges
