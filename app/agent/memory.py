"""WorkingMemory — the agent's short-term memory, backed by the Flask session.

The session is a signed cookie (~4 KB), so everything stored here is kept small
and bounded on purpose.
"""
from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any, Final

MAX_DESCRIPTION: Final = 1500
MAX_OFFERED: Final = 10


class Stage:
    IDLE: Final = "idle"
    PROBING: Final = "probing"              # asking a targeted follow-up question
    AWAITING_PRIORITY: Final = "awaiting_priority"
    AWAITING_DETAILS: Final = "awaiting_details"
    CONFIRMING: Final = "confirming"
    ESCALATION_OFFER: Final = "escalation_offer"

    DRAFTING: Final = frozenset({PROBING, AWAITING_PRIORITY, AWAITING_DETAILS, CONFIRMING})


class WorkingMemory:
    def __init__(self, store: MutableMapping[str, Any]) -> None:
        self.store = store
        store.setdefault("stage", Stage.IDLE)
        store.setdefault("turns", 0)
        store.setdefault("offered", [])

    # ── stage & bookkeeping ──
    @property
    def stage(self) -> str:
        return self.store["stage"]

    @stage.setter
    def stage(self, value: str) -> None:
        self.store["stage"] = value

    @property
    def turns(self) -> int:
        return self.store["turns"]

    def tick(self) -> int:
        self.store["turns"] += 1
        return self.store["turns"]

    # ── complaint draft ──
    @property
    def draft(self) -> dict[str, Any] | None:
        return self.store.get("draft")

    @property
    def drafting(self) -> bool:
        return bool(self.draft) and self.stage in Stage.DRAFTING

    def start_draft(self, text: str, analysis: dict[str, Any]) -> dict[str, Any]:
        self.store["draft"] = {"description": text[:MAX_DESCRIPTION], "probed": False, **_lean(analysis)}
        return self.store["draft"]

    def extend_draft(self, text: str, analysis_fn) -> dict[str, Any]:
        draft = self.draft or {}
        combined = f"{draft.get('description', '')} {text}".strip()[:MAX_DESCRIPTION]
        keep_priority = draft.get("priority_locked") and draft.get("priority")
        draft.update({"description": combined, **_lean(analysis_fn(combined, None))})
        if keep_priority:
            draft["priority"] = keep_priority
        self.store["draft"] = draft
        return draft

    def set_priority(self, priority: str) -> None:
        if self.draft is not None:
            self.draft.update({"priority": priority, "priority_locked": True})

    # ── proactive offers (don't nag about the same ticket twice per session) ──
    def was_offered(self, ticket_id: str) -> bool:
        return ticket_id in self.store["offered"]

    def mark_offered(self, ticket_id: str) -> None:
        self.store["offered"] = (self.store["offered"] + [ticket_id])[-MAX_OFFERED:]

    @property
    def pending_ticket(self) -> str | None:
        return self.store.get("pending_ticket")

    @pending_ticket.setter
    def pending_ticket(self, ticket_id: str | None) -> None:
        self.store["pending_ticket"] = ticket_id

    def reset(self) -> None:
        offered, turns = self.store.get("offered", []), self.store.get("turns", 0)
        self.store.clear()
        self.store.update({"stage": Stage.IDLE, "turns": turns, "offered": offered})


def _lean(analysis: dict[str, Any]) -> dict[str, Any]:
    """Keep only the analysis fields worth carrying between turns."""
    keys = ("category", "priority", "sentiment", "confidence", "matched_terms", "summary", "title", "rationale", "source")
    return {k: analysis[k] for k in keys if k in analysis}
