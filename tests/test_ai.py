"""AI provider chain, safety of model output, and agent behaviour with/without AI."""
import pytest

from app.ai.providers import AIUnavailable, CircuitBreaker, Completion, LLMProvider, ProviderChain, ProviderError
from app.ai.service import AIService, extract_json, redact
from tests.conftest import make_complaint, make_user


class StubProvider(LLMProvider):
    def __init__(self, name, replies):
        super().__init__("key", ["m1", "m2"], 1)
        self.name, self.replies, self.calls = name, list(replies), []

    def _call(self, model, *args):
        self.calls.append(model)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_model_then_provider_failover():
    first = StubProvider("groq", [ProviderError("503", status=503), ProviderError("503", status=503)])
    second = StubProvider("gemini", ['{"ok": true}'])
    result = ProviderChain([first, second]).complete("sys", "hi")
    assert isinstance(result, Completion) and result.provider == "gemini"
    assert first.calls == ["m1", "m2"]  # tried every model before moving on


def test_circuit_breaker_skips_failing_provider():
    flaky = StubProvider("groq", [ProviderError("down")] * 10)
    healthy = StubProvider("gemini", ['{"a":1}'] * 10)
    chain = ProviderChain([flaky, healthy], threshold=2, cooldown=60)
    for _ in range(4):
        chain.complete("s", "p")
    assert chain.breakers["groq"].state == "open"
    assert len(flaky.calls) == 3  # round 1: both models; round 2: only the soonest-recovering one; then skipped


def test_invalid_key_trips_breaker_immediately():
    bad = StubProvider("groq", [ProviderError("HTTP 401", status=401, retryable=False)] * 5)
    good = StubProvider("gemini", ['{"ok":1}'] * 5)
    chain = ProviderChain([bad, good], threshold=3)
    chain.complete("s", "p")
    chain.complete("s", "p")
    assert bad.calls == ["m1"] and chain.breakers["groq"].state == "open"  # one call, then disabled


def test_slow_model_is_cooled_down():
    provider = StubProvider("gemini", [ProviderError("timeout"), '{"a":1}', '{"a":2}'])
    provider.complete("s", "p")
    provider.complete("s", "p")
    assert provider.calls == ["m1", "m2", "m2"]  # m1 skipped on the second request


def test_chain_raises_when_everything_fails():
    with pytest.raises(AIUnavailable):
        ProviderChain([StubProvider("groq", [ProviderError("x", retryable=False)])]).complete("s", "p")


def test_half_open_breaker_recovers(monkeypatch):
    breaker = CircuitBreaker(threshold=1, cooldown=0.0)
    breaker.failure()
    assert breaker.allow()
    breaker.success()
    assert breaker.state == "closed"


def test_json_extraction_and_redaction():
    assert extract_json('```json\n{"intent": "greeting"}\n```') == {"intent": "greeting"}
    assert extract_json('Sure! {"a": {"b": 2}} trailing') == {"a": {"b": 2}}
    assert extract_json("no json here") is None
    masked = redact("Mail me at ada@example.com or +234 803 123 4567 about CMP-2026-123456")
    assert "ada@example.com" not in masked and "4567" not in masked and "CMP-2026-123456" in masked


def test_model_output_is_validated_against_allow_lists():
    class Echo(LLMProvider):
        name = "echo"

        def _call(self, *args):
            return '{"intent": "drop_tables", "category": "Hacking", "priority": "Apocalyptic"}'

    service = AIService(ProviderChain([Echo("k", ["m"], 1)]), enabled=True)
    assert service.understand("x", stage="idle", draft_summary=None, categories=["ICT"]) is None

    class Partial(LLMProvider):
        name = "partial"

        def _call(self, *args):
            return '{"intent": "complaint", "confidence": 7, "category": "Ransomware", "priority": "high"}'

    reading = AIService(ProviderChain([Partial("k", ["m"], 1)]), enabled=True).understand(
        "x", stage="idle", draft_summary=None, categories=["ICT"])
    assert reading["intent"] == "complaint" and reading["category"] is None
    assert reading["priority"] == "High" and reading["confidence"] == 1.0


# ── agent with AI ────────────────────────────────────────────────────────────

def _chat(client, message):
    return client.post("/api/chatbot", json={"message": message}).get_json()


@pytest.fixture()
def chat_client(app):
    from tests.conftest import login

    make_user("chat@example.com", name="Chidi Okafor")
    client = app.test_client()
    login(client, "chat@example.com")
    return client


def test_ai_understands_unusual_phrasing(app, chat_client, fake_ai):
    ai = fake_ai(reading={"intent": "complaint", "confidence": 0.93, "category": "Finance", "priority": "High",
                          "sentiment": "Negative", "distress": False, "summary": "School fees paid but not reflected on portal.",
                          "title": "Fees payment not reflected", "rationale": "Payment verification is a bursary matter.", "language": "en"})
    r = _chat(chat_client, "abeg my money don comot but portal never show am")
    assert r["category"] == "Finance" and r["priority"] == "High"
    card = next(c for c in r["cards"] if c["type"] == "analysis")
    assert card["source"] == "fake" and card["rationale"]
    assert r["trace"]["engine"] == "fake" and "understand" in ai.calls


def test_ai_cannot_lower_rule_based_urgency(app, chat_client, fake_ai):
    fake_ai(reading={"intent": "complaint", "confidence": 0.9, "category": "Security", "priority": "Low",
                     "sentiment": "Neutral", "distress": False, "summary": "Threat at gate.", "title": "Threat", "language": "en"})
    r = _chat(chat_client, "Someone threatened me with a knife at the hostel gate")
    assert r["priority"] == "Critical" and "safety comes first" in r["reply"].lower()


def test_questions_get_grounded_answers_and_foreign_ids_are_scrubbed(app, chat_client, fake_ai):
    fake_ai(reading={"intent": "question", "confidence": 0.9, "language": "en"},
            answer="High priority tickets get a response within 48 hours. See CMP-2026-999999 for an example.")
    r = _chat(chat_client, "how long do high priority complaints take to get answered?")
    assert "48 hours" in r["reply"] and "CMP-2026-999999" not in r["reply"]


def test_smalltalk_is_social(app, chat_client, fake_ai):
    fake_ai(reading={"intent": "smalltalk", "confidence": 0.9, "language": "en"})
    r = _chat(chat_client, "do you like football?")
    assert "help you fix" in r["reply"] and "social" in r["trace"]["layers"]


def test_falls_back_to_rules_when_ai_fails(app, chat_client, fake_ai):
    fake_ai(fail=True)
    r = _chat(chat_client, "My hostel room has no water since Monday and the toilet is blocked")
    assert r["category"] == "Hostel" and r["trace"]["engine"] == "rules"


def test_exact_commands_skip_the_llm(app, chat_client, fake_ai):
    ai = fake_ai(reading={"intent": "complaint", "confidence": 0.9})
    _chat(chat_client, "hello")
    _chat(chat_client, "My tickets")
    assert "understand" not in ai.calls


def test_chat_rate_limit(app, chat_client):
    app.config["CHAT_MESSAGES_PER_MINUTE"] = 3
    codes = [chat_client.post("/api/chatbot", json={"message": "hi"}).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[-1] == 429


def test_copilot_ai_and_rules_fallback(app, fake_ai):
    from tests.conftest import login

    owner = make_user("cop@example.com", name="Ngozi Bello")
    complaint = make_complaint(owner)
    admin = make_user("copadmin@example.com", role="admin")
    client = app.test_client()
    login(client, admin.email, staff=True)

    fake_ai(copilot={"summary": "Water outage in hostel.", "next_step": "Dispatch plumber.", "reply": "Hello Ngozi, a plumber is coming.", "risk": "medium"})
    data = client.post(f"/api/copilot/complaints/{complaint.id}").get_json()
    assert data["source"] == "fake" and "plumber" in data["reply"]

    fake_ai(fail=True)
    data = client.post(f"/api/copilot/complaints/{complaint.id}").get_json()
    assert data["source"] == "rules" and complaint.ticket_id in data["reply"] and "Ngozi" in data["reply"]


def test_separate_issue_mid_draft_is_queued_then_opened(app, chat_client, fake_ai):
    readings = {
        "stole": {"intent": "complaint", "confidence": 0.95, "category": "Security", "priority": "High",
                  "summary": "Phone stolen in library.", "title": "Phone theft", "language": "en"},
        "bulb": {"intent": "complaint", "confidence": 0.92, "category": "Maintenance", "priority": "Medium",
                 "summary": "Flickering bulb in lecture theatre 3.", "title": "Flickering bulb", "language": "en"},
    }
    fake_ai(reading=lambda text: next((v for k, v in readings.items() if k in text.lower()), None))
    _chat(chat_client, "Someone stole my phone from the library this afternoon")
    r = _chat(chat_client, "also the bulb in lecture theatre 3 keeps flickering")
    assert "separate **Maintenance** issue" in r["reply"] and r["category"] == "Security"
    _chat(chat_client, "Use suggested")
    r = _chat(chat_client, "Submit")
    assert r["done"] and "other issue" in r["reply"] and r["category"] == "Maintenance"
