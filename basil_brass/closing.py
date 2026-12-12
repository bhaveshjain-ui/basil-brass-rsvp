"""What happens when an event's RSVP window closes: every guest gets a final status and the seats are
allocated, once, and the result is stored. The dashboard (and, later, the final email) read this stored
result; they never work it out again.

  decide_all   the single place that turns the guests' current answers into final decisions
               (used for the provisional preview before close and for the final result at close)
  finalize     freezes the decisions into the database when the window has closed
  notices      tells waitlisted guests, clearly, that they are on the waitlist (once each)
  summary      what the dashboard shows: final result after close, a clearly marked preview before it

Nothing here confirms a seat to a guest: seats are only decided at close, so a late VIP can still take
priority, and no guest is ever promised a seat that might be taken back.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from . import budget, clock, policy, repository, schedule_rules
from .allocation import ATTENDING, WAITLISTED, Party, allocate
from .mail import Transport
from .mail.config import from_address
from .mail.templates import build_escalation, build_final_headcount, build_waitlist_notice
from .report import build_report


@dataclass(frozen=True)
class Decision:
    final_status: str
    reason: str | None
    seats: int
    seats_requested: int
    rank: int | None


def party_order(row) -> tuple:
    """Place in line: when the guest's current YES was given (earliest first), then row order."""
    when = row["first_yes_at"] or row["responded_at"]
    return (clock.parse(when).timestamp() if when else 0.0, row["id"])


def decide_all(rows, capacity: int, *, at_close: bool) -> dict[int, Decision]:
    """Final decisions for every guest. Before close (at_close=False) guests who may still answer
    (PENDING, UNCLEAR) get no decision yet; at close they do (NO_REPLY / DECLINED)."""
    yes = [r for r in rows if r["status"] == policy.YES]
    placed = allocate([Party(r["id"], bool(r["is_vip"]), 1 + r["plus_ones"], party_order(r)) for r in yes], capacity)
    decisions: dict[int, Decision] = {}
    for r in rows:
        if r["status"] == policy.YES:
            p = placed[r["id"]]
            reason = None if p.status == ATTENDING else policy.REASON_PARTY_DOES_NOT_FIT
            decisions[r["id"]] = Decision(p.status, reason, p.seats, 1 + r["plus_ones"], p.rank)
            continue
        outcome = policy.outcome_at_close(r["status"]) if at_close else policy.decided_outcome(r["status"])
        if outcome:
            decisions[r["id"]] = Decision(outcome[0], outcome[1], 0, 0, None)
    return decisions


@dataclass
class ClosingRun:
    events_allocated: int = 0
    notices_sent: int = 0
    notices_failed: int = 0
    escalations_sent: int = 0
    final_reports_sent: int = 0
    host_emails_failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def finalize_event(conn: sqlite3.Connection, event, now: datetime) -> bool:
    """Allocate and store the final result if the window has closed and it has not been done. Idempotent."""
    if schedule_rules.window_is_open(event["invitations_started_at"], event["rsvp_window_minutes"], now):
        return False
    if event["invitations_started_at"] is None or event["allocated_at"] is not None:
        return False
    rows = repository.allocation_inputs(conn, event["id"])
    decisions = decide_all(rows, event["venue_capacity"], at_close=True)
    return repository.save_allocation(conn, event["id"], decisions, now.isoformat(timespec="seconds"))


def send_waitlist_notices(conn: sqlite3.Connection, transport: Transport, event, now: datetime, run: ClosingRun) -> None:
    sender = from_address()
    for guest in repository.waitlisted_without_notice(conn, event["id"]):
        if budget.exhausted():
            break
        try:
            message = build_waitlist_notice(
                event_id=event["event_id"], event_name=event["name"], guest_name=guest["name"],
                guest_email=guest["email"], party_size=guest["seats_requested"], from_address=sender,
                in_reply_to=repository.invitation_message_id(conn, guest["id"]))
            log_id = repository.claim_notice(conn, event_pk=event["id"], guest_pk=guest["id"], message=message,
                                             transport_name=transport.name, now=now)
            if log_id is None:
                continue
            error = None
            try:
                transport.send(message)
            except Exception as exc:
                error = (str(exc) or exc.__class__.__name__)[:500]
            repository.finish_followup(conn, log_id=log_id, guest_pk=guest["id"], kind=policy.KIND_WAITLIST_NOTICE,
                                       error=error, now=now)
            if error:
                run.notices_failed += 1
            else:
                run.notices_sent += 1
        except Exception as exc:
            run.errors.append(f"{event['event_id']}/{guest['guest_id']}: {exc.__class__.__name__}: {exc}")


def _send_to_host(conn, transport, *, event, guest_pk, kind, message, now, run: ClosingRun) -> bool:
    log_id = repository.claim_host_email(conn, event_pk=event["id"], guest_pk=guest_pk, kind=kind, message=message,
                                         transport_name=transport.name, now=now)
    if log_id is None:
        return False
    error = None
    try:
        transport.send(message)
    except Exception as exc:
        error = (str(exc) or exc.__class__.__name__)[:500]
    repository.finish_host_email(conn, log_id=log_id, event_pk=event["id"], guest_pk=guest_pk, kind=kind,
                                 error=error, now=now)
    if error:
        run.host_emails_failed += 1
        return False
    return True


def send_host_emails(conn: sqlite3.Connection, transport: Transport, event, now: datetime, run: ClosingRun) -> None:
    """At window close the host gets, in this order: an ESCALATION for each VIP who never replied (they hear
    about it straight away), then the single Final headcount email. Each is sent once, from the stored result."""
    sender = from_address()
    try:
        for vip in repository.silent_vips_without_escalation(conn, event["id"]):
            message = build_escalation(event_id=event["event_id"], event_name=event["name"],
                                       host_email=event["host_email"], guest_id=vip["guest_id"],
                                       guest_name=vip["name"], guest_email=vip["email"], from_address=sender)
            if _send_to_host(conn, transport, event=event, guest_pk=vip["id"], kind=policy.KIND_ESCALATION,
                             message=message, now=now, run=run):
                run.escalations_sent += 1
        if repository.final_headcount_pending(conn, event["id"]):
            report = build_report(repository.report_rows(conn, event["id"]))
            message = build_final_headcount(event_id=event["event_id"], event_name=event["name"],
                                            host_email=event["host_email"], report=report, from_address=sender)
            if _send_to_host(conn, transport, event=event, guest_pk=None, kind=policy.KIND_FINAL_HEADCOUNT,
                             message=message, now=now, run=run):
                run.final_reports_sent += 1
    except Exception as exc:
        run.errors.append(f"{event['event_id']}: {exc.__class__.__name__}: {exc}")


def finalize_due_events(conn: sqlite3.Connection, transport: Transport, now: datetime) -> ClosingRun:
    run = ClosingRun()
    for event in repository.events_to_close(conn):
        try:
            if finalize_event(conn, event, now):
                run.events_allocated += 1
        except Exception as exc:
            run.errors.append(f"{event['event_id']}: {exc.__class__.__name__}: {exc}")
    for event in repository.events_allocated(conn):
        if budget.exhausted():
            break
        send_host_emails(conn, transport, event, now, run)     # the host first
        send_waitlist_notices(conn, transport, event, now, run)
    return run


def summary(conn: sqlite3.Connection, event) -> dict:
    """The allocation as the dashboard shows it. Final (read from the database) once the event is allocated,
    otherwise a provisional preview computed by the same rules, clearly marked as not final."""
    rows = repository.allocation_inputs(conn, event["id"])
    final = event["allocated_at"] is not None
    if final:
        stored = {r["id"]: r for r in conn.execute(
            "SELECT id, final_status, final_reason, seats, seats_requested, allocation_rank FROM guests"
            " WHERE event_pk = ?", (event["id"],)).fetchall()}
        decisions = {pk: Decision(r["final_status"], r["final_reason"], r["seats"], r["seats_requested"],
                                  r["allocation_rank"]) for pk, r in stored.items() if r["final_status"]}
    else:
        decisions = decide_all(rows, event["venue_capacity"], at_close=False)

    guests, counts = {}, {ATTENDING: 0, WAITLISTED: 0, policy.FINAL_DECLINED: 0, policy.FINAL_NO_REPLY: 0, "UNDECIDED": 0}
    for r in rows:
        d = decisions.get(r["id"])
        counts[d.final_status if d else "UNDECIDED"] += 1
        guests[r["guest_id"]] = {
            "final_status": d.final_status if d else None, "reason": d.reason if d else None,
            "seats": d.seats if d else 0, "rank": d.rank if d else None, "provisional": not final,
        }
    taken = sum(d.seats for d in decisions.values())
    demand = sum(1 + r["plus_ones"] for r in rows if r["status"] == policy.YES)
    return {
        "final": final, "allocated_at": event["allocated_at"], "capacity": event["venue_capacity"],
        "seats_taken": taken, "seats_remaining": event["venue_capacity"] - taken, "seats_requested": demand,
        "counts": counts, "guests": guests,
    }
