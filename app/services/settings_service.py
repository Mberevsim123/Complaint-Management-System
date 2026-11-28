"""System settings, catalog management and account administration."""
from __future__ import annotations

from datetime import timedelta

from app.extensions import db
from app.models import (
    ChatbotLog,
    Complaint,
    ComplaintCategory,
    Department,
    KnowledgeBaseArticle,
    Notification,
    SystemSetting,
    User,
)
from app.security.rbac import ADMIN_ROLES, STAFF_ROLES
from app.services.security_service import audit as _audit
from app.utils.time import utcnow


class SettingsService:
    DEFAULTS = {
        "system_name": "Smart Complaint",
        "institution_name": "Complaint Management System",
        "support_email": "support@example.com",
        "support_phone": "+234 000 000 0000",
    }

    audit = staticmethod(_audit)

    # ── key/value settings ──
    @staticmethod
    def get(key: str, default: str = "") -> str:
        setting = SystemSetting.query.filter_by(key=key).first()
        if setting and setting.value is not None:
            return setting.value
        return SettingsService.DEFAULTS.get(key, default)

    @staticmethod
    def set_many(values: dict[str, str], actor_id=None) -> None:
        for key, value in values.items():
            setting = SystemSetting.query.filter_by(key=key).first()
            if not setting:
                setting = SystemSetting(key=key)
                db.session.add(setting)
            setting.value = value
        if actor_id:
            _audit(actor_id, "SYSTEM_SETTINGS_UPDATED", "Updated system information")
        db.session.commit()

    # ── staff & admin accounts ──
    @staticmethod
    def create_staff_account(full_name: str, email: str, password: str, role: str, department_id: int | None,
                             actor_id=None) -> User:
        if role not in STAFF_ROLES:
            raise ValueError("Unknown role.")
        department = db.session.get(Department, department_id) if department_id else None
        if role == "staff" and department is None:
            raise ValueError("Department staff must belong to a department.")
        account = User(full_name=full_name.strip(), email=email.lower().strip(), role=role,
                       department_id=department.id if department else None,
                       department=department.name if department else "Administration", must_change_password=True)
        account.set_password(password)
        db.session.add(account)
        if actor_id:
            _audit(actor_id, "STAFF_ACCOUNT_CREATED", f"{account.email} ({role})")
        db.session.commit()
        return account

    @staticmethod
    def create_admin(full_name: str, email: str, password: str, role: str = "admin", actor_id=None) -> User:
        return SettingsService.create_staff_account(full_name, email, password, role, None, actor_id)

    @staticmethod
    def remove_staff_account(account_id: int, actor_id: int) -> bool:
        """Deactivate (never hard-delete) a staff account so audit history stays intact."""
        account = db.get_or_404(User, account_id)
        if account.id == actor_id or account.role not in STAFF_ROLES or account.is_deleted:
            return False
        if account.role == "super_admin" and User.query.filter_by(role="super_admin", account_status="active").count() <= 1:
            return False  # never remove the last super admin
        original = account.email
        account.account_status, account.deleted_at = "deleted", utcnow()
        account.email = f"deleted-staff-{account.id}-{int(utcnow().timestamp())}@local.invalid"
        account.full_name = f"Former staff #{account.id}"
        account.rotate_session()
        Complaint.query.filter_by(assignee_id=account.id).update({"assignee_id": None}, synchronize_session=False)
        _audit(actor_id, "STAFF_ACCOUNT_REMOVED", original)
        db.session.commit()
        return True

    delete_admin = remove_staff_account

    # ── catalog ──
    @staticmethod
    def create_category(name: str, description: str = "", actor_id=None) -> ComplaintCategory:
        category = ComplaintCategory(name=name.strip(), description=description.strip(), is_active=True)
        db.session.add(category)
        if actor_id:
            _audit(actor_id, "CATEGORY_CREATED", name)
        db.session.commit()
        return category

    @staticmethod
    def toggle_category(category_id: int, actor_id=None) -> ComplaintCategory:
        category = db.get_or_404(ComplaintCategory, category_id)
        category.is_active = not category.is_active
        if actor_id:
            _audit(actor_id, "CATEGORY_TOGGLED", f"{category.name}: {category.is_active}")
        db.session.commit()
        return category

    @staticmethod
    def delete_category(category_id: int, actor_id=None) -> bool:
        category = db.get_or_404(ComplaintCategory, category_id)
        if Complaint.query.filter_by(category_id=category.id).first():
            category.is_active = False
            db.session.commit()
            return False
        if actor_id:
            _audit(actor_id, "CATEGORY_DELETED", category.name)
        db.session.delete(category)
        db.session.commit()
        return True

    @staticmethod
    def create_department(name: str, description: str = "", actor_id=None) -> Department:
        department = Department(name=name.strip(), description=description.strip(), is_active=True)
        db.session.add(department)
        if actor_id:
            _audit(actor_id, "DEPARTMENT_CREATED", name)
        db.session.commit()
        return department

    @staticmethod
    def toggle_department(department_id: int, actor_id=None) -> Department:
        department = db.get_or_404(Department, department_id)
        department.is_active = not department.is_active
        if actor_id:
            _audit(actor_id, "DEPARTMENT_TOGGLED", f"{department.name}: {department.is_active}")
        db.session.commit()
        return department

    @staticmethod
    def create_kb(title: str, keywords: str, solution: str, actor_id=None) -> KnowledgeBaseArticle:
        article = KnowledgeBaseArticle(title=title.strip(), keywords=keywords.strip(), solution=solution.strip(), is_active=True)
        db.session.add(article)
        if actor_id:
            _audit(actor_id, "KNOWLEDGE_BASE_CREATED", title)
        db.session.commit()
        return article

    @staticmethod
    def toggle_kb(article_id: int, actor_id=None) -> KnowledgeBaseArticle:
        article = db.get_or_404(KnowledgeBaseArticle, article_id)
        article.is_active = not article.is_active
        if actor_id:
            _audit(actor_id, "KNOWLEDGE_BASE_TOGGLED", article.title)
        db.session.commit()
        return article

    # ── data jobs ──
    @staticmethod
    def delete_old_complaints(older_than_days: int, status_filter: str, actor_id=None) -> int:
        cutoff = utcnow() - timedelta(days=older_than_days)
        query = Complaint.query.filter(Complaint.created_at < cutoff)
        if status_filter == "resolved_closed":
            query = query.filter(Complaint.status.in_(["Resolved", "Closed"]))
        count = 0
        for complaint in query.yield_per(200):
            db.session.delete(complaint)
            count += 1
        if actor_id:
            _audit(actor_id, "OLD_COMPLAINTS_DELETED", f"{count} records older than {older_than_days}d ({status_filter})")
        db.session.commit()
        return count

    @staticmethod
    def clear_chatbot_logs(actor_id=None) -> int:
        count = ChatbotLog.query.delete(synchronize_session=False)
        if actor_id:
            _audit(actor_id, "CHATBOT_LOGS_CLEARED", f"{count} logs")
        db.session.commit()
        return count

    @staticmethod
    def mark_notifications_read(user_id: int) -> int:
        count = Notification.query.filter_by(user_id=user_id, is_read=False).update({"is_read": True})
        db.session.commit()
        return count

    # ── complainant accounts ──
    @staticmethod
    def _managed(user_id: int, actor_id: int) -> User:
        user = db.get_or_404(User, user_id)
        if user.role in STAFF_ROLES or user.id == actor_id or user.account_status == "deleted":
            raise ValueError("This account can't be changed from User Management.")
        return user

    @staticmethod
    def suspend_user(user_id: int, actor_id: int) -> User:
        user = SettingsService._managed(user_id, actor_id)
        user.account_status, user.suspended_at = "suspended", utcnow()
        user.rotate_session()  # sign the user out everywhere
        _audit(actor_id, "USER_SUSPENDED", user.email)
        db.session.commit()
        return user

    @staticmethod
    def activate_user(user_id: int, actor_id: int) -> User:
        user = db.get_or_404(User, user_id)
        if user.role in ADMIN_ROLES or user.account_status == "deleted":
            raise ValueError("This account can't be activated from User Management.")
        user.account_status, user.suspended_at = "active", None
        _audit(actor_id, "USER_ACTIVATED", user.email)
        db.session.commit()
        return user

    @staticmethod
    def soft_delete_user(user_id: int, actor_id: int) -> User:
        user = SettingsService._managed(user_id, actor_id)
        original = user.email
        user.account_status, user.deleted_at, user.suspended_at = "deleted", utcnow(), None
        user.email = f"deleted-user-{user.id}-{int(utcnow().timestamp())}@local.invalid"
        user.full_name = f"Deleted User #{user.id}"
        user.rotate_session()
        _audit(actor_id, "USER_DELETED", original)
        db.session.commit()
        return user

    @staticmethod
    def reset_user_password(user_id: int, actor_id: int, temporary_password: str) -> User:
        user = SettingsService._managed(user_id, actor_id)
        user.set_password(temporary_password)
        user.must_change_password = True
        user.rotate_session()
        _audit(actor_id, "USER_PASSWORD_RESET", user.email)
        db.session.commit()
        return user
