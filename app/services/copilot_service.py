"""Staff copilot: case summary + next step + drafted reply (AI with a rules fallback)."""
from __future__ import annotations

from typing import Any

from app.ai import get_ai
from app.models import CLOSED_STATUSES, Complaint
from app.services.complaint_service import SLA_HOURS

_NEXT_STEPS = {
    "Pending": "Acknowledge the complainant and confirm the details needed to start work.",
    "Under Review": "Confirm ownership in the department and set an expected fix time.",
    "In Progress": "Share a concrete progress update and the next milestone.",
    "Awaiting User": "Follow up for the missing information; the SLA clock is paused.",
    "Reopened": "Acknowledge the reopen, review what failed and agree a new fix.",
}


def _fallback(complaint: Complaint) -> dict[str, Any]:
    name = complaint.user.full_name.split()[0] if complaint.user else "there"
    status = complaint.status
    if status in CLOSED_STATUSES:
        reply = (f"Hello {name},\n\nYour complaint {complaint.ticket_id} has been marked {status.lower()}. If anything "
                 "is still not right, you can reopen the ticket from your dashboard and we'll pick it up again.\n\nSupport Team")
    else:
        reply = (f"Hello {name},\n\nThank you for reporting \"{complaint.title}\". The {complaint.department} team is "
                 f"handling ticket {complaint.ticket_id} (priority: {complaint.priority}). We aim to respond within "
                 f"{SLA_HOURS.get(complaint.priority, 72)} hours and will update you here as soon as there's progress.\n\nSupport Team")
    overdue = " It is past its SLA deadline." if complaint.is_overdue else ""
    return {
        "summary": f"{complaint.category.name if complaint.category else 'General'} issue reported by {name}: "
                   f"{complaint.title}. Status {status}, priority {complaint.priority}.{overdue}",
        "next_step": _NEXT_STEPS.get(status, "Confirm the outcome with the complainant and invite feedback."),
        "reply": reply,
        "risk": "high" if complaint.is_overdue or complaint.priority == "Critical" else "medium" if complaint.priority == "High" else "low",
        "source": "rules",
    }


class CopilotService:
    @staticmethod
    def assist(complaint: Complaint) -> dict[str, Any]:
        ticket = {
            "ticket_id": complaint.ticket_id, "title": complaint.title, "description": complaint.description[:1800],
            "category": complaint.category.name if complaint.category else "", "department": complaint.department,
            "priority": complaint.priority, "status": complaint.status, "overdue": complaint.is_overdue,
            "sla_hours": SLA_HOURS.get(complaint.priority, 72), "complainant_first_name": complaint.user.full_name.split()[0],
        }
        thread = [{"who": "staff-internal" if r.is_internal else ("complainant" if r.responder_id == complaint.user_id else "staff"),
                   "text": r.message} for r in complaint.responses]
        result = get_ai().copilot(ticket=ticket, thread=thread)
        if not result:
            return _fallback(complaint)
        meta = result.pop("_meta", {})
        return {**result, "source": meta.get("provider", "ai"), "model": meta.get("model")}
