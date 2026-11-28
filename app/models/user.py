from __future__ import annotations

from secrets import token_hex

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, login_manager
from app.security.rbac import ADMIN_ROLES, STAFF_ROLES, has_permission
from app.utils.time import utcnow


def _nonce() -> str:
    return token_hex(8)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(30), default="user", nullable=False, index=True)
    department = db.Column(db.String(80), default="General")          # complainant: faculty/department label
    phone = db.Column(db.String(32), nullable=True)
    identifier = db.Column(db.String(40), nullable=True)               # matric / staff / customer number
    email_notifications = db.Column(db.Boolean, default=True, nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True, index=True)
    account_status = db.Column(db.String(20), default="active", nullable=False, index=True)
    must_change_password = db.Column(db.Boolean, default=False, nullable=False)
    session_nonce = db.Column(db.String(32), default=_nonce)            # rotating it signs out every session
    last_login_at = db.Column(db.DateTime, nullable=True)
    suspended_at = db.Column(db.DateTime, nullable=True)
    deleted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    complaints = db.relationship("Complaint", back_populates="user", lazy="dynamic", foreign_keys="Complaint.user_id")
    staff_department = db.relationship("Department", foreign_keys=[department_id])

    # ── credentials & sessions ──
    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def rotate_session(self) -> None:
        """Invalidate every existing login session for this account."""
        self.session_nonce = _nonce()

    def get_id(self) -> str:  # Flask-Login: embeds the nonce so rotation logs out other devices
        if not self.session_nonce:
            self.session_nonce = _nonce()
        return f"{self.id}:{self.session_nonce}"

    # ── roles ──
    @property
    def is_admin(self) -> bool:
        return self.role in ADMIN_ROLES

    @property
    def is_super_admin(self) -> bool:
        return self.role == "super_admin"

    @property
    def is_staff_member(self) -> bool:
        """Anyone allowed into the staff/admin portal."""
        return self.role in STAFF_ROLES

    def can(self, permission: str) -> bool:
        return has_permission(self, permission)

    @property
    def role_label(self) -> str:
        return {"user": "Complainant", "staff": "Department Staff", "admin": "Admin", "super_admin": "Super Admin"}.get(self.role, self.role)

    # ── account state ──
    @property
    def is_active(self) -> bool:
        """Flask-Login hook: only active accounts can authenticate."""
        return self.account_status == "active"

    @property
    def is_suspended(self) -> bool:
        return self.account_status == "suspended"

    @property
    def is_deleted(self) -> bool:
        return self.account_status == "deleted"

    @property
    def can_receive_email(self) -> bool:
        return self.is_active and bool(self.email) and not self.email.endswith(".invalid")

    @property
    def initials(self) -> str:
        parts = [p for p in (self.full_name or "").split() if p]
        return ("".join(p[0] for p in parts[:2]) or "U").upper()

    @property
    def first_name(self) -> str:
        return (self.full_name or "there").split()[0]

    @property
    def profile_completion(self) -> int:
        """Percentage of optional profile fields filled in (drives the profile progress ring)."""
        fields = [self.full_name, self.email, self.phone, self.identifier,
                  self.department if self.department not in (None, "", "General") else None]
        return round(100 * sum(1 for f in fields if f) / len(fields))


@login_manager.user_loader
def load_user(session_id: str):
    raw_id, _, nonce = str(session_id).partition(":")
    if not raw_id.isdigit():
        return None
    user = db.session.get(User, int(raw_id))
    if user is None or not nonce or nonce != user.session_nonce:
        return None
    return user


class PasswordResetToken(db.Model):
    """One-time password reset token. ``token`` holds the SHA-256 digest, never the raw value."""

    __tablename__ = "password_reset_tokens"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    token = db.Column(db.String(128), unique=True, nullable=False, index=True)
    is_used = db.Column(db.Boolean, default=False, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    user = db.relationship("User")

    @property
    def is_expired(self) -> bool:
        return utcnow() > self.expires_at
