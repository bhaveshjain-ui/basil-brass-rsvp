"""Simulated inbox (the default): a mailbox kept in the database where test replies are delivered."""
import sqlite3
from email.utils import make_msgid

from .base import Receiver
from .message import InboundMessage


class SimulatedInbox(Receiver):
    name = "SIMULATED"

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def deliver(self, message: InboundMessage) -> tuple[int, bool]:
        """Put a message in the inbox. Returns (inbox id, newly_delivered).

        Delivering the same email twice (same Message-ID) does not create a second copy.
        An email with no Message-ID gets one, like a real mail server would add.
        """
        if not (message.message_id and message.message_id.strip()):
            message.message_id = make_msgid(domain="simulated.local")
        key = message.dedupe_key()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO inbox_messages (dedupe_key, message_id, from_address, subject, body,"
                " in_reply_to, refs, received_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NEW')"
                " ON CONFLICT (dedupe_key) DO NOTHING RETURNING id",
                (key, message.message_id, message.from_address, message.subject, message.body,
                 message.in_reply_to, " ".join(message.references), message.received_iso()),
            )
            row = cur.fetchone()          # None when the email was already there (nothing inserted)
        if row is not None:
            return row[0], True
        row = self.conn.execute("SELECT id FROM inbox_messages WHERE dedupe_key = ?", (key,)).fetchone()
        return row["id"], False

    def fetch_new(self) -> list[InboundMessage]:
        rows = self.conn.execute("SELECT * FROM inbox_messages WHERE status = 'NEW' ORDER BY id").fetchall()
        return [message_from_row(r) for r in rows]


def message_from_row(row: sqlite3.Row) -> InboundMessage:
    from datetime import datetime
    return InboundMessage(
        from_address=row["from_address"], subject=row["subject"], body=row["body"],
        message_id=row["message_id"], in_reply_to=row["in_reply_to"],
        references=(row["refs"] or "").split(),
        received_at=datetime.fromisoformat(row["received_at"]),
    )
