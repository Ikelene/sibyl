"""Sending email for the [email: to | subject | body] tag (and the web UI's test button). SMTP settings live in the web UI.

Guard rails, because a chat is full of people who aren't the owner: by default only the bot's owner can make it send mail,
and when the allowed list is filled in, mail only goes to those addresses (or whole domains, written as @example.com)."""
import asyncio
import re
import smtplib
import ssl
from email.message import EmailMessage

ADDRESS = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def configured(settings):
    return bool(settings.get("email.host") and settings.get("email.from"))


def allowed(settings, to):
    raw = [a.strip().lower() for a in re.split(r"[,\s]+", settings.get("email.allowed") or "") if a.strip()]
    if not raw:
        return True
    to = to.lower()
    return to in raw or any(a.startswith("@") and to.endswith(a) for a in raw)


def parse(value):
    """'to | subject | body' -> (to, subject, body)"""
    parts = [p.strip() for p in str(value).split("|", 2)]
    while len(parts) < 3:
        parts.append("")
    return parts[0], parts[1] or "A message from Sibyl", parts[2]


def _send(settings, to, subject, body):
    msg = EmailMessage()
    msg["From"] = settings["email.from"]
    msg["To"] = to
    msg["Subject"] = subject[:200]
    msg.set_content(body[:20000])
    host, port, sec = settings["email.host"], int(settings.get("email.port") or 587), settings.get("email.security") or "starttls"
    ctx = ssl.create_default_context()
    if sec == "ssl":
        server = smtplib.SMTP_SSL(host, port, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
        if sec == "starttls":
            server.starttls(context=ctx)
    try:
        if settings.get("email.username"):
            server.login(settings["email.username"], settings.get("email.password") or "")
        server.send_message(msg)
    finally:
        server.quit()


async def send(settings, to, subject, body):
    to = to.strip().strip("<>")
    if not configured(settings):
        raise ValueError("email isn't set up in the web UI")
    if not ADDRESS.match(to):
        raise ValueError(f"'{to}' isn't an email address")
    if not allowed(settings, to):
        raise ValueError(f"{to} isn't on the allowed list")
    await asyncio.to_thread(_send, settings, to, subject, body)
