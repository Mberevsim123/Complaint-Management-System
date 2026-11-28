from datetime import datetime
from secrets import randbelow


def generate_ticket_id(max_attempts: int = 20) -> str:
    """Return a unique, human-friendly ticket ID such as ``CMP-2026-483920``.

    Uses a cryptographically secure RNG (IDs are not guessable) and checks the
    database so two complaints never collide on the unique constraint.
    """
    from app.models import Complaint

    year = datetime.utcnow().year
    for _ in range(max_attempts):
        candidate = f"CMP-{year}-{100000 + randbelow(900000)}"
        if not Complaint.query.filter_by(ticket_id=candidate).first():
            return candidate
    raise RuntimeError("Could not allocate a unique ticket ID; ticket space for this year is nearly exhausted.")
