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


def address(settings):
    """the bot's own email address ('' when no mail is set up): the From address, else the login if it looks like one"""
    if not (configured(settings) or can_read(settings)):
        return ""
    for v in (settings.get("email.from"), settings.get("email.username")):
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", str(v or ""))
        if m:
            return m.group(0)
    return ""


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


# ---------------------------------------------------------------- reading (IMAP)
# [inbox: recent | words] lists mail, [mail: id] opens one. Read only: the folder is opened read-only and bodies are fetched
# with BODY.PEEK, so nothing gets marked as read, moved or deleted. Same username and password as sending.

def can_read(settings):
    return bool(settings.get("email.imap_host") and settings.get("email.username"))


def _imap(settings):
    import imaplib
    host, port = settings["email.imap_host"], int(settings.get("email.imap_port") or 993)
    ctx = ssl.create_default_context()
    box = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=30) if port == 993 else imaplib.IMAP4(host, port, timeout=30)
    if port != 993:
        box.starttls(ssl_context=ctx)
    box.login(settings["email.username"], settings.get("email.password") or "")
    box.select(settings.get("email.imap_folder") or "INBOX", readonly=True)
    return box


def _header(msg, name):
    from email.header import decode_header, make_header
    try:
        return str(make_header(decode_header(msg.get(name, "") or "")))
    except Exception:  # noqa: BLE001 - a broken header is still worth showing raw
        return str(msg.get(name, "") or "")


def _list(settings, query, limit):
    import email as em
    box = _imap(settings)
    try:
        q = str(query or "").strip()
        if q and q.lower() not in ("recent", "latest", "new", "inbox", "all"):
            q = q.replace("\\", " ").replace('"', " ")[:100]
            typ, data = box.uid("SEARCH", "CHARSET", "UTF-8", "TEXT", f'"{q}"')
        else:
            typ, data = box.uid("SEARCH", None, "ALL")
        uids = (data[0] or b"").split()[-limit:][::-1]  # newest first
        out = []
        for uid in uids:
            typ, parts = box.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            flags = b" ".join(p[0] for p in parts if isinstance(p, tuple))
            msg = em.message_from_bytes(raw)
            out.append({"id": uid.decode(), "from": _header(msg, "From"), "subject": _header(msg, "Subject") or "(no subject)",
                        "date": _header(msg, "Date"), "unread": b"\\Seen" not in flags})
        return out
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass


def _text_of(msg):
    """the readable text of a message: its text/plain part, else its HTML with the tags taken out"""
    plain = html = None
    names = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fname = part.get_filename()
        if fname:
            names.append(fname)
            continue
        ctype = part.get_content_type()
        try:
            body = part.get_content()
        except Exception:  # noqa: BLE001
            body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if ctype == "text/plain" and plain is None:
            plain = body
        elif ctype == "text/html" and html is None:
            html = body
    text = plain
    if text is None and html:
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        import html as h
        text = h.unescape(text)
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text or "")).strip()
    return text, names


def _read(settings, uid):
    import email as em
    from email import policy
    uid = re.sub(r"\D", "", str(uid or ""))
    if not uid:
        raise ValueError("which email? give its number from [inbox]")
    box = _imap(settings)
    try:
        typ, parts = box.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
        if not raw:
            raise ValueError(f"there's no email number {uid}")
        msg = em.message_from_bytes(raw, policy=policy.default)
        text, files = _text_of(msg)
        return {"id": uid, "from": _header(msg, "From"), "to": _header(msg, "To"), "subject": _header(msg, "Subject"),
                "date": _header(msg, "Date"), "text": text[:6000] + ("\n[...cut]" if len(text) > 6000 else ""), "files": files}
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass


def explain_read(e):
    import imaplib
    if isinstance(e, imaplib.IMAP4.error) and ("auth" in str(e).lower() or "login" in str(e).lower()):
        return "the mail server refused the username or password for reading mail"
    if isinstance(e, (TimeoutError, ssl.SSLError, ConnectionError)):
        return f"couldn't talk to the IMAP server ({e}). IMAP is usually port 993"
    if isinstance(e, OSError) and not isinstance(e, imaplib.IMAP4.error):
        return f"couldn't reach the IMAP server: {e}"
    return str(e) or type(e).__name__


async def inbox(settings, query="", limit=10):
    if not can_read(settings):
        raise ValueError("reading email isn't set up (an IMAP server in Settings)")
    try:
        return await asyncio.to_thread(_list, settings, query, limit)
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(explain_read(e)) from e


async def read(settings, uid):
    if not can_read(settings):
        raise ValueError("reading email isn't set up (an IMAP server in Settings)")
    try:
        return await asyncio.to_thread(_read, settings, uid)
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(explain_read(e)) from e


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
