"""Error tracking (Sentry) — enabled only when ``SENTRY_DSN`` is set."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
_SCRUB_KEYS = {"password", "current_password", "new_password", "confirm_password", "csrf_token", "token", "api_key"}


def _scrub(event, _hint):
    request = event.get("request") or {}
    request.pop("cookies", None)
    request.pop("data", None)  # never ship form bodies (complaint text / passwords)
    headers = request.get("headers") or {}
    for key in list(headers):
        if key.lower() in {"authorization", "cookie", "x-csrftoken"}:
            headers[key] = "[filtered]"
    for frame_vars in (event.get("extra") or {}, ):
        for key in list(frame_vars):
            if key.lower() in _SCRUB_KEYS:
                frame_vars[key] = "[filtered]"
    return event


def init_error_tracking(app) -> bool:
    dsn = app.config.get("SENTRY_DSN")
    if not dsn or app.testing:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:  # pragma: no cover - dependency missing
        log.warning("SENTRY_DSN set but sentry-sdk is not installed")
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=app.config.get("APP_ENV"),
        release=app.config.get("APP_VERSION"),
        traces_sample_rate=float(app.config.get("SENTRY_TRACES_SAMPLE_RATE", 0.1)),
        send_default_pii=False,
        before_send=_scrub,
        integrations=[FlaskIntegration(), LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
    )
    log.info("sentry enabled (env=%s, release=%s)", app.config.get("APP_ENV"), app.config.get("APP_VERSION"))
    return True
