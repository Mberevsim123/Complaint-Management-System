"""Backwards-compatible decorator names. Prefer ``app.security.rbac``."""
from app.security.rbac import permission_required, staff_required

admin_required = staff_required

__all__ = ["admin_required", "permission_required", "staff_required"]
