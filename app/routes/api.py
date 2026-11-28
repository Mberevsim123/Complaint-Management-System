from __future__ import annotations

from flask import Blueprint, abort, current_app, jsonify, request, session
from flask_login import current_user, login_required

from app.agent import Stimulus, build_agent
from app.ai import get_ai
from app.extensions import db
from app.models import Complaint, Notification
from app.security.rbac import can_access_complaint, staff_required
from app.services.analytics_service import AnalyticsService
from app.services.copilot_service import CopilotService
from app.services.security_service import get_rate_limiter

api_bp = Blueprint("api", __name__)

AGENT_SESSION_KEY = "agent_memory"
MAX_MESSAGE_LENGTH = 2000
agent = build_agent()


def _stimulus(utterance: str = "") -> Stimulus:
    return Stimulus(user_id=current_user.id, full_name=current_user.full_name, utterance=utterance)


def _run_agent(cycle):
    """Run an agent cycle against session-backed working memory and persist it."""
    memory = dict(session.get(AGENT_SESSION_KEY, {}))
    response = cycle(memory)
    session[AGENT_SESSION_KEY] = memory  # reassign so Flask marks the session modified
    return jsonify(response.to_dict())


def _throttle(bucket: str, limit: int) -> None:
    if not get_rate_limiter().hit(f"{bucket}:{current_user.id}", limit):
        abort(429, description="You're sending messages very quickly — please wait a moment.")


# ── analytics (scoped to what the caller may see) ─────────────────────────────

@api_bp.route("/analytics/overview")
@staff_required
def analytics_overview():
    return jsonify(AnalyticsService.overview(current_user))


@api_bp.route("/analytics/categories")
@staff_required
def analytics_categories():
    return jsonify(AnalyticsService.category_distribution(current_user))


@api_bp.route("/analytics/status")
@staff_required
def analytics_status():
    return jsonify(AnalyticsService.status_distribution(current_user))


@api_bp.route("/analytics/trend")
@staff_required
def analytics_trend():
    return jsonify(AnalyticsService.monthly_trend(current_user))


# ── agent ─────────────────────────────────────────────────────────────────────

@api_bp.route("/chatbot", methods=["POST"])
@login_required
def chatbot():
    _throttle("chat", current_app.config.get("CHAT_MESSAGES_PER_MINUTE", 30))
    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message", ""))[:MAX_MESSAGE_LENGTH]
    return _run_agent(lambda memory: agent.step(_stimulus(message), memory))


@api_bp.route("/agent/briefing")
@login_required
def agent_briefing():
    return _run_agent(lambda memory: agent.briefing(_stimulus(), memory))


@api_bp.route("/agent/reset", methods=["POST"])
@login_required
def agent_reset():
    session.pop(AGENT_SESSION_KEY, None)
    session.pop("chat_memory", None)  # legacy v1 key
    return jsonify({"ok": True})


@api_bp.route("/agent/status")
@login_required
def agent_status():
    ai = get_ai()
    return jsonify({"ai_enabled": ai.enabled, "ai_available": ai.available,
                    "providers": [p["name"] for p in ai.status()]})


# ── staff copilot ─────────────────────────────────────────────────────────────

@api_bp.route("/copilot/complaints/<int:complaint_id>", methods=["POST"])
@staff_required
def copilot(complaint_id: int):
    _throttle("copilot", 12)
    complaint = db.get_or_404(Complaint, complaint_id)
    if not can_access_complaint(current_user, complaint):
        abort(404)
    return jsonify(CopilotService.assist(complaint))


@api_bp.route("/triage", methods=["POST"])
@login_required
def triage():
    """Instant, rules-based triage for the complaint form (no AI cost per keystroke)."""
    from app.agent.sensors import extract_entities
    from app.chatbot.engine import classify_text
    from app.models import ComplaintCategory, KnowledgeBaseArticle
    from app.services.complaint_service import SLA_HOURS, department_for

    _throttle("triage", 60)
    payload = request.get_json(silent=True) or {}
    text = f"{payload.get('title', '')}. {payload.get('description', '')}".strip(" .")[:3000]
    if len(text.split()) < 4:
        return jsonify({"ready": False})
    result = classify_text(text)
    category = ComplaintCategory.query.filter_by(name=result["category"], is_active=True).first()
    words = set(text.lower().split())
    tips = []
    for article in KnowledgeBaseArticle.query.filter_by(is_active=True).all():
        vocab = {w for w in f"{article.title} {article.keywords}".lower().split() if len(w) > 3}
        if vocab & words:
            tips.append({"title": article.title, "body": article.solution})
    entities = extract_entities(text)
    location = next(iter(entities.get("hostels") or entities.get("places") or []), None)
    return jsonify({
        "ready": True, "category": result["category"], "category_id": category.id if category else None,
        "department": department_for(result["category"]), "priority": result["priority"], "sentiment": result["sentiment"],
        "confidence": result["confidence"], "signals": result["matched_terms"][:5], "sla_hours": SLA_HOURS,
        "tips": tips[:2], "location_hint": location,
    })


@api_bp.route("/notifications/count")
@login_required
def notification_count():
    return jsonify({"unread": Notification.query.filter_by(user_id=current_user.id, is_read=False).count()})
