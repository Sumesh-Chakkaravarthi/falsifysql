"""AST-level SQL security guard & multi-tenancy filter injector."""

from __future__ import annotations

from falsifysql.config import SecurityPolicy
from falsifysql.models import GateFinding, SchemaProfile
from falsifysql.sql_ast import ParsedSQL, inject_tenant_isolation


def verify_ast_security(
    parsed: ParsedSQL,
    policy: SecurityPolicy,
    schema: SchemaProfile | None = None,
) -> tuple[bool, list[GateFinding], str]:
    """Enforce single-statement SELECT/WITH allowlisting, UDF bans, and tenant AST injection.

    Returns:
        (is_safe, findings, isolated_sql)
    """
    findings: list[GateFinding] = []

    if parsed.statement_count == 0:
        findings.append(
            GateFinding(
                code="EMPTY_SQL",
                gate="Gate1.Security",
                severity="critical",
                message="Empty SQL payload rejected by AST security gate.",
            )
        )
        return False, findings, parsed.raw_sql

    if parsed.statement_count > 1:
        findings.append(
            GateFinding(
                code="MULTI_STATEMENT_INJECTION",
                gate="Gate1.Security",
                severity="critical",
                message=(
                    f"Rejected multi-statement payload ({parsed.statement_count} statements). "
                    "Only single-statement read-only SELECT/WITH ASTs are permitted."
                ),
                suggestion="Split into separate verified read-only queries.",
            )
        )
        return False, findings, parsed.raw_sql

    if parsed.statement_type not in policy.allow_statements:
        findings.append(
            GateFinding(
                code="DISALLOWED_STATEMENT_TYPE",
                gate="Gate1.Security",
                severity="critical",
                message=(
                    f"Blocked non-read statement type '{parsed.statement_type}'. "
                    f"Allowlist permits only {policy.allow_statements}."
                ),
            )
        )
        return False, findings, parsed.raw_sql

    blocked_set = {u.lower() for u in policy.blocked_udfs}
    hit_udfs = [fn for fn in parsed.function_calls if fn.lower() in blocked_set]
    if hit_udfs:
        findings.append(
            GateFinding(
                code="BLOCKED_UDF_CALL",
                gate="Gate1.Security",
                severity="critical",
                message=f"Blocked high-risk UDF/system function(s) in AST: {', '.join(hit_udfs)}.",
                suggestion="Remove side-effecting or external-I/O database functions.",
            )
        )
        return False, findings, parsed.raw_sql

    if parsed.max_paren_depth > policy.max_ast_depth:
        findings.append(
            GateFinding(
                code="AST_DEPTH_EXCEEDED",
                gate="Gate1.Security",
                severity="high",
                message=f"AST nesting depth ({parsed.max_paren_depth}) exceeds policy limit ({policy.max_ast_depth}).",
            )
        )
        return False, findings, parsed.raw_sql

    if len(parsed.joins) > policy.max_joins:
        findings.append(
            GateFinding(
                code="JOIN_FANOUT_LIMIT",
                gate="Gate1.Security",
                severity="high",
                message=f"Query contains {len(parsed.joins)} joins (max allowed: {policy.max_joins}).",
            )
        )
        return False, findings, parsed.raw_sql

    isolated_sql = parsed.raw_sql
    if policy.enforced_tenant_id:
        table_cols = (
            {tname: set(tprof.columns.keys()) for tname, tprof in schema.tables.items()}
            if schema is not None
            else None
        )
        isolated_sql = inject_tenant_isolation(
            parsed.raw_sql,
            tenant_id=policy.enforced_tenant_id,
            tenant_column=policy.tenant_column,
            table_columns=table_cols,
        )
        if isolated_sql != parsed.raw_sql:
            findings.append(
                GateFinding(
                    code="TENANT_ISOLATION_INJECTED",
                    gate="Gate1.Security",
                    severity="info",
                    message=f"AST-injected mandatory tenant predicate ({policy.tenant_column} = '{policy.enforced_tenant_id}').",
                )
            )

    return True, findings, isolated_sql
