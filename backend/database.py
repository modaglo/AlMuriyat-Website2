from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import DATABASE_URL


def normalize_database_url(url: str) -> str:
    """Normalize Render/Neon postgres:// or postgresql:// URLs to psycopg v3 driver."""
    u = (url or "").strip()
    if u.startswith("postgres://"):
        return "postgresql+psycopg://" + u[len("postgres://"):]
    if u.startswith("postgresql://") and not u.startswith("postgresql+"):
        return "postgresql+psycopg://" + u[len("postgresql://"):]
    return u


NORMALIZED_DATABASE_URL = normalize_database_url(DATABASE_URL)
IS_SQLITE = NORMALIZED_DATABASE_URL.startswith("sqlite")
IS_POSTGRES = NORMALIZED_DATABASE_URL.startswith("postgresql")

engine_kwargs: dict = {"future": True}
if IS_SQLITE:
    engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
elif IS_POSTGRES:
    # Conservative pool settings tuned for Neon Free serverless PostgreSQL limits
    connect_args: dict = {}
    if "sslmode=" not in NORMALIZED_DATABASE_URL.lower() and not any(
        h in NORMALIZED_DATABASE_URL.lower() for h in ("@localhost", "@127.0.0.1", "@[::1]")
    ):
        connect_args["sslmode"] = "require"
    engine_kwargs.update({
        "pool_size": 2,
        "max_overflow": 2,
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_timeout": 30,
        **({"connect_args": connect_args} if connect_args else {}),
    })

engine = create_engine(NORMALIZED_DATABASE_URL, **engine_kwargs)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_conn, _conn_record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA busy_timeout=15000;")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def immediate_tx(db: Session):
    """Atomic write lock protecting last seat, daily/weekly limits, and credit ledger."""
    if IS_SQLITE:
        if db.in_transaction():
            db.commit()
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
    elif IS_POSTGRES:
        try:
            # Transaction-scoped advisory lock serializes concurrent booking/refund writes cleanly on Neon
            db.execute(text("SELECT pg_advisory_xact_lock(97822377)"))
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
    else:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
