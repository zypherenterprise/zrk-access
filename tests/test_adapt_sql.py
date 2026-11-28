"""Postgres SQL adapter rewrites — no database connection."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from db.conn import adapt_sql  # noqa: E402


def test_placeholder_rewrite():
    assert adapt_sql("SELECT * FROM t WHERE id = ?") == "SELECT * FROM t WHERE id = %s"


def test_ifnull_to_coalesce():
    assert "COALESCE(" in adapt_sql("SELECT IFNULL(a, 0) FROM t")


def test_insert_or_ignore():
    sql = adapt_sql("INSERT OR IGNORE INTO zones (name) VALUES (?)")
    assert "INSERT INTO zones" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert "?" not in sql
    assert "%s" in sql


def test_autoincrement():
    sql = adapt_sql("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    assert "BIGSERIAL PRIMARY KEY" in sql
