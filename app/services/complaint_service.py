"""Complaint lifecycle — the single place where ticket state changes.

Every mutation records a timeline entry and an audit log, notifies the right
people, and keeps SLA bookkeeping consistent:

* **pause** — entering ``Awaiting User`` stops the clock; leaving it extends
  the deadline by the time spent waiting.
* **resolve** — stamps ``resolved_at``; **reopen** restarts a fresh SLA.
* **merge** — closes a duplicate and points it at the surviving ticket.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from flask import current_app, url_for

from app.extensions import db
from app.models import (
    CLOSED_STATUSES,
    PAUSED_STATUSES,
    PRIORITIES,
    STATUSES,
    Complaint,
    ComplaintCategory,
    ComplaintResponse,
    ComplaintTimeline,
    Department,
    User,
)
from app.security.rbac import STAFF_ROLES
from app.services.notification_service import NotificationService
from app.services.security_service import audit
from app.utils.tickets import generate_ticket_id
from app.utils.time import utcnow

SLA_HOURS = {"Critical": 24, "High": 48, "Medium": 72, "Low": 120}
CATEGORY_DEPARTMENTS = {
    "ICT": "ICT Department", "Academic": "Academic Affairs", "Hostel": "Hostel Management",
    "Finance": "Finance/Bursary", "Security": "Security Unit", "Maintenance": "Maintenance Unit",
    "Administration": "Administration Office", "Health Services": "Health Services",
}


def department_for(category_name: str) -> str:
    """Name of the department that owns a category (single source of truth)."""
    return CATEGORY_DEPARTMENTS.get(category_name, "Administration Office")


class WorkflowError(ValueError):
    """A requested transition isn't allowed; the message is safe to show users."""


def _ticket_link(complaint: Complaint, *, staff: bool) -> str | None:
    try:
        return (url_for("admin.complaint_detail", complaint_id=complaint.id) if staff
                else url_for("user.track", ticket_id=complaint.ticket_id))
    except RuntimeError:
        return None


def _timeline(complaint: Complaint, actor_id: int | None, title: str, note: str = "", *, internal: bool = False) -> None:
    db.session.add(ComplaintTimeline(complaint_id=complaint.id, actor_id=actor_id, title=title[:160],
                                     note=(note or "")[:255], is_internal=internal))


class ComplaintService:
    # ── helpers ──────────────────────────────────────────────────────────
    @staticmethod
    def sla_due(priority: str, start=None):
        return (start or utcnow()) + timedelta(hours=SLA_HOURS.get(priority, 72))

    _sla_due = sla_due  # backwards compatibility

    @staticmethod
    def best_department(category_name: str) -> Department | None:
        return Department.query.filter_by(name=department_for(category_name)).first()

    _best_department = best_department

    @staticmethod
    def get_or_404(complaint_id: int) -> Complaint:
        return db.get_or_404(Complaint, complaint_id)

    # ── creation ─────────────────────────────────────────────────────────
    @staticmethod
    def create_complaint(user_id: int, title: str, description: str, category_id: int | None = None,
                         priority: str | None = None, attachment=None, analysis: dict[str, Any] | None = None,
                         location: str | None = None, occurred_on=None, channel: str = "web") -> Complaint:
        """Create a ticket. Attachment validation happens *before* commit (all-or-nothing)."""
        from app.chatbot.engine import classify_text
        from app.services.file_service import FileService

        analysis = analysis or classify_text(description)
        if category_id is None:
            category = ComplaintCategory.query.filter_by(name=analysis.get("category")).first()
            category = category or ComplaintCategory.query.order_by(ComplaintCategory.id).first()
            category_id = category.id
        category = db.session.get(ComplaintCategory, category_id)
        chosen_priority = priority if priority in PRIORITIES else analysis.get("priority", "Medium")
        dept = ComplaintService.best_department(category.name if category else analysis.get("category", ""))
        complaint = Complaint(
            ticket_id=generate_ticket_id(), user_id=user_id, category_id=category_id,
            department_id=dept.id if dept else None, title=title[:160], description=description,
            priority=chosen_priority, sentiment=analysis.get("sentiment", "Neutral"),
            department=dept.name if dept else analysis.get("category", "General"),
            location=(location or "").strip()[:160] or None, occurred_on=occurred_on,
            sla_due_at=ComplaintService.sla_due(chosen_priority),
        )
        db.session.add(complaint)
        db.session.flush()
        try:
            if attachment:
                FileService.store(complaint.id, user_id, attachment)
        except Exception:
            db.session.rollback()
            raise
        _timeline(complaint, user_id, "Complaint Submitted", "Ticket created successfully.")
        owner = db.session.get(User, user_id)
        NotificationService.notify(owner, "Complaint received", f"Ticket {complaint.ticket_id} has been created and routed to {complaint.department}.",
                                   link=_ticket_link(complaint, staff=False))
        for member in NotificationService.complaint_team(complaint):
            NotificationService.notify(member, "New complaint", f"{complaint.ticket_id} [{complaint.priority}]: {complaint.title}",
                                       link=_ticket_link(complaint, staff=True), email=member.role == "staff")
        audit(user_id, "COMPLAINT_CREATED", f"Created {complaint.ticket_id}")
        db.session.commit()
        from app.core import metrics

        metrics.TICKETS_CREATED.labels(metrics.safe_label(category.name if category else "unknown"), chosen_priority, channel).inc()
        return complaint

    # ── state machine ────────────────────────────────────────────────────
    @staticmethod
    def _apply_status(complaint: Complaint, status: str, actor_id: int | None) -> str:
        if status not in STATUSES:
            raise WorkflowError("Unknown status.")
        if complaint.merged_into_id and status not in CLOSED_STATUSES:
            raise WorkflowError("This ticket was merged into another ticket and can't be reopened.")
        old, now = complaint.status, utcnow()
        if status == old:
            return old
        if old in PAUSED_STATUSES and complaint.sla_paused_at and complaint.sla_due_at:
            complaint.sla_due_at += now - complaint.sla_paused_at   # resume: credit the waiting time
        complaint.sla_paused_at = now if status in PAUSED_STATUSES else None
        if status in CLOSED_STATUSES:
            complaint.resolved_at = complaint.resolved_at or now
        elif old in CLOSED_STATUSES:
            complaint.resolved_at = None
            complaint.reopened_count = (complaint.reopened_count or 0) + 1
            complaint.sla_due_at = ComplaintService.sla_due(complaint.priority, now)
            complaint.sla_breached_at = None
        complaint.status = status
        from app.core import metrics

        metrics.TICKET_TRANSITIONS.labels(status).inc()
        note = "SLA clock paused while we wait for your reply." if status in PAUSED_STATUSES else ""
        _timeline(complaint, actor_id, f"Status changed to {status}", note)
        return old

    @staticmethod
    def update(complaint_id: int, actor: User, *, status: str, message: str, department_id: int | None = None,
               assignee_id: int | None = None, category_id: int | None = None, internal: bool = False) -> Complaint:
        """Staff update: status, routing, assignment, reclassification and a reply / internal note."""
        complaint = ComplaintService.get_or_404(complaint_id)
        if category_id and category_id != complaint.category_id:
            ComplaintService.reclassify(complaint, category_id, actor, commit=False)
        if department_id and department_id != complaint.department_id:
            dept = db.session.get(Department, department_id)
            if dept:
                complaint.department_id, complaint.department = dept.id, dept.name
                _timeline(complaint, actor.id, "Assigned to Department", dept.name)
        if assignee_id is not None and assignee_id != (complaint.assignee_id or 0):
            ComplaintService.assign(complaint, assignee_id or None, actor, commit=False)
        old = complaint.status
        if not internal:
            ComplaintService._apply_status(complaint, status, actor.id)
        message = (message or "").strip()
        if message:
            db.session.add(ComplaintResponse(complaint_id=complaint.id, responder_id=actor.id, message=message, is_internal=internal))
            if internal:
                _timeline(complaint, actor.id, "Internal note added", message[:240], internal=True)
        if not internal:
            changed = old != complaint.status
            NotificationService.notify(
                complaint.user,
                "Complaint updated",
                f"{complaint.ticket_id} is now {complaint.status}." if changed else f"New reply on {complaint.ticket_id}.",
                link=_ticket_link(complaint, staff=False),
                email_body=(f"Your ticket {complaint.ticket_id} changed from {old} to {complaint.status}.\n\n{message}" if changed
                            else f"Support replied on {complaint.ticket_id}:\n\n{message}"),
            )
        audit(actor.id, "COMPLAINT_UPDATED", f"{complaint.ticket_id}: {old} -> {complaint.status}{' (internal note)' if internal else ''}")
        db.session.commit()
        return complaint

    @staticmethod
    def update_status(complaint_id: int, admin_id: int, status: str, message: str, department_id: int | None = None) -> Complaint:
        """Backwards-compatible wrapper used by older callers/tests."""
        actor = db.session.get(User, admin_id)
        return ComplaintService.update(complaint_id, actor, status=status, message=message, department_id=department_id)

    @staticmethod
    def assign(complaint: Complaint, assignee_id: int | None, actor: User, *, commit: bool = True) -> Complaint:
        assignee = db.session.get(User, assignee_id) if assignee_id else None
        if assignee is not None and (assignee.role not in STAFF_ROLES or not assignee.is_active):
            raise WorkflowError("Tickets can only be assigned to active staff members.")
        complaint.assignee_id = assignee.id if assignee else None
        _timeline(complaint, actor.id, "Assigned" if assignee else "Unassigned", assignee.full_name if assignee else "", internal=True)
        if assignee and assignee.id != actor.id:
            NotificationService.notify(assignee, "Ticket assigned to you", f"{complaint.ticket_id}: {complaint.title}",
                                       link=_ticket_link(complaint, staff=True))
        audit(actor.id, "COMPLAINT_ASSIGNED", f"{complaint.ticket_id} -> {assignee.email if assignee else 'nobody'}")
        if commit:
            db.session.commit()
        return complaint

    @staticmethod
    def reclassify(complaint: Complaint, category_id: int, actor: User, *, commit: bool = True) -> Complaint:
        """Correct the category (feeds the learning loop) and re-route to the owning department."""
        from app.services.learning_service import LearningService

        category = db.session.get(ComplaintCategory, category_id)
        if category is None:
            raise WorkflowError("Unknown category.")
        previous = complaint.category.name if complaint.category else None
        complaint.category_id = category.id
        dept = ComplaintService.best_department(category.name)
        if dept:
            complaint.department_id, complaint.department = dept.id, dept.name
        LearningService.record_correction(complaint, previous, category.name, actor.id)
        _timeline(complaint, actor.id, "Category corrected", f"{previous} → {category.name}", internal=True)
        audit(actor.id, "COMPLAINT_RECLASSIFIED", f"{complaint.ticket_id}: {previous} -> {category.name}")
        if commit:
            db.session.commit()
        return complaint

    # ── complainant actions ──────────────────────────────────────────────
    @staticmethod
    def add_user_reply(complaint_id: int, user_id: int, message: str, attachment=None) -> Complaint:
        from app.services.file_service import FileService

        complaint = ComplaintService.get_or_404(complaint_id)
        db.session.add(ComplaintResponse(complaint_id=complaint.id, responder_id=user_id, message=message))
        _timeline(complaint, user_id, "User Reply Added", message[:240])
        if complaint.status in PAUSED_STATUSES:
            ComplaintService._apply_status(complaint, "In Progress", user_id)  # the reply un-pauses the SLA
        if attachment:
            FileService.store(complaint.id, user_id, attachment)
        for member in NotificationService.complaint_team(complaint, include_admins=complaint.assignee_id is None):
            NotificationService.notify(member, "New reply from complainant", f"{complaint.ticket_id} has a new response.",
                                       link=_ticket_link(complaint, staff=True))
        db.session.commit()
        return complaint

    @staticmethod
    def rate(complaint: Complaint, user: User, rating: int, comment: str = "") -> Complaint:
        if complaint.user_id != user.id:
            raise WorkflowError("Only the complainant can rate this ticket.")
        if complaint.status not in CLOSED_STATUSES:
            raise WorkflowError("You can rate a ticket once it has been resolved.")
        if not 1 <= int(rating) <= 5:
            raise WorkflowError("Choose a rating between 1 and 5.")
        complaint.satisfaction_rating, complaint.rated_at = int(rating), utcnow()
        complaint.satisfaction_comment = (comment or "").strip()[:500] or None
        _timeline(complaint, user.id, "Feedback received", f"{rating}/5")
        audit(user.id, "COMPLAINT_RATED", f"{complaint.ticket_id}: {rating}/5")
        db.session.commit()
        return complaint

    @staticmethod
    def can_reopen(complaint: Complaint) -> bool:
        window = timedelta(days=current_app.config.get("REOPEN_WINDOW_DAYS", 14))
        return (complaint.status in CLOSED_STATUSES and not complaint.merged_into_id and complaint.resolved_at is not None
                and utcnow() - complaint.resolved_at <= window)

    @staticmethod
    def reopen(complaint: Complaint, user: User, reason: str) -> Complaint:
        if complaint.user_id != user.id:
            raise WorkflowError("Only the complainant can reopen this ticket.")
        if not ComplaintService.can_reopen(complaint):
            raise WorkflowError("This ticket can no longer be reopened. Please submit a new complaint.")
        reason = (reason or "").strip()
        if len(reason) < 5:
            raise WorkflowError("Please tell us briefly why the issue isn't resolved.")
        ComplaintService._apply_status(complaint, "Reopened", user.id)
        complaint.satisfaction_rating = complaint.rated_at = complaint.satisfaction_comment = None
        db.session.add(ComplaintResponse(complaint_id=complaint.id, responder_id=user.id, message=f"Reopened: {reason}"))
        NotificationService.notify_many(NotificationService.complaint_team(complaint), "Ticket reopened",
                                        f"{complaint.ticket_id} was reopened by the complainant.", link=_ticket_link(complaint, staff=True))
        audit(user.id, "COMPLAINT_REOPENED", complaint.ticket_id)
        db.session.commit()
        return complaint

    # ── staff power tools ────────────────────────────────────────────────
    @staticmethod
    def escalate(complaint: Complaint, actor_id: int, reason: str = "") -> tuple[str, str]:
        """Raise priority one level and alert the team. Returns ``(previous, new)`` priority."""
        previous = complaint.priority if complaint.priority in PRIORITIES else "Medium"
        complaint.priority = PRIORITIES[min(PRIORITIES.index(previous) + 1, len(PRIORITIES) - 1)]
        _timeline(complaint, actor_id, "Escalated by AI Assistant", f"{previous} → {complaint.priority}. {reason}"[:255])
        NotificationService.notify_many(NotificationService.complaint_team(complaint), "Escalation requested",
                                        f"{complaint.ticket_id} escalated to {complaint.priority} by the complainant.",
                                        link=_ticket_link(complaint, staff=True))
        NotificationService.notify(complaint.user, "Escalation sent", f"{complaint.ticket_id} was escalated to {complaint.priority}.",
                                   link=_ticket_link(complaint, staff=False), email=False)
        audit(actor_id, "COMPLAINT_ESCALATED", f"{complaint.ticket_id}: {previous} -> {complaint.priority}")
        db.session.commit()
        from app.core import metrics

        metrics.ESCALATIONS.inc()
        return previous, complaint.priority

    @staticmethod
    def merge(source: Complaint, target: Complaint, actor: User) -> Complaint:
        if source.id == target.id:
            raise WorkflowError("A ticket can't be merged into itself.")
        if target.merged_into_id:
            raise WorkflowError("The target ticket was itself merged; merge into the surviving ticket instead.")
        source.merged_into_id = target.id
        ComplaintService._apply_status(source, "Closed", actor.id)
        _timeline(source, actor.id, "Merged", f"Duplicate of {target.ticket_id}")
        _timeline(target, actor.id, "Duplicate merged", f"{source.ticket_id} merged into this ticket")
        db.session.add(ComplaintResponse(complaint_id=source.id, responder_id=actor.id,
                                         message=f"This ticket duplicates {target.ticket_id}; we'll continue the work there."))
        NotificationService.notify(source.user, "Tickets merged", f"{source.ticket_id} was merged into {target.ticket_id}.",
                                   link=_ticket_link(target, staff=False) if target.user_id == source.user_id else None)
        audit(actor.id, "COMPLAINT_MERGED", f"{source.ticket_id} -> {target.ticket_id}")
        db.session.commit()
        return target

    @staticmethod
    def bulk(query, ids: Iterable[int], actor: User, action: str, value: str | None) -> int:
        """Apply ``action`` to every ticket in ``ids`` that ``query`` (already permission-scoped) allows."""
        ids = [int(i) for i in ids if str(i).isdigit()][:200]
        if not ids:
            return 0
        complaints = query.filter(Complaint.id.in_(ids)).all()
        for complaint in complaints:
            if action == "status" and value in STATUSES:
                old = ComplaintService._apply_status(complaint, value, actor.id)
                if old != complaint.status:
                    NotificationService.notify(complaint.user, "Complaint updated", f"{complaint.ticket_id} is now {complaint.status}.",
                                               link=_ticket_link(complaint, staff=False))
            elif action == "assign_me":
                ComplaintService.assign(complaint, actor.id, actor, commit=False)
            elif action == "priority" and value in PRIORITIES:
                complaint.priority = value
                _timeline(complaint, actor.id, "Priority changed", value, internal=True)
            else:
                raise WorkflowError("Choose a valid bulk action.")
        audit(actor.id, "COMPLAINTS_BULK", f"{action}={value} on {len(complaints)} ticket(s)")
        db.session.commit()
        return len(complaints)
