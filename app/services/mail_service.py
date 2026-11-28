"""Outbound email.

* SMTP when ``MAIL_SERVER`` is configured (STARTTLS or SSL), delivered on a small
  background pool so requests never wait on the mail server.
* Otherwise a **console backend**: in development the full message is logged
  (handy for reset links); in production only the subject/recipient are logged,
  so secrets never land in log files.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import make_msgid

from flask import current_app

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mail")


def _count(outcome: str) -> None:
    from app.core import metrics

    metrics.EMAILS.labels(outcome).inc()


def _deliver(settings: dict, message: EmailMessage) -> None:
    try:
        if settings["MAIL_USE_SSL"]:
            server = smtplib.SMTP_SSL(settings["MAIL_SERVER"], settings["MAIL_PORT"], timeout=15,
                                      context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(settings["MAIL_SERVER"], settings["MAIL_PORT"], timeout=15)
        with server:
            if settings["MAIL_USE_TLS"] and not settings["MAIL_USE_SSL"]:
                server.starttls(context=ssl.create_default_context())
            if settings["MAIL_USERNAME"]:
                server.login(settings["MAIL_USERNAME"], settings["MAIL_PASSWORD"])
            server.send_message(message)
        _count("sent")
        log.info("mail.sent to=%s subject=%r", message["To"], message["Subject"])
    except Exception:
        _count("failed")
        log.exception("mail.failed to=%s subject=%r", message["To"], message["Subject"])


class MailService:
    @staticmethod
    def configured() -> bool:
        return bool(current_app.config.get("MAIL_SERVER"))

    @staticmethod
    def send(to: str, subject: str, body: str, *, html: str | None = None) -> None:
        if not to or to.endswith(".invalid"):
            return
        config = current_app.config
        app_name = config.get("APP_NAME", "Smart Complaint")
        message = EmailMessage()
        message["From"] = config.get("MAIL_FROM")
        message["To"] = to
        message["Subject"] = f"[{app_name}] {subject}"
        message["Message-ID"] = make_msgid(domain="smart-complaint")
        message.set_content(f"{body}\n\n— {app_name}\nThis is an automated message.")
        if html:
            message.add_alternative(html, subtype="html")

        if not MailService.configured():
            _count("console")
            if config.get("APP_ENV") == "development":
                log.warning("mail.console to=%s subject=%r\n%s", to, subject, body)
            elif not config.get("TESTING"):
                log.warning("mail.not_configured to=%s subject=%r (set MAIL_SERVER to deliver)", to, subject)
            return
        settings = {k: config.get(k) for k in ("MAIL_SERVER", "MAIL_PORT", "MAIL_USERNAME", "MAIL_PASSWORD",
                                                "MAIL_USE_TLS", "MAIL_USE_SSL")}
        _pool.submit(_deliver, settings, message)
