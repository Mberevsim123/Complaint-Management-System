"""First-run seeding and safe upgrades of existing installations."""
from __future__ import annotations

import logging
import secrets
import string

from flask import current_app
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import ComplaintCategory, Department, KnowledgeBaseArticle, User
from app.services.settings_service import SettingsService

log = logging.getLogger(__name__)

DEFAULT_CATEGORIES = ["Academic", "Hostel", "ICT", "Finance", "Security", "Maintenance", "Administration", "Health Services"]
DEFAULT_DEPARTMENTS = ["ICT Department", "Academic Affairs", "Hostel Management", "Finance/Bursary", "Security Unit",
                       "Maintenance Unit", "Administration Office", "Health Services"]
DEFAULT_KB = [
    ("Portal login issue", "portal login password ict",
     "Try confirming your matric/email details, reset your password, then submit a complaint if the issue continues."),
    ("Payment receipt not reflecting", "payment receipt fee finance bursary",
     "Confirm your payment reference number and upload a receipt screenshot so Finance/Bursary can verify it faster."),
    ("Hostel facility issue", "hostel water room bed toilet",
     "Include hostel name, block, room number, and a photo if possible for quick assignment to Hostel Management."),
]
LEGACY_DEFAULT_PASSWORD = "Admin@123"  # noqa: S105 - published in old READMEs — must never remain usable


def _random_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        candidate = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.isdigit() for c in candidate) and any(c.isalpha() for c in candidate):
            return candidate


def _new_super_admin(email: str) -> dict:
    config = current_app.config
    generated = not config.get("ADMIN_PASSWORD")
    password = config.get("ADMIN_PASSWORD") or _random_password()
    admin = User(full_name=config.get("ADMIN_NAME") or "System Administrator", email=email,
                 role="super_admin", department="Administration", must_change_password=True)
    admin.set_password(password)
    db.session.add(admin)
    return {"email": email, "password": password if generated else None}


def _ensure_super_admin() -> dict | None:
    """Guarantee the configured super admin exists. Returns details to log *after* commit.

    * No admin at all → create one (``ADMIN_EMAIL`` or admin@example.com).
    * ``ADMIN_EMAIL`` explicitly configured but no account with that email → create it as super admin,
      even when other admins already exist. Existing accounts are never modified (no password resets).
    """
    import os

    config = current_app.config
    configured = (os.environ.get("ADMIN_EMAIL") or "").strip().lower()
    if configured and User.query.filter(db.func.lower(User.email) == configured).first() is None:
        return _new_super_admin(configured)
    if User.query.filter(User.role.in_(["admin", "super_admin"])).first() is None:
        return _new_super_admin((config.get("ADMIN_EMAIL") or "admin@example.com").lower())
    # Upgrade path: promote the earliest admin if no super admin exists yet.
    if User.query.filter_by(role="super_admin").first() is None:
        first = User.query.filter_by(role="admin").order_by(User.id).first()
        if first:
            first.role = "super_admin"
            log.info("bootstrap: promoted %s to super_admin", first.email)
    return None


def _secure_existing_accounts() -> None:
    for user in User.query.filter(db.or_(User.session_nonce.is_(None), User.session_nonce == "")).all():
        user.rotate_session()
    for admin in User.query.filter(User.role.in_(["admin", "super_admin"]), User.must_change_password.is_(False)).all():
        if admin.check_password(LEGACY_DEFAULT_PASSWORD):
            admin.must_change_password = True
            log.warning("bootstrap: %s still uses the published default password — a change is now required", admin.email)


BOOTSTRAP_LOCK_ID = 7_245_190_001  # arbitrary, app-wide PostgreSQL advisory lock id


def _seed_once() -> dict | None:
    from app.models import SystemSetting

    if db.engine.dialect.name == "postgresql":
        # Serialise concurrent boots (several gunicorn workers / replicas): the lock is held
        # until this transaction commits, so the second process sees the first one's rows.
        db.session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": BOOTSTRAP_LOCK_ID})
    for name in DEFAULT_CATEGORIES:
        if not ComplaintCategory.query.filter_by(name=name).first():
            db.session.add(ComplaintCategory(name=name, description=f"{name} related complaints", is_active=True))
    for name in DEFAULT_DEPARTMENTS:
        if not Department.query.filter_by(name=name).first():
            db.session.add(Department(name=name, description=f"Handles {name.lower()} related complaints", is_active=True))
    for title, keywords, solution in DEFAULT_KB:
        if not KnowledgeBaseArticle.query.filter_by(title=title).first():
            db.session.add(KnowledgeBaseArticle(title=title, keywords=keywords, solution=solution, is_active=True))
    for key, value in SettingsService.DEFAULTS.items():
        if not SystemSetting.query.filter_by(key=key).first():
            db.session.add(SystemSetting(key=key, value=value))
    db.session.flush()
    created = _ensure_super_admin()
    _secure_existing_accounts()
    db.session.commit()  # single transaction: all defaults or nothing
    return created


def seed_defaults(attempts: int = 3) -> None:
    """Idempotent, concurrency-safe first-run seeding. Never raises on a lost race."""
    for attempt in range(1, attempts + 1):
        try:
            created = _seed_once()
            break
        except IntegrityError:
            db.session.rollback()  # another process inserted the same defaults first — re-check
            if attempt == attempts:
                log.warning("bootstrap: defaults are being created by another process; skipping")
                return
    else:  # pragma: no cover
        return
    if created:
        if created["password"]:
            log.warning("bootstrap: ════ SUPER ADMIN CREATED ════ email=%s  one-time password=%s  "
                        "(sign in at /auth/admin/login; you must change it immediately)", created["email"], created["password"])
        else:
            log.warning("bootstrap: ════ SUPER ADMIN CREATED ════ email=%s using ADMIN_PASSWORD "
                        "(must be changed at first sign-in)", created["email"])
    if User.query.filter_by(role="super_admin", account_status="active").first() is None:
        log.error("bootstrap: no active super admin exists — run `flask --app wsgi create-admin --email you@example.com`")
