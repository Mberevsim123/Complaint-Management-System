"""Opaque one-time tokens. Only a SHA-256 digest is ever stored."""
from __future__ import annotations

import hashlib
import hmac
from secrets import token_urlsafe


def new_token() -> tuple[str, str]:
    """Return ``(raw_token_for_user, digest_for_database)``."""
    raw = token_urlsafe(32)
    return raw, digest(raw)


def digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a or "", b or "")
