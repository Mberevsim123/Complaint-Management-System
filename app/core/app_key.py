"""Persistent, auto-generated application secret key.

When no ``SECRET_KEY`` is configured in production, the first process to boot generates
a 256-bit key and stores it in ``system_settings``. Every worker, replica and later
deploy reads the same value, so sessions and CSRF tokens stay valid across restarts.
An explicit ``SECRET_KEY`` environment variable always takes precedence.
"""
from __future__ import annotations

import logging
import secrets

from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

log = logging.getLogger(__name__)
KEY_NAME = "__app_secret_key__"


def ensure_persistent_secret(app) -> bool:
    """Load (or create once) the stored key and install it on ``app``. Returns False if the DB isn't ready."""
    from app.extensions import db
    from app.models import SystemSetting

    try:
        row = SystemSetting.query.filter_by(key=KEY_NAME).first()
        if row is None:
            db.session.add(SystemSetting(key=KEY_NAME, value=secrets.token_hex(32)))
            try:
                db.session.commit()
                log.warning("app key: no SECRET_KEY configured — generated a unique key and stored it in the database")
            except IntegrityError:  # another worker created it first; use theirs
                db.session.rollback()
            row = SystemSetting.query.filter_by(key=KEY_NAME).one()
    except (OperationalError, ProgrammingError):
        db.session.rollback()
        log.warning("app key: database not migrated yet — using a temporary key for this process")
        return False
    app.config["SECRET_KEY"] = row.value
    return True
