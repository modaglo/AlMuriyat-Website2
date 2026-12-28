"""Repair uq_active_member_day partial unique index for PostgreSQL and SQLite.

Ensures uq_active_member_day is a UNIQUE partial index scoped to WHERE status = 'active'
so cancelled bookings do not block a member from re-booking on the same day.

Revision ID: 0002_fix_uq_active_member_day_pg
Revises: 0001_initial_schema
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_fix_uq_active_member_day_pg"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def _is_partial_active_index(indexdef: str | None) -> bool:
    if not indexdef:
        return False
    norm = " ".join(indexdef.lower().replace("(", " ").replace(")", " ").split())
    return "unique" in norm and "where" in norm and "status" in norm and "'active'" in norm


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    needs_recreate = False
    exists = False

    if dialect == "postgresql":
        row = bind.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = current_schema() "
                "AND tablename = 'bookings' AND indexname = 'uq_active_member_day'"
            )
        ).fetchone()
        if row is None:
            needs_recreate = True
        else:
            exists = True
            if not _is_partial_active_index(row[0]):
                needs_recreate = True
    elif dialect == "sqlite":
        row = bind.execute(
            sa.text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'bookings' AND name = 'uq_active_member_day'"
            )
        ).fetchone()
        if row is None:
            needs_recreate = True
        else:
            exists = True
            if not _is_partial_active_index(row[0]):
                needs_recreate = True
    else:
        return

    if needs_recreate:
        if exists:
            op.drop_index("uq_active_member_day", table_name="bookings")
        op.create_index(
            "uq_active_member_day",
            "bookings",
            ["member_id", "session_date"],
            unique=True,
            sqlite_where=sa.text("status = 'active'"),
            postgresql_where=sa.text("status = 'active'"),
        )


def downgrade() -> None:
    # Keep partial index intact on downgrade to avoid breaking active booking uniqueness.
    pass
