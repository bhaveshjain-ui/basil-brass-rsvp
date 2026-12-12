"""Send one RSVP invitation to every guest of an event.

Rules:
  * A guest who already has a SENT invitation is never emailed again.
  * Running it again retries only guests whose earlier attempt FAILED (or was never made).
  * Every attempt, successful or not, is written to email_logs.
  * Each guest is claimed (NOT_SENT/FAILED -> SENDING) before sending, so two
    overlapping requests cannot both email the same guest.
  * One guest failing never stops the others.
"""
import sqlite3
from dataclasses import dataclass

from . import budget, clock, repository
from .mail import Transport
from .mail.config import from_address
from .mail.templates import build_invitation


class EventNotFoundError(Exception):
    pass


@dataclass
class InvitationRun:
    attempted: int = 0
    sent: int = 0
    failed: int = 0
    already_sent: int = 0    # guests skipped because they already have an invitation
    skipped_busy: int = 0    # guests being handled by another request right now
    remaining: int = 0       # guests still to do because the time budget ran out (press send again)


def send_invitations(conn: sqlite3.Connection, event_id: str, transport: Transport) -> InvitationRun:
    event = repository.get_event_row(conn, event_id)
    if event is None:
        raise EventNotFoundError(event_id)
    run = InvitationRun()
    try:
        repository.release_stale_claims(conn, clock.now())
    except Exception:
        pass   # housekeeping only; never let it stop the send
    sender = from_address()
    total = conn.execute("SELECT COUNT(*) FROM guests WHERE event_pk = ?", (event["id"],)).fetchone()[0]
    targets = repository.guests_to_invite(conn, event["id"])
    run.already_sent = total - len(targets)
    if not targets:
        return run
    repository.mark_invitations_started(conn, event["id"])

    for i, guest in enumerate(targets):
        if budget.exhausted():
            run.remaining = len(targets) - i
            break
        if not repository.claim_guest_for_invite(conn, guest["id"]):
            run.skipped_busy += 1
            continue
        message = build_invitation(
            event_id=event["event_id"], event_name=event["name"],
            rsvp_window_minutes=event["rsvp_window_minutes"],
            guest_name=guest["name"], guest_email=guest["email"], from_address=sender,
        )
        error = None
        try:
            transport.send(message)
        except Exception as exc:  # one bad address must not stop the rest
            error = (str(exc) or exc.__class__.__name__)[:500]
        repository.record_invitation_result(
            conn, event_pk=event["id"], guest_pk=guest["id"], recipient=message.to,
            subject=message.subject, body=message.body, message_id=message.message_id,
            transport=transport.name, error=error,
        )
        run.attempted += 1
        if error:
            run.failed += 1
        else:
            run.sent += 1
    return run
