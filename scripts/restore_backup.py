#!/usr/bin/env python3
"""Safe, transactional backup restore tool for Al-Muriyat Equestrian Stable.

SECURITY WARNING:
Backup JSON files exported by `GET /api/v1/admin/backup/export` are SENSITIVE.
They contain member data and Argon2id `pin_hash` values.
Never commit backup files to GitHub, store them in public folders, or share them openly.

Safety guarantees:
- Validates `schema_version == 1` and `app == "al-muriyat-equestrian"`.
- Validates required tables and foreign-key relationships BEFORE writing.
- Runs inside a single database transaction (rolls back completely on any error; no partial restore).
- Never restores `auth_sessions` (old login sessions are never replayed).
- Prevents accidental duplicate inserts (aborts if target tables already contain data unless `--skip-existing` is passed).
- Resets PostgreSQL serial sequences after restoring explicit integer IDs.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.database import Base, normalize_database_url  # noqa: E402
from backend.models import (  # noqa: E402
    Account,
    AuditLog,
    Booking,
    ClosedDate,
    ClosedSession,
    CreditTransaction,
    NotificationEvent,
    OpenDateOverride,
    ScheduleConfig,
    SessionRule,
    SiteSetting,
)

SUPPORTED_SCHEMA_VERSION = 1
EXPECTED_APP_SLUG = "al-muriyat-equestrian"
REQUIRED_TABLES = (
    "accounts",
    "session_rules",
    "schedule_config",
    "bookings",
    "credit_transactions",
    "closed_dates",
    "open_date_overrides",
    "closed_sessions",
    "site_settings",
    "audit_logs",
    "notification_events",
)


def _parse_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def validate_backup_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Backup root must be a JSON object.")
    if payload.get("schema_version") != SUPPORTED_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema_version: {payload.get('schema_version')!r} "
            f"(expected {SUPPORTED_SCHEMA_VERSION})."
        )
    if payload.get("app") != EXPECTED_APP_SLUG:
        raise ValueError(
            f"Backup app mismatch: {payload.get('app')!r} (expected {EXPECTED_APP_SLUG!r})."
        )
    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("Backup is missing the 'tables' object.")
    for name in REQUIRED_TABLES:
        if name not in tables or not isinstance(tables[name], list):
            raise ValueError(f"Backup is missing required table list: {name!r}.")
    if "auth_sessions" in tables:
        raise ValueError("Refusing backup containing 'auth_sessions'; login sessions must never be restored.")

    account_ids = {row["id"] for row in tables["accounts"]}
    session_ids = {row["id"] for row in tables["session_rules"]}
    booking_ids = {row["id"] for row in tables["bookings"]}

    for b in tables["bookings"]:
        if b["member_id"] not in account_ids:
            raise ValueError(f"Broken FK: booking {b.get('id')} references missing account {b.get('member_id')}.")
        if b["session_rule_id"] not in session_ids:
            raise ValueError(f"Broken FK: booking {b.get('id')} references missing session_rule {b.get('session_rule_id')}.")
        if b.get("cancelled_by_id") is not None and b["cancelled_by_id"] not in account_ids:
            raise ValueError(f"Broken FK: booking {b.get('id')} cancelled_by_id {b.get('cancelled_by_id')} missing.")

    for tx in tables["credit_transactions"]:
        if tx["member_id"] not in account_ids:
            raise ValueError(f"Broken FK: credit_tx {tx.get('id')} references missing account {tx.get('member_id')}.")
        if tx.get("booking_id") is not None and tx["booking_id"] not in booking_ids:
            raise ValueError(f"Broken FK: credit_tx {tx.get('id')} references missing booking {tx.get('booking_id')}.")
        if tx.get("actor_id") is not None and tx["actor_id"] not in account_ids:
            raise ValueError(f"Broken FK: credit_tx {tx.get('id')} references missing actor {tx.get('actor_id')}.")

    for cs in tables["closed_sessions"]:
        if cs["session_rule_id"] not in session_ids:
            raise ValueError(f"Broken FK: closed_session {cs.get('id')} references missing session_rule {cs.get('session_rule_id')}.")

    for a in tables["audit_logs"]:
        if a.get("actor_id") is not None and a["actor_id"] not in account_ids:
            raise ValueError(f"Broken FK: audit_log {a.get('id')} references missing actor {a.get('actor_id')}.")

    return tables


def _reset_pg_sequences(session: Session) -> None:
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table_name in (
        "accounts",
        "session_rules",
        "closed_dates",
        "open_date_overrides",
        "closed_sessions",
        "bookings",
        "credit_transactions",
        "audit_logs",
        "notification_events",
    ):
        session.execute(
            text(
                f"SELECT setval(pg_get_serial_sequence('{table_name}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {table_name}), 1), "
                f"(SELECT COUNT(*) > 0 FROM {table_name}))"
            )
        )


def restore_backup(backup_path: Path, database_url: str, *, skip_existing: bool = False) -> dict[str, int]:
    payload = json.loads(backup_path.read_text(encoding="utf-8"))
    tables = validate_backup_payload(payload)

    norm_url = normalize_database_url(database_url)
    engine = create_engine(norm_url, future=True)
    if norm_url.startswith("sqlite"):
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON;")
    Base.metadata.create_all(bind=engine)

    inserted: dict[str, int] = {t: 0 for t in REQUIRED_TABLES}
    with Session(engine) as session:
        with session.begin():
            if not skip_existing:
                for model_cls, name in (
                    (Account, "accounts"),
                    (Booking, "bookings"),
                    (CreditTransaction, "credit_transactions"),
                ):
                    if session.scalar(select(model_cls.id).limit(1)) is not None:
                        raise RuntimeError(
                            f"Target table '{name}' is not empty. "
                            "Aborting to prevent duplicates or partial overwrite (use --skip-existing to skip existing IDs)."
                        )

            now_utc = datetime.now(timezone.utc)

            for r in tables["accounts"]:
                if skip_existing and session.get(Account, r["id"]) is not None:
                    continue
                session.add(Account(
                    id=r["id"],
                    username=r.get("username"),
                    full_name=r["full_name"],
                    phone=r["phone"],
                    pin_hash=r["pin_hash"],
                    role=r["role"],
                    status=r["status"],
                    credits=r["credits"],
                    notes=r.get("notes", ""),
                    created_at=_parse_dt(r.get("created_at")) or now_utc,
                    updated_at=_parse_dt(r.get("updated_at")) or now_utc,
                ))
                inserted["accounts"] += 1
            session.flush()

            for r in tables["session_rules"]:
                if skip_existing and session.get(SessionRule, r["id"]) is not None:
                    continue
                session.add(SessionRule(
                    id=r["id"],
                    code=r["code"],
                    label_ar=r["label_ar"],
                    start_time=r["start_time"],
                    end_time=r["end_time"],
                    capacity=r["capacity"],
                    is_active=bool(r.get("is_active", True)),
                    sort_order=r.get("sort_order", 1),
                ))
                inserted["session_rules"] += 1
            session.flush()

            for r in tables["schedule_config"]:
                if skip_existing and session.get(ScheduleConfig, r["id"]) is not None:
                    continue
                session.add(ScheduleConfig(
                    id=r["id"],
                    working_weekdays=r["working_weekdays"],
                    booking_horizon_days=r["booking_horizon_days"],
                    updated_at=now_utc,
                ))
                inserted["schedule_config"] += 1
            session.flush()

            for r in tables["closed_dates"]:
                if skip_existing and session.get(ClosedDate, r["id"]) is not None:
                    continue
                session.add(ClosedDate(id=r["id"], date_str=r["date_str"], reason=r.get("reason", "إغلاق إداري"), created_at=now_utc))
                inserted["closed_dates"] += 1

            for r in tables["open_date_overrides"]:
                if skip_existing and session.get(OpenDateOverride, r["id"]) is not None:
                    continue
                session.add(OpenDateOverride(id=r["id"], date_str=r["date_str"], reason=r.get("reason", "فتح استثنائي"), created_at=now_utc))
                inserted["open_date_overrides"] += 1

            for r in tables["closed_sessions"]:
                if skip_existing and session.get(ClosedSession, r["id"]) is not None:
                    continue
                session.add(ClosedSession(
                    id=r["id"],
                    date_str=r["date_str"],
                    session_rule_id=r["session_rule_id"],
                    reason=r.get("reason", "إغلاق حصة"),
                    created_at=now_utc,
                ))
                inserted["closed_sessions"] += 1
            session.flush()

            for r in tables["bookings"]:
                if skip_existing and session.get(Booking, r["id"]) is not None:
                    continue
                session.add(Booking(
                    id=r["id"],
                    member_id=r["member_id"],
                    session_rule_id=r["session_rule_id"],
                    session_date=r["session_date"],
                    start_at_utc=_parse_dt(r["start_at_utc"]),
                    end_at_utc=_parse_dt(r["end_at_utc"]),
                    status=r["status"],
                    credit_refunded=bool(r.get("credit_refunded", False)),
                    cancellation_reason=r.get("cancellation_reason", ""),
                    cancelled_by_id=r.get("cancelled_by_id"),
                    cancelled_at=_parse_dt(r.get("cancelled_at")),
                    created_at=_parse_dt(r.get("created_at")) or now_utc,
                ))
                inserted["bookings"] += 1
            session.flush()

            for r in tables["credit_transactions"]:
                if skip_existing and session.get(CreditTransaction, r["id"]) is not None:
                    continue
                session.add(CreditTransaction(
                    id=r["id"],
                    member_id=r["member_id"],
                    tx_type=r["tx_type"],
                    amount=r["amount"],
                    balance_after=r["balance_after"],
                    booking_id=r.get("booking_id"),
                    actor_id=r.get("actor_id"),
                    note=r.get("note", ""),
                    audit_ref=r["audit_ref"],
                    created_at=_parse_dt(r.get("created_at")) or now_utc,
                ))
                inserted["credit_transactions"] += 1

            for r in tables["site_settings"]:
                if skip_existing and session.get(SiteSetting, r["key"]) is not None:
                    continue
                session.add(SiteSetting(
                    key=r["key"],
                    value=r.get("value", ""),
                    label_ar=r.get("label_ar", ""),
                    group_name=r.get("group_name", "general"),
                    updated_at=now_utc,
                ))
                inserted["site_settings"] += 1

            for r in tables["audit_logs"]:
                if skip_existing and session.get(AuditLog, r["id"]) is not None:
                    continue
                session.add(AuditLog(
                    id=r["id"],
                    actor_id=r.get("actor_id"),
                    actor_label=r.get("actor_label", "system"),
                    action=r["action"],
                    target_type=r.get("target_type", ""),
                    target_id=r.get("target_id", ""),
                    context_json=r.get("context_json", "{}"),
                    created_at=_parse_dt(r.get("created_at")) or now_utc,
                ))
                inserted["audit_logs"] += 1

            for r in tables["notification_events"]:
                if skip_existing and session.get(NotificationEvent, r["id"]) is not None:
                    continue
                session.add(NotificationEvent(
                    id=r["id"],
                    event_type=r["event_type"],
                    recipient_phone=r["recipient_phone"],
                    template_name=r["template_name"],
                    payload_json=r.get("payload_json", "{}"),
                    status=r.get("status", "pending_disabled"),
                    created_at=_parse_dt(r.get("created_at")) or now_utc,
                ))
                inserted["notification_events"] += 1

            _reset_pg_sequences(session)

    engine.dispose()
    return inserted


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely restore an Al-Muriyat JSON backup inside a single transaction.")
    parser.add_argument("backup_file", type=Path, help="Path to JSON backup file exported from /api/v1/admin/backup/export")
    parser.add_argument("--database-url", required=True, help="Target SQLAlchemy DATABASE_URL (PostgreSQL or SQLite)")
    parser.add_argument("--skip-existing", action="store_true", help="Skip rows whose primary key already exists")
    args = parser.parse_args()

    result = restore_backup(args.backup_file, args.database_url, skip_existing=args.skip_existing)
    print(json.dumps({"status": "restored", "inserted": result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
