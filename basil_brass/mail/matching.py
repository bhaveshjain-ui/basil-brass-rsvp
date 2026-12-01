"""Match an incoming email to the event and guest it belongs to.

Evidence used (never a name):
  * thread:  In-Reply-To / References equal to the Message-ID of an invitation we sent
  * subject: the event ID in the subject, e.g. "Re: [EV-01] RSVP Confirmation"
  * sender:  the From address must belong to a guest

A reply is matched only when the evidence is consistent and points to exactly one guest.
Otherwise it is NOT matched, and the reason is returned so a person can look at it:

  no_event_info    no thread reference and no [EVENT-ID] in the subject
  unknown_event    the subject names an event that does not exist
  unknown_sender   the sender is not a guest of that event
  ambiguous_sender two guests of that event share the sender's address
  sender_mismatch  the thread points to a guest whose address is not the sender's
  conflict         thread and subject point to different events or guests
"""
import re
import sqlite3
from dataclasses import dataclass
from email.utils import parseaddr

from .message import InboundMessage

_TAG = re.compile(r"\[([^\[\]]+)\]")


@dataclass
class Match:
    event_pk: int
    guest_pk: int
    how: str  # "message-id", "subject+sender" or "message-id+subject"


def event_id_from_subject(subject: str) -> str | None:
    m = _TAG.search(subject or "")
    return m.group(1).strip() if m else None


def sender_address(from_header: str) -> str:
    return parseaddr(from_header or "")[1].strip().lower()


def resolve(conn: sqlite3.Connection, msg: InboundMessage) -> tuple[Match | None, str]:
    """Return (match, reason). reason is "ok" on success, otherwise one of the codes above."""
    sender = sender_address(msg.from_address)

    # 1. thread: the invitation we sent that this email replies to
    thread = None
    for ref in [r for r in [msg.in_reply_to, *msg.references] if r]:
        row = conn.execute(
            "SELECT l.event_pk, l.guest_pk, lower(g.email) AS email FROM email_logs l"
            " JOIN guests g ON g.id = l.guest_pk"
            " WHERE l.message_id = ? AND l.direction = 'OUT'",
            (ref.strip(),),
        ).fetchone()
        if row:
            thread = row
            break

    # 2. subject: event ID tag
    tag = event_id_from_subject(msg.subject)
    event = None
    if tag:
        event = conn.execute("SELECT id FROM events WHERE lower(event_id) = lower(?)", (tag,)).fetchone()

    if thread is None and not tag:
        return None, "no_event_info"
    if thread is None and event is None:
        return None, "unknown_event"
    if thread is not None and event is not None and event["id"] != thread["event_pk"]:
        return None, "conflict"

    if thread is not None:
        if not sender or sender != thread["email"]:
            return None, "sender_mismatch"
        how = "message-id+subject" if event is not None else "message-id"
        return Match(thread["event_pk"], thread["guest_pk"], how), "ok"

    # subject + sender only
    if not sender:
        return None, "unknown_sender"
    rows = conn.execute(
        "SELECT id FROM guests WHERE event_pk = ? AND lower(email) = ?", (event["id"], sender)
    ).fetchall()
    if not rows:
        return None, "unknown_sender"
    if len(rows) > 1:
        return None, "ambiguous_sender"
    return Match(event["id"], rows[0]["id"], "subject+sender"), "ok"


def match_inbound(conn: sqlite3.Connection, msg: InboundMessage) -> Match | None:
    return resolve(conn, msg)[0]
