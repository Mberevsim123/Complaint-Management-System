"""Atlas — the ComplaintAI service agent.

A layered intelligent agent built on the classic *perceive → deliberate → act*
cycle:

    ┌──────────────┐   Percept   ┌──────────────────────────────┐   Actions   ┌──────────────┐
    │   Sensors    │ ──────────▶ │ Cognition (layered policy)   │ ──────────▶ │  Actuators   │
    │ lexical      │             │  • reactive  – handle now    │             │ reply        │
    │ intent       │             │  • proactive – pursue goals  │             │ ticket       │
    │ entity       │             │  • social    – tone, empathy │             │ escalation   │
    │ affect       │             └──────────────────────────────┘             │ lookup       │
    │ context (DB) │                         ▲                                │ notify       │
    │ temporal     │                         │ WorkingMemory (session)        └──────────────┘
    │ knowledge    │ ────────────────────────┘
    └──────────────┘

Public surface is intentionally tiny: build an agent with :func:`build_agent`
and call ``step`` (per message) or ``briefing`` (proactive opener).
"""
from app.agent.core import ComplaintAgent, build_agent
from app.agent.percepts import Percept, Stimulus

__all__ = ["ComplaintAgent", "Percept", "Stimulus", "build_agent"]
