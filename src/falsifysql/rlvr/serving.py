"""vLLM + XGrammar Guided Decoding Serving Config, SQL EBNF Grammar, and Latency Benchmark."""

from __future__ import annotations

SQL_REPAIR_EBNF = r"""
root ::= repair_or_refuse
repair_or_refuse ::= refuse_stmt | select_query
refuse_stmt ::= "REFUSE(" reason_text ")"
reason_text ::= [^\)]+
select_query ::= (with_clause ws)? select_stmt ";"?
with_clause ::= "WITH" ws cte_def ("," ws cte_def)* ws
cte_def ::= ident ws "AS" ws "(" ws select_stmt ws ")"
select_stmt ::= "SELECT" ws ("DISTINCT" ws)? select_list ws "FROM" ws table_ref (ws join_clause)* (ws where_clause)? (ws group_clause)? (ws order_clause)? (ws limit_clause)?
select_list ::= [^;]+
table_ref ::= ident (ws ("AS" ws)? ident)?
join_clause ::= (("INNER" | "LEFT" | "RIGHT") ws)? "JOIN" ws table_ref ws "ON" ws [^;]+
where_clause ::= "WHERE" ws [^;]+
group_clause ::= "GROUP BY" ws [^;]+
order_clause ::= "ORDER BY" ws [^;]+
limit_clause ::= "LIMIT" ws [0-9]+
ident ::= [a-zA-Z_][a-zA-Z0-9_]*
ws ::= [ \t\r\n]+
"""


def build_vllm_serve_command(
    model_path: str = "checkpoints/falsifysql-qwen3-8b-rlvr",
    port: int = 8000,
) -> list[str]:
    """Build production vLLM command with XGrammar guided decoding and Qwen3 reasoning support."""
    return [
        "vllm",
        "serve",
        model_path,
        "--port",
        str(port),
        "--dtype",
        "bfloat16",
        "--max-model-len",
        "16384",
        "--guided-decoding-backend",
        "xgrammar",
        "--structured-outputs-config.enable_in_reasoning=True",
    ]
