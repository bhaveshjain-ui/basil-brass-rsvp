"""When is a follow-up email due? One pure function, used by both the scheduler and the final
safety re-check made at the moment an email is claimed, so the two can never disagree.

Rules (all times come from database timestamps, never from in-memory timers):
  * The RSVP window closes `rsvp_window_minutes` after the first invitation was sent.
  * Nothing is sent once less than MIN_REMAINING_MINUTES are left before the window closes.
  * Only guests whose invitation was actually sent are ever followed up.
  * REMINDER_1: guest still PENDING, due `reminder_gap_minutes` after their invitation was sent.
  * REMINDER_2: guest still PENDING, due `reminder_gap_minutes` after reminder 1 was actually sent.
    Never more than two reminders.
  * CLARIFICATION: guest status UNCLEAR and no clarification sent yet. Exactly one, ever.
  * STOP / YES / NO / UNCLEAR_AFTER_CLARIFICATION guests get nothing.
"""
from datetime import datetime, timedelta

from . import policy
from .clock import parse

MIN_REMAINING_MINUTES = 1     # "sufficient time remains": at least this long before the window closes
MAX_FAILED_ATTEMPTS = 3       # give up on one follow-up after this many failed sends
RETRY_DELAY_MINUTES = 5       # wait this long before retrying a failed send


def window_closes_at(started_at: str | None, window_minutes: int) -> datetime | None:
    if not started_at:
        return None
    return parse(started_at) + timedelta(minutes=window_minutes)


def window_is_open(started_at: str | None, window_minutes: int, now: datetime) -> bool:
    closes = window_closes_at(started_at, window_minutes)
    return closes is not None and now < closes


def next_followup(guest, event, now: datetime) -> str | None:
    """Which follow-up (if any) is due for this guest right now. `guest`/`event` are row-like mappings."""
    closes = window_closes_at(event["invitations_started_at"], event["rsvp_window_minutes"])
    if closes is None or now > closes - timedelta(minutes=MIN_REMAINING_MINUTES):
        return None
    if guest["invite_status"] != "SENT" or not guest["invited_at"]:
        return None
    if guest["followup_failures"] >= MAX_FAILED_ATTEMPTS or guest["contact_blocked"]:
        return None
    if guest["followup_retry_at"] and now < parse(guest["followup_retry_at"]):
        return None

    status = guest["status"]
    gap = timedelta(minutes=event["reminder_gap_minutes"])
    if status == policy.PENDING:
        if guest["reminder_count"] == 0:
            return policy.KIND_REMINDER_1 if now >= parse(guest["invited_at"]) + gap else None
        if guest["reminder_count"] == 1 and guest["first_reminder_at"]:
            return policy.KIND_REMINDER_2 if now >= parse(guest["first_reminder_at"]) + gap else None
        return None
    if status == policy.UNCLEAR and guest["clarification_status"] == policy.CLARIFICATION_NONE:
        return policy.KIND_CLARIFICATION
    return None
