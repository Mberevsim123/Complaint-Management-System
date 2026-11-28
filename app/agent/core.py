"""Cognition — the agent's layered decision policy.

One turn of the agent cycle::

    percept  = sensors.perceive(stimulus)          # SENSE
    reflexes(percept)                               # reactive  · safety first
    stage_policy(percept) or intent_policy(percept) # reactive  · answer what was asked
    proactive(percept)                              # proactive · pursue goals unprompted
    (social framing is woven through every reply)   # social    · empathy, names, tone
    actuators.actuate(...)                          # ACT

The agent holds goals of its own — *no ticket silently breaches its SLA*,
*no draft is left forgotten*, *no duplicate complaints* — and pursues them even
when the user did not ask.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from difflib import SequenceMatcher
from typing import Any, Final

from app.agent import actuators
from app.agent.memory import Stage, WorkingMemory
from app.agent.percepts import AgentResponse, Percept, Stimulus
from app.agent.sensors import SensorArray, extract_entities, humanize, ticket_snapshot
from app.chatbot.engine import PRIORITY_WORDS, _normalise, classify_text
from app.services.complaint_service import SLA_HOURS, department_for
from app.utils.time import utcnow

log = logging.getLogger(__name__)

AGENT_NAME: Final = "Atlas"

# Intents that may interrupt a draft without being swallowed as complaint text.
INTERRUPTS: Final = frozenset({"greeting", "farewell", "gratitude", "wellbeing", "identity", "capabilities",
                               "track", "list_tickets", "escalate", "faq", "question", "smalltalk"})
PRIORITY_ORDER: Final = ("Low", "Medium", "High", "Critical")
_TICKET_ID = re.compile(r"\bCMP-\d{4}-\d{6}\b", re.I)
SOCIAL_OPENERS: Final = frozenset({"greeting", "gratitude", "wellbeing", "capabilities", "no_context", "list_tickets"})

EXAMPLES: Final = ("My hostel room has no water since Monday",
                   "My fee payment is not reflecting on the portal",
                   "My tickets")
PRIORITY_CHIPS: Final = ("Use suggested", "Low", "Medium", "High", "Critical")

# Category → (entity keys that satisfy the slot, targeted follow-up question)
SLOTS: Final[dict[str, tuple[tuple[str, ...] | None, str]]] = {
    "Hostel": (("rooms", "blocks", "hostels"), "Which **hostel, block and room number** is affected?"),
    "Maintenance": (("rooms", "blocks", "hostels", "places"), "Where exactly is the fault — **building, block or room**?"),
    "Finance": (("references", "amounts"), "Do you have the **payment reference (RRR / transaction ID)** or the amount paid? It speeds up verification."),
    "Academic": (("course_codes",), "Which **course code** and session/semester does this concern?"),
    "Security": (("places", "dates", "hostels", "rooms"), "**Where and roughly when** did this happen?"),
    "Health Services": (("places", "dates", "hostels", "rooms"), "Where are you now, and **when did this start**?"),
    "ICT": (None, "What exactly happens — **any error message**, and on which page or service?"),
}

EMPATHY: Final = {
    "Very Negative": ("I'm really sorry you're dealing with this — that sounds genuinely frustrating.",
                      "That sounds stressful, and I'm sorry it happened. Let's get it sorted properly."),
    "Negative": ("I understand how inconvenient this is.",
                 "Thanks for flagging this — I know it's a hassle.",
                 "Sorry about the trouble — let's get the right people on it."),
}


class Plan:
    """Mutable builder that accumulates one turn's output across all layers."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.chips: list[str] = []
        self.cards: list[dict[str, Any]] = []
        self.layers: list[str] = []
        self.actions: list[str] = []
        self.mood = "neutral"
        self.done = False
        self.ticket_id: str | None = None

    def say(self, *lines: str) -> Plan:
        self.lines.extend(line for line in lines if line)
        return self

    def offer(self, *chips: str) -> Plan:
        self.chips.extend(c for c in chips if c and c not in self.chips)
        return self

    def show(self, *cards: dict[str, Any]) -> Plan:
        self.cards.extend(cards)
        return self

    def via(self, layer: str) -> Plan:
        if layer not in self.layers:
            self.layers.append(layer)
        return self


class ComplaintAgent:
    """A reactive, proactive and social service agent for complaint handling."""

    name = AGENT_NAME

    def __init__(self, sensors: SensorArray | None = None,
                 classifier: Callable[[str], dict[str, Any]] = classify_text) -> None:
        self.sensors = sensors or SensorArray()
        self.classify = classifier
        self._intent_handlers: dict[str, Callable[[Percept, Plan, WorkingMemory, Stimulus], None]] = {
            "greeting": self._greet, "farewell": self._farewell, "gratitude": self._thank,
            "wellbeing": self._wellbeing, "identity": self._identity, "capabilities": self._capabilities,
            "track": self._track, "list_tickets": self._list, "escalate": self._escalate, "faq": self._faq,
            "question": self._answer, "smalltalk": self._smalltalk,
            "complaint": self._begin_complaint, "unclear": self._clarify,
        }

    # ══ Public API ═══════════════════════════════════════════════════════════

    def step(self, stimulus: Stimulus, store: dict[str, Any]) -> AgentResponse:
        """Run one full perceive → deliberate → act cycle for a user message."""
        memory, plan = WorkingMemory(store), Plan()
        memory.tick()
        draft = memory.draft if memory.drafting else None
        percept = self.sensors.perceive(stimulus, {"stage": memory.stage, "draft": draft,
                                                   "draft_summary": (draft or {}).get("summary")})

        if not percept.utterance:
            plan.say("I'm listening — describe the issue in your own words and I'll take it from there.")
        else:
            self._reflexes(percept, plan, memory)
            if not self._stage_policy(percept, plan, memory, stimulus):
                handler = self._intent_handlers.get(percept.intent, self._no_context)
                handler(percept, plan, memory, stimulus)
            self._proactive(percept, plan, memory, stimulus)

        response = self._compose(plan, percept, memory)
        ai_meta = (percept.ai or {}).get("_meta") or {}
        self._act(plan, stimulus, "memory.log", {"reply": response.reply, "intent": percept.intent,
                                                 "provider": ai_meta.get("provider"), "latency_ms": ai_meta.get("latency_ms")})
        response.trace["actuators"] = plan.actions
        from app.core import metrics

        metrics.AGENT_TURNS.labels(metrics.safe_label(percept.intent), metrics.safe_label(response.trace.get("engine"))).inc()
        return response

    def briefing(self, stimulus: Stimulus, store: dict[str, Any]) -> AgentResponse:
        """Proactive opener: scan the environment and speak first."""
        memory, plan = WorkingMemory(store), Plan()
        percept = self.sensors.perceive(Stimulus(stimulus.user_id, stimulus.full_name, ""))
        env = percept.environment
        plan.via("social").say(f"Good {env.daypart}, {stimulus.first_name}. I'm **{self.name}**, your complaint service agent.")

        if memory.drafting:
            plan.via("proactive").say(f"You have an unfinished draft: *{memory.draft.get('summary', '')}*. Shall we pick up where we left off?")
            plan.offer("Submit", "Add more details", "Discard draft")
        else:
            briefed = self._situational_awareness(percept, plan, memory)
            if not briefed:
                plan.say("Describe any issue in your own words — I'll classify it, route it to the right department and keep track of it for you.")
            plan.offer(*EXAMPLES[:2], "My tickets", "What can you do?")
        return self._compose(plan, percept, memory)

    # ══ Reactive layer ═══════════════════════════════════════════════════════

    def _reflexes(self, p: Percept, plan: Plan, m: WorkingMemory) -> None:
        """Hard-wired responses that pre-empt everything else."""
        if p.distress:
            plan.via("reactive").say("**Your safety comes first.** If anyone is in immediate danger, contact campus "
                                     "security or emergency services right now — don't wait on this ticket.")
            plan.mood = "urgent"

    def _stage_policy(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> bool:
        """Interpret the message in light of the conversation stage. True = handled."""
        intent, stage = p.intent, m.stage

        if intent == "restart":
            m.reset()
            plan.via("reactive").say("Fresh start. What would you like to report?").offer(*EXAMPLES)
            return True
        if intent == "cancel":
            had_work = m.drafting or stage != Stage.IDLE
            m.reset()
            plan.via("reactive").say("Done — I've discarded that draft. Nothing was submitted." if had_work
                                     else "There's nothing in progress to cancel. How can I help?")
            return True

        if stage == Stage.ESCALATION_OFFER:
            ticket_id, m.pending_ticket, m.stage = m.pending_ticket, None, Stage.IDLE
            if intent == "affirm" and ticket_id:
                self._escalate_ticket(ticket_id, plan, s, "Accepted the assistant's proactive escalation offer")
                return True
            if intent in {"deny", "skip"}:
                plan.via("social").say("No problem — I'll keep watching it and let you know when anything changes.")
                return True
            return False  # any other message: drop the offer and handle normally

        if stage not in Stage.DRAFTING or not m.draft:
            if stage in Stage.DRAFTING:
                m.reset()
            return False
        if intent in INTERRUPTS:
            return False
        if self._is_separate_issue(p, m):
            self._queue_separate_issue(p, plan, m, s)
            return True

        plan.via("reactive")
        priority = PRIORITY_WORDS.get(p.normalized) or p.chosen_priority

        if stage == Stage.PROBING:
            m.draft["probed"] = True
            if priority:
                m.set_priority(priority)
                return self._confirm(plan, m, s) or True
            if intent not in {"skip", "deny", "affirm"}:
                self._extend(p, plan, m)
                plan.say("Thanks — that detail helps the team act faster.")
            self._ask_priority(plan, m)
            return True

        if stage == Stage.AWAITING_PRIORITY:
            if priority:
                m.set_priority(priority)
            elif intent in {"affirm", "skip"}:
                m.set_priority(m.draft.get("priority", "Medium"))
            elif intent == "more_details":
                m.stage = Stage.AWAITING_DETAILS
                plan.say("Sure — type the extra details and I'll add them to the report.")
                return True
            elif intent == "deny":
                plan.say("Which level fits best?").offer(*PRIORITY_CHIPS)
                return True
            else:
                self._extend(p, plan, m)
            self._confirm(plan, m, s)
            return True

        if stage == Stage.AWAITING_DETAILS:
            if intent not in {"skip", "deny"}:
                self._extend(p, plan, m)
            self._confirm(plan, m, s)
            return True

        # Stage.CONFIRMING
        if intent == "affirm":
            self._submit(plan, m, s)
        elif intent == "deny":
            plan.via("social").say("No problem — nothing has been submitted. You can add details, change the "
                                   "priority, or discard the draft.").offer("Add more details", *PRIORITY_CHIPS[1:], "Discard draft")
        elif intent == "more_details":
            m.stage = Stage.AWAITING_DETAILS
            plan.say("Of course — what else should the team know?")
        else:
            if priority:
                m.set_priority(priority)
            elif intent != "skip":
                self._extend(p, plan, m)
            self._confirm(plan, m, s)
        return True

    # ── complaint drafting ──

    def _begin_complaint(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        analysis = self._triage(p.utterance, p.ai)
        if p.distress:
            analysis["priority"] = "Critical"
        draft = m.start_draft(p.utterance, analysis)
        self._empathise(p, plan, m)
        plan.via("reactive").say(f"I've analysed your report — it belongs with **{department_for(draft['category'])}**.")
        plan.show(self._analysis_card(draft))
        if p.knowledge and not p.distress:
            plan.show({"type": "tip", "title": p.knowledge[0]["title"], "body": p.knowledge[0]["solution"]})

        question = self._missing_slot(draft)
        if question and not p.distress:
            m.stage = Stage.PROBING
            plan.via("proactive").say(question).offer("Skip")
        else:
            m.draft["probed"] = True
            self._ask_priority(plan, m)

    def _extend(self, p: Percept, plan: Plan, m: WorkingMemory) -> None:
        before = m.draft.get("category")
        draft = m.extend_draft(p.utterance, self._triage)
        if p.distress and not draft.get("priority_locked"):
            draft["priority"] = "Critical"
        if draft.get("category") != before:
            plan.say(f"With that detail, this now looks like a **{draft['category']}** issue — I've re-routed it.")

    def _ask_priority(self, plan: Plan, m: WorkingMemory) -> None:
        m.stage = Stage.AWAITING_PRIORITY
        suggested = m.draft.get("priority", "Medium")
        plan.say(f"Suggested priority: **{suggested}** (response target {SLA_HOURS.get(suggested, 72)}h). "
                 "Keep it, or pick another level.")
        plan.offer(*PRIORITY_CHIPS, "Add more details")

    def _confirm(self, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        m.stage = Stage.CONFIRMING
        draft = m.draft
        plan.say("Here's your complaint, ready to file:").show(self._analysis_card(draft, final=True))
        twin = self._find_duplicate(s, draft)
        if twin:
            plan.via("proactive").say(f"Heads-up: this looks similar to **{twin['ticket_id']}** ({twin['status']}, "
                                      f"updated {twin['updated']}). Submit anyway, or check that ticket first.")
            plan.offer("Submit", f"Track {twin['ticket_id']}", "Discard draft")
        else:
            plan.say("Reply **Submit** to file it, or add anything else first.")
            plan.offer("Submit", "Add more details", "Discard draft")

    def _submit(self, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        result = self._act(plan, s, "ticket.create", dict(m.draft))
        ticket = result["ticket"]
        queued = m.store.get("queued")
        m.reset()
        plan.done, plan.ticket_id, plan.mood = True, ticket["ticket_id"], "celebratory"
        plan.via("social").say(
            f"All set, {s.first_name}! Ticket **{ticket['ticket_id']}** is filed and routed to **{ticket['department']}**.",
            f"Response target: **{ticket['sla_due']}** ({ticket['sla_in']}). I'll surface staff updates here — "
            "ask me for its status any time.",
        ).show(ticket).offer(f"Track {ticket['ticket_id']}", "My tickets", "New complaint")
        if queued:  # proactive: pick up the second issue the user mentioned mid-draft
            plan.chips.clear()
            plan.via("proactive").say("Now, the other issue you mentioned:")
            follow_up = self.sensors.perceive(Stimulus(s.user_id, s.full_name, queued), {"stage": Stage.IDLE})
            self._begin_complaint(follow_up, plan, m, s)

    # ── multi-issue handling ──

    @staticmethod
    def _is_separate_issue(p: Percept, m: WorkingMemory) -> bool:
        """The LLM distinguishes 'add_details' from a brand-new 'complaint' about a different category."""
        reading = p.ai or {}
        return (m.stage != Stage.AWAITING_DETAILS and reading.get("intent") == "complaint"
                and reading.get("confidence", 0) >= 0.75 and bool(reading.get("category"))
                and reading.get("category") != (m.draft or {}).get("category") and not m.store.get("queued"))

    def _queue_separate_issue(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        m.store["queued"] = p.utterance[:1000]
        plan.via("proactive").say(
            f"That sounds like a separate **{p.ai['category']}** issue — I've noted it and will open it right after "
            f"we file *{m.draft.get('summary', 'this one')}*.")
        if m.stage == Stage.CONFIRMING:
            plan.say("Reply **Submit** to file the current one.").offer("Submit", "Add more details", "Discard draft")
        elif m.stage == Stage.AWAITING_PRIORITY:
            self._ask_priority(plan, m)
        else:
            question = self._missing_slot({**m.draft, "probed": False})
            plan.say(question or "Anything else to add to the current report?").offer("Skip")

    # ── ticket intents ──

    def _track(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("reactive")
        ids = p.entities.get("ticket_ids", [])
        if not ids:
            open_tickets = p.environment.open_tickets
            if not open_tickets:
                plan.say("You don't have any open tickets right now. Want to report something new?").offer(*EXAMPLES[:2])
                return
            plan.say(f"You have **{len(open_tickets)}** open ticket{'s' if len(open_tickets) != 1 else ''}. The most recent:")
            plan.show(*open_tickets[:3])
            return
        result = self._act(plan, s, "ticket.lookup", {"ticket_ids": ids})
        for card in result["tickets"]:
            line = f"**{card['ticket_id']}** is **{card['status']}** with {card['department']} — priority {card['priority']}."
            if card["status"] not in {"Resolved", "Closed"} and card["sla_due"]:
                line += (f" ⚠ It passed its response deadline ({card['sla_due']})." if card["overdue"]
                         else f" Response due {card['sla_in']}.")
            plan.say(line).show(card)
            if card["overdue"] and not m.was_offered(card["ticket_id"]):
                self._offer_escalation(card, plan, m, already_explained=True)
        for missing in result["missing"]:
            plan.say(f"I couldn't find **{missing}** on your account — please double-check the ID.")

    def _list(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        result = self._act(plan.via("reactive"), s, "ticket.list", {"limit": 5})
        if not result["ok"]:
            plan.say("You haven't filed any complaints yet. Describe an issue and I'll handle the rest.").offer(*EXAMPLES[:2])
            return
        open_n = len(p.environment.open_tickets)
        plan.say(f"Here are your latest tickets — **{open_n}** still open.").show(*result["tickets"])

    def _escalate(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("reactive")
        ids = p.entities.get("ticket_ids", [])
        env = p.environment
        if not ids and m.drafting:
            ladder = actuators.PRIORITY_LADDER
            current = m.draft.get("priority", "Medium")
            raised = ladder[min(ladder.index(current) + 1 if current in ladder else 2, len(ladder) - 1)]
            m.set_priority(raised)
            plan.say(f"Understood — I've raised your draft to **{raised}** priority.")
            return
        target = ids[0] if ids else (env.overdue[0]["ticket_id"] if len(env.overdue) == 1
                                     else env.open_tickets[0]["ticket_id"] if len(env.open_tickets) == 1 else None)
        if target:
            self._escalate_ticket(target, plan, s, p.utterance)
        elif env.open_tickets:
            plan.say("Which ticket should I escalate?").offer(*(f"Escalate {t['ticket_id']}" for t in env.open_tickets[:3]))
        else:
            plan.say("You don't have any open tickets to escalate. Tell me what's wrong and I'll file it with the right priority.")

    def _escalate_ticket(self, ticket_id: str, plan: Plan, s: Stimulus, reason: str) -> None:
        result = self._act(plan, s, "ticket.escalate", {"ticket_id": ticket_id, "reason": reason})
        if result["ok"]:
            t = result["ticket"]
            plan.mood = "urgent"
            plan.say(f"Escalated. **{ticket_id}** moved from {result['previous']} to **{t['priority']}**, and every "
                     "administrator has been alerted. You'll see their response in the ticket timeline.").show(t)
        elif result["reason"] == "cooldown":
            plan.say(f"**{ticket_id}** was already escalated in the last 24 hours — the admin team has it flagged. "
                     "I'll let you know the moment they respond.")
        elif result["reason"] == "closed":
            plan.say(f"**{ticket_id}** is already {result['ticket']['status'].lower()}. If the problem is back, "
                     "describe it and I'll open a fresh ticket.")
        else:
            plan.say(f"I couldn't find **{ticket_id}** on your account — please double-check the ID.")

    # ── social intents ──

    def _greet(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say(f"Good {p.environment.daypart}, {s.first_name}! How can I help today?")
        if not m.drafting:
            plan.offer(*EXAMPLES)

    def _farewell(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say(f"Take care, {s.first_name}. I'll keep watch over your tickets and brief you next time.")

    def _thank(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say(f"You're very welcome, {s.first_name}! Anything else I can sort out for you?")

    def _wellbeing(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say("Running smoothly, thanks for asking! How are things on your side — anything I can help fix?")

    def _identity(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say(
            f"I'm **{self.name}**, the ComplaintAI service agent. I perceive what you tell me — plus your ticket "
            "history, deadlines and staff updates — and act on it: filing complaints, routing them to the right "
            "department, tracking progress and escalating when deadlines slip.",
            "I'm an AI; a human team reviews and resolves every ticket.")

    def _capabilities(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say(
            "Here's what I can do:",
            "• **File complaints** — describe the issue naturally; I classify, prioritise and route it\n"
            "• **Track tickets** — ask “status of CMP-2026-123456” or “my tickets”\n"
            "• **Escalate** — I'll flag overdue tickets to administrators\n"
            "• **Self-help** — I suggest knowledge-base fixes before you file\n"
            "• Type **restart** or **cancel** any time").offer(*EXAMPLES)

    def _faq(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        if self._grounded_answer(p, plan, s):
            return
        top = p.knowledge[0]
        plan.via("reactive").say("This may solve it straight away:").show({"type": "tip", "title": top["title"], "body": top["solution"]})
        plan.say("If it doesn't, describe what's happening and I'll file a complaint for you.")

    def _answer(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        """Open questions about the service — answered by the LLM, grounded in KB + the user's own facts."""
        if self._grounded_answer(p, plan, s):
            return
        if p.knowledge:
            return self._faq(p, plan, m, s)
        self._capabilities(p, plan, m, s)

    def _smalltalk(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        from app.ai import get_ai

        result = get_ai().converse(p.utterance, first_name=s.first_name, language=p.language)
        if result:
            plan.via("social").say(result["reply"]).offer(*EXAMPLES[:2], "My tickets")
            return
        self._no_context(p, plan, m, s)

    def _grounded_answer(self, p: Percept, plan: Plan, s: Stimulus) -> bool:
        from app.ai import get_ai

        ai = get_ai()
        if not ai.available:
            return False
        knowledge = list(p.knowledge)
        try:
            from app.models import KnowledgeBaseArticle

            titles = {k["title"] for k in knowledge}
            knowledge += [{"title": a.title, "solution": a.solution} for a in
                          KnowledgeBaseArticle.query.filter_by(is_active=True).limit(8) if a.title not in titles]
        except Exception:
            log.debug("non-fatal lookup failed", exc_info=True)
        env = p.environment
        facts = {
            "user_first_name": s.first_name,
            "response_targets_hours": SLA_HOURS,
            "previously_filed_open_tickets": [{k: t[k] for k in ("ticket_id", "title", "status", "priority", "department", "sla_due")}
                                              for t in env.open_tickets[:5]],
            "statuses": "Pending → Under Review → In Progress → (Awaiting User pauses the SLA) → Resolved/Closed; "
                        "resolved tickets can be reopened within 14 days and rated 1-5.",
            "channels": "Complaints can be filed here in chat, or via 'Submit Complaint' with attachments (JPG, PNG, PDF, DOC, DOCX).",
        }
        draft = p.context.get("draft")
        if draft:
            priority = draft.get("priority", "Medium")
            facts["complaint_being_drafted_now"] = {
                "summary": draft.get("summary"), "category": draft.get("category"),
                "department": department_for(draft.get("category", "")), "suggested_priority": priority,
                "response_target_hours": SLA_HOURS.get(priority, 72),
                "note": "The user is in the middle of filing this; it is not submitted yet. They can reply Submit.",
            }
        result = ai.answer(p.utterance, knowledge=knowledge, facts=facts, language=p.language)
        if not result:
            return False
        own_ids = {t["ticket_id"] for t in env.open_tickets}
        text = _TICKET_ID.sub(lambda mt: mt.group(0) if mt.group(0).upper() in own_ids else "[ticket]", result["answer"])
        plan.via("reactive").say(text)
        if result.get("suggest_filing"):
            plan.offer(*EXAMPLES[:2])
        plan.offer("My tickets", "What can you do?")
        return True

    def _clarify(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say("Could you tell me a little more? A sentence or two about **what** is wrong and "
                               "**where** helps me route it correctly.").offer(*EXAMPLES)

    def _no_context(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        plan.via("social").say("Happy to help — what would you like to do?").offer(*EXAMPLES)

    # ══ Proactive layer ══════════════════════════════════════════════════════

    def _proactive(self, p: Percept, plan: Plan, m: WorkingMemory, s: Stimulus) -> None:
        if plan.done:
            return
        if m.drafting and p.intent in INTERRUPTS:
            plan.via("proactive").say(f"By the way, your draft about *{m.draft.get('summary', 'your issue')}* is still "
                                      "open — reply **Submit** to file it or **Discard draft** to drop it.")
            plan.offer("Submit", "Discard draft")
        elif m.stage == Stage.IDLE and p.intent in SOCIAL_OPENERS | {"affirm", "deny", "skip", "more_details", "set_priority"}:
            self._situational_awareness(p, plan, m)

    def _situational_awareness(self, p: Percept, plan: Plan, m: WorkingMemory) -> bool:
        """Report fresh staff updates and offer to escalate overdue tickets."""
        env, acted = p.environment, False
        for update in env.recently_updated[:2]:
            plan.via("proactive").say(f"Update on **{update['ticket_id']}**: {update['event']} ({update['when']}).")
            acted = True
        overdue = next((t for t in env.overdue if not m.was_offered(t["ticket_id"])), None)
        if overdue:
            self._offer_escalation(overdue, plan, m)
            acted = True
        return acted

    def _offer_escalation(self, ticket: dict[str, Any], plan: Plan, m: WorkingMemory, already_explained: bool = False) -> None:
        m.mark_offered(ticket["ticket_id"])
        m.stage, m.pending_ticket = Stage.ESCALATION_OFFER, ticket["ticket_id"]
        lead = "" if already_explained else f"**{ticket['ticket_id']}** has passed its response deadline ({ticket['sla_due']}). "
        plan.via("proactive").say(f"{lead}Want me to escalate it to the admin team?").offer("Escalate it", "Not now")

    def _find_duplicate(self, s: Stimulus, draft: dict[str, Any]) -> dict[str, Any] | None:
        from app.models import Complaint

        since = utcnow() - timedelta(days=14)
        text = _normalise(draft.get("description", ""))[:400]
        candidates = (Complaint.query.filter(Complaint.user_id == s.user_id, Complaint.created_at >= since,
                                             Complaint.status.notin_(["Resolved", "Closed"]))
                      .order_by(Complaint.created_at.desc()).limit(15).all())
        for c in candidates:
            if SequenceMatcher(None, text, _normalise(c.description)[:400]).ratio() >= 0.6:
                return ticket_snapshot(c)
        return None

    # ══ Social layer helpers ═════════════════════════════════════════════════

    def _empathise(self, p: Percept, plan: Plan, m: WorkingMemory) -> None:
        phrases = EMPATHY.get(p.sentiment)
        if phrases and not p.distress:
            plan.via("social").say(phrases[m.turns % len(phrases)])
            plan.mood = "empathetic"

    # ══ Utilities ════════════════════════════════════════════════════════════

    @staticmethod
    def _missing_slot(draft: dict[str, Any]) -> str | None:
        keys, question = SLOTS.get(draft.get("category", ""), (None, ""))
        if not question or draft.get("probed"):
            return None
        description = draft.get("description", "")
        if keys is None:  # free-form slot: satisfied by a detailed description
            return None if len(description.split()) >= 14 or "error" in description.lower() else question
        found = extract_entities(description)
        return None if any(found.get(k) for k in keys) else question

    def _triage(self, text: str, hint: dict[str, Any] | None = None) -> dict[str, Any]:
        """Hybrid triage: rules always run; a valid LLM reading refines category, summary and title.

        Urgency is the *maximum* of both opinions — the model can raise priority, never lower it.
        """
        rules = self.classify(text)
        reading = hint if hint and hint.get("category") else None
        if reading is None:
            from app.ai import get_ai

            ai = get_ai()
            if ai.available:
                try:
                    from app.services.learning_service import LearningService

                    examples = LearningService.examples()
                except Exception:
                    examples = []
                from app.agent.sensors import _active_categories

                reading = ai.classify(text, _active_categories(), examples)
        if not reading:
            return {**rules, "source": "rules"}
        rule_p, ai_p = rules.get("priority", "Medium"), reading.get("priority") or "Medium"
        priority = max(rule_p, ai_p, key=lambda x: PRIORITY_ORDER.index(x) if x in PRIORITY_ORDER else 1)
        meta = reading.get("_meta") or {}
        return {
            **rules,
            "category": reading["category"],
            "priority": priority,
            "sentiment": reading.get("sentiment") or rules.get("sentiment"),
            "confidence": max(50, min(99, round(100 * reading.get("confidence", 0.8)))),
            "summary": reading.get("summary") or rules.get("summary"),
            "title": reading.get("title"),
            "rationale": reading.get("rationale"),
            "source": meta.get("provider", "ai"),
        }

    @staticmethod
    def _analysis_card(draft: dict[str, Any], final: bool = False) -> dict[str, Any]:
        priority = draft.get("priority", "Medium")
        return {
            "type": "analysis", "final": final,
            "rationale": draft.get("rationale"), "source": draft.get("source", "rules"),
            "category": draft.get("category"), "department": department_for(draft.get("category", "")),
            "confidence": draft.get("confidence", 0), "priority": priority,
            "sentiment": draft.get("sentiment"), "summary": draft.get("summary"),
            "signals": draft.get("matched_terms", []), "sla_hours": SLA_HOURS.get(priority, 72),
        }

    def _act(self, plan: Plan, s: Stimulus, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        plan.actions.append(name)
        return actuators.actuate(name, s, payload)

    def _compose(self, plan: Plan, p: Percept, m: WorkingMemory) -> AgentResponse:
        draft = m.draft or {}
        return AgentResponse(
            reply="\n\n".join(plan.lines),
            stage=m.stage, done=plan.done, mood=plan.mood, ticket_id=plan.ticket_id,
            quick_replies=plan.chips[:6], cards=plan.cards,
            analysis={k: draft[k] for k in ("category", "priority", "sentiment", "confidence", "summary") if k in draft},
            trace={"agent": self.name, "sensors": self.sensors.names, "percept": p.summary(),
                   "engine": ((p.ai or {}).get("_meta") or {}).get("provider") or draft.get("source") or "rules",
                   "layers": plan.layers or ["reactive"], "actuators": list(plan.actions)},
        )


def build_agent() -> ComplaintAgent:
    """Factory used by the API layer (single place to swap sensors/classifier)."""
    return ComplaintAgent()


__all__ = ["AGENT_NAME", "ComplaintAgent", "build_agent", "humanize"]
