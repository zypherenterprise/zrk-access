"""PostgreSQL connection pool for ZRK Access.

Replaces sqlite3. ``DATABASE_URL`` is required (no SQLite fallback).

Keeps call sites close to the old sqlite3 shape:
  - ``?`` placeholders → ``%s``
  - ``cur.lastrowid`` after INSERT (via RETURNING id)
  - ``with conn:`` as a transaction (does not close the connection)
  - dict-like rows (``row["col"]``)
  - light SQL rewrites (IFNULL, INSERT OR IGNORE/REPLACE, AUTOINCREMENT in DDL)
"""
from __future__ import annotations

import os
import re
import threading
from contextlib import contextmanager
from typing import Any, Optional, Sequence

from psycopg import IntegrityError as PsycopgIntegrityError
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

IntegrityError = PsycopgIntegrityError

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


class Row(dict):
    """dict_row result that also supports positional ``row[0]`` (SQLite habit)."""

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def _as_row(row: Any) -> Any:
    if row is None:
        return None
    if isinstance(row, dict) and not isinstance(row, Row):
        return Row(row)
    return row


def database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is required (PostgreSQL). "
            "Windows local example: postgresql://zrk_vision:CHANGE_ME@127.0.0.1:5432/zrk-vision "
            "Compose example: postgresql://zrk_vision:CHANGE_ME@postgres:5432/zrk-vision"
        )
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _pool_max() -> int:
    try:
        return max(2, int(os.environ.get("DB_POOL_MAX", "16")))
    except ValueError:
        return 16


def _pool_min() -> int:
    try:
        return max(1, int(os.environ.get("DB_POOL_MIN", "2")))
    except ValueError:
        return 2


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is not None:
            return _pool
        _pool = ConnectionPool(
            conninfo=database_url(),
            min_size=_pool_min(),
            max_size=_pool_max(),
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        return _pool


def close_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


def adapt_sql(sql: str) -> str:
    """Rewrite a small set of SQLite idioms to Postgres."""
    s = sql
    s = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "BIGSERIAL PRIMARY KEY",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\bIFNULL\s*\(", "COALESCE(", s, flags=re.IGNORECASE)
    # GROUP_CONCAT(DISTINCT x) / GROUP_CONCAT(x) → string_agg
    s = re.sub(
        r"GROUP_CONCAT\s*\(\s*DISTINCT\s+([^)]+)\)",
        r"string_agg(DISTINCT \1, ',')",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"GROUP_CONCAT\s*\(\s*([^)]+)\)",
        r"string_agg(\1, ',')",
        s,
        flags=re.IGNORECASE,
    )
    was_ignore = bool(re.search(r"\bINSERT\s+OR\s+IGNORE\b", sql, re.IGNORECASE))
    was_replace_settings = bool(
        re.search(r"\bINSERT\s+OR\s+REPLACE\s+INTO\s+system_settings\b", sql, re.IGNORECASE)
    )
    was_replace = bool(re.search(r"\bINSERT\s+OR\s+REPLACE\s+INTO\b", sql, re.IGNORECASE))

    s = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", s, flags=re.IGNORECASE)
    s = re.sub(r"\bINSERT\s+OR\s+REPLACE\s+INTO\b", "INSERT INTO", s, flags=re.IGNORECASE)

    if was_replace_settings and "ON CONFLICT" not in s.upper():
        s = (
            s.rstrip().rstrip(";")
            + " ON CONFLICT (key) DO UPDATE SET"
            + " value = EXCLUDED.value, updated_at = EXCLUDED.updated_at"
        )
    elif was_ignore and "ON CONFLICT" not in s.upper():
        s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    elif was_replace and not was_replace_settings and "ON CONFLICT" not in s.upper():
        s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"

    s = s.replace("?", "%s")
    return s


class PgCursor:
    __slots__ = ("_cur", "lastrowid", "rowcount")

    def __init__(self, cur, lastrowid: Any = None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount

    def fetchone(self):
        return _as_row(self._cur.fetchone())

    def fetchall(self):
        return [_as_row(r) for r in self._cur.fetchall()]

    def fetchmany(self, size: Optional[int] = None):
        if size is None:
            rows = self._cur.fetchmany()
        else:
            rows = self._cur.fetchmany(size)
        return [_as_row(r) for r in rows]

    def __iter__(self):
        for r in self._cur:
            yield _as_row(r)


class PgConnection:
    """Thin façade over a pooled psycopg connection."""

    def __init__(self, raw, *, return_to_pool):
        self._raw = raw
        self._return_to_pool = return_to_pool
        self._in_with = False
        self._tx = None

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> PgCursor:
        adapted = adapt_sql(sql)
        params = tuple(params) if params is not None else None
        upper = adapted.lstrip().upper()
        # Only RETURNING id for plain INSERTs into serial-id tables.
        # Junction / ON CONFLICT inserts have no `id` (or don't need lastrowid).
        want_id = (
            upper.startswith("INSERT")
            and "RETURNING" not in upper
            and "ON CONFLICT" not in upper
        )
        if want_id:
            adapted = adapted.rstrip().rstrip(";") + " RETURNING id"
        cur = self._raw.execute(adapted, params)
        lastrowid = None
        if want_id:
            row = cur.fetchone()
            if row is not None:
                lastrowid = row["id"] if isinstance(row, dict) else row[0]
        return PgCursor(cur, lastrowid=lastrowid)

    def executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]) -> PgCursor:
        """Batch execute. Does not attach RETURNING id (lastrowid stays None)."""
        adapted = adapt_sql(sql)
        upper = adapted.lstrip().upper()
        if "RETURNING" in upper:
            adapted = adapted.rsplit("RETURNING", 1)[0].rstrip().rstrip(";")
        n = 0
        for params in params_seq:
            self._raw.execute(adapted, tuple(params))
            n += 1
        # Callers never fetch from executemany; only rowcount/lastrowid matter.
        stub = type("_Cur", (), {"rowcount": n, "fetchone": lambda s: None,
                                 "fetchall": lambda s: [], "fetchmany": lambda s, size=None: [],
                                 "__iter__": lambda s: iter([])})()
        return PgCursor(stub, lastrowid=None)

    def executescript(self, script: str) -> None:
        adapted = adapt_sql(script)
        parts: list[str] = []
        buf: list[str] = []
        for line in adapted.splitlines():
            if line.strip().startswith("--"):
                continue
            buf.append(line)
            if ";" in line:
                chunk = "\n".join(buf)
                buf = []
                for stmt in chunk.split(";"):
                    s = stmt.strip()
                    if s:
                        parts.append(s)
        if buf:
            s = "\n".join(buf).strip()
            if s:
                parts.append(s)
        for stmt in parts:
            self._raw.execute(stmt)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def __enter__(self) -> "PgConnection":
        # A prior SELECT under autocommit=False leaves an open txn. Starting
        # ``transaction()`` then only opens a SAVEPOINT; close() would later
        # roll back the outer txn and silently drop the writes (serials still
        # advance — the classic "INSERT succeeded then vanished" symptom).
        if self._raw.info.transaction_status != TransactionStatus.IDLE:
            try:
                self._raw.rollback()
            except Exception:
                pass
        self._in_with = True
        self._tx = self._raw.transaction()
        self._tx.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self._tx.__exit__(exc_type, exc, tb)
        finally:
            self._in_with = False
            self._tx = None

    def close(self) -> None:
        try:
            if not self._raw.closed and self._raw.info.transaction_status != TransactionStatus.IDLE:
                try:
                    self._raw.rollback()
                except Exception:
                    pass
        except Exception:
            pass
        self._return_to_pool()


def connect() -> PgConnection:
    """Checkout a connection from the pool (caller must ``close()``)."""
    raw = get_pool().getconn()

    def _put():
        get_pool().putconn(raw)

    return PgConnection(raw, return_to_pool=_put)


@contextmanager
def connection():
    conn = connect()
    try:
        yield conn
        if not conn._in_with:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
