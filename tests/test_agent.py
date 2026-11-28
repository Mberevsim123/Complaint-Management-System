"""Tests for the Atlas agent: sensors, cognition layers, actuators and API."""
from datetime import timedelta

import pytest

from app import create_app
from app.agent import Stimulus
from app.agent.sensors import SensorArray, extract_entities
from app.extensions import db
from app.utils.time import utcnow
from config import TestingConfig


@pytest.fixture()
def app():
    app = create_app(TestingConfig)
    with app.app_context():
        yield app


@pytest.fixture()
def user(app):
    from app.models import User

    u = User(full_name="Ada Lovelace", email="ada@example.com")
    u.set_password("secret123")
    db.session.add(u)
    db.session.commit()
    return u


@pytest.fixture()
def client(app, user):
    c = app.test_client()
    c.post("/auth/login", data={"email": "ada@example.com", "password": "secret123"})
    return c


def chat(client, message):
    res = client.post("/api/chatbot", json={"message": message})
    assert res.status_code == 200
    return res.get_json()


# ── Sensors ──────────────────────────────────────────────────────────────────

def test_entity_extraction():
    found = extract_entities("Block C room 12 in Moremi hostel, ref RRR123456789, CSC 301, paid N45,000 yesterday. CMP-2026-123456")
    assert found["ticket_ids"] == ["CMP-2026-123456"]
    assert "12" in found["rooms"] and "C" in found["blocks"]
    assert "Moremi" in found["hostels"]
    assert "CSC 301" in found["course_codes"]
    assert found["references"] and found["amounts"] and "yesterday" in found["dates"]


@pytest.mark.parametrize("text,intent", [
    ("hello", "greeting"),
    ("who are you?", "identity"),
    ("what can you do", "capabilities"),
    ("thank you so much", "gratitude"),
    ("how are you", "wellbeing"),
    ("show my tickets", "list_tickets"),
    ("what is the status of my complaint", "track"),
    ("CMP-2026-123456", "track"),
    ("please escalate this, nobody is responding", "escalate"),
    ("The hostel bathroom tap has been leaking for days", "complaint"),
    ("hmm", "unclear"),
])
def test_intent_sensor(app, text, intent):
    percept = SensorArray().perceive(Stimulus(1, "Ada", text))
    assert percept.intent == intent


def test_affect_sensor_detects_distress(app):
    percept = SensorArray().perceive(Stimulus(1, "Ada", "Someone attacked me near the library, I am injured"))
    assert percept.distress and percept.urgency == "Critical"


@pytest.mark.parametrize("text,category,min_priority", [
    ("My room door lock is broken and someone stole my laptop last night, I am worried and scared", "Security", "Critical"),
    ("The security door at the faculty entrance is broken", "Maintenance", "Medium"),
    ("Someone threatened me at the hostel gate", "Security", "Critical"),
    ("I was harassed by a group near the cafeteria", "Security", "High"),
    ("The projector in lecture theatre is spoilt", "Maintenance", "Medium"),
    ("My lecturer has not uploaded the project scores", "Academic", "Medium"),
    ("I cannot login to the portal, it says wrong password", "ICT", "Medium"),
    ("I paid but the transfer has not shown", "Finance", "Medium"),
    ("I feel sick and have a fever, the clinic is closed", "Health Services", "High"),
])
def test_classifier_regressions(app, text, category, min_priority):
    from app.chatbot.engine import classify_text

    ladder = ["Low", "Medium", "High", "Critical"]
    result = classify_text(text)
    assert result["category"] == category
    assert ladder.index(result["priority"]) >= ladder.index(min_priority)


def test_sentiment_ignores_substrings(app):
    """'ok' inside 'broken'/'lock' must not count as positive sentiment."""
    from app.chatbot.engine import classify_text

    assert classify_text("My door lock is broken and I am worried and scared")["sentiment"] in {"Negative", "Very Negative"}


def test_signals_only_contain_words_the_user_used(app):
    from app.chatbot.engine import classify_text

    signals = classify_text("The security door at the faculty entrance is broken")["matched_terms"]
    assert not {"attack", "robbery", "stolen", "threat"} & set(signals)


# ── Full conversation through the API ────────────────────────────────────────

def test_complaint_flow_with_probing_and_submission(client, app):
    from app.models import Complaint

    r = chat(client, "The water in my hostel has not been running since Monday and the toilet is blocked")
    assert r["stage"] == "probing" and any(c["type"] == "analysis" for c in r["cards"])
    assert r["category"] == "Hostel"

    r = chat(client, "Moremi hostel block C room 12")
    assert r["stage"] == "awaiting_priority"

    r = chat(client, "High")
    assert r["stage"] == "confirming" and r["priority"] == "High"

    r = chat(client, "Submit")
    assert r["done"] is True and r["ticket_id"].startswith("CMP-")
    complaint = Complaint.query.filter_by(ticket_id=r["ticket_id"]).one()
    assert complaint.priority == "High" and "room 12" in complaint.description
    assert complaint.department == "Hostel Management"
    assert "ticket.create" in r["trace"]["actuators"]


def test_distress_triggers_reactive_safety_and_critical(client):
    r = chat(client, "There is a fire in the hostel kitchen and someone is injured")
    assert "safety comes first" in r["reply"].lower()
    assert r["priority"] == "Critical" and r["mood"] == "urgent"
    assert r["stage"] == "awaiting_priority"  # no probing when someone is in danger


def test_social_interrupt_keeps_draft_and_reminds(client):
    chat(client, "My school fees payment is not reflecting on the portal since last week")
    r = chat(client, "thanks")
    assert "welcome" in r["reply"].lower()
    assert "draft" in r["reply"].lower() and "proactive" in r["trace"]["layers"]
    r = chat(client, "Discard draft")
    assert r["stage"] == "idle"


def test_track_and_proactive_escalation_of_overdue_ticket(client, app, user):
    from app.models import ComplaintTimeline, Notification
    from app.services.complaint_service import ComplaintService

    c = ComplaintService.create_complaint(user.id, "Broken door", "The door to my room is broken and cannot lock", priority="Medium")
    c.sla_due_at = utcnow() - timedelta(hours=2)
    db.session.commit()

    r = chat(client, f"status of {c.ticket_id}")
    assert c.ticket_id in r["reply"] and r["stage"] == "escalation_offer"
    assert any(card.get("ticket_id") == c.ticket_id for card in r["cards"])

    r = chat(client, "Escalate it")
    assert "Escalated" in r["reply"] and "ticket.escalate" in r["trace"]["actuators"]
    db.session.refresh(c)
    assert c.priority == "High"
    assert ComplaintTimeline.query.filter_by(complaint_id=c.id, title="Escalated by AI Assistant").count() == 1
    assert Notification.query.filter_by(title="Escalation requested").count() >= 1

    r = chat(client, f"escalate {c.ticket_id}")
    assert "already escalated" in r["reply"]


def test_briefing_is_proactive_about_staff_updates(client, app, user):
    from app.models import User
    from app.services.complaint_service import ComplaintService

    c = ComplaintService.create_complaint(user.id, "Portal", "I cannot log in to the student portal at all", priority="Low")
    admin = User.query.filter_by(email="admin@example.com").one()
    ComplaintService.update_status(c.id, admin.id, "In Progress", "Our ICT team is looking into it")

    r = client.get("/api/agent/briefing").get_json()
    assert "Ada" in r["reply"] and c.ticket_id in r["reply"]
    assert "proactive" in r["trace"]["layers"]


def test_duplicate_detection_on_confirm(client, user):
    from app.services.complaint_service import ComplaintService

    text = "My course result for CSC 301 is missing from the portal transcript page"
    ComplaintService.create_complaint(user.id, "Result missing", text)
    chat(client, text)
    r = chat(client, "Use suggested")
    assert "looks similar" in r["reply"]


def test_cannot_track_someone_elses_ticket(client, app):
    from app.models import User
    from app.services.complaint_service import ComplaintService

    other = User(full_name="Other Person", email="other@example.com")
    other.set_password("secret123")
    db.session.add(other)
    db.session.commit()
    c = ComplaintService.create_complaint(other.id, "Private", "This is somebody else's private complaint text")
    r = chat(client, f"track {c.ticket_id}")
    assert "couldn't find" in r["reply"] and not r["cards"]


def test_long_messages_are_truncated(client):
    r = chat(client, "water " * 2000)
    assert r["reply"]


# ── Security fixes ───────────────────────────────────────────────────────────

def test_analytics_api_is_admin_only(client):
    assert client.get("/api/analytics/overview").status_code == 403


def test_csrf_enforced_on_admin_actions():
    class CsrfConfig(TestingConfig):
        WTF_CSRF_ENABLED = True

    app = create_app(CsrfConfig)
    c = app.test_client()
    assert c.post("/admin/users/1/suspend").status_code == 400  # missing token is rejected


def test_logout_clears_agent_memory(client):
    chat(client, "The lecture hall projector is broken and lectures cannot hold")
    client.get("/auth/logout")
    with client.session_transaction() as sess:
        assert "agent_memory" not in sess


def test_ticket_ids_are_unique(app):
    from app.utils.tickets import generate_ticket_id

    ids = {generate_ticket_id() for _ in range(200)}
    assert len(ids) == 200 and all(i.startswith(f"CMP-{utcnow().year}-") for i in ids)
