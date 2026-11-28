"""Learning loop: staff category corrections continuously improve triage.

Each correction stores the complaint text and adds its distinctive terms as
evidence for the corrected category. The rules engine merges these learned
terms (once seen ``MIN_HITS`` times) and the LLM receives recent corrections
as few-shot examples.
"""
from __future__ import annotations

import re
import threading
import time
from collections import defaultdict

from app.extensions import db

MIN_HITS = 2
MAX_TERMS_PER_CORRECTION = 8
_EXTRA_STOP = {"there", "since", "about", "which", "would", "should", "still", "please", "today", "really",
               "because", "being", "after", "before", "where", "while", "these", "those", "every", "other"}


class LearningService:
    _cache: dict = {"at": 0.0, "keywords": None, "examples": None}
    _lock = threading.Lock()
    TTL = 60.0

    @staticmethod
    def _terms(text: str) -> list[str]:
        from app.chatbot.engine import STOPWORDS

        seen: list[str] = []
        for token in re.findall(r"[a-z]{4,}", (text or "").lower()):
            if token in STOPWORDS or token in _EXTRA_STOP or token in seen:
                continue
            seen.append(token)
            if len(seen) == MAX_TERMS_PER_CORRECTION:
                break
        return seen

    @classmethod
    def record_correction(cls, complaint, predicted: str | None, corrected: str, actor_id: int | None) -> None:
        from app.models import ClassificationFeedback, LearnedTerm

        db.session.add(ClassificationFeedback(complaint_id=complaint.id, actor_id=actor_id, text=complaint.description[:2000],
                                              predicted_category=predicted, corrected_category=corrected))
        for term in cls._terms(f"{complaint.title} {complaint.description}"):
            row = LearnedTerm.query.filter_by(category_name=corrected, term=term).first()
            if row:
                row.hits += 1
            else:
                db.session.add(LearnedTerm(category_name=corrected, term=term, hits=1))
        cls.invalidate()

    @classmethod
    def invalidate(cls) -> None:
        with cls._lock:
            cls._cache.update(at=0.0, keywords=None, examples=None)

    @classmethod
    def _refresh(cls) -> None:
        from app.models import ClassificationFeedback, LearnedTerm

        keywords: dict[str, list[str]] = defaultdict(list)
        for row in LearnedTerm.query.filter(LearnedTerm.hits >= MIN_HITS).order_by(LearnedTerm.hits.desc()).limit(500):
            keywords[row.category_name].append(row.term)
        examples = [(f.text[:180], f.corrected_category) for f in
                    ClassificationFeedback.query.order_by(ClassificationFeedback.created_at.desc()).limit(6)]
        cls._cache.update(at=time.monotonic(), keywords=dict(keywords), examples=examples)

    @classmethod
    def _get(cls, key: str):
        with cls._lock:
            if cls._cache[key] is None or time.monotonic() - cls._cache["at"] > cls.TTL:
                try:
                    cls._refresh()
                except Exception:  # outside an app context / table missing during first boot
                    return {} if key == "keywords" else []
            return cls._cache[key]

    @classmethod
    def keywords(cls) -> dict[str, list[str]]:
        return cls._get("keywords") or {}

    @classmethod
    def examples(cls) -> list[tuple[str, str]]:
        return cls._get("examples") or []
