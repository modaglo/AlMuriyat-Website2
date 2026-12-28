from __future__ import annotations

import os
import secrets
from pathlib import Path
from zoneinfo import ZoneInfo

_TRUE_VALUES = {"true", "1", "yes", "y", "on"}
_FALSE_VALUES = {"false", "0", "no", "n", "off"}


def get_env_str(name: str, default: str = "") -> str:
    """Return a stripped environment variable value, or `default` when missing/empty/whitespace."""
    raw = os.getenv(name)
    if raw is None:
        return default
    cleaned = raw.strip()
    return cleaned if cleaned else default


def get_env_int(
    name: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """Parse an optional integer env var; treat missing/empty/whitespace as unset."""
    raw = get_env_str(name, "")
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer configuration for environment variable '{name}'.") from exc
    if min_value is not None and value < min_value:
        raise ValueError(
            f"Configuration error: '{name}' must be >= {min_value} (got {value})."
        )
    if max_value is not None and value > max_value:
        raise ValueError(
            f"Configuration error: '{name}' must be <= {max_value} (got {value})."
        )
    return value


def get_env_float(
    name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    """Parse an optional float env var; treat missing/empty/whitespace as unset."""
    raw = get_env_str(name, "")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid numeric configuration for environment variable '{name}'.") from exc
    if min_value is not None and value < min_value:
        raise ValueError(
            f"Configuration error: '{name}' must be >= {min_value} (got {value})."
        )
    if max_value is not None and value > max_value:
        raise ValueError(
            f"Configuration error: '{name}' must be <= {max_value} (got {value})."
        )
    return value


def get_env_bool(name: str, default: bool) -> bool:
    """Parse an optional boolean env var; treat missing/empty/whitespace as unset."""
    raw = get_env_str(name, "")
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ValueError(
        f"Invalid boolean configuration for environment variable '{name}'. "
        "Expected one of: true, false, 1, 0, yes, no, on, off."
    )


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
PUBLIC_DIR = ROOT_DIR / "public"
DATA_DIR.mkdir(parents=True, exist_ok=True)

APP_NAME = "إسطبل الموريات للفروسية"
APP_SLUG = "al-muriyat-equestrian"
BUILD_ID = "al-muriyat-complete-2026-12-27"
VIDEO_VERSION = get_env_str("VIDEO_VERSION", "1")
TIMEZONE_NAME = "Asia/Muscat"
MUSCAT_TZ = ZoneInfo(TIMEZONE_NAME)

APP_ENV = get_env_str("APP_ENV", "").lower()
IS_RENDER = get_env_bool("RENDER", default=False)
IS_PRODUCTION = APP_ENV == "production" or IS_RENDER

_raw_database_url = get_env_str("DATABASE_URL", "")
if IS_PRODUCTION:
    if not _raw_database_url:
        raise RuntimeError(
            "DATABASE_URL is required in production (PostgreSQL / Neon). "
            "Refusing to start with an ephemeral SQLite database."
        )
    if not (
        _raw_database_url.startswith("postgres://")
        or _raw_database_url.startswith("postgresql://")
        or _raw_database_url.startswith("postgresql+")
    ):
        raise RuntimeError(
            "DATABASE_URL must be a PostgreSQL connection URL in production. "
            "Silent fallback to SQLite is disabled."
        )
    DATABASE_URL = _raw_database_url
else:
    DATABASE_URL = _raw_database_url or f"sqlite:///{(DATA_DIR / 'al_muriyat.sqlite3').as_posix()}"


def _load_or_persist_secret() -> str:
    app_secret = get_env_str("APP_SECRET_KEY", "")
    fallback_secret = get_env_str("SECRET_KEY", "")
    env_name = "APP_SECRET_KEY" if app_secret else ("SECRET_KEY" if fallback_secret else "")
    env_secret = app_secret or fallback_secret
    if env_secret:
        if len(env_secret) < 16:
            raise RuntimeError(
                f"Configuration error: '{env_name}' must be at least 16 characters long."
            )
        return env_secret
    if IS_PRODUCTION:
        raise RuntimeError(
            "Configuration error: Missing required environment variable 'APP_SECRET_KEY' "
            "(or 'SECRET_KEY'). Refusing to generate an ephemeral secret in production."
        )
    secret_path = DATA_DIR / ".runtime_secret"
    if secret_path.exists():
        val = secret_path.read_text(encoding="utf-8").strip()
        if len(val) >= 32:
            return val
    generated = secrets.token_urlsafe(48)
    tmp = DATA_DIR / ".runtime_secret.tmp"
    tmp.write_text(generated, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(secret_path)
    return generated


APP_SECRET_KEY = _load_or_persist_secret()
SESSION_COOKIE_NAME = "am_session"
CSRF_COOKIE_NAME = "am_csrf"
SESSION_TTL_HOURS = get_env_int("SESSION_TTL_HOURS", default=72, min_value=1)
COOKIE_SECURE = get_env_bool("COOKIE_SECURE", default=IS_PRODUCTION)

# Designated OWNER_ADMIN initial bootstrap values.
# No hardcoded fallback PIN exists anywhere in code. OWNER_PIN must be supplied via environment variable
# when bootstrapping a new OWNER_ADMIN account (hashed with Argon2id on first seed; never overwritten).
OWNER_PHONE_SEED = get_env_str("OWNER_PHONE", "97822377")
OWNER_PIN_SEED = get_env_str("OWNER_PIN", "")
OWNER_USERNAME_SEED = get_env_str("OWNER_USERNAME", "owner_admin")
OWNER_DISPLAY_NAME = get_env_str("OWNER_DISPLAY_NAME", "مدير الإسطبل")

# Official WhatsApp Business Cloud API preparation (strictly disabled by default)
WHATSAPP_ENABLED = get_env_bool("WHATSAPP_ENABLED", default=False)
WHATSAPP_API_URL = get_env_str("WHATSAPP_API_URL", "")
WHATSAPP_ACCESS_TOKEN = get_env_str("WHATSAPP_ACCESS_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = get_env_str("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_BUSINESS_ACCOUNT_ID = get_env_str("WHATSAPP_BUSINESS_ACCOUNT_ID", "")
WHATSAPP_OWNER_RECIPIENT = get_env_str("WHATSAPP_OWNER_RECIPIENT", "")

# Rate limiting & account lockout
LOGIN_MAX_ATTEMPTS = get_env_int("LOGIN_MAX_ATTEMPTS", default=5, min_value=1)
LOGIN_WINDOW_SECONDS = get_env_int("LOGIN_WINDOW_SECONDS", default=300, min_value=1)
LOGIN_LOCKOUT_SECONDS = get_env_int("LOGIN_LOCKOUT_SECONDS", default=600, min_value=1)


# Optional CORS origins for separated static frontend hosting (e.g. Cloudflare Pages / external HTML host)
# Comma-separated explicit origins (never wildcard '*' with credentials).
_raw_cors_origins = get_env_str("CORS_ORIGINS", "")
CORS_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in _raw_cors_origins.split(",")
    if origin.strip() and origin.strip() != "*"
]

# Cross-origin cookie policy:
# - Same-origin hosting uses "lax".
# - Separate frontend/backend HTTPS domains require SameSite="none" + Secure=True.
_default_samesite = "none" if (CORS_ORIGINS and COOKIE_SECURE) else "lax"
_raw_samesite = get_env_str("COOKIE_SAMESITE", _default_samesite).lower()
if _raw_samesite not in {"lax", "strict", "none"}:
    raise RuntimeError(f"Invalid COOKIE_SAMESITE value: {_raw_samesite!r}. Expected 'lax', 'strict', or 'none'.")
if _raw_samesite == "none" and not COOKIE_SECURE:
    raise RuntimeError("COOKIE_SAMESITE=none requires COOKIE_SECURE=true (HTTPS).")
COOKIE_SAMESITE = _raw_samesite

# Core booking rules
PACKAGE_CREDIT_SIZE = 8
DEFAULT_SESSION_CAPACITY = 3
CANCELLATION_CUTOFF_MINUTES = 15
DEFAULT_BOOKING_HORIZON_DAYS = 14


def get_startup_env_report(*, owner_exists: bool = False) -> dict[str, list[str]]:
    """Return missing/configured environment variable names without ever exposing secret values."""
    missing_required: list[str] = []
    configured: list[str] = []

    if get_env_str("DATABASE_URL", ""):
        configured.append("DATABASE_URL")
    elif IS_PRODUCTION:
        missing_required.append("DATABASE_URL")

    if get_env_str("APP_SECRET_KEY", "") or get_env_str("SECRET_KEY", ""):
        configured.append("APP_SECRET_KEY/SECRET_KEY")
    elif IS_PRODUCTION:
        missing_required.append("APP_SECRET_KEY (or SECRET_KEY)")

    if get_env_str("OWNER_PIN", ""):
        configured.append("OWNER_PIN")
    elif not owner_exists:
        missing_required.append("OWNER_PIN")

    for opt_name in ("OWNER_PHONE", "COOKIE_SECURE", "COOKIE_SAMESITE", "CORS_ORIGINS", "SESSION_TTL_HOURS", "LOGIN_MAX_ATTEMPTS", "VIDEO_VERSION", "WHATSAPP_ENABLED"):
        if get_env_str(opt_name, ""):
            configured.append(opt_name)

    return {"configured": configured, "missing_required": missing_required}
