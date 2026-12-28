#!/usr/bin/env python3
"""Safely migrate Al-Muriyat data from local SQLite to Neon PostgreSQL.

Usage:
    # 1. Inspect what will be migrated (no writes):
    DATABASE_URL="postgresql://..." python3 scripts/migrate_sqlite_to_postgres.py --dry-run

    # 2. Apply migration after verifying Alembic schema is at head:
    alembic upgrade head
    DATABASE_URL="postgresql://..." python3 scripts/migrate_sqlite_to_postgres.py --apply

Rules:
- Never prints DATABASE_URL, PINs, or Argon2id hashes.
- Preserves OWNER_ADMIN (97822377), existing Argon2id pin_hash, roles, permissions,
  members, credits, bookings, and site settings.
- Sets effective schedule_config.booking_horizon_days to 14 by default.
- Skips transient auth_sessions.
- Resets PostgreSQL sequences after inserts.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

TABLES_IN_ORDER = [
    "accounts",
    "schedule_config",
    "date_overrides",
    "bookings",
    "credit_transactions",
    "site_settings",
    "faqs",
    "content_items",
    "audit_logs",
    "whatsapp_notifications",
]


def normalize_pg_url(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+psycopg://") and "sslmode=" not in url:
        if "localhost" not in url and "127.0.0.1" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}sslmode=require"
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate SQLite data to Neon PostgreSQL safely.")
    parser.add_argument("--sqlite-path", default="data/al_muriyat.sqlite3", help="Source SQLite database path")
    parser.add_argument("--target-horizon", type=int, default=14, help="Effective booking_horizon_days (default: 14)")
    parser.add_argument("--apply", action="store_true", help="Actually write to target PostgreSQL (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Show row counts without writing (default)")
    parser.add_argument("--skip-existing", action="store_true", help="Skip rows if target table already has data")
    args = parser.parse_args()

    do_apply = args.apply and not args.dry_run
    sqlite_file = Path(args.sqlite_path)
    if not sqlite_file.is_file():
        print(f"ERROR: SQLite source file not found: {sqlite_file}", file=sys.stderr)
        return 1

    raw_pg_url = os.environ.get("DATABASE_URL", "").strip()
    if do_apply and not raw_pg_url:
        print("ERROR: DATABASE_URL environment variable is required with --apply.", file=sys.stderr)
        return 1

    src = sqlite3.connect(str(sqlite_file))
    src.row_factory = sqlite3.Row
    try:
        src_tables = {
            r[0]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        plan: dict[str, list[dict]] = {}
        for tbl in TABLES_IN_ORDER:
            if tbl not in src_tables:
                continue
            rows = [dict(r) for r in src.execute(f'SELECT * FROM "{tbl}"').fetchall()]
            if tbl == "schedule_config" and args.target_horizon > 0:
                for row in rows:
                    if "booking_horizon_days" in row:
                        row["booking_horizon_days"] = args.target_horizon
            plan[tbl] = rows

        print(f"Source SQLite: {sqlite_file}")
        print(f"Mode: {'APPLY (write to PostgreSQL)' if do_apply else 'DRY-RUN (no writes)'}")
        for tbl, rows in plan.items():
            extra = ""
            if tbl == "schedule_config" and rows:
                extra = f" (target booking_horizon_days={rows[0].get('booking_horizon_days')})"
            elif tbl == "accounts" and rows:
                owners = [r for r in rows if r.get("role") == "OWNER_ADMIN"]
                extra = f" (OWNER_ADMIN rows={len(owners)}, phone preserved)"
            print(f"  - {tbl}: {len(rows)} row(s){extra}")

        if not do_apply:
            print("Dry-run complete. Re-run with --apply and DATABASE_URL set to execute.")
            return 0

        pg_url = normalize_pg_url(raw_pg_url)
        if not pg_url.startswith("postgresql+psycopg://"):
            print("ERROR: DATABASE_URL must be a PostgreSQL connection string.", file=sys.stderr)
            return 1

        engine = create_engine(pg_url, pool_pre_ping=True, pool_size=2, max_overflow=2)
        with engine.begin() as conn:
            insp = inspect(conn)
            target_tables = set(insp.get_table_names())
            if "accounts" not in target_tables:
                print("ERROR: Target PostgreSQL schema missing. Run 'alembic upgrade head' first.", file=sys.stderr)
                return 1

            for tbl, rows in plan.items():
                if not rows or tbl not in target_tables:
                    continue
                existing_count = conn.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar_one()
                if existing_count > 0:
                    if args.skip_existing:
                        print(f"  SKIP {tbl}: target already has {existing_count} row(s).")
                        continue
                    print(
                        f"ERROR: Target table '{tbl}' already has {existing_count} row(s). "
                        "Aborting to prevent overwrite (pass --skip-existing to skip non-empty tables).",
                        file=sys.stderr,
                    )
                    return 1

                target_cols = {c["name"] for c in insp.get_columns(tbl)}
                filtered_rows = [
                    {k: v for k, v in row.items() if k in target_cols}
                    for row in rows
                ]
                cols = list(filtered_rows[0].keys())
                col_list = ", ".join(f'"{c}"' for c in cols)
                param_list = ", ".join(f":{c}" for c in cols)
                conn.execute(
                    text(f'INSERT INTO "{tbl}" ({col_list}) VALUES ({param_list})'),
                    filtered_rows,
                )
                print(f"  MIGRATED {tbl}: {len(filtered_rows)} row(s).")

                if "id" in target_cols:
                    seq_sql = text(
                        f"""SELECT setval(
                            pg_get_serial_sequence('"{tbl}"', 'id'),
                            COALESCE((SELECT MAX(id) FROM "{tbl}"), 1),
                            true
                        )"""
                    )
                    conn.execute(seq_sql)

        print("Migration completed successfully (sequences synchronized; auth_sessions skipped).")
        return 0
    finally:
        src.close()


if __name__ == "__main__":
    raise SystemExit(main())
