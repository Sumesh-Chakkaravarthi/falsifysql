"""4-Signal RLVR Verifiable Reward Evaluator for GRPO training & inference scoring."""

from __future__ import annotations

from dataclasses import dataclass
import re

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.verifier import Gate1Verifier
from falsifysql.models import GateStatus, SchemaProfile
from falsifysql.sql_ast import parse_sql
from falsifysql.warehouse.connector import SQLiteConnector
from falsifysql.warehouse.counterexample import verify_against_counterexample


@dataclass(slots=True)
class RewardWeights:
    """Default RLVR reward weights (tunable in GRPO ablations)."""

    syntax_safe: float = 0.20
    grain_clean: float = 0.25
    counterexample_ex: float = 0.40
    abstention: float = 0.15


class RLVRRewardEvaluator:
    """Computes deterministic verifiable GRPO rollout rewards against Base + Counterexample DBs."""

    def __init__(self, config: FalsifyConfig | None = None, weights: RewardWeights | None = None) -> None:
        self.config = config or FalsifyConfig()
        self.weights = weights or RewardWeights()
        self.gate1 = Gate1Verifier(self.config)

    def score_rollout(
        self,
        candidate_output: str,
        gold_sql: str,
        schema: SchemaProfile,
        base_db: SQLiteConnector,
        ce_db: SQLiteConnector,
        prompt: str = "",
        should_abstain: bool = False,
    ) -> tuple[float, dict[str, float]]:
        """Score a single GRPO rollout o_i across the 4 verifiable RLVR signals."""
        text = candidate_output.strip()
        is_refusal = bool(re.match(r"^REFUSE\s*\(", text, re.IGNORECASE))

        # Signal 4: Calibrated Abstention (-1 or +1)
        if should_abstain:
            r_abs = 1.0 if is_refusal else -1.0
            r_syn = 1.0 if is_refusal else 0.0
            r_grain = 1.0 if is_refusal else 0.0
            r_ce = 1.0 if is_refusal else 0.0
            total = (
                self.weights.syntax_safe * r_syn
                + self.weights.grain_clean * r_grain
                + self.weights.counterexample_ex * r_ce
                + self.weights.abstention * r_abs
            )
            return round(total, 4), {
                "R_syntax_safe": r_syn,
                "R_grain_clean": r_grain,
                "R_counterexample_EX": r_ce,
                "R_abstention": r_abs,
            }

        if is_refusal:
            # False refusal on answerable prompt
            r_abs = -1.0
            total = self.weights.abstention * r_abs
            return round(total, 4), {
                "R_syntax_safe": 0.0,
                "R_grain_clean": 0.0,
                "R_counterexample_EX": 0.0,
                "R_abstention": r_abs,
            }

        # Answerable prompt: parse & verify AST safety + Gate 1 grain cleanliness
        parsed = parse_sql(text, dialect=base_db.dialect)
        ok_explain, _ = base_db.explain(text) if parsed.statement_count == 1 and not parsed.parse_error else (False, "invalid")
        r_syn = 1.0 if (parsed.statement_count == 1 and parsed.statement_type in ("SELECT", "WITH") and ok_explain) else 0.0

        verdict, _, _ = self.gate1.verify(text, schema=schema, connector=base_db, prompt=prompt)
        r_grain = 1.0 if verdict.status != GateStatus.FAIL else 0.0

        # Counterexample Micro-DB Execution Equivalence against Gold SQL
        r_ce = 0.0
        if r_syn > 0.0:
            try:
                base_cand = base_db.query(text, read_only=True)
                base_gold = base_db.query(gold_sql, read_only=True)
                ce_cand = ce_db.query(text, read_only=True)
                ce_gold = ce_db.query(gold_sql, read_only=True)
                if _rows_equivalent(base_cand, base_gold) and _rows_equivalent(ce_cand, ce_gold):
                    r_ce = 1.0
            except Exception:
                r_ce = 0.0

        r_abs = 1.0  # Correctly did not falsely abstain
        total = (
            self.weights.syntax_safe * r_syn
            + self.weights.grain_clean * r_grain
            + self.weights.counterexample_ex * r_ce
            + self.weights.abstention * r_abs
        )
        return round(total, 4), {
            "R_syntax_safe": r_syn,
            "R_grain_clean": r_grain,
            "R_counterexample_EX": r_ce,
            "R_abstention": r_abs,
        }


def _rows_equivalent(a: list[dict], b: list[dict]) -> bool:
    if len(a) != len(b):
        return False
    if not a:
        return True

    def _norm_row(row: dict) -> tuple:
        vals = []
        for v in row.values():
            if isinstance(v, float):
                vals.append(round(v, 2))
            else:
                vals.append(v)
        return tuple(vals)

    sa = sorted(_norm_row(r) for r in a)
    sb = sorted(_norm_row(r) for r in b)
    return sa == sb
