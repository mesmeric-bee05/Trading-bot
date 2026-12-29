"""Email delivery for password reset links (SMTP).

Set these environment variables to turn it on:

    BREEZY_SMTP_HOST      e.g. smtp.gmail.com
    BREEZY_SMTP_PORT      e.g. 587 (STARTTLS) or 465 (SSL)
    BREEZY_SMTP_USER      SMTP account user name
    BREEZY_SMTP_PASSWORD  SMTP account password or app password
    BREEZY_SMTP_FROM      sender address (defaults to BREEZY_SMTP_USER)
    BREEZY_PUBLIC_URL     public base URL used in the reset link

When the host is not set, email delivery is off and the API says so.
"""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


def email_configured() -> bool:
    host = os.environ.get("BREEZY_SMTP_HOST", "").strip()
    if not host:
        return False
    user = os.environ.get("BREEZY_SMTP_USER", "").strip()
    password = os.environ.get("BREEZY_SMTP_PASSWORD", "")
    # A host with a user but no password cannot log in; treat it as not set up.
    return bool(password) or not user


def send_reset_email(to_address: str, name: str, link: str) -> bool:
    """Send the reset link by SMTP. Returns False when email is not configured."""
    host = os.environ.get("BREEZY_SMTP_HOST", "").strip()
    user = os.environ.get("BREEZY_SMTP_USER", "").strip()
    password = os.environ.get("BREEZY_SMTP_PASSWORD", "")
    if not host or (user and not password):
        return False
    port = int(os.environ.get("BREEZY_SMTP_PORT", "587").strip() or "587")
    sender = os.environ.get("BREEZY_SMTP_FROM", "").strip() or user or "no-reply@localhost"
    msg = EmailMessage()
    msg["Subject"] = "Breezy Trading Bot: reset your password"
    msg["From"] = sender
    msg["To"] = to_address
    msg.set_content(
        f"Hello {name},\n\n"
        "Use this link to set a new password for your Breezy Trading Bot account:\n\n"
        f"{link}\n\n"
        "The link works once and expires in 30 minutes. "
        "If you did not ask for a reset, you can ignore this email.\n"
    )
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
    return True
