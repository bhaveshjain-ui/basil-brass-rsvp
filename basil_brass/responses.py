"""Receive guest replies, match them to an event and guest, interpret them, and save the result.

For each incoming email:
  1. duplicates are ignored (the same email is never processed twice)
  2. it is matched to one event and one guest, or kept as UNMATCHED for a person to look at
  3. the reply is interpreted (ai package) and stored in rsvp_responses
  4. the guest's RSVP status is updated

Nothing here sends email, and nothing decides capacity or seats.
"""
import sqlite3
from dataclasses import dataclass

from . import repository
from .ai import Interpreter, interpret_reply
from .mail import InboundMessage, Receiver
from .mail.matching import resolve


@dataclass
class Outcome:
    status: str                      # PROCESSED | UNMATCHED | DUPLICATE
    detail: str = ""
    inbox_id: int | None = None
    event_id: str | None = None
    guest_id: str | None = None
    intent: str | None = None
    plus_ones: int = 0
    dietary: list[str] | None = None
    flags: list[str] | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def process_message(conn: sqlite3.Connection, msg: InboundMessage, interpreter: Interpreter) -> Outcome:
    key = msg.dedupe_key()
    repository.store_inbox_message(conn, key, msg)  # no-op if the simulated inbox already delivered it
    row = repository.get_inbox_row(conn, key)
    if row["status"] != "NEW" or not repository.claim_inbox_message(conn, row["id"]):
        return Outcome("DUPLICATE", "This email was already received and is not processed again.", row["id"])

    match, reason = resolve(conn, msg)
    if match is None:
        repository.finish_inbox_message(conn, row["id"], "UNMATCHED", reason)
        return Outcome("UNMATCHED", reason, row["id"])

    interp = interpret_reply(msg.body, interpreter)
    repository.save_response(conn, inbox_id=row["id"], event_pk=match.event_pk, guest_pk=match.guest_pk,
                             msg=msg, interp=interp, matched_by=match.how)
    ev = conn.execute("SELECT event_id FROM events WHERE id = ?", (match.event_pk,)).fetchone()
    gu = conn.execute("SELECT guest_id FROM guests WHERE id = ?", (match.guest_pk,)).fetchone()
    return Outcome("PROCESSED", f"matched by {match.how}", row["id"], ev["event_id"], gu["guest_id"],
                   interp.intent, interp.plus_ones, interp.dietary, interp.flags)


def process_inbox(conn: sqlite3.Connection, receiver: Receiver, interpreter: Interpreter) -> list[Outcome]:
    outcomes = []
    for msg in receiver.fetch_new():
        outcome = process_message(conn, msg, interpreter)
        outcomes.append(outcome)
        receiver.mark_processed(msg)
    return outcomes
