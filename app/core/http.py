"""HTTP hardening: request ids, access log, security headers, health probes, error pages."""
from __future__ import annotations

import logging
import time
import uuid

from flask import Blueprint, g, jsonify, render_template, request
from sqlalchemy import text

log = logging.getLogger("http")
health_bp = Blueprint("health", __name__)

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://cdn.jsdelivr.net",
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
    "font-src 'self' data: https://cdn.jsdelivr.net",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "base-uri 'self'",
    "object-src 'none'",
])


@health_bp.get("/healthz")
def healthz():
    """Liveness: the process is up."""
    return jsonify(status="ok")


@health_bp.get("/readyz")
def readyz():
    """Readiness: dependencies reachable (database) + AI provider status."""
    from app.ai import get_ai
    from app.extensions import db

    try:
        db.session.execute(text("SELECT 1"))
        database = "ok"
    except Exception:  # pragma: no cover - exercised only when the DB is down
        log.exception("readiness: database check failed")
        database = "error"
    ai = get_ai()
    body = {"status": "ok" if database == "ok" else "degraded", "database": database,
            "ai": {"enabled": ai.enabled, "providers": ai.status()}}
    return jsonify(body), (200 if database == "ok" else 503)


def init_http(app) -> None:
    app.register_blueprint(health_bp)

    from app.core import metrics

    slow_ms = float(app.config.get("SLOW_REQUEST_MS", 1500))

    @app.before_request
    def _start_request():
        g.request_id = (request.headers.get("X-Request-ID") or uuid.uuid4().hex)[:64]
        g.started_at = time.perf_counter()
        if not request.path.startswith("/static/"):
            metrics.HTTP_IN_FLIGHT.inc()
            g.in_flight = True

    @app.after_request
    def _finish_request(response):
        response.headers["X-Request-ID"] = getattr(g, "request_id", "-")
        if app.config.get("SECURITY_HEADERS", True):
            response.headers.setdefault("Content-Security-Policy", CSP)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            if app.config.get("SESSION_COOKIE_SECURE"):
                response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith(("/api/", "/files/")) or response.mimetype == "text/html":
            response.headers.setdefault("Cache-Control", "no-store")
        if not request.path.startswith("/static/"):
            seconds = time.perf_counter() - getattr(g, "started_at", time.perf_counter())
            endpoint = metrics.endpoint_label()
            if endpoint != "/metrics":
                metrics.HTTP_REQUESTS.labels(request.method, endpoint, str(response.status_code)).inc()
                metrics.HTTP_LATENCY.labels(request.method, endpoint).observe(seconds)
            user_id = getattr(getattr(g, "_login_user", None), "id", None)
            context = {"method": request.method, "path": request.path, "endpoint": endpoint, "status": response.status_code,
                       "duration_ms": round(seconds * 1000, 1), "user_id": user_id}
            level = logging.WARNING if seconds * 1000 >= slow_ms else logging.INFO
            log.log(level, "%s %s %s %.0fms%s", request.method, request.path, response.status_code, seconds * 1000,
                    " SLOW" if level == logging.WARNING else "", extra={"ctx": context})
        return response

    @app.teardown_request
    def _end_request(_exc=None):
        if g.pop("in_flight", False):
            metrics.HTTP_IN_FLIGHT.dec()

    def _wants_json() -> bool:
        return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"

    def _error(code: int, title: str, message: str):
        if _wants_json():
            return jsonify(error=title, message=message, request_id=getattr(g, "request_id", "-")), code
        return render_template("error.html", code=code, title=title, message=message), code

    @app.errorhandler(400)
    def bad_request(error):
        return _error(400, "Bad request", getattr(error, "description", "The request could not be processed."))

    @app.errorhandler(401)
    def unauthorized(error):
        return _error(401, "Sign in required", "Please sign in to continue.")

    @app.errorhandler(403)
    def forbidden(error):
        return _error(403, "Access denied", "You don't have permission to view this page.")

    @app.errorhandler(404)
    def not_found(error):
        return _error(404, "Page not found", "The page you're looking for doesn't exist or was moved.")

    @app.errorhandler(413)
    def too_large(error):
        limit = app.config.get("MAX_CONTENT_LENGTH", 0) // (1024 * 1024)
        return _error(413, "File too large", f"Uploads are limited to {limit} MB.")

    @app.errorhandler(429)
    def too_many(error):
        return _error(429, "Slow down", getattr(error, "description", "Too many requests. Please wait a moment."))

    @app.errorhandler(500)
    def server_error(error):
        from app.extensions import db

        db.session.rollback()
        metrics.HTTP_EXCEPTIONS.labels(metrics.endpoint_label()).inc()
        log.exception("unhandled error", exc_info=getattr(error, "original_exception", error))
        return _error(500, "Something went wrong", "An unexpected error occurred. Our team has been notified.")
