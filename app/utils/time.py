"""Time helpers.

All timestamps are stored as *naive UTC* (portable across SQLite and PostgreSQL).
Use :func:`utcnow` everywhere instead of the deprecated ``datetime.utcnow``;
convert to the institution's timezone only for display (:func:`localize`).
"""
from __future__ import annotations

from datetime import UTC, datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@lru_cache(maxsize=8)
def _zone(name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def localize(moment: datetime | None, tz_name: str) -> datetime | None:
    if moment is None:
        return None
    aware = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment
    return aware.astimezone(_zone(tz_name))


def format_dt(moment: datetime | None, tz_name: str, fmt: str = "%d %b %Y, %I:%M %p") -> str:
    local = localize(moment, tz_name)
    return local.strftime(fmt) if local else "—"
