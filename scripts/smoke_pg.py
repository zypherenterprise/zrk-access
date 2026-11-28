"""Smoke-test Postgres init_db. Run from repo root or backend/."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import env_loader  # noqa: E402, F401
from db.conn import close_pool, database_url  # noqa: E402
import database  # noqa: E402


def main() -> None:
    print("url", database_url()[:48] + "...")
    database.init_db()
    print("init_db ok")
    conn = database._conn()
    try:
        n = conn.execute("SELECT COUNT(*) AS c FROM zones").fetchone()
        print("zones", dict(n) if n else None)
        cams = conn.execute("SELECT COUNT(*) AS c FROM cameras").fetchone()[0]
        print("cameras", cams)
        tables = conn.execute(
            "SELECT COUNT(*) AS c FROM information_schema.tables "
            "WHERE table_schema = 'public'"
        ).fetchone()[0]
        print("public_tables", tables)
    finally:
        conn.close()
        close_pool()
    print("smoke ok")


if __name__ == "__main__":
    main()
