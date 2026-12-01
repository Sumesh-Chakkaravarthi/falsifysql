"""SQL AST parser, static extractor, and sqlglot[c] adapter.

Provides:
1. Proper SQL tokenization & multi-statement splitting (respecting quotes and comments).
2. Optional `sqlglot[c]` integration when installed (`HAS_SQLGLOT`), paired with a
   zero-dependency recursive/structural AST parser so FalsifySQL runs deterministically
   out-of-the-box without requiring external wheels.
3. Structured AST extraction for tables, aliases, joins, duplicate-sensitive aggregates,
   string literals, date windows, disallowed UDFs, and AST-node tenant filter injection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

try:
    import sqlglot
    from sqlglot import exp as sg_exp

    HAS_SQLGLOT = True
except Exception:  # pragma: no cover - optional extra
    sqlglot = None  # type: ignore[assignment]
    sg_exp = None  # type: ignore[assignment]
    HAS_SQLGLOT = False


@dataclass(slots=True)
class Token:
    kind: str  # WORD, NUMBER, STRING, OP, PUNCT, COMMENT, EOF
    value: str
    pos: int


@dataclass(slots=True)
class TableRef:
    name: str
    alias: str
    is_cte: bool = False
    is_subquery: bool = False


@dataclass(slots=True)
class JoinEdge:
    join_type: str  # INNER, LEFT, RIGHT, FULL, CROSS
    left_table: str | None
    left_col: str | None
    right_table: str
    right_alias: str
    right_col: str | None
    raw_on: str


@dataclass(slots=True)
class AggregateExpr:
    func: str  # SUM, COUNT, AVG, MIN, MAX
    distinct: bool
    arg: str
    table_ref: str | None
    column_ref: str | None
    alias: str | None = None


@dataclass(slots=True)
class StringFilterLiteral:
    table_ref: str | None
    column: str
    operator: str
    value: str


@dataclass(slots=True)
class DatePredicate:
    table_ref: str | None
    column: str
    operator: str  # BETWEEN, >=, <=, >, <, =, DATE_TRUNC
    start_date: str | None = None
    end_date: str | None = None
    raw: str = ""


@dataclass(slots=True)
class ParsedSQL:
    raw_sql: str
    statement_count: int
    statement_type: str  # SELECT, WITH, INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, OTHER
    ctes: list[str] = field(default_factory=list)
    tables: list[TableRef] = field(default_factory=list)
    joins: list[JoinEdge] = field(default_factory=list)
    aggregates: list[AggregateExpr] = field(default_factory=list)
    selected_columns: list[str] = field(default_factory=list)
    group_by_columns: list[str] = field(default_factory=list)
    string_literals: list[StringFilterLiteral] = field(default_factory=list)
    date_predicates: list[DatePredicate] = field(default_factory=list)
    function_calls: list[str] = field(default_factory=list)
    has_order_by: bool = False
    has_limit: bool = False
    has_distinct: bool = False
    has_subquery: bool = False
    max_paren_depth: int = 0
    where_clause: str = ""
    parse_error: str | None = None
    engine: str = "falsifysql_ast"


SQL_KEYWORDS = {
    "SELECT",
    "FROM",
    "WHERE",
    "JOIN",
    "INNER",
    "LEFT",
    "RIGHT",
    "FULL",
    "OUTER",
    "CROSS",
    "ON",
    "GROUP",
    "BY",
    "HAVING",
    "ORDER",
    "LIMIT",
    "OFFSET",
    "AS",
    "AND",
    "OR",
    "NOT",
    "IN",
    "IS",
    "NULL",
    "BETWEEN",
    "LIKE",
    "ILIKE",
    "WITH",
    "UNION",
    "ALL",
    "DISTINCT",
    "CASE",
    "WHEN",
    "THEN",
    "ELSE",
    "END",
    "DESC",
    "ASC",
    "USING",
    "OVER",
    "PARTITION",
}


def tokenize_sql(sql: str) -> list[Token]:
    """Lex SQL into tokens while preserving quotes and stripping comments."""
    tokens: list[Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        # Line comment --
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i)
            i = n if end == -1 else end + 1
            continue
        # Block comment /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        # Single-quoted string literal
        if ch == "'":
            j = i + 1
            buf = []
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    j += 1
                    break
                buf.append(sql[j])
                j += 1
            tokens.append(Token("STRING", "".join(buf), i))
            i = j
            continue
        # Double-quoted or backtick identifier
        if ch in ('"', "`"):
            quote = ch
            j = i + 1
            while j < n and sql[j] != quote:
                j += 1
            tokens.append(Token("WORD", sql[i + 1 : j], i))
            i = min(j + 1, n)
            continue
        # Multi-char operators
        if i + 1 < n and sql[i : i + 2] in ("<=", ">=", "<>", "!=", "||", "::"):
            tokens.append(Token("OP", sql[i : i + 2], i))
            i += 2
            continue
        # Single-char operators / punctuation
        if ch in ("(", ")", ",", ";", ".", "=", "<", ">", "+", "-", "*", "/"):
            kind = "PUNCT" if ch in ("(", ")", ",", ";", ".") else "OP"
            tokens.append(Token(kind, ch, i))
            i += 1
            continue
        # Numbers
        if ch.isdigit():
            j = i
            while j < n and (sql[j].isdigit() or sql[j] == "."):
                j += 1
            tokens.append(Token("NUMBER", sql[i:j], i))
            i = j
            continue
        # Identifiers / keywords
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in ("_", "$")):
                j += 1
            tokens.append(Token("WORD", sql[i:j], i))
            i = j
            continue
        tokens.append(Token("OP", ch, i))
        i += 1
    return tokens


def split_statements(sql: str) -> list[str]:
    """Split SQL text into non-empty statements outside string literals/comments."""
    stmts: list[str] = []
    in_single = False
    in_double = False
    i = 0
    start = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if not in_single and not in_double:
            if ch == "-" and i + 1 < n and sql[i + 1] == "-":
                nl = sql.find("\n", i)
                i = n if nl == -1 else nl + 1
                continue
            if ch == "/" and i + 1 < n and sql[i + 1] == "*":
                end = sql.find("*/", i + 2)
                i = n if end == -1 else end + 2
                continue
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and sql[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            part = sql[start:i].strip()
            if part:
                stmts.append(part)
            start = i + 1
        i += 1
    tail = sql[start:].strip()
    if tail:
        stmts.append(tail)
    return stmts


def _strip_comments(sql: str) -> str:
    """Remove SQL comments outside string literals for structural analysis."""
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if not in_single and ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if not in_single and ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_top_level_comma(expr: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_single = False
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "'":
            in_single = not in_single
        elif not in_single:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                part = expr[start:idx].strip()
                if part:
                    parts.append(part)
                start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def parse_sql(sql: str, dialect: str = "postgres") -> ParsedSQL:
    """Parse SQL into a structured AST representation (with sqlglot[c] when available)."""
    statements = split_statements(sql)
    if not statements:
        return ParsedSQL(
            raw_sql=sql,
            statement_count=0,
            statement_type="EMPTY",
            parse_error="Empty SQL payload",
        )

    first_stmt = _strip_comments(statements[0]).strip()
    tokens = tokenize_sql(first_stmt)
    if not tokens:
        return ParsedSQL(
            raw_sql=sql,
            statement_count=len(statements),
            statement_type="EMPTY",
            parse_error="SQL contains only comments/whitespace",
        )

    stmt_type = tokens[0].value.upper()
    if len(statements) > 1:
        # Still inspect tokens for diagnostics
        return ParsedSQL(
            raw_sql=sql,
            statement_count=len(statements),
            statement_type=stmt_type,
            function_calls=_extract_function_calls(tokens),
            parse_error=f"Multiple SQL statements detected ({len(statements)})",
        )

    # Depth tracking
    depth = 0
    max_depth = 0
    for tok in tokens:
        if tok.value == "(":
            depth += 1
            max_depth = max(max_depth, depth)
        elif tok.value == ")":
            depth = max(0, depth - 1)

    parsed = ParsedSQL(
        raw_sql=sql,
        statement_count=len(statements),
        statement_type=stmt_type,
        function_calls=_extract_function_calls(tokens),
        max_paren_depth=max_depth,
        engine="sqlglot" if HAS_SQLGLOT else "falsifysql_ast",
    )

    if HAS_SQLGLOT:
        try:
            tree = sqlglot.parse_one(first_stmt, read=dialect)
            if tree is not None:
                parsed.statement_type = type(tree).__name__.upper()
                if parsed.statement_type == "SELECT" and first_stmt.upper().startswith("WITH"):
                    parsed.statement_type = "WITH"
                for cte in tree.find_all(sg_exp.CTE):
                    alias = cte.alias_or_name
                    if alias:
                        parsed.ctes.append(alias)
                cte_set = {c.lower() for c in parsed.ctes}
                for tbl in tree.find_all(sg_exp.Table):
                    tname = tbl.name
                    if not tname:
                        continue
                    alias = tbl.alias_or_name or tname
                    parsed.tables.append(
                        TableRef(name=tname, alias=alias, is_cte=tname.lower() in cte_set)
                    )
        except Exception as exc:
            parsed.parse_error = f"SQL syntax error: {exc}"

    # Always run structural extraction so join edges, predicates, aggregates, and dates
    # behave identically across sqlglot and zero-dep environments.
    _populate_structural_ast(first_stmt, parsed)
    return parsed


def _extract_function_calls(tokens: list[Token]) -> list[str]:
    calls: list[str] = []
    for idx in range(len(tokens) - 1):
        if tokens[idx].kind == "WORD" and tokens[idx + 1].value == "(":
            name = tokens[idx].value.lower()
            if name.upper() not in SQL_KEYWORDS and name not in calls:
                calls.append(name)
    return calls


def _extract_ctes(sql: str) -> tuple[list[str], str]:
    """Return (cte_names, main_query_body) when SQL begins with WITH."""
    m = re.match(r"^\s*WITH\s+(?:RECURSIVE\s+)?", sql, re.IGNORECASE)
    if not m:
        return [], sql
    pos = m.end()
    ctes: list[str] = []
    n = len(sql)
    while pos < n:
        name_m = re.match(r"\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(", sql[pos:], re.IGNORECASE)
        if not name_m:
            break
        ctes.append(name_m.group(1))
        paren_start = pos + name_m.end() - 1
        depth = 0
        in_single = False
        i = paren_start
        while i < n:
            ch = sql[i]
            if ch == "'":
                in_single = not in_single
            elif not in_single:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        pos = i + 1
                        break
            i += 1
        else:
            break
        rest = sql[pos:].lstrip()
        if rest.startswith(","):
            pos = sql.find(",", pos) + 1
        else:
            return ctes, rest
    return ctes, sql


def _populate_structural_ast(sql: str, parsed: ParsedSQL) -> None:
    ctes, body = _extract_ctes(sql)
    if ctes and not parsed.ctes:
        parsed.ctes = ctes
    cte_lower = {c.lower() for c in parsed.ctes}

    # Subquery check
    if re.search(r"\(\s*SELECT\b", body, re.IGNORECASE):
        parsed.has_subquery = True

    # Clause flags
    upper_body = body.upper()
    parsed.has_order_by = bool(re.search(r"\bORDER\s+BY\b", upper_body))
    parsed.has_limit = bool(re.search(r"\bLIMIT\b", upper_body))
    parsed.has_distinct = bool(re.search(r"\bSELECT\s+DISTINCT\b", upper_body))

    # Extract SELECT list (top-level up to FROM)
    sel_m = re.search(
        r"\bSELECT\s+(?:DISTINCT\s+)?(.*?)\bFROM\b",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if sel_m:
        select_exprs = _split_top_level_comma(sel_m.group(1))
        parsed.selected_columns = select_exprs
        for expr in select_exprs:
            agg_m = re.search(
                r"\b(SUM|COUNT|AVG|MIN|MAX)\s*\(\s*(DISTINCT\s+)?([^)]+)\)",
                expr,
                re.IGNORECASE,
            )
            if agg_m:
                func = agg_m.group(1).upper()
                distinct = bool(agg_m.group(2))
                arg = agg_m.group(3).strip()
                t_ref, c_ref = _split_qual(arg)
                alias_m = re.search(r"\bAS\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*$", expr, re.IGNORECASE)
                parsed.aggregates.append(
                    AggregateExpr(
                        func=func,
                        distinct=distinct,
                        arg=arg,
                        table_ref=t_ref,
                        column_ref=c_ref,
                        alias=alias_m.group(1) if alias_m else None,
                    )
                )

    # Extract base FROM table (unless already populated cleanly by sqlglot)
    from_m = re.search(
        r"\bFROM\s+([a-zA-Z_][a-zA-Z0-9_\.]*)(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?",
        body,
        re.IGNORECASE,
    )
    alias_to_table: dict[str, str] = {}
    if from_m:
        tname = from_m.group(1).split(".")[-1]
        cand_alias = from_m.group(2)
        if cand_alias and cand_alias.upper() in SQL_KEYWORDS:
            cand_alias = None
        alias = cand_alias or tname
        alias_to_table[alias.lower()] = tname
        alias_to_table[tname.lower()] = tname
        if not any(t.name.lower() == tname.lower() and t.alias.lower() == alias.lower() for t in parsed.tables):
            parsed.tables.append(
                TableRef(name=tname, alias=alias, is_cte=tname.lower() in cte_lower)
            )

    # Extract JOIN clauses
    join_pattern = re.compile(
        r"\b((?:INNER|LEFT|RIGHT|FULL|CROSS)(?:\s+OUTER)?\s+)?JOIN\s+"
        r"([a-zA-Z_][a-zA-Z0-9_\.]*)"
        r"(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?"
        r"(?:\s+ON\s+([^\n;]+?))?(?=\s+(?:INNER|LEFT|RIGHT|FULL|CROSS)?\s*JOIN\b|\s+WHERE\b|\s+GROUP\b|\s+HAVING\b|\s+ORDER\b|\s+LIMIT\b|$)",
        re.IGNORECASE | re.DOTALL,
    )
    for jm in join_pattern.finditer(body):
        jtype = (jm.group(1) or "INNER").strip().upper()
        rtable = jm.group(2).split(".")[-1]
        ralias = jm.group(3)
        if ralias and ralias.upper() in SQL_KEYWORDS:
            ralias = None
        ralias = ralias or rtable
        on_expr = (jm.group(4) or "").strip()
        alias_to_table[ralias.lower()] = rtable
        alias_to_table[rtable.lower()] = rtable
        if not any(t.name.lower() == rtable.lower() and t.alias.lower() == ralias.lower() for t in parsed.tables):
            parsed.tables.append(
                TableRef(name=rtable, alias=ralias, is_cte=rtable.lower() in cte_lower)
            )
        left_t, left_c, right_c = _parse_join_on(on_expr, alias_to_table, rtable, ralias)
        parsed.joins.append(
            JoinEdge(
                join_type=jtype,
                left_table=left_t,
                left_col=left_c,
                right_table=rtable,
                right_alias=ralias,
                right_col=right_c,
                raw_on=on_expr,
            )
        )

    # Ensure existing sqlglot tables map aliases too
    for tref in parsed.tables:
        alias_to_table.setdefault(tref.alias.lower(), tref.name)
        alias_to_table.setdefault(tref.name.lower(), tref.name)

    # Extract WHERE / HAVING body
    where_m = re.search(
        r"\bWHERE\s+(.*?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if where_m:
        parsed.where_clause = where_m.group(1).strip()
        _extract_predicates(parsed.where_clause, alias_to_table, parsed)

    having_m = re.search(
        r"\bHAVING\s+(.*?)(?=\bORDER\s+BY\b|\bLIMIT\b|$)",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if having_m:
        _extract_predicates(having_m.group(1).strip(), alias_to_table, parsed)

    # GROUP BY
    gb_m = re.search(
        r"\bGROUP\s+BY\s+(.*?)(?=\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if gb_m:
        parsed.group_by_columns = [c.strip() for c in _split_top_level_comma(gb_m.group(1))]


def _split_qual(expr: str) -> tuple[str | None, str | None]:
    clean = expr.strip()
    if clean == "*" or "(" in clean:
        return None, clean
    if "." in clean:
        parts = clean.split(".", 1)
        return parts[0].strip('"` '), parts[1].strip('"` ')
    return None, clean.strip('"` ')


def _parse_join_on(
    on_expr: str,
    alias_to_table: dict[str, str],
    right_table: str,
    right_alias: str,
) -> tuple[str | None, str | None, str | None]:
    eq_m = re.search(
        r"([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)",
        on_expr,
    )
    if not eq_m:
        return None, None, None
    a1, c1, a2, c2 = eq_m.group(1), eq_m.group(2), eq_m.group(3), eq_m.group(4)
    if a2.lower() in (right_alias.lower(), right_table.lower()):
        return alias_to_table.get(a1.lower(), a1), c1, c2
    if a1.lower() in (right_alias.lower(), right_table.lower()):
        return alias_to_table.get(a2.lower(), a2), c2, c1
    return alias_to_table.get(a1.lower(), a1), c1, c2


def _extract_predicates(
    clause: str,
    alias_to_table: dict[str, str],
    parsed: ParsedSQL,
) -> None:
    # Equality / IN / != string literals
    eq_str = re.finditer(
        r"(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?([a-zA-Z_][a-zA-Z0-9_]*)\s*(=|!=|<>|LIKE|ILIKE)\s*'([^']*)'",
        clause,
        re.IGNORECASE,
    )
    for m in eq_str:
        t_alias, col, op, val = m.group(1), m.group(2), m.group(3).upper(), m.group(4)
        tname = alias_to_table.get(t_alias.lower(), t_alias) if t_alias else None
        # Distinguish date literals vs enum string literals
        if re.match(r"^\d{4}-\d{2}-\d{2}", val):
            parsed.date_predicates.append(
                DatePredicate(
                    table_ref=tname,
                    column=col,
                    operator=op,
                    start_date=val[:10],
                    raw=m.group(0),
                )
            )
        else:
            parsed.string_literals.append(
                StringFilterLiteral(table_ref=tname, column=col, operator=op, value=val)
            )

    # IN ('A', 'B')
    in_str = re.finditer(
        r"(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?([a-zA-Z_][a-zA-Z0-9_]*)\s+IN\s*\(([^)]+)\)",
        clause,
        re.IGNORECASE,
    )
    for m in in_str:
        t_alias, col, items = m.group(1), m.group(2), m.group(3)
        tname = alias_to_table.get(t_alias.lower(), t_alias) if t_alias else None
        for lit in re.findall(r"'([^']*)'", items):
            parsed.string_literals.append(
                StringFilterLiteral(table_ref=tname, column=col, operator="IN", value=lit)
            )

    # BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'
    btw = re.finditer(
        r"(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?([a-zA-Z_][a-zA-Z0-9_]*)\s+BETWEEN\s+'(\d{4}-\d{2}-\d{2})[^']*'\s+AND\s+'(\d{4}-\d{2}-\d{2})[^']*'",
        clause,
        re.IGNORECASE,
    )
    for m in btw:
        t_alias, col, d1, d2 = m.group(1), m.group(2), m.group(3), m.group(4)
        tname = alias_to_table.get(t_alias.lower(), t_alias) if t_alias else None
        parsed.date_predicates.append(
            DatePredicate(
                table_ref=tname,
                column=col,
                operator="BETWEEN",
                start_date=d1,
                end_date=d2,
                raw=m.group(0),
            )
        )

    # >=, <=, >, < date bounds
    cmp_date = re.finditer(
        r"(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?([a-zA-Z_][a-zA-Z0-9_]*)\s*(>=|<=|>|<)\s*'(\d{4}-\d{2}-\d{2})[^']*'",
        clause,
        re.IGNORECASE,
    )
    for m in cmp_date:
        t_alias, col, op, d1 = m.group(1), m.group(2), m.group(3), m.group(4)
        tname = alias_to_table.get(t_alias.lower(), t_alias) if t_alias else None
        parsed.date_predicates.append(
            DatePredicate(
                table_ref=tname,
                column=col,
                operator=op,
                start_date=d1,
                raw=m.group(0),
            )
        )


def inject_tenant_isolation(
    sql: str,
    tenant_id: str,
    tenant_column: str = "tenant_id",
    table_columns: dict[str, set[str]] | None = None,
) -> str:
    """AST-level injection of tenant_id predicates onto every physical Table node.

    Uses sqlglot AST transformation when available, and falls back to structural
    clause injection on our parsed TableRef nodes.
    """
    if not tenant_id:
        return sql

    safe_tenant = tenant_id.replace("'", "''")
    parsed = parse_sql(sql)
    if parsed.statement_count != 1 or parsed.statement_type not in ("SELECT", "WITH"):
        return sql

    # Determine which table aliases have tenant_column
    eligible: list[TableRef] = []
    for tref in parsed.tables:
        if tref.is_cte:
            continue
        if table_columns is not None:
            cols = table_columns.get(tref.name, set())
            if tenant_column not in cols:
                continue
        eligible.append(tref)

    if not eligible:
        return sql

    if HAS_SQLGLOT:
        try:
            tree = sqlglot.parse_one(sql, read="postgres")
            cte_names = {c.alias_or_name.lower() for c in tree.find_all(sg_exp.CTE) if c.alias_or_name}
            for select_node in tree.find_all(sg_exp.Select):
                # Find direct table refs in this SELECT scope
                predicates = []
                from_node = select_node.args.get("from")
                joins = select_node.args.get("joins") or []
                scope_tables: list[sg_exp.Table] = []
                if from_node and isinstance(from_node.this, sg_exp.Table):
                    scope_tables.append(from_node.this)
                for j in joins:
                    if isinstance(j.this, sg_exp.Table):
                        scope_tables.append(j.this)
                for tbl in scope_tables:
                    tname = tbl.name
                    if not tname or tname.lower() in cte_names:
                        continue
                    if table_columns is not None and tenant_column not in table_columns.get(tname, set()):
                        continue
                    qual = tbl.alias_or_name or tname
                    predicates.append(f"{qual}.{tenant_column} = '{safe_tenant}'")
                if predicates:
                    cond = sqlglot.parse_one(" AND ".join(predicates), read="postgres")
                    existing_where = select_node.args.get("where")
                    if existing_where:
                        new_where = sg_exp.and_(existing_where.this, cond)
                        select_node.set("where", sg_exp.Where(this=new_where))
                    else:
                        select_node.set("where", sg_exp.Where(this=cond))
            return tree.sql(dialect="postgres")
        except Exception:
            pass

    # Structural fallback: wrap or inject predicate into WHERE cleanly
    preds = [f"{t.alias}.{tenant_column} = '{safe_tenant}'" for t in eligible]
    pred_str = " AND ".join(preds)

    # Check if already contains exact tenant_id filter for primary alias
    if all(f"{t.alias}.{tenant_column}" in sql or f"{t.name}.{tenant_column}" in sql for t in eligible):
        return sql

    # Inject safely into top-level WHERE (or before GROUP BY / HAVING / ORDER BY / LIMIT)
    # Match outer WHERE only if not inside CTE
    ctes, body = _extract_ctes(sql)
    prefix = sql[: len(sql) - len(body)] if ctes else ""
    where_m = re.search(
        r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if where_m:
        existing = where_m.group(1).strip()
        new_where = f" WHERE ({existing}) AND ({pred_str}) "
        updated_body = body[: where_m.start()] + new_where + body[where_m.end() :]
        return prefix + updated_body

    tail_m = re.search(r"\b(GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT)\b", body, re.IGNORECASE)
    if tail_m:
        idx = tail_m.start()
        updated_body = body[:idx].rstrip() + f" WHERE {pred_str} " + body[idx:]
        return prefix + updated_body
    return prefix + body.rstrip().rstrip(";") + f" WHERE {pred_str}"
