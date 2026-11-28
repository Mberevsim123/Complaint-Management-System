"""In-app notifications + email, delivered **only after the transaction commits**.

Emails are queued on the SQLAlchemy session and flushed by an ``after_commit``
hook, so a rolled-back change can never send a misleading email.
"""
from __future__ import annotations

from collections.abc import Iterable

from flask import current_app, url_for
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.extensions import db

_QUEUE_KEY = "pending_mail"


def _absolute(link: str | None) -> str:
    if not link:
        return ""
    base = current_app.config.get("PUBLIC_BASE_URL")
    if base:
        return base + link
    try:
        return url_for("main.index", _external=True).rstrip("/") + link
    except RuntimeError:
        return link


@event.listens_for(Session, "after_commit")
def _flush_mail(session: Session) -> None:
    from app.services.mail_service import MailService

    queued = session.info.pop(_QUEUE_KEY, [])
    for to, subject, body in queued:
        MailService.send(to, subject, body)


@event.listens_for(Session, "after_rollback")
def _drop_mail(session: Session) -> None:
    session.info.pop(_QUEUE_KEY, None)


class NotificationService:
    @staticmethod
    def notify(user, title: str, message: str, *, link: str | None = None, email: bool = True,
               email_body: str | None = None) -> None:
        """Queue an in-app notification (and optionally an email) for one user."""
        from app.models import Notification

        if user is None or not user.is_active:
            return
        db.session.add(Notification(user_id=user.id, title=title[:160], message=message[:255], link=link))
        if email and user.can_receive_email and getattr(user, "email_notifications", True):
            body = email_body or message
            if link:
                body += f"\n\nOpen: {_absolute(link)}"
            db.session.info.setdefault(_QUEUE_KEY, []).append((user.email, title, f"Hello {user.full_name.split()[0]},\n\n{body}"))

    @staticmethod
    def notify_many(users: Iterable, title: str, message: str, **kwargs) -> None:
        seen: set[int] = set()
        for user in users:
            if user is not None and user.id not in seen:
                seen.add(user.id)
                NotificationService.notify(user, title, message, **kwargs)

    @staticmethod
    def complaint_team(complaint, *, include_admins: bool = True) -> list:
        """Everyone responsible for a ticket: assignee, department staff and (optionally) admins."""
        from app.models import User

        people = []
        if complaint.assignee is not None:
            people.append(complaint.assignee)
        if complaint.department_id:
            people += User.query.filter_by(role="staff", department_id=complaint.department_id, account_status="active").all()
        if include_admins:
            people += User.query.filter(User.role.in_(["admin", "super_admin"]), User.account_status == "active").all()
        return people
