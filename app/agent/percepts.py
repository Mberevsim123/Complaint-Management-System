"""Value objects that flow through the agent cycle.

Everything here is a plain, typed, mostly-immutable data carrier so each stage
of the pipeline can be unit-tested in isolation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Stimulus:
    """Raw input reaching the agent from the outside world."""

    user_id: int
    full_name: str
    utterance: str = ""

    @property
    def first_name(self) -> str:
        return (self.full_name or "there").split()[0]


@dataclass(slots=True)
class Environment:
    """What the context sensors observed about the user's world."""

    open_tickets: list[dict[str, Any]] = field(default_factory=list)
    overdue: list[dict[str, Any]] = field(default_factory=list)
    recently_updated: list[dict[str, Any]] = field(default_factory=list)
    unread: int = 0
    daypart: str = "day"


@dataclass(slots=True)
class Percept:
    """The fused output of every sensor for a single turn."""

    utterance: str
    normalized: str
    tokens: list[str]
    intent: str = "unclear"
    intent_confidence: float = 0.0
    entities: dict[str, list[str]] = field(default_factory=dict)
    sentiment: str = "Neutral"
    urgency: str = "Medium"
    distress: bool = False
    knowledge: list[dict[str, str]] = field(default_factory=list)
    environment: Environment = field(default_factory=Environment)
    context: dict[str, Any] = field(default_factory=dict)      # stage / draft supplied by cognition
    ai: dict[str, Any] | None = None                          # LLM reading (None = rules only)
    language: str = "en"
    chosen_priority: str | None = None

    def summary(self) -> dict[str, Any]:
        """Compact, UI-safe view used in the agent trace."""
        return {
            "intent": self.intent,
            "confidence": round(self.intent_confidence, 2),
            "entities": {k: v for k, v in self.entities.items() if v},
            "sentiment": self.sentiment,
            "urgency": self.urgency,
            "distress": self.distress,
            "knowledge_hits": len(self.knowledge),
            "open_tickets": len(self.environment.open_tickets),
            "overdue": len(self.environment.overdue),
            "language": self.language,
            "ai": dict(self.ai.get("_meta") or {}) if self.ai else None,
        }


@dataclass(slots=True)
class Action:
    """An instruction for one actuator."""

    actuator: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AgentResponse:
    """Everything the UI needs to render one agent turn."""

    reply: str
    stage: str = "idle"
    done: bool = False
    mood: str = "neutral"
    ticket_id: str | None = None
    quick_replies: list[str] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)
    analysis: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # Flatten the analysis for backwards compatibility with the v1 widget/API.
        data.update({k: v for k, v in self.analysis.items() if k not in data})
        return data
