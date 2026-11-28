#!/usr/bin/env python3
"""One-shot SQLite → PostgreSQL data migrator.

Creates the Postgres schema via ``database.init_db()``, then copies every
user table from a SQLite file (default ``backend/vision_ai.db``).

Usage (from repo root, venv active, DATABASE_URL pointing at an empty DB):

    python scripts/sqlite_to_postgres.py
    python scripts/sqlite_to_postgres.py --sqlite backend/vision_ai.db
    python scripts/sqlite_to_postgres.py --dry-run

Requires: psycopg, and that Postgres is reachable via DATABASE_URL
(loaded from ``.env`` / ``.env.local`` via env_loader).
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

# Load .env before DATABASE_URL is read.
import env_loader  # noqa: E402, F401

import database  # noqa: E402
from db.conn import adapt_sql, close_pool, connect  # noqa: E402

# Tables to skip (Postgres-only bookkeeping, or SQLite internals).
_SKIP = {
    "sqlite_sequence",
    "sqlite_stat1",
    "schema_migrations",
}


def _sqlite_tables(src: sqlite3.Connection) -> list[str]:
    rows = src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        " ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows if r[0] not in _SKIP]


def _columns(src: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in src.execute(f"PRAGMA table_info({table})").fetchall()]


def _pg_columns(conn, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name AS name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ?",
        (table,),
    ).fetchall()
    return {r["name"] for r in rows}


def migrate(sqlite_path: Path, *, dry_run: bool = False, truncate: bool = True) -> None:
    if not sqlite_path.is_file():
        raise SystemExit(f"SQLite file not found: {sqlite_path}")

    print(f"SQLite : {sqlite_path}")
    print(f"Postgres: {os.environ.get('DATABASE_URL', '')[:48]}...")

    print("-> init_db() (create schema)")
    if not dry_run:
        database.init_db()

    src = sqlite3.connect(str(sqlite_path))
    src.row_factory = sqlite3.Row
    tables = _sqlite_tables(src)
    print(f"-> {len(tables)} tables to copy")

    dst = connect()
    try:
        for table in tables:
            cols_src = _columns(src, table)
            if dry_run:
                n = src.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]
                print(f"  [dry-run] {table}: {n} rows, cols={cols_src}")
                continue

            pg_cols = _pg_columns(dst, table)
            if not pg_cols:
                print(f"  ! skip {table} (not in Postgres schema)")
                continue
            cols = [c for c in cols_src if c in pg_cols]
            if not cols:
                print(f"  ! skip {table} (no overlapping columns)")
                continue

            rows = src.execute(
                f"SELECT {', '.join('[' + c + ']' for c in cols)} FROM [{table}]"
            ).fetchall()
            if truncate:
                dst.execute(f"TRUNCATE TABLE {table} CASCADE")
                dst.commit()

            if not rows:
                print(f"  {table}: 0 rows")
                continue

            placeholders = ", ".join("?" for _ in cols)
            col_list = ", ".join(cols)
            sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"
            # Bypass RETURNING-id for bulk copy — use raw adapted SQL.
            adapted = adapt_sql(sql)
            # Strip auto RETURNING if somehow present
            if "RETURNING" in adapted.upper():
                adapted = adapted.rsplit("RETURNING", 1)[0].rstrip()

            with dst._raw.cursor() as cur:
                for r in rows:
                    cur.execute(adapted, tuple(r[c] for c in cols))
            dst.commit()

            # Fix serial sequences so next INSERT doesn't collide.
            if "id" in cols:
                try:
                    dst.execute(
                        f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {table}), 1), true)"
                    )
                    dst.commit()
                except Exception as e:
                    dst.rollback()
                    print(f"  ! sequence reset {table}: {e}")

            print(f"  {table}: {len(rows)} rows")
    finally:
        dst.close()
        src.close()
        close_pool()
    print("done.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--sqlite",
        type=Path,
        default=ROOT / "backend" / "vision_ai.db",
        help="Path to the source SQLite file",
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--no-truncate",
        action="store_true",
        help="Append instead of TRUNCATE before copy (default truncates)",
    )
    args = ap.parse_args()
    migrate(args.sqlite, dry_run=args.dry_run, truncate=not args.no_truncate)


if __name__ == "__main__":
    main()
