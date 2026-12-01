"""Versioned Living Context Store (SQLite + Cosine Vector Search + pgvector Schema Adapter)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sqlite3
from typing import Any

PGVECTOR_DDL = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS living_context_rules (
    rule_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    kind TEXT NOT NULL,           -- 'regime_break' | 'synonym' | 'join_rule'
    metric_name TEXT,
    effective_date TEXT,
    rule_key TEXT NOT NULL,
    note TEXT NOT NULL,
    source_commit TEXT,
    embedding vector(64),
    confirmed_by TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
"""


def _embed_text(text: str, dim: int = 64) -> list[float]:
    """Deterministic normalized character-trigram + token feature hashing embedding."""
    vec = [0.0] * dim
    tokens = re.findall(r"[a-z0-9_]+", text.lower())
    for tok in tokens:
        h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).hexdigest(), 16)
        vec[h % dim] += 1.0
        for i in range(max(0, len(tok) - 2)):
            tri = tok[i : i + 3]
            ht = int(hashlib.blake2b(tri.encode("utf-8"), digest_size=8).hexdigest(), 16)
            vec[ht % dim] += 0.5
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def _cosine_sim(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class LivingContextStore:
    """Stores analyst-confirmed regime shifts, synonyms, and join rules with vector recall."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS living_context_rules (
                rule_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                metric_name TEXT,
                effective_date TEXT,
                rule_key TEXT NOT NULL,
                note TEXT NOT NULL,
                source_commit TEXT,
                embedding_json TEXT NOT NULL,
                confirmed_by TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        self.conn.commit()
        self._seed_defaults()

    def _seed_defaults(self) -> None:
        cnt = self.conn.execute("SELECT COUNT(*) FROM living_context_rules").fetchone()[0]
        if cnt > 0:
            return
        defaults = [
            (
                "ctx_regime_lead_score",
                "acme_corp",
                "regime_break",
                "qualified_leads",
                "2026-10-15",
                "lead_score_cutoff_70_to_80",
                "RevOps raised MQL lead_score threshold from 70 to 80 in dbt PR #412; drop reflects stricter scoring, not ad spend.",
                "dbt-models@9a4e21b",
                "revops_lead",
            ),
            (
                "ctx_synonym_apac",
                "acme_corp",
                "synonym",
                "region",
                "2026-01-01",
                "APAC",
                "Business term 'APAC' maps to orders.region = 'Asia-Pacific'.",
                "analytics-catalog@31f0c8",
                "data_eng",
            ),
            (
                "ctx_join_payments",
                "acme_corp",
                "join_rule",
                "revenue",
                "2026-01-01",
                "orders_payments_1_to_N",
                "orders -> payments is 1:N (multiple installments). Pre-aggregate payments by order_id before summing orders.amount.",
                "warehouse-erd@77b12e",
                "analytics_eng",
            ),
            (
                "ctx_snapshot_inventory",
                "acme_corp",
                "join_rule",
                "inventory_value",
                "2026-01-01",
                "inventory_snapshots_daily",
                "inventory_snapshots stores daily point-in-time stock. Never SUM across multiple snapshot_date partitions.",
                "warehouse-erd@88c401",
                "finops",
            ),
        ]
        now = datetime.now(timezone.utc).isoformat()
        for rid, tid, kind, metric, eff, key, note, commit, conf in defaults:
            emb = json.dumps(_embed_text(f"{kind} {metric} {key} {note}"))
            self.conn.execute(
                "INSERT INTO living_context_rules VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rid, tid, kind, metric, eff, key, note, commit, emb, conf, now),
            )
        self.conn.commit()

    def confirm_rule(
        self,
        tenant_id: str,
        kind: str,
        rule_key: str,
        note: str,
        metric_name: str = "",
        effective_date: str = "",
        source_commit: str = "analyst-ui",
        confirmed_by: str = "analyst",
    ) -> dict[str, Any]:
        rid = "ctx_" + hashlib.sha256(f"{tenant_id}:{kind}:{rule_key}".encode()).hexdigest()[:12]
        emb = json.dumps(_embed_text(f"{kind} {metric_name} {rule_key} {note}"))
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            """
            INSERT OR REPLACE INTO living_context_rules
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (rid, tenant_id, kind, metric_name, effective_date, rule_key, note, source_commit, emb, confirmed_by, now),
        )
        self.conn.commit()
        return {"rule_id": rid, "kind": kind, "rule_key": rule_key, "note": note, "created_at": now}

    def lookup_regime_context(
        self,
        metric_name: str,
        around_date: str,
        tenant_id: str = "acme_corp",
    ) -> dict[str, Any] | None:
        rows = self.conn.execute(
            "SELECT * FROM living_context_rules WHERE tenant_id = ? AND kind = 'regime_break'",
            (tenant_id,),
        ).fetchall()
        for r in rows:
            if r["metric_name"] == metric_name or (around_date and r["effective_date"] == around_date):
                return dict(r)
        return None

    def semantic_search(self, query: str, tenant_id: str = "acme_corp", top_k: int = 3) -> list[dict[str, Any]]:
        q_emb = _embed_text(query)
        rows = self.conn.execute(
            "SELECT * FROM living_context_rules WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchall()
        scored = []
        for r in rows:
            emb = json.loads(r["embedding_json"])
            sim = _cosine_sim(q_emb, emb)
            scored.append(
                {
                    "rule_id": r["rule_id"],
                    "kind": r["kind"],
                    "metric_name": r["metric_name"],
                    "effective_date": r["effective_date"],
                    "rule_key": r["rule_key"],
                    "note": r["note"],
                    "source_commit": r["source_commit"],
                    "similarity": round(sim, 4),
                }
            )
        scored.sort(key=lambda d: d["similarity"], reverse=True)
        return scored[:top_k]

    def list_rules(self, tenant_id: str = "acme_corp") -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT rule_id, kind, metric_name, effective_date, rule_key, note, source_commit, confirmed_by, created_at "
            "FROM living_context_rules WHERE tenant_id = ? ORDER BY created_at DESC",
            (tenant_id,),
        ).fetchall()
        return [dict(r) for r in rows]
