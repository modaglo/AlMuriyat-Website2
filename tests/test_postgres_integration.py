"""Real PostgreSQL integration tests (env-gated via TEST_POSTGRES_URL).

These tests are SKIPPED unless TEST_POSTGRES_URL points to a live PostgreSQL database
(e.g. a dedicated test database or branch on Neon Free). Never run against production data.
"""
from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

TEST_PG_URL = os.getenv("TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_PG_URL,
    reason="TEST_POSTGRES_URL not set — real PostgreSQL runtime tests NOT RUN in this environment.",
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _next_working_date(offset_days: int = 3, weekday: int = 5) -> str:
    d = datetime.now().date() + timedelta(days=offset_days)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d.isoformat()


def test_pg_migrations_and_partial_unique_index():
    env = os.environ.copy()
    env["DATABASE_URL"] = TEST_PG_URL
    env["APP_ENV"] = "production"
    env.setdefault("OWNER_PIN", "987654")
    res = subprocess.run(["alembic", "upgrade", "head"], cwd=str(ROOT), env=env, capture_output=True, text=True)
    assert res.returncode == 0, f"alembic upgrade head failed: {res.stderr}"

    from backend.database import normalize_database_url
    eng = create_engine(normalize_database_url(TEST_PG_URL), future=True)
    try:
        with eng.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE schemaname = current_schema() "
                    "AND tablename = 'bookings' AND indexname = 'uq_active_member_day'"
                )
            ).fetchone()
            assert row is not None, "uq_active_member_day missing on PostgreSQL"
            idx_def = row[0].lower()
            assert "unique" in idx_def and "where" in idx_def and "active" in idx_def, f"Unexpected indexdef: {row[0]}"
    finally:
        eng.dispose()


def test_pg_booking_cancel_rebook_limits_concurrency_and_persistence():
    from backend.database import normalize_database_url
    from backend.models import Account, Booking, SessionRule
    from backend.security import hash_pin
    from backend.services import add_package_credits, cancel_booking_by_member, create_booking_atomic

    eng = create_engine(normalize_database_url(TEST_PG_URL), future=True, pool_size=4, max_overflow=4)
    SessionPG = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False, future=True)

    d1 = _next_working_date(offset_days=3, weekday=5)   # Saturday
    d2 = (datetime.fromisoformat(d1).date() + timedelta(days=1)).isoformat()  # Sunday
    d3 = (datetime.fromisoformat(d1).date() + timedelta(days=2)).isoformat()  # Monday

    with SessionPG() as db:
        rule = db.scalar(select(SessionRule).order_by(SessionRule.id).limit(1))
        assert rule is not None, "Run migration and seed first"
        owner = db.scalar(select(Account).where(Account.role == "OWNER_ADMIN"))
        assert owner is not None

        members = []
        for idx in range(4):
            phone = f"9999000{idx}"
            m = db.scalar(select(Account).where(Account.phone == phone))
            if not m:
                m = Account(full_name=f"PG Test {idx}", phone=phone, pin_hash=hash_pin("123456"), role="MEMBER", status="active", credits=0)
                db.add(m)
                db.flush()
                add_package_credits(db, owner, m, 8, "pg test package")
            members.append(m)
        db.commit()

        # 1. Book -> cancel -> rebook same day succeeds
        b1 = create_booking_atomic(db, members[0], d1, rule.id)
        before_refund = db.get(Account, members[0].id).credits
        cancel_booking_by_member(db, members[0], b1.id, "pg test cancel")
        after_refund = db.get(Account, members[0].id).credits
        assert after_refund == before_refund + 1
        # Double cancel must not double refund
        with pytest.raises(Exception):
            cancel_booking_by_member(db, members[0], b1.id, "double cancel")
        assert db.get(Account, members[0].id).credits == after_refund

        b2 = create_booking_atomic(db, members[0], d1, rule.id)
        assert b2.status == "active"

        # 2. Second active booking same day blocked by uq_active_member_day
        with pytest.raises(Exception):
            create_booking_atomic(db, members[0], d1, rule.id)

        # 3. Weekly limit: 2 distinct days OK, 3rd distinct day blocked
        create_booking_atomic(db, members[0], d2, rule.id)
        with pytest.raises(Exception):
            create_booking_atomic(db, members[0], d3, rule.id)

    # 4. Concurrent last-seat race: fill 2 seats, then race 2 members for 1 seat
    with SessionPG() as db:
        rule = db.scalar(select(SessionRule).order_by(SessionRule.id).limit(1))
        d_race = _next_working_date(offset_days=10, weekday=6)
        m1 = db.scalar(select(Account).where(Account.phone == "99990001"))
        m2 = db.scalar(select(Account).where(Account.phone == "99990002"))
        m3 = db.scalar(select(Account).where(Account.phone == "99990003"))
        m0 = db.scalar(select(Account).where(Account.phone == "99990000"))
        create_booking_atomic(db, m0, d_race, rule.id)
        create_booking_atomic(db, m1, d_race, rule.id)
        db.commit()

        def _try_book(phone: str) -> bool:
            with SessionPG() as s:
                m = s.scalar(select(Account).where(Account.phone == phone))
                try:
                    create_booking_atomic(s, m, d_race, rule.id)
                    return True
                except Exception:
                    return False

        with ThreadPoolExecutor(max_workers=2) as ex:
            results = list(ex.map(_try_book, [m2.phone, m3.phone]))
        assert results.count(True) == 1 and results.count(False) == 1

    eng.dispose()
    # 5. Persistence across new engine/connection
    eng2 = create_engine(normalize_database_url(TEST_PG_URL), future=True)
    try:
        with eng2.connect() as conn:
            cnt = conn.execute(
                text("SELECT COUNT(*) FROM bookings WHERE session_date = :d AND status = 'active'"),
                {"d": d_race},
            ).scalar()
            assert cnt == 3
    finally:
        eng2.dispose()
