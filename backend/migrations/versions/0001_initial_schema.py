"""Initial schema for Al-Muriyat Equestrian Stable (SQLite & PostgreSQL).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes(table_name: str) -> set[str]:
    insp = sa.inspect(op.get_bind())
    if table_name not in insp.get_table_names():
        return set()
    return {ix["name"] for ix in insp.get_indexes(table_name) if ix.get("name")}


def upgrade() -> None:
    tables = _existing_tables()

    if "accounts" not in tables:
        op.create_table(
            "accounts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("username", sa.String(length=64), nullable=True, unique=True),
            sa.Column("full_name", sa.String(length=120), nullable=False),
            sa.Column("phone", sa.String(length=8), nullable=False, unique=True),
            sa.Column("pin_hash", sa.String(length=255), nullable=False),
            sa.Column("role", sa.String(length=20), nullable=False, server_default="MEMBER"),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
            sa.Column("credits", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("role IN ('OWNER_ADMIN', 'MEMBER')", name="ck_accounts_role"),
            sa.CheckConstraint("status IN ('active', 'suspended')", name="ck_accounts_status"),
            sa.CheckConstraint("credits >= 0", name="ck_accounts_credits_nonneg"),
        )
    if "ix_accounts_phone" not in _existing_indexes("accounts"):
        op.create_index("ix_accounts_phone", "accounts", ["phone"], unique=True)

    if "auth_sessions" not in tables:
        op.create_table(
            "auth_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
            sa.Column("csrf_token", sa.String(length=64), nullable=False),
            sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("ip_address", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("user_agent", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    auth_ix = _existing_indexes("auth_sessions")
    if "ix_auth_sessions_token_hash" not in auth_ix:
        op.create_index("ix_auth_sessions_token_hash", "auth_sessions", ["token_hash"], unique=True)
    if "ix_auth_sessions_account_id" not in auth_ix:
        op.create_index("ix_auth_sessions_account_id", "auth_sessions", ["account_id"], unique=False)
    if "ix_auth_sessions_expires_at" not in auth_ix:
        op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"], unique=False)

    if "session_rules" not in tables:
        op.create_table(
            "session_rules",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("code", sa.String(length=32), nullable=False, unique=True),
            sa.Column("label_ar", sa.String(length=64), nullable=False),
            sa.Column("start_time", sa.String(length=5), nullable=False),
            sa.Column("end_time", sa.String(length=5), nullable=False),
            sa.Column("capacity", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="1"),
            sa.CheckConstraint("capacity >= 1 AND capacity <= 20", name="ck_session_capacity"),
        )

    if "schedule_config" not in tables:
        op.create_table(
            "schedule_config",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("working_weekdays", sa.String(length=32), nullable=False, server_default="5,6,0,1,2,3"),
            sa.Column("booking_horizon_days", sa.Integer(), nullable=False, server_default="14"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("booking_horizon_days >= 1 AND booking_horizon_days <= 365", name="ck_horizon_days"),
        )

    if "closed_dates" not in tables:
        op.create_table(
            "closed_dates",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("date_str", sa.String(length=10), nullable=False, unique=True),
            sa.Column("reason", sa.String(length=200), nullable=False, server_default="إغلاق إداري"),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    if "ix_closed_dates_date_str" not in _existing_indexes("closed_dates"):
        op.create_index("ix_closed_dates_date_str", "closed_dates", ["date_str"], unique=True)

    if "open_date_overrides" not in tables:
        op.create_table(
            "open_date_overrides",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("date_str", sa.String(length=10), nullable=False, unique=True),
            sa.Column("reason", sa.String(length=200), nullable=False, server_default="فتح استثنائي"),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    if "ix_open_date_overrides_date_str" not in _existing_indexes("open_date_overrides"):
        op.create_index("ix_open_date_overrides_date_str", "open_date_overrides", ["date_str"], unique=True)

    if "closed_sessions" not in tables:
        op.create_table(
            "closed_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("date_str", sa.String(length=10), nullable=False),
            sa.Column("session_rule_id", sa.Integer(), sa.ForeignKey("session_rules.id", ondelete="CASCADE"), nullable=False),
            sa.Column("reason", sa.String(length=200), nullable=False, server_default="إغلاق حصة"),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("date_str", "session_rule_id", name="uq_closed_session"),
        )
    if "ix_closed_sessions_date_str" not in _existing_indexes("closed_sessions"):
        op.create_index("ix_closed_sessions_date_str", "closed_sessions", ["date_str"], unique=False)

    if "bookings" not in tables:
        op.create_table(
            "bookings",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("member_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("session_rule_id", sa.Integer(), sa.ForeignKey("session_rules.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("session_date", sa.String(length=10), nullable=False),
            sa.Column("start_at_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("end_at_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
            sa.Column("credit_refunded", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("cancellation_reason", sa.String(length=250), nullable=False, server_default=""),
            sa.Column("cancelled_by_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "status IN ('active', 'cancelled_member', 'cancelled_admin', 'completed', 'no_show')",
                name="ck_bookings_status",
            ),
        )
    bookings_ix = _existing_indexes("bookings")
    if "ix_bookings_member_id" not in bookings_ix:
        op.create_index("ix_bookings_member_id", "bookings", ["member_id"], unique=False)
    if "ix_bookings_date_session_status" not in bookings_ix:
        op.create_index("ix_bookings_date_session_status", "bookings", ["session_date", "session_rule_id", "status"], unique=False)
    if "uq_active_member_day" not in bookings_ix:
        op.create_index(
            "uq_active_member_day",
            "bookings",
            ["member_id", "session_date"],
            unique=True,
            sqlite_where=sa.text("status = 'active'"),
            postgresql_where=sa.text("status = 'active'"),
        )

    if "credit_transactions" not in tables:
        op.create_table(
            "credit_transactions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("member_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("tx_type", sa.String(length=24), nullable=False),
            sa.Column("amount", sa.Integer(), nullable=False),
            sa.Column("balance_after", sa.Integer(), nullable=False),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True),
            sa.Column("actor_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("note", sa.String(length=250), nullable=False, server_default=""),
            sa.Column("audit_ref", sa.String(length=40), nullable=False, unique=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "tx_type IN ('package_add', 'booking_deduct', 'cancel_refund', 'admin_refund', 'admin_adjust')",
                name="ck_credit_tx_type",
            ),
            sa.CheckConstraint("amount != 0", name="ck_credit_tx_nonzero"),
            sa.UniqueConstraint("booking_id", "tx_type", name="uq_credit_tx_booking_type"),
        )
    if "ix_credit_transactions_member_id" not in _existing_indexes("credit_transactions"):
        op.create_index("ix_credit_transactions_member_id", "credit_transactions", ["member_id"], unique=False)

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("actor_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("actor_label", sa.String(length=120), nullable=False, server_default="system"),
            sa.Column("action", sa.String(length=64), nullable=False),
            sa.Column("target_type", sa.String(length=40), nullable=False, server_default=""),
            sa.Column("target_id", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("context_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    audit_ix = _existing_indexes("audit_logs")
    if "ix_audit_logs_actor_id" not in audit_ix:
        op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"], unique=False)
    if "ix_audit_logs_action" not in audit_ix:
        op.create_index("ix_audit_logs_action", "audit_logs", ["action"], unique=False)
    if "ix_audit_logs_created_at" not in audit_ix:
        op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)

    if "site_settings" not in tables:
        op.create_table(
            "site_settings",
            sa.Column("key", sa.String(length=80), primary_key=True),
            sa.Column("value", sa.Text(), nullable=False, server_default=""),
            sa.Column("label_ar", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("group_name", sa.String(length=40), nullable=False, server_default="general"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "gallery_assets" not in tables:
        op.create_table(
            "gallery_assets",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("title_ar", sa.String(length=120), nullable=False),
            sa.Column("description_ar", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("category", sa.String(length=40), nullable=False, server_default="horses"),
            sa.Column("file_path", sa.String(length=255), nullable=False),
            sa.Column("orientation", sa.String(length=16), nullable=False, server_default="landscape"),
            sa.Column("featured", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("visible", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "notification_events" not in tables:
        op.create_table(
            "notification_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("event_type", sa.String(length=40), nullable=False),
            sa.Column("recipient_phone", sa.String(length=16), nullable=False),
            sa.Column("template_name", sa.String(length=64), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="pending_disabled"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    if "ix_notification_events_event_type" not in _existing_indexes("notification_events"):
        op.create_index("ix_notification_events_event_type", "notification_events", ["event_type"], unique=False)


def downgrade() -> None:
    for tbl in [
        "notification_events",
        "gallery_assets",
        "site_settings",
        "audit_logs",
        "credit_transactions",
        "bookings",
        "closed_sessions",
        "open_date_overrides",
        "closed_dates",
        "schedule_config",
        "session_rules",
        "auth_sessions",
        "accounts",
    ]:
        if tbl in _existing_tables():
            op.drop_table(tbl)
