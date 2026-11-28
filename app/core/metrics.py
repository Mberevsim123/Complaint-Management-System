"""Prometheus metrics.

* Works with a single process (dev) and with gunicorn's multi-process workers:
  set ``PROMETHEUS_MULTIPROC_DIR`` (gunicorn.conf.py does this automatically).
* ``/metrics`` is protected by ``METRICS_TOKEN`` (``Authorization: Bearer <token>``
  or ``?token=``). In production it is disabled entirely unless a token is set.
* Business gauges (open / overdue tickets) are computed from the database at
  scrape time, so every worker reports the same truth.

Label values are kept low-cardinality on purpose: URL *rules* (``/user/track/<ticket_id>``),
never raw paths.
"""
from __future__ import annotations

import hmac
import os
from collections.abc import Iterable

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily

_MULTIPROC = bool(os.getenv("PROMETHEUS_MULTIPROC_DIR"))

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "endpoint", "status"])
HTTP_LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "endpoint"],
                         buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20))
HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "Requests currently being served",
                       **({"multiprocess_mode": "livesum"} if _MULTIPROC else {}))
HTTP_EXCEPTIONS = Counter("http_exceptions_total", "Unhandled exceptions", ["endpoint"])

AI_REQUESTS = Counter("ai_requests_total", "LLM provider calls", ["provider", "model", "outcome"])
AI_LATENCY = Histogram("ai_request_duration_seconds", "LLM provider latency", ["provider"],
                       buckets=(0.25, 0.5, 1, 2, 3, 5, 8, 12, 20))
AI_FALLBACKS = Counter("ai_fallback_total", "Times the rules engine answered because no provider could")

TICKETS_CREATED = Counter("complaints_created_total", "Complaints filed", ["category", "priority", "channel"])
TICKET_TRANSITIONS = Counter("complaint_status_changes_total", "Complaint status transitions", ["to_status"])
ESCALATIONS = Counter("complaint_escalations_total", "Escalations requested via the assistant")
SLA_BREACHES = Counter("sla_breaches_total", "Tickets flagged as past their SLA deadline")
LOGIN_ATTEMPTS = Counter("auth_login_attempts_total", "Sign-in attempts", ["portal", "outcome"])
AGENT_TURNS = Counter("agent_turns_total", "Atlas conversation turns", ["intent", "engine"])
EMAILS = Counter("emails_total", "Outbound emails", ["outcome"])

BUILD_INFO = Gauge("app_build_info", "Build information", ["version", "env"],
                   **({"multiprocess_mode": "max"} if _MULTIPROC else {}))


def safe_label(value: object, limit: int = 60) -> str:
    text = str(value or "unknown")
    return text[:limit]


class BusinessCollector:
    """Live operational gauges computed from the database on each scrape."""

    def __init__(self, app) -> None:
        self.app = app

    def describe(self) -> list:  # prevents prometheus_client from collecting (querying the DB) at registration
        return []

    def collect(self) -> Iterable[GaugeMetricFamily]:
        from sqlalchemy import func

        from app.extensions import db
        from app.models import OPEN_STATUSES, Complaint, User
        from app.utils.time import utcnow

        with self.app.app_context():
            try:
                by_status = GaugeMetricFamily("complaints_by_status", "Complaints currently in each status", labels=["status"])
                for status, count in db.session.query(Complaint.status, func.count(Complaint.id)).group_by(Complaint.status):
                    by_status.add_metric([safe_label(status)], count)
                overdue = Complaint.query.filter(Complaint.status.in_(OPEN_STATUSES), Complaint.sla_paused_at.is_(None),
                                                 Complaint.sla_due_at < utcnow()).count()
                open_count = Complaint.query.filter(Complaint.status.in_(OPEN_STATUSES)).count()
                users = User.query.filter_by(role="user", account_status="active").count()
            except Exception:  # never break the scrape because of a DB hiccup
                db.session.rollback()
                yield GaugeMetricFamily("business_metrics_up", "1 if business metrics could be computed", value=0)
                return
            finally:
                db.session.remove()
        yield by_status
        yield GaugeMetricFamily("complaints_open", "Open complaints", value=open_count)
        yield GaugeMetricFamily("complaints_overdue", "Open complaints past their SLA deadline", value=overdue)
        yield GaugeMetricFamily("users_active", "Active complainant accounts", value=users)
        yield GaugeMetricFamily("business_metrics_up", "1 if business metrics could be computed", value=1)


def _exposition(app) -> bytes:
    """Process/worker metrics + this app's business gauges (separate registries, no global side effects)."""
    business = app.extensions.get("metrics_business_registry")
    if business is None:
        business = CollectorRegistry(auto_describe=False)
        business.register(BusinessCollector(app))
        app.extensions["metrics_business_registry"] = business
    if _MULTIPROC:
        from prometheus_client import multiprocess

        process = CollectorRegistry()
        multiprocess.MultiProcessCollector(process)
    else:
        from prometheus_client import REGISTRY as process
    return generate_latest(process) + generate_latest(business)


def init_metrics(app) -> None:
    from flask import Response, abort, request

    BUILD_INFO.labels(version=safe_label(app.config.get("APP_VERSION")), env=safe_label(app.config.get("APP_ENV"))).set(1)

    @app.get("/metrics")
    def metrics():
        token = app.config.get("METRICS_TOKEN") or ""
        if not token:
            if app.config.get("APP_ENV") == "production":
                abort(404)  # never expose unauthenticated metrics in production
        else:
            supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip() or request.args.get("token", "")
            if not hmac.compare_digest(supplied, token):
                abort(404)
        return Response(_exposition(app), mimetype=CONTENT_TYPE_LATEST)

    app.extensions["metrics_ready"] = True


def endpoint_label() -> str:
    from flask import request

    rule = getattr(request, "url_rule", None)
    return rule.rule if rule is not None else "unmatched"
