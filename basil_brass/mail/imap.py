"""Real IMAP receiving (used when BASIL_BRASS_EMAIL_MODE=smtp). Not enabled by default.

Messages are fetched with BODY.PEEK so they are not marked as read until the app has
stored them and calls mark_processed(). It has been tested only against a fake IMAP server.
"""
import email
import imaplib
from email import policy
from email.utils import parsedate_to_datetime

from .base import Receiver, TransportError
from .config import ImapSettings
from .message import InboundMessage


def parse_raw_email(raw: bytes, handle: str | None = None) -> InboundMessage:
    msg = email.message_from_bytes(raw, policy=policy.default)
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = body_part.get_content() if body_part is not None else ""
    if body_part is not None and body_part.get_content_type() == "text/html":
        import re
        body = re.sub(r"<[^>]+>", " ", body)
    try:
        received = parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
    except (TypeError, ValueError):
        received = None
    refs = (msg["References"] or "").split()
    return InboundMessage(
        from_address=str(msg["From"] or ""),
        subject=str(msg["Subject"] or ""),
        body=body,
        message_id=str(msg["Message-ID"]).strip() if msg["Message-ID"] else None,
        in_reply_to=str(msg["In-Reply-To"]).strip() if msg["In-Reply-To"] else None,
        references=refs,
        received_at=received,
        handle=handle,
    )


class ImapReceiver(Receiver):
    name = "IMAP"

    def __init__(self, settings: ImapSettings):
        self.settings = settings

    @classmethod
    def from_env(cls) -> "ImapReceiver":
        return cls(ImapSettings.from_env())

    def _connect(self) -> imaplib.IMAP4:
        s = self.settings
        conn = imaplib.IMAP4_SSL(s.host, s.port)
        conn.login(s.user, s.password)
        conn.select(s.folder)
        return conn

    def fetch_new(self) -> list[InboundMessage]:
        try:
            conn = self._connect()
            try:
                status, data = conn.search(None, "UNSEEN")
                if status != "OK":
                    raise TransportError("IMAP search failed")
                messages = []
                for uid in data[0].split():
                    status, parts = conn.fetch(uid, "(BODY.PEEK[])")
                    if status != "OK" or not parts or not isinstance(parts[0], tuple):
                        continue
                    messages.append(parse_raw_email(parts[0][1], handle=uid.decode()))
                return messages
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except (imaplib.IMAP4.error, OSError) as exc:
            raise TransportError(f"IMAP error: {exc}") from exc

    def mark_processed(self, message: InboundMessage) -> None:
        if not message.handle:
            return
        try:
            conn = self._connect()
            try:
                conn.store(message.handle, "+FLAGS", "\\Seen")
            finally:
                conn.logout()
        except (imaplib.IMAP4.error, OSError) as exc:
            raise TransportError(f"IMAP error: {exc}") from exc
