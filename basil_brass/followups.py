"""Send the reminders and clarification emails that are due.

For every event whose invitations have gone out, and whose RSVP window is still open, each guest is
checked with schedule_rules.next_followup. A due email is built, RESERVED in the database (which
re-checks that it is still due and is protected by a unique index), sent, and then marked SENT or FAILED.
Nothing is decided from in-memory state, so a restart or a second scheduler cannot cause a duplicate.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from . import budget, policy, repository, schedule_rules
from .mail import Transport
from .mail.config import from_address
from .mail.templates import build_clarification, build_reminder


@dataclass
class FollowupRun:
    reminders_1: int = 0
    reminders_2: int = 0
    clarifications: int = 0
    failed: int = 0
    skipped_closed_events: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def sent(self) -> int:
        return self.reminders_1 + self.reminders_2 + self.clarifications

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        d["sent"] = self.sent
        return d


def _build(kind: str, event, guest, now: datetime, sender: str, thread_id: str | None):
    common = dict(event_id=event["event_id"], event_name=event["name"], guest_name=guest["name"],
                  guest_email=guest["email"], from_address=sender, in_reply_to=thread_id)
    if kind == policy.KIND_CLARIFICATION:
        return build_clarification(**common)
    closes = schedule_rules.window_closes_at(event["invitations_started_at"], event["rsvp_window_minutes"])
    minutes_left = int((closes - now).total_seconds() // 60)
    number = 1 if kind == policy.KIND_REMINDER_1 else 2
    return build_reminder(number=number, minutes_left=minutes_left, **common)


def run_followups(conn: sqlite3.Connection, transport: Transport, now: datetime) -> FollowupRun:
    run = FollowupRun()
    sender = from_address()
    for event in repository.events_with_open_invitations(conn):
        if not schedule_rules.window_is_open(event["invitations_started_at"], event["rsvp_window_minutes"], now):
            run.skipped_closed_events += 1
            continue
        for guest in repository.followup_candidates(conn, event["id"]):
            if budget.exhausted():
                break
            try:
                kind = schedule_rules.next_followup(guest, event, now)
                if kind is None:
                    continue
                message = _build(kind, event, guest, now, sender, repository.invitation_message_id(conn, guest["id"]))
                log_id = repository.claim_followup(conn, event_pk=event["id"], guest_pk=guest["id"], kind=kind,
                                                   message=message, transport_name=transport.name, now=now)
                if log_id is None:
                    continue  # no longer due (guest replied, or another scheduler got there first)
                error = None
                try:
                    transport.send(message)
                except Exception as exc:  # one bad address must not stop the others
                    error = (str(exc) or exc.__class__.__name__)[:500]
                repository.finish_followup(conn, log_id=log_id, guest_pk=guest["id"], kind=kind, error=error, now=now)
                if error:
                    run.failed += 1
                elif kind == policy.KIND_REMINDER_1:
                    run.reminders_1 += 1
                elif kind == policy.KIND_REMINDER_2:
                    run.reminders_2 += 1
                else:
                    run.clarifications += 1
            except Exception as exc:  # keep going with the other guests and events
                run.errors.append(f"{event['event_id']}/{guest['guest_id']}: {exc.__class__.__name__}: {exc}")
    return run
