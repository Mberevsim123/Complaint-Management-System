"""SLA monitoring: flags tickets that pass their response deadline and alerts the team once."""
from __future__ import annotations

import logging

from sqlalchemy import update

from app.extensions import db
from app.utils.time import utcnow

log = logging.getLogger(__name__)


class SlaService:
    @staticmethod
    def scan(now=None, batch: int = 500) -> int:
        """Idempotent: each ticket is flagged exactly once, even with concurrent scanners."""
        from app.models import OPEN_STATUSES, Complaint, ComplaintTimeline
        from app.services.complaint_service import _ticket_link
        from app.services.notification_service import NotificationService
        from app.services.security_service import audit

        now = now or utcnow()
        candidates = (Complaint.query
                      .filter(Complaint.status.in_(OPEN_STATUSES), Complaint.sla_paused_at.is_(None),
                              Complaint.sla_due_at.isnot(None), Complaint.sla_due_at < now,
                              Complaint.sla_breached_at.is_(None))
                      .order_by(Complaint.sla_due_at.asc()).limit(batch).all())
        flagged = 0
        for complaint in candidates:
            claimed = db.session.execute(
                update(Complaint).where(Complaint.id == complaint.id, Complaint.sla_breached_at.is_(None))
                .values(sla_breached_at=now).execution_options(synchronize_session=False)
            ).rowcount
            if not claimed:
                continue  # another worker got it first
            flagged += 1
            from app.core import metrics

            metrics.SLA_BREACHES.inc()
            db.session.add(ComplaintTimeline(complaint_id=complaint.id, actor_id=None, title="SLA deadline passed",
                                             note="Supervisors have been alerted automatically."))
            NotificationService.notify_many(
                NotificationService.complaint_team(complaint), "SLA breached",
                f"{complaint.ticket_id} [{complaint.priority}] passed its response deadline.",
                link=_ticket_link(complaint, staff=True))
            audit(None, "SLA_BREACHED", complaint.ticket_id)
        db.session.commit()
        return flagged
