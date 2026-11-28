"""Workflow, SLA, analytics and learning-loop tests."""
from datetime import timedelta

from app.extensions import db
from app.utils.time import utcnow
from tests.conftest import login, make_complaint, make_user


def _admin():
    return make_user("lead@example.com", role="admin", name="Lead Agent")


def test_awaiting_user_pauses_sla_and_reply_resumes(app):
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("p@example.com"), _admin()
    c = make_complaint(owner)
    due = c.sla_due_at
    ComplaintService.update(c.id, admin, status="Awaiting User", message="Which room number?")
    assert c.is_paused and not c.is_overdue
    c.sla_paused_at = utcnow() - timedelta(hours=5)  # pretend we waited five hours
    db.session.commit()
    ComplaintService.add_user_reply(c.id, owner.id, "Room 12, block C")
    assert c.status == "In Progress" and not c.is_paused
    assert c.sla_due_at - due >= timedelta(hours=4, minutes=59)  # waiting time credited back


def test_internal_notes_hidden_from_complainant(app):
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("n@example.com"), _admin()
    c = make_complaint(owner)
    ComplaintService.update(c.id, admin, status=c.status, message="Plumber suspects vandalism — keep quiet", internal=True)
    ComplaintService.update(c.id, admin, status="In Progress", message="A plumber is on the way.")
    client = app.test_client()
    login(client, owner.email)
    page = client.get(f"/user/track/{c.ticket_id}").get_data(as_text=True)
    assert "A plumber is on the way." in page and "vandalism" not in page and "Internal note" not in page


def test_rate_and_reopen_flow(app):
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("r@example.com"), _admin()
    c = make_complaint(owner)
    client = app.test_client()
    login(client, owner.email)
    client.post(f"/user/track/{c.ticket_id}/rate", data={"rating": "5"})
    assert c.satisfaction_rating is None  # can't rate before resolution
    ComplaintService.update(c.id, admin, status="Resolved", message="Fixed the pump.")
    client.post(f"/user/track/{c.ticket_id}/rate", data={"rating": "4", "comment": "Quick work"})
    db.session.refresh(c)
    assert c.satisfaction_rating == 4
    client.post(f"/user/track/{c.ticket_id}/reopen", data={"reason": "Water stopped again this morning"})
    db.session.refresh(c)
    assert c.status == "Reopened" and c.reopened_count == 1 and c.resolved_at is None and c.satisfaction_rating is None


def test_reopen_window_enforced(app):
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("w@example.com"), _admin()
    c = make_complaint(owner)
    ComplaintService.update(c.id, admin, status="Closed", message="Done.")
    c.resolved_at = utcnow() - timedelta(days=app.config["REOPEN_WINDOW_DAYS"] + 1)
    db.session.commit()
    assert not ComplaintService.can_reopen(c)


def test_merge_duplicate(app):
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("m@example.com"), _admin()
    original, duplicate = make_complaint(owner), make_complaint(owner)
    client = app.test_client()
    login(client, admin.email, staff=True)
    client.post(f"/admin/complaints/{duplicate.id}/merge", data={"target_ticket": original.ticket_id})
    db.session.refresh(duplicate)
    assert duplicate.merged_into_id == original.id and duplicate.status == "Closed"
    try:
        ComplaintService.update(duplicate.id, admin, status="In Progress", message="reopen?")
        raise AssertionError("merged tickets must stay closed")
    except Exception as exc:
        assert "merged" in str(exc)


def test_bulk_status_and_assign(app):
    owner, admin = make_user("b@example.com"), _admin()
    tickets = [make_complaint(owner) for _ in range(3)]
    client = app.test_client()
    login(client, admin.email, staff=True)
    client.post("/admin/complaints/bulk", data={"ids": [t.id for t in tickets[:2]], "action": "status", "value": "Under Review"})
    client.post("/admin/complaints/bulk", data={"ids": [tickets[2].id], "action": "assign_me"})
    for t in tickets:
        db.session.refresh(t)
    assert [t.status for t in tickets] == ["Under Review", "Under Review", "Pending"]
    assert tickets[2].assignee_id == admin.id
    assert client.get("/admin/complaints?queue=mine").get_data(as_text=True).count(f"<b>{tickets[2].ticket_id}</b>") == 1


def test_sla_scan_is_idempotent_and_alerts_team(app):
    from app.models import ComplaintTimeline, Notification
    from app.services.sla_service import SlaService

    owner = make_user("s@example.com")
    staff = make_user("hostel.agent@example.com", role="staff", department="Hostel Management")
    c = make_complaint(owner, "The hostel bathroom tap is broken and water floods the room")
    c.sla_due_at = utcnow() - timedelta(minutes=5)
    db.session.commit()
    assert SlaService.scan() == 1
    assert SlaService.scan() == 0
    assert ComplaintTimeline.query.filter_by(complaint_id=c.id, title="SLA deadline passed").count() == 1
    assert Notification.query.filter_by(user_id=staff.id, title="SLA breached").count() == 1


def test_reclassification_teaches_the_classifier(app):
    from app.chatbot.engine import classify_text
    from app.models import ClassificationFeedback, ComplaintCategory
    from app.services.complaint_service import ComplaintService
    from app.services.learning_service import LearningService

    owner, admin = make_user("l@example.com"), _admin()
    text = "The zumba studio mirrors are cracked badly"
    assert classify_text(text)["category"] != "Maintenance"
    maintenance = ComplaintCategory.query.filter_by(name="Maintenance").one()
    for _ in range(2):
        c = make_complaint(owner, text)
        ComplaintService.update(c.id, admin, status=c.status, message="", category_id=maintenance.id)
        assert c.department == "Maintenance Unit"
    assert ClassificationFeedback.query.count() == 2
    LearningService.invalidate()
    assert classify_text("zumba studio mirrors cracked again")["category"] == "Maintenance"


def test_reports_search_and_dashboard_render(app):
    owner, admin = make_user("rep@example.com"), _admin()
    c = make_complaint(owner)
    client = app.test_client()
    login(client, admin.email, staff=True)
    assert client.get("/admin/dashboard").status_code == 200
    assert b"SLA Compliance" in client.get("/admin/reports?days=30").data
    found = client.get(f"/admin/search?q={c.ticket_id}").get_data(as_text=True)
    assert c.ticket_id in found and "rep@example.com" not in found
    assert "rep@example.com" in client.get("/admin/search?q=rep@").get_data(as_text=True)
    assert client.get("/admin/complaints?status=open&priority=Medium&queue=unassigned").status_code == 200
    assert client.get("/admin/complaints/export-excel").status_code == 200


def test_analytics_overview_single_query_kpis(app):
    from app.services.analytics_service import AnalyticsService
    from app.services.complaint_service import ComplaintService

    owner, admin = make_user("k@example.com"), _admin()
    a, b = make_complaint(owner), make_complaint(owner)
    b.sla_due_at = utcnow() - timedelta(hours=1)
    db.session.commit()
    ComplaintService.update(a.id, admin, status="Resolved", message="Done")
    stats = AnalyticsService.overview()
    assert stats["total"] == 2 and stats["resolved"] == 1 and stats["open"] == 1 and stats["overdue"] == 1
    levels = AnalyticsService.service_levels()
    assert levels["resolved"] == 1 and levels["sla_compliance"] == 100


def test_notifications_email_only_after_commit(app, mailbox):
    from app.services.notification_service import NotificationService

    user = make_user("mail@example.com")
    NotificationService.notify(user, "Hello", "Queued")
    assert mailbox == []
    db.session.rollback()
    db.session.commit()
    assert mailbox == []  # rolled back → never sent
    NotificationService.notify(user, "Hello", "Delivered")
    db.session.commit()
    assert [m[1] for m in mailbox] == ["Hello"]
