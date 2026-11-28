"""Tiny in-process scheduler for periodic jobs (SLA scanning).

Jobs are idempotent and use atomic database updates, so running several
workers — or this scheduler *and* a cron-driven ``flask sla-scan`` — is safe.
For large deployments disable it (``SCHEDULER_ENABLED=false``) and use cron.
"""
from __future__ import annotations

import logging
import os
import threading

log = logging.getLogger(__name__)
_started = False
_lock = threading.Lock()


def start_scheduler(app) -> None:
    global _started
    if not app.config.get("SCHEDULER_ENABLED") or app.testing:
        return
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return  # skip the reloader's parent process
    with _lock:
        if _started:
            return
        _started = True
    interval = max(30, int(app.config.get("SLA_SCAN_INTERVAL_SECONDS", 300)))
    stop = threading.Event()

    def loop() -> None:
        from app.services.sla_service import SlaService

        while not stop.wait(interval):
            try:
                with app.app_context():
                    breached = SlaService.scan()
                if breached:
                    log.info("sla.scan flagged %d ticket(s)", breached)
            except Exception:
                log.exception("sla.scan failed")

    threading.Thread(target=loop, name="sla-scheduler", daemon=True).start()
    log.info("scheduler started (every %ss)", interval)
