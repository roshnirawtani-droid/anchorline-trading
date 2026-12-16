"""Send mail over SMTP and read the inbox over IMAP (works with a Gmail App Password)."""
from __future__ import annotations

import email
from datetime import datetime, timedelta
import imaplib
import smtplib
import ssl
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr

from sqlalchemy.orm import Session

from app import config
from app.models import EmailLog
from app.services.news import strip_html


def send_email(db: Session, to: list[str], subject: str, text: str, html: str | None = None, kind: str = "other",
               in_reply_to: str | None = None) -> EmailLog:
    s = config.settings
    sender = s.email_from or s.email_address or ""
    log = EmailLog(direction="out", from_addr=sender, to_addr=", ".join(to), subject=subject,
                   body=text, kind=kind, authorized=True)
    db.add(log)
    if not s.can_send_email:
        log.status, log.result = "failed", {"error": f"email sending ({s.email_provider}) not configured"}
        db.flush()
        return log
    if s.email_provider == "resend":
        return _send_resend(db, log, to, subject, text, html, in_reply_to)
    msg = EmailMessage()
    msg["From"] = f"Anchorline AI Pilot <{s.email_address}>"
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=(s.email_address or "local").split("@")[-1])
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    log.message_id = msg["Message-ID"]
    try:
        ctx = ssl.create_default_context()
        if s.smtp_port == 465:
            with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ctx, timeout=30) as smtp:
                smtp.login(s.email_address, s.email_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
                smtp.starttls(context=ctx)
                smtp.login(s.email_address, s.email_password)
                smtp.send_message(msg)
        log.status = "sent"
    except Exception as e:  # noqa: BLE001
        log.status, log.result = "failed", {"error": str(e)[:500]}
    db.flush()
    return log


def _send_resend(db: Session, log: EmailLog, to: list[str], subject: str, text: str, html: str | None,
                 in_reply_to: str | None) -> EmailLog:
    import httpx

    s = config.settings
    payload: dict = {"from": f"Anchorline AI Pilot <{log.from_addr}>", "to": to, "subject": subject, "text": text}
    if html:
        payload["html"] = html
    if s.email_address and s.email_address != log.from_addr:
        payload["reply_to"] = s.email_address  # replies come back to the inbox the system reads
    if in_reply_to:
        payload["headers"] = {"In-Reply-To": in_reply_to, "References": in_reply_to}
    try:
        r = httpx.post("https://api.resend.com/emails", json=payload,
                       headers={"Authorization": f"Bearer {s.resend_api_key}"}, timeout=30.0)
        if r.status_code >= 400:
            log.status, log.result = "failed", {"error": f"resend {r.status_code}: {r.text[:400]}"}
        else:
            log.status, log.message_id = "sent", r.json().get("id", "")
    except httpx.HTTPError as e:
        log.status, log.result = "failed", {"error": str(e)[:500]}
    db.flush()
    return log


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        return value


def parse_message(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw)
    body = ""
    if msg.is_multipart():
        plain = html = None
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            if ctype == "text/plain" and plain is None:
                plain = text
            elif ctype == "text/html" and html is None:
                html = text
        body = plain if plain is not None else strip_html(html or "")
    else:
        payload = msg.get_payload(decode=True) or b""
        body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
        if msg.get_content_type() == "text/html":
            body = strip_html(body)
    return {
        "message_id": msg.get("Message-ID", "").strip(),
        "from": _decode(msg.get("From")),
        "from_addr": parseaddr(_decode(msg.get("From")))[1].lower(),
        "subject": _decode(msg.get("Subject")),
        "body": body.strip(),
        # The receiving server adds its own Authentication-Results header at the top.
        "auth_results": msg.get_all("Authentication-Results") or [],
    }


def fetch_unseen(limit: int = 25) -> list[dict]:
    """Return recent unread messages without exposing the owner's private mail.

    Only headers are read first (BODY.PEEK leaves the message unread). Messages from an
    authorised sender are then read in full and marked as read. Anything else stays unread
    in the mailbox and comes back with its subject and body blanked, so only the sender
    and the fact that it was ignored are recorded.
    """
    s = config.settings
    if not s.email_configured:
        return []
    out = []
    since = (datetime.utcnow() - timedelta(days=1)).strftime("%d-%b-%Y")
    allowed = set(s.authorized_senders)
    with imaplib.IMAP4_SSL(s.imap_host) as imap:
        imap.login(s.email_address, s.email_password)
        imap.select("INBOX")
        status, data = imap.search(None, "UNSEEN", "SINCE", since)
        if status != "OK":
            return []
        for num in data[0].split()[-limit:]:
            status, head = imap.fetch(num, "(BODY.PEEK[HEADER])")
            if status != "OK" or not head or not isinstance(head[0], tuple):
                continue
            meta = parse_message(head[0][1])
            if meta["from_addr"] not in allowed:
                meta.update(subject="", body="")
                out.append(meta)
                continue
            status, full = imap.fetch(num, "(BODY.PEEK[])")
            if status == "OK" and full and isinstance(full[0], tuple):
                out.append(parse_message(full[0][1]))
                imap.store(num, "+FLAGS", "\\Seen")
    return out