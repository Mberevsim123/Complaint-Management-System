"""Global staff search across tickets and accounts (permission-scoped)."""
from __future__ import annotations

from app.extensions import db
from app.models import Complaint, User
from app.security.rbac import Perm, has_permission, scope_complaints


class SearchService:
    @staticmethod
    def search(term: str, actor, limit: int = 25) -> dict:
        term = (term or "").strip()[:100]
        if len(term) < 2:
            return {"term": term, "complaints": [], "users": []}
        like = f"%{term}%"
        complaints = (scope_complaints(Complaint.query, actor)
                      .filter(db.or_(Complaint.ticket_id.ilike(like), Complaint.title.ilike(like), Complaint.description.ilike(like)))
                      .order_by(Complaint.created_at.desc()).limit(limit).all())
        users = []
        if has_permission(actor, Perm.USERS_MANAGE):
            users = (User.query.filter(db.or_(User.full_name.ilike(like), User.email.ilike(like)))
                     .order_by(User.created_at.desc()).limit(limit).all())
        return {"term": term, "complaints": complaints, "users": users}
