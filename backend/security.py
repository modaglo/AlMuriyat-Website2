from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import (
    APP_SECRET_KEY,
    COOKIE_SECURE,
    COOKIE_SAMESITE,
    CSRF_COOKIE_NAME,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_ATTEMPTS,
    LOGIN_WINDOW_SECONDS,
    SESSION_COOKIE_NAME,
    SESSION_TTL_HOURS,
)
from backend.models import Account, AuthSession, utc_now

_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)
_ip_failures: dict[str, deque[float]] = defaultdict(deque)
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize_omani_phone(raw: str) -> str:
    if raw is None:
        raise ValueError("يرجى إدخال رقم الهاتف.")
    cleaned = str(raw).strip().translate(_ARABIC_DIGITS)
    cleaned = re.sub(r"[\s\-()]+", "", cleaned)
    if cleaned.startswith("+968"):
        cleaned = cleaned[4:]
    elif cleaned.startswith("00968"):
        cleaned = cleaned[5:]
    elif cleaned.startswith("968") and len(cleaned) == 11:
        cleaned = cleaned[3:]
    if not re.fullmatch(r"\d{8}", cleaned):
        raise ValueError("رقم الهاتف يجب أن يتكون من 8 أرقام عُمانية صحيحة بدون الحاجة لإدخال +968.")
    return cleaned


def validate_pin(raw: str) -> str:
    if raw is None:
        raise ValueError("يرجى إدخال رمز الدخول.")
    cleaned = str(raw).strip().translate(_ARABIC_DIGITS)
    if not re.fullmatch(r"\d{6}", cleaned):
        raise ValueError("رمز الدخول (PIN) يجب أن يتكون من 6 أرقام بالضبط.")
    return cleaned


def hash_pin(pin: str) -> str:
    return _ph.hash(pin)


def verify_pin(pin: str, pin_hash: str) -> bool:
    try:
        return _ph.verify(pin_hash, pin)
    except (VerifyMismatchError, InvalidHashError):
        return False


def hash_session_token(token: str) -> str:
    return hmac.new(APP_SECRET_KEY.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def check_ip_rate_limit(ip: str) -> None:
    now = time.monotonic()
    q = _ip_failures[ip or "unknown"]
    while q and now - q[0] > LOGIN_WINDOW_SECONDS:
        q.popleft()
    if len(q) >= LOGIN_MAX_ATTEMPTS * 3:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="تم تجاوز عدد محاولات الدخول المسموح بها مؤقتاً. يرجى المحاولة لاحقاً.",
        )


def record_ip_failure(ip: str) -> None:
    _ip_failures[ip or "unknown"].append(time.monotonic())


def clear_ip_failures(ip: str) -> None:
    _ip_failures.pop(ip or "unknown", None)


def create_session(db: Session, account: Account, request: Request, response: Response) -> AuthSession:
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    expires_at = utc_now() + timedelta(hours=SESSION_TTL_HOURS)
    ip = request.client.host if request.client else ""
    ua = (request.headers.get("user-agent") or "")[:255]
    row = AuthSession(
        token_hash=hash_session_token(raw_token),
        csrf_token=csrf_token,
        account_id=account.id,
        expires_at=expires_at,
        revoked=False,
        ip_address=ip,
        user_agent=ua,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    max_age = SESSION_TTL_HOURS * 3600
    response.set_cookie(SESSION_COOKIE_NAME, raw_token, max_age=max_age, httponly=True, samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE, path="/")
    response.set_cookie(CSRF_COOKIE_NAME, csrf_token, max_age=max_age, httponly=False, samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE, path="/")
    return row


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", samesite=COOKIE_SAMESITE, secure=COOKIE_SECURE)


def get_session_and_account(request: Request, db: Session) -> tuple[AuthSession | None, Account | None]:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        return None, None
    sess = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_session_token(raw_token)))
    if not sess or sess.revoked:
        return None, None
    exp = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
    if exp <= utc_now():
        return None, None
    account = db.get(Account, sess.account_id)
    if not account or account.status != "active":
        return None, None
    return sess, account


def require_csrf(request: Request, sess: AuthSession) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    hdr = request.headers.get("x-csrf-token") or ""
    if not hdr or not hmac.compare_digest(hdr, sess.csrf_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="تعذّر التحقق من رمز الحماية (CSRF).")


def revoke_account_sessions(db: Session, account_id: int) -> None:
    for r in db.scalars(select(AuthSession).where(AuthSession.account_id == account_id, AuthSession.revoked.is_(False))).all():
        r.revoked = True


def is_account_locked(account: Account) -> bool:
    if not account.locked_until:
        return False
    lu = account.locked_until if account.locked_until.tzinfo else account.locked_until.replace(tzinfo=timezone.utc)
    return lu > utc_now()


def register_failed_login(db: Session, account: Account) -> None:
    account.failed_attempts = (account.failed_attempts or 0) + 1
    if account.failed_attempts >= LOGIN_MAX_ATTEMPTS:
        account.locked_until = utc_now() + timedelta(seconds=LOGIN_LOCKOUT_SECONDS)
    db.commit()


def reset_failed_login(db: Session, account: Account) -> None:
    if account.failed_attempts or account.locked_until:
        account.failed_attempts = 0
        account.locked_until = None
        db.commit()
