"""Observability: Prometheus metrics, token protection, structured logs, production guards."""
import json
import logging

import pytest

from app import create_app
from config import TestingConfig
from tests.conftest import login, make_complaint, make_user


def test_metrics_expose_http_business_and_domain_series(app):
    owner = make_user("metrics@example.com")
    make_complaint(owner)
    client = app.test_client()
    client.get("/")
    login(client, owner.email, "wrong-password-1")
    body = client.get("/metrics").get_data(as_text=True)
    for series in ("http_requests_total", "http_request_duration_seconds_bucket", "complaints_created_total",
                   "auth_login_attempts_total", "complaints_open 1.0", "complaints_by_status", "business_metrics_up 1.0",
                   "app_build_info"):
        assert series in body, series
    assert 'endpoint="/"' in body and "/user/track/CMP" not in body  # route templates, never raw paths


def test_metrics_token_required_when_configured(app):
    app.config["METRICS_TOKEN"] = "s3cret-token"
    client = app.test_client()
    assert client.get("/metrics").status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 404
    assert client.get("/metrics", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    assert client.get("/metrics?token=s3cret-token").status_code == 200


def test_metrics_disabled_in_production_without_token(app):
    app.config.update(APP_ENV="production", METRICS_TOKEN="")
    assert app.test_client().get("/metrics").status_code == 404


def test_production_requires_database_url_and_secret(monkeypatch):
    class Prod(TestingConfig):
        APP_ENV = "production"

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_app(Prod)

    class ProdNoSecret(Prod):
        SECRET_KEY = ""

    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(ProdNoSecret)


def test_json_logs_carry_request_context(app, capsys):
    from app.core.logging import JsonFormatter

    record = logging.LogRecord("http", logging.INFO, __file__, 1, "GET / 200", None, None)
    record.request_id, record.ctx = "abc123", {"status": 200, "duration_ms": 4.2, "endpoint": "/"}
    payload = json.loads(JsonFormatter().format(record))
    assert payload["request_id"] == "abc123" and payload["status"] == 200 and payload["service"] == "smart-complaint"


def test_request_id_is_propagated(app):
    response = app.test_client().get("/healthz", headers={"X-Request-ID": "trace-42"})
    assert response.headers["X-Request-ID"] == "trace-42"


def test_ai_fallback_is_counted(app):
    from app.ai.providers import LLMProvider, ProviderChain, ProviderError
    from app.ai.service import AIService
    from app.core import metrics

    class Down(LLMProvider):
        name = "down"

        def _call(self, *args):
            raise ProviderError("boom")

    before = metrics.AI_FALLBACKS._value.get()
    service = AIService(ProviderChain([Down("k", ["m"], 1)]), enabled=True)
    assert service.understand("hello", stage="idle", draft_summary=None, categories=["ICT"]) is None
    assert metrics.AI_FALLBACKS._value.get() == before + 1


@pytest.mark.parametrize("secret", ["", "change-this-secret-key", '<python -c "import secrets">', "short-key"])
def test_production_rejects_missing_placeholder_or_short_secret(secret):
    from config import resolve_secret_key

    with pytest.raises(RuntimeError):
        resolve_secret_key({"APP_ENV": "production", "SECRET_KEY": secret})
    assert len(resolve_secret_key({"APP_ENV": "production", "SECRET_KEY": "a" * 64})) == 64
