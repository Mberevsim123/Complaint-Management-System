"""Level-2 NLP-enhanced complaint triage chatbot engine.

The chatbot remains local/offline for final-year project reliability, but it now
uses a stronger NLP-inspired pipeline instead of simple keyword checks only:

- text normalization and tokenization
- synonym expansion
- phrase and token matching
- fuzzy similarity matching
- weighted category scoring
- confidence percentage
- sentiment and urgency simulation
- auto-summary generation
- session-based conversational memory

This gives a more intelligent user experience without requiring paid API keys or
internet access during project defense.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from difflib import SequenceMatcher

log = logging.getLogger(__name__)

DEFAULT_CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "Academic": [
        "result", "lecturer", "course", "exam", "class", "assignment", "grade", "lecture", "timetable",
        "matriculation", "project", "supervisor", "attendance", "transcript", "carryover", "score",
    ],
    "Hostel": [
        "hostel", "room", "water", "toilet", "bed", "accommodation", "roommate", "bathroom", "bunk",
        "wardrobe", "kitchen", "tap", "electricity in hostel",
    ],
    "ICT": [
        "portal", "login", "password", "network", "wifi", "computer", "email", "server", "website", "dashboard",
        "system", "account", "app", "application", "error", "not opening", "reset password", "otp",
    ],
    "Finance": [
        "fee", "payment", "receipt", "invoice", "money", "bank", "school fees", "transaction", "remita",
        "clearance fee", "wallet", "debit", "refund", "paid", "payment not reflecting",
    ],
    "Security": [
        "theft", "fight", "threat", "attack", "unsafe", "harassment", "stolen", "robbery", "cult", "violence",
        "assault", "intimidation", "security", "missing item", "stole", "steal", "burglary", "break in",
        "broke into", "bully", "bullying", "harass",
    ],
    "Maintenance": [
        "light", "electric", "repair", "broken", "damage", "fan", "door", "window", "leakage", "plumbing",
        "chair", "desk", "socket", "bulb", "air conditioner", "ac", "maintenance", "projector", "spoilt",
        "faulty", "generator", "roof", "ceiling", "pipe", "burst",
    ],
    "Administration": [
        "office", "admin", "clearance", "registration", "document", "approval", "record", "id card",
        "certificate", "admission", "file", "signature", "form", "verification",
    ],
    "Health Services": [
        "clinic", "sick", "health", "medical", "nurse", "doctor", "hospital", "injury", "medicine", "treatment",
        "headache", "fever", "emergency ward", "ambulance",
    ],
}

SYNONYMS: dict[str, list[str]] = {
    "login": ["sign in", "signin", "cannot enter", "access", "log in"],
    "password": ["passcode", "pin", "reset", "forgot password"],
    "payment": ["paid", "pay", "debit", "transaction", "transfer", "receipt", "remita"],
    "portal": ["student portal", "school portal", "website", "dashboard", "online platform"],
    "hostel": ["accommodation", "lodge", "room", "hall of residence"],
    "water": ["tap", "borehole", "no water", "water supply"],
    "security": ["unsafe", "threat", "stolen", "robbery", "attack"],
    "repair": ["fix", "broken", "spoilt", "damaged", "not working"],
    "result": ["score", "grade", "marks", "transcript"],
    "medical": ["clinic", "sick", "hospital", "doctor", "nurse"],
}

STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "at", "for", "from", "is", "are", "was", "were",
    "be", "been", "being", "my", "me", "i", "we", "our", "it", "this", "that", "there", "their", "with",
    "please", "kindly", "want", "need", "have", "has", "had", "not", "can", "cannot", "cant", "could", "would",
}

GREETINGS = {"hi", "hello", "hey", "good morning", "good afternoon", "good evening", "good day"}
YES_WORDS = {"yes", "y", "submit", "ok", "okay", "correct", "confirm", "proceed"}
NO_WORDS = {"no", "n", "not yet", "cancel", "stop"}
MORE_DETAIL_WORDS = {"more", "more details", "details", "add more", "update", "change"}
PRIORITY_WORDS = {"low": "Low", "medium": "Medium", "normal": "Medium", "high": "High", "critical": "Critical", "urgent": "High", "emergency": "Critical"}

URGENT_WORDS = {
    "urgent", "emergency", "critical", "danger", "unsafe", "attack", "sick", "threat", "bleeding", "fire",
    "immediately", "serious", "risk", "injury", "harassment", "stolen", "robbery", "fight", "blocked",
    "stole", "theft", "scared", "harass", "threaten",
}

# Safety-related categories outrank routine ones when a report mixes both
# (e.g. "door lock broken AND laptop stolen" is a security incident first).
CATEGORY_WEIGHTS: dict[str, float] = {"Security": 2.2, "Health Services": 1.8}
# Security is only boosted for real incidents, not e.g. "the security door is broken".
INCIDENT_TERMS = {"theft", "stolen", "stole", "steal", "robbery", "attack", "assault", "threat", "harassment",
                  "harass", "fight", "violence", "burglary", "break in", "broke into", "cult", "intimidation",
                  "bully", "bullying", "unsafe"}
NEGATIVE_WORDS = {
    "bad", "angry", "pain", "frustrated", "terrible", "worried", "unsafe", "annoyed", "unhappy", "disappointed",
    "stress", "stressed", "suffering", "failed", "problem", "issue", "complaint", "delay", "blocked",
    "scared", "afraid", "upset", "horrible", "awful", "worst", "helpless", "furious", "fed up", "sad",
    "threat", "scary",
}
POSITIVE_WORDS = {"thanks", "thank", "good", "resolved", "fine", "okay", "ok", "helpful"}

SMART_SUGGESTIONS = [
    # Safety advice is listed first so it wins ties against routine tips.
    (("theft", "stole", "stolen", "steal", "robbery", "threat", "attack", "assault", "unsafe", "harass", "harassment"),
     "Because this may be safety-related, report to the nearest security office immediately while this ticket is also being logged."),
    (("password", "login", "portal", "account"), "Try confirming your matric/registration number and using the password reset option before resubmitting. If it still fails, the ICT unit should review your account."),
    (("payment", "receipt", "transaction", "school fees", "remita"), "Keep your payment receipt/transaction reference ready. The finance or ICT unit may need it for verification."),
    (("hostel", "water", "room", "toilet", "electricity"), "Mention your hostel name, room number, and how long the issue has been happening so the right unit can respond faster."),
    (("result", "score", "grade", "course"), "Include the course code, session/semester, and any evidence of registration or exam participation."),
]


def _normalise(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\s-]", " ", text)
    return re.sub(r"\s+", " ", text)


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{2,}", _normalise(text)) if t not in STOPWORDS]


def _ngrams(tokens: list[str], size: int) -> Iterable[str]:
    for idx in range(max(len(tokens) - size + 1, 0)):
        yield " ".join(tokens[idx:idx + size])


def _expanded_terms(text: str) -> list[str]:
    lower = _normalise(text)
    ordered = _tokens(lower)
    terms = set(ordered)
    terms.update(_ngrams(ordered, 2))  # bigrams must follow word order, not set order
    # One-way expansion: a related phrase implies its root concept ("spoilt" → "repair"),
    # but a root never injects every related word ("security" must not imply "attack").
    for root, related in SYNONYMS.items():
        if _count_words(lower, related):
            terms.add(root)
    return sorted(terms)


def _is_greeting(text: str) -> bool:
    lower = _normalise(text)
    return lower in GREETINGS or (len(lower.split()) <= 3 and any(g == lower for g in GREETINGS))


def _dynamic_category_keywords() -> dict[str, list[str]]:
    """Load active database categories and merge them with default keywords."""
    keywords = {name: words[:] for name, words in DEFAULT_CATEGORY_KEYWORDS.items()}
    try:
        from app.models import ComplaintCategory

        for category in ComplaintCategory.query.filter_by(is_active=True).all():
            name = category.name.strip()
            words = set(keywords.get(name, []))
            words.update(re.findall(r"[a-zA-Z]{3,}", name.lower()))
            if category.description:
                words.update(re.findall(r"[a-zA-Z]{3,}", category.description.lower()))
            keywords[name] = sorted(words)
    except Exception:
        log.debug("non-fatal lookup failed", exc_info=True)
    try:  # terms learned from staff corrections (see LearningService)
        from app.services.learning_service import LearningService

        for name, terms in LearningService.keywords().items():
            if name in keywords:
                keywords[name] = sorted(set(keywords[name]) | set(terms))
    except Exception:
        log.debug("non-fatal lookup failed", exc_info=True)
    return keywords


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _score_category(text: str, category_words: list[str]) -> tuple[float, list[str]]:
    lower = _normalise(text)
    terms = _expanded_terms(text)
    stems = {_stem(t) for t in terms if " " not in t}
    matched: list[str] = []
    score = 0.0

    for raw_word in category_words:
        word = _normalise(raw_word)
        if not word or len(word) < 2:
            continue
        if " " in word and word in lower:
            score += 4.0
            matched.append(raw_word)
            continue
        if word in terms:
            score += 2.3
            matched.append(raw_word)
            continue
        if " " not in word and (_stem(word) in stems
                                or (len(word) >= 5 and any(t.startswith(word) for t in terms if " " not in t))):
            score += 2.0  # inflected form: stole/stolen, threat/threatened
            matched.append(raw_word)
            continue
        if len(word) >= 5 and any(_similarity(word, term) >= 0.86 for term in terms):
            score += 1.2
            matched.append(raw_word)

    return score, matched[:6]


def _count_words(lower: str, vocabulary: Iterable[str]) -> int:
    """Count whole-word/phrase hits (avoids false hits like 'ok' inside 'broken')."""
    # Words of 4+ letters may carry a suffix ("threat" → "threatened"); short ones must match exactly.
    suffix = r"\w*"
    return sum(1 for w in vocabulary
               if re.search(r"\b" + re.escape(w) + (suffix if len(w) >= 4 else "") + r"\b", lower))


def _stem(word: str) -> str:
    """Very light suffix stripping so 'stole'/'stolen' or 'broke'/'broken' meet."""
    for suffix in ("ing", "ed", "en", "es", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _priority_score(text: str, sentiment: str) -> str:
    lower = _normalise(text)
    urgent_hits = _count_words(lower, URGENT_WORDS)
    exclamation_boost = text.count("!")
    if urgent_hits >= 2 or _count_words(lower, {"fire", "attack", "bleeding", "threat", "robbery"}):
        return "Critical"
    if urgent_hits == 1 or (sentiment in {"Negative", "Very Negative"} and len(text) > 130) or exclamation_boost >= 2:
        return "High"
    if len(text) > 220:
        return "High"
    return "Medium"


def _sentiment(text: str) -> str:
    lower = _normalise(text)
    negative = _count_words(lower, NEGATIVE_WORDS)
    positive = _count_words(lower, POSITIVE_WORDS)
    if negative >= positive + 2:
        return "Very Negative"
    if negative > positive:
        return "Negative"
    if positive > negative:
        return "Positive"
    return "Neutral"


def _make_summary(text: str) -> str:
    clean = re.sub(r"\s+", " ", text.strip())
    if len(clean) <= 180:
        return clean
    sentences = re.split(r"(?<=[.!?])\s+", clean)
    if sentences and len(sentences[0]) <= 180:
        return sentences[0]
    return clean[:177].rsplit(" ", 1)[0] + "..."


def _confidence(score: float, total_score: float, text: str) -> int:
    if score <= 0:
        return 45 if len(_tokens(text)) >= 6 else 35
    margin = score / max(total_score, 1)
    raw = 48 + (margin * 37) + min(score * 2.2, 15)
    return max(50, min(96, int(round(raw))))


def classify_text(text: str) -> dict:
    """Analyze complaint text and return category, priority, sentiment and confidence."""
    categories = _dynamic_category_keywords()
    scored: dict[str, tuple[float, list[str]]] = {}
    for category, words in categories.items():
        raw, terms = _score_category(text, words)
        weight = CATEGORY_WEIGHTS.get(category, 1.0)
        if category == "Security" and not INCIDENT_TERMS.intersection(terms):
            weight = 1.0
        scored[category] = (raw * weight, terms)

    category = max(scored, key=lambda name: scored[name][0]) if scored else "Administration"
    best_score, matched_terms = scored.get(category, (0.0, []))
    total_score = sum(score for score, _ in scored.values())

    if best_score <= 0:
        category = "Administration"
        matched_terms = ["general request"]

    sentiment = _sentiment(text)
    priority = _priority_score(text, sentiment)
    confidence = _confidence(best_score, total_score, text)

    return {
        "category": category,
        "priority": priority,
        "sentiment": sentiment,
        "confidence": confidence,
        "matched_terms": matched_terms,
        "summary": _make_summary(text),
    }


def _smart_suggestion(text: str) -> str:
    lower = _normalise(text)
    for keywords, suggestion in SMART_SUGGESTIONS:
        if _count_words(lower, keywords):
            return suggestion
    try:
        from app.models import KnowledgeBaseArticle
        for article in KnowledgeBaseArticle.query.filter_by(is_active=True).all():
            words = set(re.findall(r"[a-zA-Z]{3,}", f"{article.title} {article.keywords}".lower()))
            if any(word in lower for word in words):
                return article.solution
    except Exception:
        log.debug("non-fatal lookup failed", exc_info=True)
    return "Please provide clear evidence, location, date/time, and any reference number available so the responsible unit can act faster."


def _summary(memory: dict) -> str:
    terms = ", ".join(memory.get("matched_terms") or ["general request"])
    confidence = memory.get("confidence", 0)
    return (
        "Please confirm the complaint details below:\n"
        f"Category: {memory.get('category', 'Administration')} ({confidence}% confidence)\n"
        f"Priority: {memory.get('priority', 'Medium')}\n"
        f"Sentiment: {memory.get('sentiment', 'Neutral')}\n"
        f"Key signals: {terms}\n"
        f"AI Summary: {memory.get('summary') or memory.get('description', '')}\n\n"
        "Reply YES to submit, or type MORE DETAILS to add more information."
    )


def chatbot_reply(message: str, memory: dict) -> dict:
    """Return a professional bot response and update session memory in-place."""
    text = message.strip()
    lower = _normalise(text)

    if not text:
        return {"reply": "Please type your complaint so I can guide you properly.", "done": False}

    if lower in {"restart", "reset", "start over"}:
        memory.clear()
        memory["step"] = "collect_description"
        return {"reply": "No problem. Let us start again. Please describe the issue you want to report.", "done": False}

    step = memory.get("step", "collect_description")

    if _is_greeting(text) and step == "collect_description":
        memory["step"] = "collect_description"
        return {
            "reply": (
                "Hello, welcome to Advanced AI Smart Complaint Assistant. "
                "I can analyze your complaint, suggest a category, estimate urgency, summarize the issue, "
                "and generate a tracking ticket. Please describe the issue clearly."
            ),
            "done": False,
        }

    if step == "collect_description":
        if len(_tokens(text)) < 4:
            return {
                "reply": (
                    "I need a little more information to classify your complaint correctly. "
                    "For example: 'The hostel has no water supply since this morning' or "
                    "'My payment receipt is not reflecting on the school portal.'"
                ),
                "done": False,
            }
        analysis = classify_text(text)
        memory.update({"description": text, **analysis, "step": "collect_priority"})
        return {
            "reply": (
                f"I have analyzed your message using the Advanced NLP engine.\n\n"
                f"Detected category: {analysis['category']}\n"
                f"Confidence: {analysis['confidence']}%\n"
                f"Suggested priority: {analysis['priority']}\n"
                f"Detected sentiment: {analysis['sentiment']}\n"
                f"AI summary: {analysis['summary']}\n\n"
                f"Smart suggestion: {_smart_suggestion(text)}\n\n"
                "Please choose the urgency level: Low, Medium, High, or Critical. "
                "You can also type MORE DETAILS if you want to add more information."
            ),
            "done": False,
            **analysis,
        }

    if step == "collect_priority":
        if lower in MORE_DETAIL_WORDS:
            memory["step"] = "collect_more_details"
            return {"reply": "Sure. Please type the extra details you want to add to the complaint.", "done": False}
        selected_priority = PRIORITY_WORDS.get(lower)
        if selected_priority:
            memory["priority"] = selected_priority
            memory["step"] = "confirm"
            return {"reply": _summary(memory), "done": False, **memory}
        combined = f"{memory.get('description', '')} {text}".strip()
        analysis = classify_text(combined)
        memory.update({"description": combined, **analysis, "step": "confirm"})
        return {"reply": _summary(memory), "done": False, **analysis}

    if step == "collect_more_details":
        combined = f"{memory.get('description', '')} {text}".strip()
        analysis = classify_text(combined)
        memory.update({"description": combined, **analysis, "step": "confirm"})
        return {"reply": _summary(memory), "done": False, **analysis}

    if step == "confirm":
        if lower in YES_WORDS:
            memory["step"] = "submitted"
            return {"reply": "Submitting your complaint now...", "done": True, **memory}
        if lower in NO_WORDS:
            memory.clear()
            memory["step"] = "collect_description"
            return {"reply": "Complaint submission cancelled. You can describe a new complaint whenever you are ready.", "done": False}
        if lower in MORE_DETAIL_WORDS:
            memory["step"] = "collect_more_details"
            return {"reply": "Please provide the additional details you want me to attach.", "done": False}
        combined = f"{memory.get('description', '')} {text}".strip()
        analysis = classify_text(combined)
        memory.update({"description": combined, **analysis})
        return {"reply": _summary(memory), "done": False, **analysis}

    memory.clear()
    memory["step"] = "collect_description"
    return {"reply": "Let us begin again. Please describe the complaint you want to submit.", "done": False}
