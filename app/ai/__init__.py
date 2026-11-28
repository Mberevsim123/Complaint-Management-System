"""Language intelligence (Groq / Gemini) with automatic fallback to the offline rules engine."""
from __future__ import annotations

from flask import current_app, has_app_context

from app.ai.service import AIService, build_ai

_DISABLED = AIService(None, enabled=False)


def init_ai(app) -> None:
    app.extensions["ai"] = build_ai(app.config)


def get_ai() -> AIService:
    """The app's AI service, or a disabled stub outside an app context."""
    if has_app_context():
        return current_app.extensions.get("ai", _DISABLED)
    return _DISABLED


__all__ = ["AIService", "get_ai", "init_ai"]
