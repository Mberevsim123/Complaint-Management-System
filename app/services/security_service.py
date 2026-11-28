"""Brute-force protection, rate limiting and audit helpers."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from flask import current_app, request

from app.extensions import db
from app.utils.time import utcnow


def client_ip() -> str:
    """Client address (``ProxyFix`` must be enabled via TRUST_PROXY_HOPS when behind a proxy)."""
    try:
        return (request.remote_addr or "unknown")[:45]
    except RuntimeError:
        return "unknown"


def audit(actor_id, action: str, details: str = "") -> None:
    from app.models import AuditLog

    db.session.add(AuditLog(actor_id=actor_id, action=action[:120], details=(details or "")[:255], ip=client_ip()))


class LoginGuard:
    """Database-backed throttle (works across workers and restarts).

    * per **account**: ``LOGIN_MAX_FAILURES`` failures within the window → temporary lock
    * per **IP**: ``LOGIN_IP_MAX_FAILURES`` failures within the window → throttle
    Counts only failures since the account's last successful sign-in.
    """

    @staticmethod
    def _minutes_until_unlock(oldest_counted) -> int:
        window = timedelta(minutes=current_app.config["LOGIN_WINDOW_MINUTES"])
        seconds = (oldest_counted + window - utcnow()).total_seconds()
        return max(1, int(seconds // 60) + (1 if seconds % 60 else 0))

    @classmethod
    def retry_after_minutes(cls, email: str, kind: str = "login") -> int:
        """0 if the attempt may proceed, otherwise minutes until the lock lifts."""
        from app.models import LoginAttempt

        config = current_app.config
        since = utcnow() - timedelta(minutes=config["LOGIN_WINDOW_MINUTES"])
        ip = client_ip()
        recent = LoginAttempt.query.filter(LoginAttempt.kind == kind, LoginAttempt.created_at > since)

        if kind == "reset":  # throttle reset requests per IP (success or not)
            hits = recent.filter(LoginAttempt.ip == ip).order_by(LoginAttempt.created_at.asc()).all()
            limit = config["RESET_REQUESTS_PER_WINDOW"]
            return cls._minutes_until_unlock(hits[-limit].created_at) if len(hits) >= limit else 0

        email = (email or "").strip().lower()
        last_ok = (LoginAttempt.query.filter_by(email=email, kind="login", success=True)
                   .order_by(LoginAttempt.created_at.desc()).first())
        floor = max(since, last_ok.created_at) if last_ok else since
        failures = (LoginAttempt.query.filter(LoginAttempt.email == email, LoginAttempt.kind == "login",
                                              LoginAttempt.success.is_(False), LoginAttempt.created_at > floor)
                    .order_by(LoginAttempt.created_at.asc()).all())
        limit = config["LOGIN_MAX_FAILURES"]
        if len(failures) >= limit:
            return cls._minutes_until_unlock(failures[-limit].created_at)
        ip_failures = (recent.filter(LoginAttempt.ip == ip, LoginAttempt.success.is_(False))
                       .order_by(LoginAttempt.created_at.asc()).all())
        ip_limit = config["LOGIN_IP_MAX_FAILURES"]
        if len(ip_failures) >= ip_limit:
            return cls._minutes_until_unlock(ip_failures[-ip_limit].created_at)
        return 0

    @staticmethod
    def record(email: str, success: bool, kind: str = "login") -> None:
        from app.models import LoginAttempt

        db.session.add(LoginAttempt(email=(email or "").strip().lower()[:120], ip=client_ip(), kind=kind, success=success))
        db.session.commit()

    @staticmethod
    def purge(older_than_days: int = 30) -> int:
        from app.models import LoginAttempt

        cutoff = utcnow() - timedelta(days=older_than_days)
        count = LoginAttempt.query.filter(LoginAttempt.created_at < cutoff).delete(synchronize_session=False)
        db.session.commit()
        return count


class RateLimiter:
    """In-process sliding-window limiter for cheap per-user API throttling."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, per_seconds: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits[key]
            while bucket and now - bucket[0] > per_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            if len(self._hits) > 10_000:  # bound memory
                for stale in [k for k, v in self._hits.items() if not v][:5_000]:
                    self._hits.pop(stale, None)
            return True


def get_rate_limiter() -> RateLimiter:
    """One limiter per application instance (never shared across apps/tests)."""
    return current_app.extensions.setdefault("rate_limiter", RateLimiter())
