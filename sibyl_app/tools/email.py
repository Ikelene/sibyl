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


def security_for(port, sec):
    """the two ports with only one right answer win over the dropdown: 465 is SSL from the first byte (STARTTLS there just
    times out), 587 starts plain and upgrades (SSL there fails the handshake)"""
    if port == 465 and sec == "starttls":
        return "ssl"
    if port == 587 and sec == "ssl":
        return "starttls"
    return sec


def _send(settings, to, subject, body):
    msg = EmailMessage()
    msg["From"] = settings["email.from"]
    msg["To"] = to
    msg["Subject"] = subject[:200]
    msg.set_content(body[:20000])
    host, port, sec = settings["email.host"], int(settings.get("email.port") or 587), settings.get("email.security") or "starttls"
    sec = security_for(port, sec)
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


def explain(e):
    """what went wrong, in words, for the web UI and the chat"""
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "the mail server refused the username or password"
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "the mail server won't send from that From address (it has to be one the account owns)"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "the mail server refused that recipient"
    if isinstance(e, (smtplib.SMTPServerDisconnected, TimeoutError, ssl.SSLError)):
        return f"couldn't talk to the mail server ({e}). Check the port and security: SSL is port 465, STARTTLS is 587"
    if isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException):
        return f"couldn't reach the mail server: {e}"
    return str(e) or type(e).__name__


async def send(settings, to, subject, body):
    to = to.strip().strip("<>")
    if not configured(settings):
        raise ValueError("email isn't set up in the web UI")
    if not ADDRESS.match(to):
        raise ValueError(f"'{to}' isn't an email address")
    if not allowed(settings, to):
        raise ValueError(f"{to} isn't on the allowed list")
    try:
        await asyncio.to_thread(_send, settings, to, subject, body)
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(explain(e)) from e
