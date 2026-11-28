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


def test_production_without_database_url_warns_and_falls_back(monkeypatch):
    class Prod(TestingConfig):
        APP_ENV = "production"

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.warns(UserWarning, match="EPHEMERAL"):
        create_app(Prod)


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


@pytest.mark.parametrize("secret", ['<python -c "import secrets">', "short-key"])
def test_production_rejects_placeholder_or_short_secret(secret):
    from config import resolve_secret_key

    with pytest.raises(RuntimeError):
        resolve_secret_key({"APP_ENV": "production", "SECRET_KEY": secret})


@pytest.mark.parametrize("secret", ["", "change-this-secret-key"])
def test_production_missing_secret_switches_to_auto(secret):
    from config import AUTO_SECRET, resolve_secret_key

    assert resolve_secret_key({"APP_ENV": "production", "SECRET_KEY": secret}) == AUTO_SECRET
    assert len(resolve_secret_key({"APP_ENV": "production", "SECRET_KEY": "a" * 64})) == 64


def _prod_config(db_path, secret=""):
    class Prod(TestingConfig):
        APP_ENV = "production"
        SECRET_KEY = secret
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        AUTO_CREATE_SCHEMA = True
    return Prod


def test_auto_app_key_is_unique_persistent_and_shared(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p.db'}")
    first = create_app(_prod_config(tmp_path / "p.db"))
    second = create_app(_prod_config(tmp_path / "p.db"))   # another worker / a redeploy
    key = first.config["SECRET_KEY"]
    assert len(key) == 64 and key == second.config["SECRET_KEY"]
    other = tmp_path / "other.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{other}")
    assert create_app(_prod_config(other)).config["SECRET_KEY"] != key   # unique per installation


def test_explicit_secret_key_wins(tmp_path, monkeypatch):
    from app.core.app_key import KEY_NAME
    from app.models import SystemSetting

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'e.db'}")
    explicit = "e" * 64
    app = create_app(_prod_config(tmp_path / "e.db", secret=explicit))
    assert app.config["SECRET_KEY"] == explicit
    with app.app_context():
        assert SystemSetting.query.filter_by(key=KEY_NAME).first() is None


def test_railway_variables_are_mapped_automatically():
    from config import platform_defaults

    env = {"RAILWAY_ENVIRONMENT_NAME": "production", "RAILWAY_PUBLIC_DOMAIN": "complaints.up.railway.app",
           "RAILWAY_VOLUME_MOUNT_PATH": "/data", "PGHOST": "db.internal", "PGUSER": "app", "PGPASSWORD": "p@ss/word",
           "PGDATABASE": "railway", "PGPORT": "5432"}
    mapped = platform_defaults(env)
    assert mapped["APP_ENV"] == "production" and mapped["TRUST_PROXY_HOPS"] == "1"
    assert mapped["PUBLIC_BASE_URL"] == "https://complaints.up.railway.app"
    assert mapped["UPLOAD_FOLDER"] == "/data/uploads"
    assert mapped["DATABASE_URL"] == "postgresql://app:p%40ss%2Fword@db.internal:5432/railway"
    assert platform_defaults({**env, "DATABASE_PRIVATE_URL": "postgresql://x"})["DATABASE_URL"] == "postgresql://x"
    assert "DATABASE_URL" not in platform_defaults({**env, "DATABASE_URL": "postgresql://explicit"})  # explicit wins
    assert platform_defaults({"RAILWAY_ENVIRONMENT_NAME": "p", "RAILWAY_VOLUME_MOUNT_PATH": "/data"})["DATABASE_URL"] == "sqlite:////data/complaints.db"
    assert platform_defaults({"HOME": "/root"}) == {}  # not on Railway → nothing changes
