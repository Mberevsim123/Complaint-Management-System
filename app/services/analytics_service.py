"""Operational analytics. Aggregations run in the database wherever possible."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import and_, case, func

from app.extensions import db
from app.models import CLOSED_STATUSES, OPEN_STATUSES, Complaint, ComplaintCategory, User
from app.utils.time import utcnow


def _scoped(query, user):
    if user is None:
        return query
    from app.security.rbac import scope_complaints

    return scope_complaints(query, user)


class AnalyticsService:
    @staticmethod
    def overview(user=None) -> dict:
        """All headline KPIs in a single aggregate query."""
        now = utcnow()
        is_open = Complaint.status.in_(OPEN_STATUSES)
        row = _scoped(db.session.query(
            func.count(Complaint.id),
            func.sum(case((Complaint.status == "Pending", 1), else_=0)),
            func.sum(case((Complaint.status.in_(CLOSED_STATUSES), 1), else_=0)),
            func.sum(case((and_(is_open, Complaint.priority.in_(["High", "Critical"])), 1), else_=0)),
            func.sum(case((and_(is_open, Complaint.sla_paused_at.is_(None), Complaint.sla_due_at < now), 1), else_=0)),
            func.sum(case((is_open, 1), else_=0)),
        ), user).one()
        total, pending, resolved, critical, overdue, open_count = (int(v or 0) for v in row)
        return {"total": total, "pending": pending, "resolved": resolved, "critical": critical, "overdue": overdue,
                "open": open_count, "users": User.query.filter_by(role="user").count()}

    @staticmethod
    def category_distribution(user=None) -> list[dict]:
        rows = (_scoped(db.session.query(ComplaintCategory.name, func.count(Complaint.id))
                        .outerjoin(Complaint, Complaint.category_id == ComplaintCategory.id), user)
                .group_by(ComplaintCategory.name).order_by(func.count(Complaint.id).desc()).all())
        return [{"category": name, "count": count} for name, count in rows]

    @staticmethod
    def status_distribution(user=None) -> list[dict]:
        rows = _scoped(db.session.query(Complaint.status, func.count(Complaint.id)), user).group_by(Complaint.status).all()
        return [{"status": status, "count": count} for status, count in rows]

    @staticmethod
    def _months(n: int = 6) -> list[tuple[int, int]]:
        today = utcnow()
        out = []
        for back in range(n - 1, -1, -1):
            month, year = today.month - back, today.year
            while month <= 0:
                month, year = month + 12, year - 1
            out.append((year, month))
        return out

    @staticmethod
    def monthly_trend(user=None) -> list[dict]:
        months = AnalyticsService._months()
        start = datetime(*months[0], 1)
        received, resolved = Counter(), Counter()
        for (created,) in _scoped(db.session.query(Complaint.created_at), user).filter(Complaint.created_at >= start).yield_per(1000):
            received[(created.year, created.month)] += 1
        for (done,) in _scoped(db.session.query(Complaint.resolved_at), user).filter(Complaint.resolved_at >= start).yield_per(1000):
            resolved[(done.year, done.month)] += 1
        return [{"month": datetime(y, m, 1).strftime("%b"), "received": received[(y, m)], "resolved": resolved[(y, m)]}
                for y, m in months]

    @staticmethod
    def department_performance(user=None, days: int = 90) -> list[dict]:
        """Per-department received / open / overdue / avg resolution / SLA compliance / CSAT."""
        since, now = utcnow() - timedelta(days=days), utcnow()
        stats: dict[str, dict] = defaultdict(lambda: {"received": 0, "open": 0, "overdue": 0, "resolved": 0,
                                                      "on_time": 0, "hours": 0.0, "ratings": []})
        rows = _scoped(db.session.query(Complaint.department, Complaint.status, Complaint.created_at, Complaint.resolved_at,
                                        Complaint.sla_due_at, Complaint.sla_paused_at, Complaint.satisfaction_rating), user)
        for dept, status, created, resolved_at, due, paused, rating in rows.filter(Complaint.created_at >= since).yield_per(1000):
            s = stats[dept or "Unassigned"]
            s["received"] += 1
            if status in CLOSED_STATUSES and resolved_at:
                s["resolved"] += 1
                s["hours"] += max(0.0, (resolved_at - created).total_seconds() / 3600)  # guard clock skew / imports
                s["on_time"] += bool(due and resolved_at <= due)
            else:
                s["open"] += 1
                s["overdue"] += bool(due and not paused and due < now)
            if rating:
                s["ratings"].append(rating)
        table = []
        for name, s in stats.items():
            table.append({
                "department": name, "received": s["received"], "open": s["open"], "overdue": s["overdue"],
                "resolved": s["resolved"],
                "avg_hours": round(s["hours"] / s["resolved"], 1) if s["resolved"] else None,
                "sla_compliance": round(100 * s["on_time"] / s["resolved"]) if s["resolved"] else None,
                "csat": round(sum(s["ratings"]) / len(s["ratings"]), 1) if s["ratings"] else None,
                "resolution_rate": round(100 * s["resolved"] / s["received"]) if s["received"] else 0,
            })
        return sorted(table, key=lambda r: (-r["received"], r["department"]))

    @staticmethod
    def service_levels(user=None, days: int = 90) -> dict:
        table = AnalyticsService.department_performance(user, days)
        resolved = sum(r["resolved"] for r in table)
        hours = sum((r["avg_hours"] or 0) * r["resolved"] for r in table)
        on_time = sum(round((r["sla_compliance"] or 0) * r["resolved"] / 100) for r in table)
        ratings = [(r["csat"], r["resolved"]) for r in table if r["csat"]]
        return {
            "avg_resolution_hours": round(hours / resolved, 1) if resolved else None,
            "sla_compliance": round(100 * on_time / resolved) if resolved else None,
            "csat": round(sum(c * n for c, n in ratings) / sum(n for _, n in ratings), 1) if ratings else None,
            "resolved": resolved, "window_days": days,
        }

    @staticmethod
    def emerging_issues(user=None, days: int = 7, min_count: int = 3) -> list[dict]:
        """Spikes by category vs the previous window, plus hot-spot locations mentioned in tickets."""
        from app.agent.sensors import extract_entities

        now = utcnow()
        current_start, previous_start = now - timedelta(days=days), now - timedelta(days=2 * days)
        base = _scoped(db.session.query(Complaint.category_id, Complaint.created_at, Complaint.description), user)
        names = dict(db.session.query(ComplaintCategory.id, ComplaintCategory.name).all())
        current, previous, places = Counter(), Counter(), Counter()
        for category_id, created, description in base.filter(Complaint.created_at >= previous_start).yield_per(500):
            if created >= current_start:
                current[category_id] += 1
                found = extract_entities(description or "")
                for place in {*found.get("hostels", []), *(f"Block {b}" for b in found.get("blocks", []))}:
                    places[place.title()] += 1
            else:
                previous[category_id] += 1
        issues = []
        for category_id, count in current.most_common():
            before = previous.get(category_id, 0)
            if count >= min_count and count >= 2 * max(before, 1):
                issues.append({"kind": "spike", "label": names.get(category_id, "Unknown"), "count": count, "previous": before})
        for place, count in places.most_common(3):
            if count >= min_count:
                issues.append({"kind": "hotspot", "label": place, "count": count, "previous": None})
        return issues[:6]
