"""Actuators — the only way the agent changes the world.

Every side effect (creating a ticket, escalating, writing a log) is an
actuator registered with :func:`actuator`. Cognition decides *what* to do;
actuators know *how*. Each returns a plain ``dict`` result so the outcome can be
reported back to the user and recorded in the agent trace.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any, Final

from app.agent.percepts import Stimulus
from app.agent.sensors import ticket_snapshot
from app.utils.time import utcnow

ActuatorFn = Callable[[Stimulus, dict[str, Any]], dict[str, Any]]
_ACTUATORS: dict[str, ActuatorFn] = {}

PRIORITY_LADDER: Final = ("Low", "Medium", "High", "Critical")
ESCALATION_MARK: Final = "Escalated by AI Assistant"
ESCALATION_COOLDOWN: Final = timedelta(hours=24)


def actuator(name: str) -> Callable[[ActuatorFn], ActuatorFn]:
    """Decorator: register a function as a named actuator."""

    def register(fn: ActuatorFn) -> ActuatorFn:
        _ACTUATORS[name] = fn
        return fn

    return register


def actuate(name: str, stimulus: Stimulus, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch to an actuator by name. Unknown names fail loudly in development."""
    return _ACTUATORS[name](stimulus, payload or {})


def available() -> list[str]:
    return sorted(_ACTUATORS)


def _own_ticket(stimulus: Stimulus, ticket_id: str):
    from app.models import Complaint

    return Complaint.query.filter_by(ticket_id=ticket_id.upper(), user_id=stimulus.user_id).first()


# ── Ticket actuators ──────────────────────────────────────────────────────────

@actuator("ticket.create")
def create_ticket(stimulus: Stimulus, draft: dict[str, Any]) -> dict[str, Any]:
    from app.models import ComplaintCategory
    from app.services.complaint_service import ComplaintService

    category = ComplaintCategory.query.filter_by(name=draft.get("category"), is_active=True).first()
    summary = draft.get("summary") or draft.get("description", "")[:100]
    title = draft.get("title") or f"{draft.get('category', 'General')}: {summary}"
    if len(title) > 150:
        title = title[:147].rsplit(" ", 1)[0] + "…"
    complaint = ComplaintService.create_complaint(
        stimulus.user_id,
        title=title,
        description=draft.get("description", ""),
        category_id=category.id if category else None,
        priority=draft.get("priority", "Medium"),
        analysis={k: draft[k] for k in ("category", "priority", "sentiment") if k in draft},
        channel="assistant",
    )
    return {"ok": True, "ticket": ticket_snapshot(complaint)}


@actuator("ticket.lookup")
def lookup_tickets(stimulus: Stimulus, payload: dict[str, Any]) -> dict[str, Any]:
    found, missing = [], []
    for ticket_id in payload.get("ticket_ids", []):
        complaint = _own_ticket(stimulus, ticket_id)
        if complaint:
            card = ticket_snapshot(complaint)
            latest = complaint.timeline[-1] if complaint.timeline else None
            card["last_event"] = f"{latest.title} · {latest.note}".strip(" ·") if latest else ""
            found.append(card)
        else:
            missing.append(ticket_id)
    return {"ok": bool(found), "tickets": found, "missing": missing}


@actuator("ticket.list")
def list_tickets(stimulus: Stimulus, payload: dict[str, Any]) -> dict[str, Any]:
    from app.models import Complaint

    rows = (Complaint.query.filter_by(user_id=stimulus.user_id)
            .order_by(Complaint.updated_at.desc()).limit(payload.get("limit", 5)).all())
    return {"ok": bool(rows), "tickets": [ticket_snapshot(c) for c in rows]}


@actuator("ticket.escalate")
def escalate_ticket(stimulus: Stimulus, payload: dict[str, Any]) -> dict[str, Any]:
    """Raise priority one level, alert the responsible team, and leave an audit trail."""
    from app.services.complaint_service import ComplaintService

    complaint = _own_ticket(stimulus, payload.get("ticket_id", ""))
    if not complaint:
        return {"ok": False, "reason": "not_found"}
    if not complaint.is_open:
        return {"ok": False, "reason": "closed", "ticket": ticket_snapshot(complaint)}
    cutoff = utcnow() - ESCALATION_COOLDOWN
    if any(e.title == ESCALATION_MARK and e.created_at >= cutoff for e in complaint.timeline):
        return {"ok": False, "reason": "cooldown", "ticket": ticket_snapshot(complaint)}
    previous, _ = ComplaintService.escalate(complaint, stimulus.user_id,
                                            (payload.get("reason") or "User requested escalation via assistant")[:200])
    return {"ok": True, "previous": previous, "ticket": ticket_snapshot(complaint)}


# ── Memory actuator ───────────────────────────────────────────────────────────

@actuator("memory.log")
def log_turn(stimulus: Stimulus, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist the exchange for admin analytics and auditing."""
    from app.extensions import db
    from app.models import ChatbotLog

    db.session.add(ChatbotLog(user_id=stimulus.user_id,
                              message=(stimulus.utterance or "[briefing]")[:4000],
                              response=payload.get("reply", "")[:4000],
                              intent=payload.get("intent", "unknown")[:80],
                              provider=(payload.get("provider") or "rules")[:60],
                              latency_ms=payload.get("latency_ms")))
    db.session.commit()
    return {"ok": True}
