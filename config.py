"""Application configuration.

Profiles are selected with ``APP_ENV`` (``development`` | ``production`` | ``testing``);
``FLASK_ENV`` is honoured as a legacy alias. Every setting can be overridden from
the environment / ``.env`` so the same image runs everywhere (12-factor style).
"""
from __future__ import annotations

import os
import secrets
import warnings
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()


def platform_defaults(environ) -> dict[str, str]:
    """Derive settings from the hosting platform's built-in variables (Railway today).

    Returns only keys the operator has NOT set themselves — explicit variables always win.
    """
    on_railway = any(k.startswith("RAILWAY_") for k in environ)
    derived: dict[str, str] = {}
    if not on_railway:
        return derived
    derived["APP_ENV"] = "production"
    derived["TRUST_PROXY_HOPS"] = "1"            # Railway terminates TLS at its edge proxy
    derived["SCHEDULER_ENABLED"] = "true"        # SLA scanner is idempotent, safe on every replica
    derived["LOG_JSON"] = "true"
    derived["WEB_CONCURRENCY"] = "2"             # sensible default for Railway's standard instances
    if environ.get("RAILWAY_PUBLIC_DOMAIN"):
        derived["PUBLIC_BASE_URL"] = f"https://{environ['RAILWAY_PUBLIC_DOMAIN']}"
    if environ.get("RAILWAY_VOLUME_MOUNT_PATH"):
        derived["UPLOAD_FOLDER"] = environ["RAILWAY_VOLUME_MOUNT_PATH"].rstrip("/") + "/uploads"
    # Database: explicit URL → Railway private/public URL aliases → libpq PG* variables.
    for alias in ("DATABASE_PRIVATE_URL", "DATABASE_PUBLIC_URL", "POSTGRES_URL", "PGURL"):
        if environ.get(alias):
            derived["DATABASE_URL"] = environ[alias]
            break
    else:
        if all(environ.get(k) for k in ("PGHOST", "PGUSER", "PGPASSWORD", "PGDATABASE")):
            from urllib.parse import quote

            derived["DATABASE_URL"] = (f"postgresql://{quote(environ['PGUSER'])}:{quote(environ['PGPASSWORD'], safe='')}"
                                       f"@{environ['PGHOST']}:{environ.get('PGPORT', '5432')}/{environ['PGDATABASE']}")
        elif environ.get("RAILWAY_VOLUME_MOUNT_PATH"):
            derived["DATABASE_URL"] = f"sqlite:///{environ['RAILWAY_VOLUME_MOUNT_PATH'].rstrip('/')}/complaints.db"
    return {k: v for k, v in derived.items() if not environ.get(k)}


PLATFORM_MAPPED: dict[str, str] = platform_defaults(os.environ)   # what was auto-derived (for the boot summary)
for _key, _value in PLATFORM_MAPPED.items():
    os.environ[_key] = _value

_PLACEHOLDER_SECRETS = {"", "dev-secret-key", "change-this-secret-key"}


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return default if value is None else value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def normalise_database_url(url: str) -> str:
    """Accept Heroku/Render style ``postgres://`` URLs and pin the psycopg 3 driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


class BaseConfig:
    APP_ENV = "base"
    APP_NAME = os.getenv("APP_NAME", "Smart Complaint")
    APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Africa/Lagos")
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

    # ── core / security ──
    SECRET_KEY = os.getenv("SECRET_KEY", "")
    WTF_CSRF_ENABLED = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False
    REMEMBER_COOKIE_HTTPONLY = True
    PERMANENT_SESSION_LIFETIME = timedelta(hours=env_int("SESSION_HOURS", 8))
    MAX_CONTENT_LENGTH = env_int("MAX_UPLOAD_MB", 8) * 1024 * 1024
    TRUST_PROXY_HOPS = env_int("TRUST_PROXY_HOPS", 0)
    SECURITY_HEADERS = True

    # ── database ──
    SQLALCHEMY_DATABASE_URI = normalise_database_url(os.getenv("DATABASE_URL", "sqlite:///complaints.db"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    # Dev convenience: create tables + add missing columns on boot. Production uses `flask db upgrade`.
    AUTO_CREATE_SCHEMA = env_bool("AUTO_CREATE_SCHEMA", SQLALCHEMY_DATABASE_URI.startswith("sqlite"))

    # ── bootstrap super admin (first run only) ──
    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@example.com")
    ADMIN_NAME = os.getenv("ADMIN_NAME", "System Administrator")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

    # ── authentication hardening ──
    LOGIN_MAX_FAILURES = env_int("LOGIN_MAX_FAILURES", 5)          # per account, per window
    LOGIN_IP_MAX_FAILURES = env_int("LOGIN_IP_MAX_FAILURES", 25)   # per IP, per window
    LOGIN_WINDOW_MINUTES = env_int("LOGIN_WINDOW_MINUTES", 15)
    RESET_REQUESTS_PER_WINDOW = env_int("RESET_REQUESTS_PER_WINDOW", 5)
    PASSWORD_RESET_TTL_MINUTES = env_int("PASSWORD_RESET_TTL_MINUTES", 30)
    CHAT_MESSAGES_PER_MINUTE = env_int("CHAT_MESSAGES_PER_MINUTE", 30)

    # ── workflow ──
    REOPEN_WINDOW_DAYS = env_int("REOPEN_WINDOW_DAYS", 14)
    SCHEDULER_ENABLED = env_bool("SCHEDULER_ENABLED", True)
    SLA_SCAN_INTERVAL_SECONDS = env_int("SLA_SCAN_INTERVAL_SECONDS", 300)

    # ── outbound mail (console backend when MAIL_SERVER is empty) ──
    MAIL_SERVER = os.getenv("MAIL_SERVER", "")
    MAIL_PORT = env_int("MAIL_PORT", 587)
    MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
    MAIL_USE_TLS = env_bool("MAIL_USE_TLS", True)
    MAIL_USE_SSL = env_bool("MAIL_USE_SSL", False)
    MAIL_FROM = os.getenv("MAIL_FROM", "Smart Complaint <no-reply@localhost>")

    # ── AI providers (rules engine is always the fallback) ──
    AI_ENABLED = env_bool("AI_ENABLED", True)
    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").strip().lower()   # preferred provider
    LLM_PROVIDER_ORDER = env_list("LLM_PROVIDER_ORDER", "groq,gemini")
    GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    GROQ_FALLBACK_MODELS = env_list("GROQ_FALLBACK_MODELS", "openai/gpt-oss-120b")
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    GEMINI_FALLBACK_MODELS = env_list("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite")
    AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "8"))          # per HTTP call
    AI_TOTAL_BUDGET_SECONDS = float(os.getenv("AI_TOTAL_BUDGET_SECONDS", "15"))  # whole failover chain
    AI_CIRCUIT_FAILURES = env_int("AI_CIRCUIT_FAILURES", 3)
    AI_CIRCUIT_COOLDOWN_SECONDS = env_int("AI_CIRCUIT_COOLDOWN_SECONDS", 60)
    AI_REDACT_PII = env_bool("AI_REDACT_PII", True)

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_JSON = env_bool("LOG_JSON", False)

    # ── observability ──
    APP_VERSION = (os.getenv("APP_VERSION") or os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("GITHUB_SHA") or "dev")[:12]
    METRICS_TOKEN = os.getenv("METRICS_TOKEN", "")            # required to read /metrics in production
    SENTRY_DSN = os.getenv("SENTRY_DSN", "")
    SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1"))
    SLOW_REQUEST_MS = float(os.getenv("SLOW_REQUEST_MS", "1500"))
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER") or None        # mount a persistent volume here in production


class DevelopmentConfig(BaseConfig):
    APP_ENV = "development"


class ProductionConfig(BaseConfig):
    APP_ENV = "production"
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"
    LOG_JSON = env_bool("LOG_JSON", True)
    SCHEDULER_ENABLED = env_bool("SCHEDULER_ENABLED", False)  # run `flask sla-scan` from cron instead
    AUTO_CREATE_SCHEMA = env_bool("AUTO_CREATE_SCHEMA", False)  # production schema is owned by Alembic migrations
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_recycle": 1800}


class TestingConfig(BaseConfig):
    APP_ENV = "testing"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "testing-secret-key-not-for-production"  # noqa: S105 - test profile only
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    AUTO_CREATE_SCHEMA = True
    ADMIN_PASSWORD = "Admin@12345"  # noqa: S105 - test profile only
    AI_ENABLED = False            # never call real providers from the test-suite
    GROQ_API_KEY = ""
    GEMINI_API_KEY = ""
    MAIL_SERVER = ""
    SCHEDULER_ENABLED = False
    LOG_LEVEL = "WARNING"


# Backwards-compatible alias (older imports used ``config.Config``).
Config = DevelopmentConfig

_PROFILES = {"development": DevelopmentConfig, "production": ProductionConfig, "testing": TestingConfig}


def get_config() -> type[BaseConfig]:
    name = (os.getenv("APP_ENV") or os.getenv("FLASK_ENV") or "development").strip().lower()
    return _PROFILES.get(name, DevelopmentConfig)


def validate_production(config) -> None:
    """Fail fast on unsafe production configuration instead of degrading silently."""
    if config.get("APP_ENV") != "production":
        return
    uri = config.get("SQLALCHEMY_DATABASE_URI", "")
    if not os.getenv("DATABASE_URL"):
        warnings.warn("DATABASE_URL is not set — falling back to SQLite inside the container, which is EPHEMERAL. "
                      "On Railway add a PostgreSQL service and set DATABASE_URL=${{Postgres.DATABASE_URL}}.", stacklevel=2)
    elif uri.startswith("sqlite"):
        warnings.warn("Production is using SQLite; PostgreSQL is recommended for concurrent workers.", stacklevel=2)


AUTO_SECRET = "__auto__"  # noqa: S105 - sentinel meaning "generate and persist a key", not a secret


def resolve_secret_key(config) -> str:
    """Return the configured secret key.

    In production, an absent key returns :data:`AUTO_SECRET`: the app then generates a unique key
    once and persists it in the database (shared by every worker / replica / redeploy).
    Placeholders and short keys are always rejected.
    """
    key = config.get("SECRET_KEY") or ""
    production = config.get("APP_ENV") == "production"
    if key and key not in _PLACEHOLDER_SECRETS and not key.startswith("<"):
        if production and len(key) < 32:
            raise RuntimeError("SECRET_KEY is too short for production (use at least 32 random characters).")
        return key
    if production:
        if key.startswith("<") or (key and key not in _PLACEHOLDER_SECRETS):
            raise RuntimeError("SECRET_KEY looks like a template placeholder — remove it to auto-generate one, "
                               'or set a real value: python -c "import secrets; print(secrets.token_hex(32))"')
        return AUTO_SECRET
    warnings.warn("SECRET_KEY is not set; using an ephemeral key (sessions reset on restart).", stacklevel=2)
    return secrets.token_hex(32)
