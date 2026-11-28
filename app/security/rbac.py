"""Role-based access control.

Roles form a strict hierarchy; each role inherits the permissions below it::

    user  <  staff  <  admin  <  super_admin

* **staff** — department agents: work tickets routed to *their* department.
* **admin** — operations: all tickets, users, catalog, reports.
* **super_admin** — governance: admin accounts, system settings, destructive data jobs.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Final

from flask import abort
from flask_login import current_user

ROLES: Final = ("user", "staff", "admin", "super_admin")
STAFF_ROLES: Final = frozenset({"staff", "admin", "super_admin"})
ADMIN_ROLES: Final = frozenset({"admin", "super_admin"})


class Perm:
    PORTAL = "portal.access"
    COMPLAINTS_DEPARTMENT = "complaints.department"   # see/work own department's tickets
    COMPLAINTS_ALL = "complaints.all"                 # see/work every ticket
    COMPLAINTS_RESPOND = "complaints.respond"
    COMPLAINTS_ASSIGN = "complaints.assign"
    COMPLAINTS_BULK = "complaints.bulk"
    COMPLAINTS_MERGE = "complaints.merge"
    COMPLAINTS_RECLASSIFY = "complaints.reclassify"
    USERS_MANAGE = "users.manage"
    STAFF_MANAGE = "staff.manage"                     # create/remove staff accounts
    ADMINS_MANAGE = "admins.manage"                   # create/remove admin & super admin accounts
    CATALOG_MANAGE = "catalog.manage"                 # categories, departments, knowledge base
    REPORTS_VIEW = "reports.view"
    EXPORTS_RUN = "exports.run"
    AUDIT_VIEW = "audit.view"
    SETTINGS_MANAGE = "settings.manage"
    DATA_PURGE = "data.purge"


_STAFF = frozenset({Perm.PORTAL, Perm.COMPLAINTS_DEPARTMENT, Perm.COMPLAINTS_RESPOND})
_ADMIN = _STAFF | {
    Perm.COMPLAINTS_ALL, Perm.COMPLAINTS_ASSIGN, Perm.COMPLAINTS_BULK, Perm.COMPLAINTS_MERGE,
    Perm.COMPLAINTS_RECLASSIFY, Perm.USERS_MANAGE, Perm.STAFF_MANAGE, Perm.CATALOG_MANAGE,
    Perm.REPORTS_VIEW, Perm.EXPORTS_RUN, Perm.AUDIT_VIEW,
}
_SUPER = _ADMIN | {Perm.ADMINS_MANAGE, Perm.SETTINGS_MANAGE, Perm.DATA_PURGE}

ROLE_PERMISSIONS: Final[dict[str, frozenset[str]]] = {
    "user": frozenset(), "staff": _STAFF, "admin": frozenset(_ADMIN), "super_admin": frozenset(_SUPER),
}


def has_permission(user, permission: str) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    return permission in ROLE_PERMISSIONS.get(getattr(user, "role", "user"), frozenset())


def permission_required(*permissions: str) -> Callable:
    """Decorator: the current user must hold **every** listed permission (403 otherwise)."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            if not all(has_permission(current_user, p) for p in permissions):
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


staff_required = permission_required(Perm.PORTAL)


def scope_complaints(query, user):
    """Restrict a Complaint query to what ``user`` may see."""
    from app.models import Complaint

    if has_permission(user, Perm.COMPLAINTS_ALL):
        return query
    if has_permission(user, Perm.COMPLAINTS_DEPARTMENT) and user.department_id:
        return query.filter(Complaint.department_id == user.department_id)
    return query.filter(Complaint.user_id == user.id)


def can_access_complaint(user, complaint) -> bool:
    if not getattr(user, "is_authenticated", False) or complaint is None:
        return False
    if complaint.user_id == user.id or has_permission(user, Perm.COMPLAINTS_ALL):
        return True
    return (has_permission(user, Perm.COMPLAINTS_DEPARTMENT)
            and user.department_id is not None and complaint.department_id == user.department_id)


def can_manage_account(actor, target) -> bool:
    """May ``actor`` create/modify/remove an account with ``target``'s role?"""
    role = getattr(target, "role", target)
    if role in ADMIN_ROLES:
        return has_permission(actor, Perm.ADMINS_MANAGE)
    if role == "staff":
        return has_permission(actor, Perm.STAFF_MANAGE)
    return has_permission(actor, Perm.USERS_MANAGE)


def assignable_roles(actor) -> list[tuple[str, str]]:
    roles = []
    if has_permission(actor, Perm.STAFF_MANAGE):
        roles.append(("staff", "Department Staff"))
    if has_permission(actor, Perm.ADMINS_MANAGE):
        roles += [("admin", "Admin"), ("super_admin", "Super Admin")]
    return roles
