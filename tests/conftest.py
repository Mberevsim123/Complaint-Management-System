"""Shared fixtures and factories for the test-suite."""
from __future__ import annotations

import io

import pytest

from app import create_app
from app.extensions import db
from config import TestingConfig

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PASSWORD = "Sturdy-pass-2026"


def _fresh_request_user(sender, **_):
    """Tests keep one app context open, so Flask-Login's per-context user cache must be
    cleared per request (production requests always get a fresh context)."""
    from flask import g

    g.pop("_login_user", None)


@pytest.fixture()
def app(tmp_path):
    from flask import request_started

    class IsolatedConfig(TestingConfig):
        UPLOAD_FOLDER = str(tmp_path / "uploads")  # never touch the real instance folder

    application = create_app(IsolatedConfig)
    request_started.connect(_fresh_request_user, application)
    with application.app_context():
        yield application
        db.session.remove()


@pytest.fixture()
def mailbox(monkeypatch):
    """Capture outgoing email instead of sending it."""
    sent: list[tuple[str, str, str]] = []
    from app.services.mail_service import MailService

    monkeypatch.setattr(MailService, "send", staticmethod(lambda to, subject, body, html=None: sent.append((to, subject, body))))
    return sent


def make_user(email: str, *, role: str = "user", name: str = "Test Person", department: str | None = None,
              password: str = PASSWORD, must_change: bool = False):
    from app.models import Department, User

    user = User(full_name=name, email=email, role=role, must_change_password=must_change)
    if department:
        dept = Department.query.filter_by(name=department).one()
        user.department_id, user.department = dept.id, dept.name
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def login(client, email: str, password: str = PASSWORD, *, staff: bool = False):
    url = "/auth/admin/login" if staff else "/auth/login"
    return client.post(url, data={"email": email, "password": password})


def make_complaint(owner, text: str = "The water in my hostel room has stopped running since Monday", **kwargs):
    from app.services.complaint_service import ComplaintService

    return ComplaintService.create_complaint(owner.id, kwargs.pop("title", "Water outage"), text, **kwargs)


def upload(data: bytes = PNG, name: str = "evidence.png"):
    from werkzeug.datastructures import FileStorage

    return FileStorage(stream=io.BytesIO(data), filename=name, content_type="application/octet-stream")


class FakeAI:
    """Deterministic stand-in for AIService (no network)."""

    enabled = available = True

    def __init__(self, reading=None, answer=None, copilot=None, fail=False):
        self.reading, self._answer, self._copilot, self.fail = reading, answer, copilot, fail
        self.calls: list[str] = []

    def status(self):
        return [{"name": "fake", "models": ["fake-1"], "circuit": "closed"}]

    def _meta(self):
        return {"provider": "fake", "model": "fake-1", "latency_ms": 5}

    def understand(self, utterance, **_):
        self.calls.append("understand")
        if self.fail or self.reading is None:
            return None
        reading = self.reading(utterance) if callable(self.reading) else dict(self.reading)
        return {**reading, "_meta": self._meta()} if reading else None

    def classify(self, text, categories, examples=None):
        self.calls.append("classify")
        result = self.understand(text)
        return result if result and result.get("category") else None

    def answer(self, question, **_):
        self.calls.append("answer")
        return None if self.fail or not self._answer else {"answer": self._answer, "suggest_filing": False, "_meta": self._meta()}

    def converse(self, message, **_):
        self.calls.append("converse")
        return None if self.fail else {"reply": "Ha, nice one! Anything I can help you fix today?", "_meta": self._meta()}

    def copilot(self, **_):
        self.calls.append("copilot")
        return None if self.fail or not self._copilot else {**self._copilot, "_meta": self._meta()}


@pytest.fixture()
def fake_ai(app):
    def install(**kwargs):
        ai = FakeAI(**kwargs)
        app.extensions["ai"] = ai
        return ai

    return install
