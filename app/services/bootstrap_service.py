"""First-run seeding and safe upgrades of existing installations."""
from __future__ import annotations

import logging
import secrets
import string

from flask import current_app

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


def _ensure_super_admin() -> None:
    config = current_app.config
    if User.query.filter(User.role.in_(["admin", "super_admin"])).first() is None:
        password = config.get("ADMIN_PASSWORD") or _random_password()
        admin = User(full_name=config.get("ADMIN_NAME") or "System Administrator", email=config.get("ADMIN_EMAIL", "admin@example.com").lower(),
                     role="super_admin", department="Administration", must_change_password=True)
        admin.set_password(password)
        db.session.add(admin)
        if not config.get("ADMIN_PASSWORD"):
            log.warning("bootstrap: created super admin %s with one-time password: %s  (change it at first sign-in)",
                        admin.email, password)
        return
    # Upgrade path: promote the earliest admin if no super admin exists yet.
    if User.query.filter_by(role="super_admin").first() is None:
        first = User.query.filter_by(role="admin").order_by(User.id).first()
        if first:
            first.role = "super_admin"
            log.info("bootstrap: promoted %s to super_admin", first.email)


def _secure_existing_accounts() -> None:
    for user in User.query.filter(db.or_(User.session_nonce.is_(None), User.session_nonce == "")).all():
        user.rotate_session()
    for admin in User.query.filter(User.role.in_(["admin", "super_admin"]), User.must_change_password.is_(False)).all():
        if admin.check_password(LEGACY_DEFAULT_PASSWORD):
            admin.must_change_password = True
            log.warning("bootstrap: %s still uses the published default password — a change is now required", admin.email)


def seed_defaults() -> None:
    for name in DEFAULT_CATEGORIES:
        if not ComplaintCategory.query.filter_by(name=name).first():
            db.session.add(ComplaintCategory(name=name, description=f"{name} related complaints", is_active=True))
    for name in DEFAULT_DEPARTMENTS:
        if not Department.query.filter_by(name=name).first():
            db.session.add(Department(name=name, description=f"Handles {name.lower()} related complaints", is_active=True))
    for title, keywords, solution in DEFAULT_KB:
        if not KnowledgeBaseArticle.query.filter_by(title=title).first():
            db.session.add(KnowledgeBaseArticle(title=title, keywords=keywords, solution=solution, is_active=True))
    db.session.flush()
    _ensure_super_admin()
    _secure_existing_accounts()
    db.session.commit()
    SettingsService.set_many({k: SettingsService.get(k, v) for k, v in SettingsService.DEFAULTS.items()})
