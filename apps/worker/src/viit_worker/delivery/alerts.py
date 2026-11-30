"""Email alerts: links only, never document text (rule 5 applies to everything).

Locally the SMTP server is Supabase's mail catcher (web UI http://127.0.0.1:54324).
TODO(VIIT) #11: production provider. WhatsApp: not built.
"""

from __future__ import annotations

import asyncio
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from viit_core.config import Settings


@dataclass(frozen=True)
class Alert:
    to: list[str]
    subject: str
    body: str  # short text with links; no document content


class Mailer(Protocol):
    async def send(self, alert: Alert) -> None: ...


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        self._s = settings

    def _send_sync(self, alert: Alert) -> None:
        msg = EmailMessage()
        msg["From"] = self._s.alert_email_from
        msg["To"] = ", ".join(alert.to)
        msg["Subject"] = alert.subject
        msg.set_content(alert.body)
        with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=30) as smtp:
            if self._s.smtp_starttls:
                smtp.starttls()
            if self._s.smtp_username:
                smtp.login(self._s.smtp_username, self._s.smtp_password)
            smtp.send_message(msg)

    async def send(self, alert: Alert) -> None:
        await asyncio.to_thread(self._send_sync, alert)


class NoMailer:
    """SMTP not configured: alerts are skipped (and counted in the audit row)."""

    async def send(self, alert: Alert) -> None:
        return None


class MemoryMailer:
    """Test double."""

    def __init__(self) -> None:
        self.sent: list[Alert] = []

    async def send(self, alert: Alert) -> None:
        self.sent.append(alert)


def build_mailer(settings: Settings) -> Mailer:
    if settings.smtp_host and settings.alert_email_from:
        return SmtpMailer(settings)
    return NoMailer()
