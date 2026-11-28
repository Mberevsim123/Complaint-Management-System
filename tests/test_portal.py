"""Complainant portal: layout, profile, complaint composer, notifications."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.utils.time import utcnow
from tests.conftest import PASSWORD, login, make_complaint, make_user, upload


@pytest.fixture()
def member(app):
    user = make_user("member@example.com", name="Ifeoma Nwosu")
    client = app.test_client()
    login(client, user.email)
    return user, client


def test_portal_shell_replaces_top_navbar(app, member):
    _, client = member
    html = client.get("/user/dashboard").get_data(as_text=True)
    assert 'class="up-sidebar"' in html and "user-navbar" not in html
    for label in ("Dashboard", "My complaints", "Notifications", "Help centre", "My profile", "New complaint", "Ask Atlas AI"):
        assert label in html
    assert 'aria-current="page"' in html and "Welcome back, Ifeoma" in html


def test_public_pages_keep_original_navbar(app):
    html = app.test_client().get("/auth/login").get_data(as_text=True)
    assert "user-navbar" in html and "up-sidebar" not in html


def test_every_portal_page_renders(app, member):
    user, client = member
    c = make_complaint(user, location="Moremi Hall, Block B")
    for url in ["/user/dashboard", "/user/complaints", "/user/complaints?tab=open&q=water", "/user/complaints/new",
                "/user/notifications", "/user/faq", "/user/profile", "/auth/change-password", f"/user/track/{c.ticket_id}"]:
        response = client.get(url)
        assert response.status_code == 200, url
    page = client.get(f"/user/track/{c.ticket_id}").get_data(as_text=True)
    assert "Moremi Hall, Block B" in page and "up-progress" in page


def test_profile_update_and_completion(app, member):
    user, client = member
    assert user.profile_completion < 100
    response = client.post("/user/profile", data={"profile-full_name": "Ifeoma C. Nwosu", "profile-phone": "+234 803 000 1111",
                                                  "profile-identifier": "CSC/2022/104", "profile-department": "Computer Science"})
    assert response.status_code == 302
    db.session.refresh(user)
    assert (user.full_name, user.phone, user.identifier, user.department) == ("Ifeoma C. Nwosu", "+234 803 000 1111", "CSC/2022/104", "Computer Science")
    assert user.email_notifications is False  # unchecked switch
    assert user.profile_completion == 100
    bad = client.post("/user/profile", data={"profile-full_name": "Ifeoma", "profile-phone": "call me maybe"})
    assert bad.status_code == 400 and b"valid phone number" in bad.data


def test_email_change_requires_password_and_uniqueness(app, member):
    user, client = member
    make_user("taken@example.com")
    assert client.post("/user/profile/email", data={"email-new_email": "new@example.com", "email-password": "wrong-pass-1"}).status_code == 400
    assert b"already used" in client.post("/user/profile/email", data={"email-new_email": "taken@example.com", "email-password": PASSWORD}).data
    assert client.post("/user/profile/email", data={"email-new_email": "New@Example.com", "email-password": PASSWORD}).status_code == 302
    db.session.refresh(user)
    assert user.email == "new@example.com"
    assert client.get("/user/dashboard").status_code == 200  # current session survives


def test_profile_password_change_and_revoke_sessions(app, member):
    user, client = member
    other = app.test_client()
    login(other, user.email)
    response = client.post("/user/profile/password", data={"password-current_password": PASSWORD,
                                                          "password-new_password": "Fresh-river-77", "password-confirm_password": "Fresh-river-77"})
    assert response.status_code == 302
    assert client.get("/user/profile").status_code == 200 and other.get("/user/profile").status_code == 302
    third = app.test_client()
    login(third, user.email, "Fresh-river-77")
    client.post("/user/profile/sessions/revoke")
    assert client.get("/user/profile").status_code == 200 and third.get("/user/profile").status_code == 302


def test_composer_saves_location_date_and_evidence(app, member):
    from app.models import Complaint, ComplaintCategory

    user, client = member
    hostel = ComplaintCategory.query.filter_by(name="Hostel").one()
    response = client.post("/user/complaints/new", data={
        "title": "No water in Block C", "description": "The taps in Block C have been dry since Monday morning.",
        "category": str(hostel.id), "priority": "High", "location": "Block C, Room 12",
        "occurred_on": (utcnow().date() - timedelta(days=2)).isoformat(), "attachment": upload(),
    }, content_type="multipart/form-data")
    assert response.status_code == 302
    c = Complaint.query.filter_by(user_id=user.id).one()
    assert (c.location, c.priority, c.department) == ("Block C, Room 12", "High", "Hostel Management")
    assert c.occurred_on == utcnow().date() - timedelta(days=2) and len(c.attachments) == 1


def test_composer_rejects_future_dates_and_bad_files(app, member):
    from app.models import Complaint, ComplaintCategory

    user, client = member
    cat = ComplaintCategory.query.first()
    base = {"title": "Something broke", "description": "A detailed description of the problem that happened.", "category": str(cat.id), "priority": "Low"}
    future = client.post("/user/complaints/new", data={**base, "occurred_on": (utcnow().date() + timedelta(days=3)).isoformat()})
    assert b"can&#39;t be in the future" in future.data or b"can't be in the future" in future.data
    fake = client.post("/user/complaints/new", data={**base, "attachment": upload(b"<script>", "photo.png")}, content_type="multipart/form-data")
    assert b"don&#39;t match" in fake.data or b"don't match" in fake.data
    assert Complaint.query.filter_by(user_id=user.id).count() == 0


def test_triage_api_suggests_category_and_tips(app, member):
    _, client = member
    data = client.post("/api/triage", json={"title": "Payment problem", "description": "My school fees payment receipt is not reflecting"}).get_json()
    assert data["ready"] and data["category"] == "Finance" and data["department"] == "Finance/Bursary" and data["category_id"]
    assert data["tips"] and data["sla_hours"]["Critical"] == 24
    assert client.post("/api/triage", json={"title": "hi"}).get_json() == {"ready": False}


def test_complaint_tabs_search_and_lookup(app, member):
    from app.services.complaint_service import ComplaintService

    user, client = member
    admin = make_user("agent@example.com", role="admin")
    water, portal = make_complaint(user), make_complaint(user, "The student portal rejects my password every time", title="Portal login")
    ComplaintService.update(portal.id, admin, status="Resolved", message="Reset done")
    resolved = client.get("/user/complaints?tab=resolved").get_data(as_text=True)
    assert portal.ticket_id in resolved and water.ticket_id not in resolved
    assert water.ticket_id in client.get("/user/complaints?q=water").get_data(as_text=True)
    assert client.get(f"/user/track?ticket={water.ticket_id.lower()}").headers["Location"].endswith(f"/user/track/{water.ticket_id}")
    other = make_complaint(make_user("someone@example.com"))
    assert "/user/track/" not in client.get(f"/user/track?ticket={other.ticket_id}").headers["Location"]


def test_notifications_open_mark_read_and_block_open_redirects(app, member):
    from app.models import Notification

    user, client = member
    good = Notification(user_id=user.id, title="Update", message="Ticket updated", link="/user/complaints")
    evil = Notification(user_id=user.id, title="Phish", message="x", link="//evil.example.com/steal")
    db.session.add_all([good, evil])
    db.session.commit()
    assert client.get(f"/user/notifications/{good.id}").headers["Location"].endswith("/user/complaints")
    assert db.session.get(Notification, good.id).is_read
    assert "evil" not in client.get(f"/user/notifications/{evil.id}").headers["Location"]
    client.post("/user/notifications/read")
    assert Notification.query.filter_by(user_id=user.id, is_read=False).count() == 0
    stranger = make_user("nosy@example.com")
    nosy = app.test_client()
    login(nosy, stranger.email)
    assert nosy.get(f"/user/notifications/{good.id}").status_code == 404


def test_email_preference_is_respected(app, mailbox):
    from app.services.notification_service import NotificationService

    quiet = make_user("quiet@example.com")
    quiet.email_notifications = False
    db.session.commit()
    NotificationService.notify(quiet, "Update", "Ticket updated")
    db.session.commit()
    assert mailbox == []


def test_staff_change_password_keeps_staff_layout(app):
    make_user("desk@example.com", role="admin")
    client = app.test_client()
    login(client, "desk@example.com", staff=True)
    html = client.get("/auth/change-password").get_data(as_text=True)
    assert "up-sidebar" not in html and "auth-card" in html
