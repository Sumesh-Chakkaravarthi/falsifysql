"""Unified read-only warehouse connector for SQLite, DuckDB, and PostgreSQL."""

from __future__ import annotations

from abc import ABC, abstractmethod
import sqlite3
from typing import Any

try:
    import duckdb  # type: ignore

    HAS_DUCKDB = True
except Exception:
    duckdb = None
    HAS_DUCKDB = False


class WarehouseConnector(ABC):
    """Abstract database adapter supporting catalog inspection, EXPLAIN, and read-only execution."""

    dialect: str = "sqlite"

    @abstractmethod
    def list_tables(self) -> list[str]:
        ...

    @abstractmethod
    def list_columns(self, table: str) -> list[tuple[str, str]]:
        ...

    @abstractmethod
    def query(self, sql: str, read_only: bool = True) -> list[dict[str, Any]]:
        ...

    @abstractmethod
    def explain(self, sql: str) -> tuple[bool, str]:
        ...


class SQLiteConnector(WarehouseConnector):
    """In-memory or file-backed SQLite connector with query_only read-only backstop."""

    dialect = "sqlite"

    def __init__(self, conn: sqlite3.Connection | None = None, db_path: str = ":memory:") -> None:
        if conn is not None:
            self.conn = conn
        else:
            self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def list_tables(self) -> list[str]:
        cur = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [row[0] for row in cur.fetchall()]

    def list_columns(self, table: str) -> list[tuple[str, str]]:
        safe_tbl = table.replace('"', '""')
        cur = self.conn.execute(f'PRAGMA table_info("{safe_tbl}")')
        return [(row[1], row[2] or "TEXT") for row in cur.fetchall()]

    def query(self, sql: str, read_only: bool = True) -> list[dict[str, Any]]:
        if read_only:
            self.conn.execute("PRAGMA query_only = ON")
        try:
            cur = self.conn.execute(sql)
            cols = [desc[0] for desc in (cur.description or [])]
            return [dict(zip(cols, tuple(r))) for r in cur.fetchall()]
        finally:
            if read_only:
                self.conn.execute("PRAGMA query_only = OFF")

    def explain(self, sql: str) -> tuple[bool, str]:
        try:
            self.conn.execute("PRAGMA query_only = ON")
            cur = self.conn.execute(f"EXPLAIN QUERY PLAN {sql}")
            plan_lines = [" | ".join(str(x) for x in r) for r in cur.fetchall()]
            return True, "\n".join(plan_lines)
        except Exception as exc:
            return False, str(exc)
        finally:
            self.conn.execute("PRAGMA query_only = OFF")

    def clone_to_memory(self) -> "SQLiteConnector":
        """Create an isolated in-memory clone for counterexample execution."""
        mem = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.backup(mem)
        return SQLiteConnector(conn=mem)
