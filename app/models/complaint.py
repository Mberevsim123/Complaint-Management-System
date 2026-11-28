from __future__ import annotations

from typing import Final

from app.extensions import db
from app.utils.time import utcnow

STATUSES: Final = ("Pending", "Under Review", "In Progress", "Awaiting User", "Reopened", "Resolved", "Closed")
CLOSED_STATUSES: Final = frozenset({"Resolved", "Closed"})
OPEN_STATUSES: Final = tuple(s for s in STATUSES if s not in CLOSED_STATUSES)
PAUSED_STATUSES: Final = frozenset({"Awaiting User"})   # SLA clock stops while waiting on the complainant
PRIORITIES: Final = ("Low", "Medium", "High", "Critical")


class ComplaintCategory(db.Model):
    __tablename__ = "complaint_categories"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    description = db.Column(db.String(255))
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class Department(db.Model):
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.String(255))
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class KnowledgeBaseArticle(db.Model):
    __tablename__ = "knowledge_base_articles"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(160), nullable=False)
    keywords = db.Column(db.String(255), default="")
    solution = db.Column(db.Text, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class Complaint(db.Model):
    __tablename__ = "complaints"
    __table_args__ = (db.Index("ix_complaints_status_sla", "status", "sla_due_at"),)

    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.String(40), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("complaint_categories.id"), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True, index=True)
    assignee_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    merged_into_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    priority = db.Column(db.String(20), default="Medium", index=True)
    status = db.Column(db.String(30), default="Pending", index=True)
    sentiment = db.Column(db.String(30), default="Neutral")
    department = db.Column(db.String(80), default="General", index=True)
    location = db.Column(db.String(160), nullable=True)        # where it happened (building / room / area)
    occurred_on = db.Column(db.Date, nullable=True)            # when it happened (complainant-reported)
    sla_due_at = db.Column(db.DateTime, index=True)
    sla_paused_at = db.Column(db.DateTime, nullable=True)
    sla_breached_at = db.Column(db.DateTime, nullable=True, index=True)
    satisfaction_rating = db.Column(db.Integer, nullable=True)
    satisfaction_comment = db.Column(db.String(500), nullable=True)
    rated_at = db.Column(db.DateTime, nullable=True)
    reopened_count = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    resolved_at = db.Column(db.DateTime)

    user = db.relationship("User", back_populates="complaints", foreign_keys=[user_id])
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    category = db.relationship("ComplaintCategory")
    assigned_department = db.relationship("Department")
    merged_into = db.relationship("Complaint", remote_side=[id])
    responses = db.relationship("ComplaintResponse", back_populates="complaint", cascade="all, delete-orphan",
                                order_by="ComplaintResponse.created_at.asc()")
    timeline = db.relationship("ComplaintTimeline", back_populates="complaint", cascade="all, delete-orphan",
                               order_by="ComplaintTimeline.created_at.asc()")
    attachments = db.relationship("ComplaintAttachment", back_populates="complaint", cascade="all, delete-orphan")

    @property
    def is_open(self) -> bool:
        return self.status not in CLOSED_STATUSES

    @property
    def is_paused(self) -> bool:
        return self.sla_paused_at is not None

    @property
    def is_overdue(self) -> bool:
        return bool(self.sla_due_at and self.is_open and not self.is_paused and utcnow() > self.sla_due_at)

    @property
    def public_responses(self) -> list[ComplaintResponse]:
        return [r for r in self.responses if not r.is_internal]

    @property
    def resolution_hours(self) -> float | None:
        if not self.resolved_at or not self.created_at:
            return None
        return round(max(0.0, (self.resolved_at - self.created_at).total_seconds() / 3600), 1)


class ComplaintResponse(db.Model):
    __tablename__ = "complaint_responses"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    responder_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    message = db.Column(db.Text, nullable=False)
    is_internal = db.Column(db.Boolean, default=False, nullable=False)   # staff-only note
    created_at = db.Column(db.DateTime, default=utcnow)

    complaint = db.relationship("Complaint", back_populates="responses")
    responder = db.relationship("User")


class ComplaintTimeline(db.Model):
    __tablename__ = "complaint_timeline"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    title = db.Column(db.String(160), nullable=False)
    note = db.Column(db.String(255), default="")
    is_internal = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    complaint = db.relationship("Complaint", back_populates="timeline")
    actor = db.relationship("User")


class ComplaintAttachment(db.Model):
    __tablename__ = "complaint_attachments"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=False, index=True)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(255), nullable=False)        # relative to the private upload root
    content_type = db.Column(db.String(120), nullable=True)
    size_bytes = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    complaint = db.relationship("Complaint", back_populates="attachments")
    uploaded_by = db.relationship("User")


class ClassificationFeedback(db.Model):
    """A staff correction of the AI's category — the training signal for the learning loop."""

    __tablename__ = "classification_feedback"
    id = db.Column(db.Integer, primary_key=True)
    complaint_id = db.Column(db.Integer, db.ForeignKey("complaints.id"), nullable=True, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    text = db.Column(db.Text, nullable=False)
    predicted_category = db.Column(db.String(80))
    corrected_category = db.Column(db.String(80), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)


class LearnedTerm(db.Model):
    """Keyword → category evidence accumulated from staff corrections."""

    __tablename__ = "learned_terms"
    __table_args__ = (db.UniqueConstraint("category_name", "term", name="uq_learned_term"),)
    id = db.Column(db.Integer, primary_key=True)
    category_name = db.Column(db.String(80), nullable=False, index=True)
    term = db.Column(db.String(60), nullable=False)
    hits = db.Column(db.Integer, default=1, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
