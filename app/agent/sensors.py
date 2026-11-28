"""Sensors — how the agent perceives its environment.

Each sensor is a small class registered with :func:`sensor`. The
:class:`SensorArray` runs them in declaration order; every sensor enriches the
same :class:`Percept`, so later sensors (e.g. intent) can build on earlier ones
(e.g. entities, knowledge).

Sensors never cause side effects. Anything that changes the world belongs in
``actuators.py``.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import ClassVar, Final

from app.agent.percepts import Percept, Stimulus
from app.chatbot.engine import (
    PRIORITY_WORDS,
    SMART_SUGGESTIONS,
    _count_words,
    _normalise,
    _priority_score,
    _sentiment,
    _tokens,
)
from app.utils.time import localize, utcnow

# ── Registry ──────────────────────────────────────────────────────────────────

log = logging.getLogger(__name__)

_SENSOR_REGISTRY: list[type[Sensor]] = []


def sensor(cls: type[Sensor]) -> type[Sensor]:
    """Class decorator: register a sensor in pipeline order."""
    _SENSOR_REGISTRY.append(cls)
    return cls


class Sensor:
    name: ClassVar[str] = "sensor"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:  # pragma: no cover - interface
        raise NotImplementedError


# ── Vocabulary ────────────────────────────────────────────────────────────────

TICKET_PATTERN: Final = re.compile(r"\bCMP-\d{4}-\d{6}\b", re.IGNORECASE)

ENTITY_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    "rooms": re.compile(r"\b(?:room|rm)\s*(?:no\.?|number|#)?\s*([a-z]?\d{1,4}[a-z]?)\b", re.I),
    "blocks": re.compile(r"\bblock\s+([a-z0-9]{1,3})\b", re.I),
    "hostels": re.compile(r"\b([a-z]{3,}(?:\s[a-z]{3,})?)\s+(?:hostel|hall)\b", re.I),
    "places": re.compile(
        r"\b(library|lecture (?:hall|theatre|theater)|lab(?:oratory)?|office|cafeteria|clinic|"
        r"car park|gate|chapel|mosque|sports? (?:centre|center|complex)|faculty of \w+|department of \w+)\b",
        re.I,
    ),
    "course_codes": re.compile(r"\b([a-z]{3})\s?(\d{3})\b", re.I),
    "references": re.compile(
        r"\b(?:ref(?:erence)?|rrr|transaction|txn|trans|receipt)\s*(?:id|no\.?|number|#)?\s*[:#-]?\s*([a-z0-9]{6,})\b",
        re.I,
    ),
    "amounts": re.compile(r"(?:₦|\bngn\s?|\bn(?=\d)|\$)\s?(\d[\d,]{2,})|\b(\d[\d,]{3,})\s?(?:naira|ngn)\b", re.I),
    "dates": re.compile(
        r"\b(today|yesterday|this morning|this afternoon|last night|last week|since \w+|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{1,2}(?::\d{2})?\s?(?:am|pm))\b",
        re.I,
    ),
}

_NOT_COURSE_PREFIX: Final = {"the", "and", "for", "fee", "was", "has", "are", "rrr", "ngn", "cmp", "ref", "txn", "not", "got", "pay", "but"}
_NOT_HOSTEL_NAME: Final = {"the", "my", "our", "this", "that", "your", "their", "inside", "from", "into", "near"}

DISTRESS_WORDS: Final = {
    "fire", "attack", "attacked", "bleeding", "threat", "threatened", "robbery", "assault", "assaulted",
    "harassment", "harassed", "unsafe", "emergency", "danger", "injury", "injured", "collapsed",
    "unconscious", "suicide", "kidnap", "gun", "knife", "rape",
}

# Intent rules: (intent, exact utterances, regex, max_tokens_for_regex)
_INTENT_RULES: Final[tuple[tuple[str, frozenset[str], re.Pattern[str] | None, int], ...]] = (
    ("restart", frozenset({"restart", "reset", "start over", "start again", "new complaint", "new"}), None, 0),
    ("cancel", frozenset({"cancel", "stop", "abort", "never mind", "nevermind", "forget it", "discard", "discard draft"}), None, 0),
    ("affirm", frozenset({"yes", "y", "yeah", "yep", "yes please", "sure", "ok", "okay", "submit", "submit it",
                          "confirm", "proceed", "go ahead", "correct", "do it", "escalate it"}), None, 0),
    ("deny", frozenset({"no", "n", "nope", "not yet", "not now", "no thanks", "later"}), None, 0),
    ("more_details", frozenset({"more", "more details", "details", "add more", "add details", "add more details",
                                "update", "change", "edit"}), None, 0),
    ("skip", frozenset({"skip", "none", "nothing", "no more", "that s all", "thats all", "n a", "na", "use suggested"}), None, 0),
    ("set_priority", frozenset(PRIORITY_WORDS), None, 0),
    ("farewell", frozenset({"bye", "goodbye", "good bye", "see you", "later then", "good night", "goodnight"}),
     re.compile(r"^(bye|goodbye|see you|talk later)\b"), 5),
    ("gratitude", frozenset(), re.compile(r"\b(thanks|thank you|thank u|thx|appreciate|grateful)\b"), 9),
    ("wellbeing", frozenset(), re.compile(r"how are you|how re you|how is it going|how s it going|how do you do|you good"), 8),
    ("identity", frozenset(), re.compile(r"who are you|what are you|your name|are you (?:a |an )?(?:bot|human|robot|ai|person)"), 10),
    ("capabilities", frozenset({"help", "menu", "options", "commands"}),
     re.compile(r"what can you do|how does this work|how do you work|what do you do|how can you help"), 12),
    ("escalate", frozenset(),
     re.compile(r"escalat|(?:speak|talk) to (?:a |an |the )?(?:human|person|admin|staff|someone|manager|supervisor)|"
                r"real person|no ?one (?:is )?respond|nobody (?:is )?respond|taking too long"), 40),
    ("list_tickets", frozenset({"my tickets", "my complaints", "history", "tickets", "complaints"}),
     re.compile(r"\b(?:my|all|open|pending|recent|previous)\s+(?:complaints|tickets|cases|reports)\b"), 10),
    ("track", frozenset({"track", "status"}),
     re.compile(r"\b(?:track|status|progress|update on|where is|check)\b.*\b(?:complaint|ticket|case|report)\b"), 14),
    ("greeting", frozenset({"hi", "hello", "hey", "hiya", "good morning", "good afternoon", "good evening", "good day",
                            "morning", "evening", "yo", "howdy"}),
     re.compile(r"^(?:hi|hello|hey|good (?:morning|afternoon|evening|day))\b"), 4),
    ("faq", frozenset(), re.compile(r"^(?:how (?:do|can|to|should)|what should i|where (?:can|do) i|is there a way)\b"), 30),
)


# ── Concrete sensors ──────────────────────────────────────────────────────────

def extract_entities(text: str) -> dict[str, list[str]]:
    """Pull structured facts out of free text. Pure function — reusable anywhere."""
    entities: dict[str, list[str]] = {"ticket_ids": sorted({m.upper() for m in TICKET_PATTERN.findall(text)})}
    scrubbed = TICKET_PATTERN.sub(" ", text)
    for key, pattern in ENTITY_PATTERNS.items():
        found: list[str] = []
        for match in pattern.finditer(scrubbed):
            value = " ".join(g for g in match.groups() if g).strip() or match.group(0)
            if key == "course_codes":
                if match.group(1).lower() in _NOT_COURSE_PREFIX:
                    continue
                value = f"{match.group(1).upper()} {match.group(2)}"
            if key == "hostels" and value.split()[0].lower() in _NOT_HOSTEL_NAME:
                continue
            if value not in found:
                found.append(value)
        entities[key] = found[:4]
    return entities


@sensor
class EntitySensor(Sensor):
    """Extracts structured facts: ticket IDs, rooms, course codes, references…"""

    name = "entity"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        percept.entities = extract_entities(percept.utterance)


@sensor
class AffectSensor(Sensor):
    """Reads emotional tone, urgency and signs of physical danger."""

    name = "affect"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        percept.sentiment = _sentiment(percept.utterance)
        percept.urgency = _priority_score(percept.utterance, percept.sentiment)
        percept.distress = bool(DISTRESS_WORDS.intersection(percept.normalized.split()))
        if percept.distress:
            percept.urgency = "Critical"


@sensor
class KnowledgeSensor(Sensor):
    """Retrieves the best-matching self-help articles from the knowledge base."""

    name = "knowledge"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        words = set(percept.tokens)
        if not words:
            return
        scored: list[tuple[float, dict[str, str]]] = []
        for keywords, tip in SMART_SUGGESTIONS:
            hits = _count_words(percept.normalized, keywords)
            if hits:
                scored.append((hits + 0.5, {"title": "Quick tip", "solution": tip}))
        try:
            from app.models import KnowledgeBaseArticle

            for article in KnowledgeBaseArticle.query.filter_by(is_active=True).all():
                vocab = set(re.findall(r"[a-z]{3,}", f"{article.title} {article.keywords}".lower()))
                hits = len(vocab & words)
                if hits:
                    scored.append((float(hits), {"title": article.title, "solution": article.solution}))
        except Exception:  # sensor must degrade gracefully (e.g. outside app context)
            log.debug("non-fatal lookup failed", exc_info=True)
        scored.sort(key=lambda pair: pair[0], reverse=True)
        percept.knowledge = [item for _, item in scored[:2]]


@sensor
class ContextSensor(Sensor):
    """Observes the user's world: open tickets, SLA breaches, fresh staff updates."""

    name = "context"
    RECENT_WINDOW: ClassVar[timedelta] = timedelta(hours=72)

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        env = percept.environment
        try:
            from app.models import Complaint, ComplaintTimeline, Notification

            open_q = (Complaint.query
                      .filter(Complaint.user_id == stimulus.user_id, Complaint.status.notin_(["Resolved", "Closed"]))
                      .order_by(Complaint.updated_at.desc()).limit(10).all())
            env.open_tickets = [ticket_snapshot(c) for c in open_q]
            env.overdue = [t for t in env.open_tickets if t["overdue"]]

            cutoff = utcnow() - self.RECENT_WINDOW
            events = (ComplaintTimeline.query.join(Complaint)
                      .filter(Complaint.user_id == stimulus.user_id,
                              ComplaintTimeline.created_at >= cutoff,
                              ComplaintTimeline.actor_id != stimulus.user_id)
                      .order_by(ComplaintTimeline.created_at.desc()).limit(10).all())
            seen: set[int] = set()
            for event in events:
                if event.complaint_id in seen or event.title.startswith("Escalated"):
                    continue
                seen.add(event.complaint_id)
                env.recently_updated.append({**ticket_snapshot(event.complaint), "event": event.title, "when": humanize(event.created_at)})
                if len(env.recently_updated) == 3:
                    break
            env.unread = Notification.query.filter_by(user_id=stimulus.user_id, is_read=False).count()
        except Exception:
            log.debug("non-fatal lookup failed", exc_info=True)


@sensor
class TemporalSensor(Sensor):
    """Knows what time of day it is, for natural greetings."""

    name = "temporal"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        try:
            from flask import current_app

            hour = localize(utcnow(), current_app.config.get("APP_TIMEZONE", "UTC")).hour
        except RuntimeError:
            hour = datetime.now().hour
        percept.environment.daypart = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"


@sensor
class IntentSensor(Sensor):
    """Classifies what the user wants, using everything perceived so far."""

    name = "intent"

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        text, n_tokens = percept.normalized, len(percept.normalized.split())
        for intent, exact, pattern, max_tokens in _INTENT_RULES:
            if text in exact:
                percept.intent, percept.intent_confidence = intent, 0.98
                return
            if pattern and n_tokens <= max_tokens and pattern.search(text):
                if intent == "faq" and not percept.knowledge:
                    continue
                percept.intent, percept.intent_confidence = intent, 0.86
                return
        if percept.entities.get("ticket_ids"):
            percept.intent, percept.intent_confidence = "track", 0.9
        elif len(percept.tokens) >= 4:
            percept.intent, percept.intent_confidence = "complaint", min(0.95, 0.55 + len(percept.tokens) * 0.03)
        else:
            percept.intent, percept.intent_confidence = "unclear", 0.3


# Intents an LLM may propose, mapped onto the agent's own vocabulary.
_AI_INTENT_MAP: Final = {"add_details": "complaint", "set_priority": "set_priority"}
_URGENCY_ORDER: Final = ("Low", "Medium", "High", "Critical")


@sensor
class LanguageSensor(Sensor):
    """LLM-powered understanding (Groq → Gemini), fused with the rule-based readings.

    * Skipped when the rules are already certain (button taps, exact commands) — saves latency and cost.
    * The rules' safety signals can only be *strengthened* by the model, never weakened.
    * Any provider failure leaves the rule-based percept untouched.
    """

    name = "language"
    CERTAIN: ClassVar[float] = 0.95

    def sense(self, percept: Percept, stimulus: Stimulus) -> None:
        from app.ai import get_ai

        ai = get_ai()
        if not percept.utterance or percept.intent_confidence >= self.CERTAIN or not ai.available:
            return
        context = percept.context
        categories = _active_categories()
        try:
            from app.services.learning_service import LearningService

            examples = LearningService.examples()
        except Exception:
            examples = []
        reading = ai.understand(percept.utterance, stage=context.get("stage", "idle"),
                                draft_summary=context.get("draft_summary"), categories=categories, examples=examples)
        if not reading:
            return
        percept.ai = reading
        percept.language = reading.get("language") or "en"
        intent = _AI_INTENT_MAP.get(reading["intent"], reading["intent"])
        rule_is_specific = percept.intent in {"track", "escalate"} and percept.entities.get("ticket_ids")
        if not rule_is_specific and reading["confidence"] >= 0.6:
            percept.intent, percept.intent_confidence = intent, reading["confidence"]
            if intent == "set_priority" and reading.get("priority"):
                percept.chosen_priority = reading["priority"]
        if reading.get("sentiment"):
            percept.sentiment = reading["sentiment"]
        if reading.get("distress"):
            percept.distress = True
        ai_priority = reading.get("priority")
        if ai_priority in _URGENCY_ORDER and _URGENCY_ORDER.index(ai_priority) > _URGENCY_ORDER.index(percept.urgency):
            percept.urgency = ai_priority
        if percept.distress:
            percept.urgency = "Critical"


def _active_categories() -> list[str]:
    try:
        from app.models import ComplaintCategory

        names = [c.name for c in ComplaintCategory.query.filter_by(is_active=True).order_by(ComplaintCategory.name)]
        return names or ["Administration"]
    except Exception:
        return ["Academic", "Hostel", "ICT", "Finance", "Security", "Maintenance", "Administration", "Health Services"]


# ── Pipeline ──────────────────────────────────────────────────────────────────

class SensorArray:
    """Runs every registered sensor and fuses the readings into one Percept."""

    def __init__(self, sensors: list[Sensor] | None = None) -> None:
        self.sensors = sensors or [cls() for cls in _SENSOR_REGISTRY]

    def perceive(self, stimulus: Stimulus, context: dict | None = None) -> Percept:
        utterance = (stimulus.utterance or "").strip()
        percept = Percept(utterance=utterance, normalized=_normalise(utterance), tokens=_tokens(utterance),
                          context=context or {})
        for unit in self.sensors:
            unit.sense(percept, stimulus)
        return percept

    @property
    def names(self) -> list[str]:
        return [unit.name for unit in self.sensors]


# ── Helpers shared with actuators ─────────────────────────────────────────────

def humanize(moment: datetime | None) -> str:
    if not moment:
        return "—"
    delta = utcnow() - moment
    seconds = int(delta.total_seconds())
    if seconds < 0:
        ahead = -seconds
        return f"in {ahead // 3600}h" if ahead < 86400 else f"in {ahead // 86400}d"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"
    return "just now"


def ticket_snapshot(complaint) -> dict:
    """Serialise a Complaint into the compact card format the UI renders."""
    return {
        "type": "ticket",
        "ticket_id": complaint.ticket_id,
        "title": complaint.title,
        "status": complaint.status,
        "priority": complaint.priority,
        "department": complaint.department,
        "category": complaint.category.name if complaint.category else "",
        "sla_due": complaint.sla_due_at.strftime("%d %b %Y, %H:%M") if complaint.sla_due_at else "",
        "sla_in": humanize(complaint.sla_due_at) if complaint.sla_due_at else "",
        "overdue": bool(complaint.is_overdue),
        "updated": humanize(complaint.updated_at),
    }


SensorFactory = Callable[[], SensorArray]
