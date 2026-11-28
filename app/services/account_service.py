"""Self-service account operations shared by the profile page and auth routes."""
from __future__ import annotations

from flask_login import login_user

from app.extensions import db
from app.models import User
from app.services.security_service import audit


class AccountError(ValueError):
    """User-safe validation failure."""


def _real(user) -> User:
    """Unwrap Flask-Login's ``current_user`` proxy: passing the proxy to ``login_user`` recurses forever."""
    return user._get_current_object() if hasattr(user, "_get_current_object") else user


class AccountService:
    @staticmethod
    def change_password(user: User, current: str, new: str) -> None:
        """Verify, update, sign out *other* devices and keep this session alive."""
        user = _real(user)
        if not user.check_password(current):
            raise AccountError("Current password is incorrect.")
        if current == new:
            raise AccountError("Choose a password different from your current one.")
        user.set_password(new)
        user.must_change_password = False
        user.rotate_session()
        login_user(user)
        audit(user.id, "PASSWORD_CHANGED")
        db.session.commit()

    @staticmethod
    def update_profile(user: User, *, full_name: str, phone: str | None, identifier: str | None,
                       department: str | None, email_notifications: bool) -> None:
        user.full_name = full_name.strip()
        user.phone = (phone or "").strip() or None
        user.identifier = (identifier or "").strip() or None
        user.department = (department or "").strip() or "General"
        user.email_notifications = bool(email_notifications)
        audit(user.id, "PROFILE_UPDATED")
        db.session.commit()

    @staticmethod
    def change_email(user: User, new_email: str, password: str) -> None:
        user = _real(user)
        new_email = new_email.strip().lower()
        if not user.check_password(password):
            raise AccountError("Password is incorrect.")
        if new_email == user.email:
            raise AccountError("That's already your email address.")
        if User.query.filter_by(email=new_email).first():
            raise AccountError("That email is already used by another account.")
        old = user.email
        user.email = new_email
        user.rotate_session()
        login_user(user)
        audit(user.id, "EMAIL_CHANGED", f"{old} -> {new_email}")
        db.session.commit()

    @staticmethod
    def sign_out_everywhere(user: User) -> None:
        user = _real(user)
        user.rotate_session()
        login_user(user)
        audit(user.id, "SESSIONS_REVOKED")
        db.session.commit()
