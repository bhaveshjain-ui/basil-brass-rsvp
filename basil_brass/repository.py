"""Database access for events and guests. No web code here."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import timedelta

from . import clock, policy, schedule_rules
from .db import STATUS_PENDING
from .roster import Event, Guest


class EventExistsError(Exception):
    def __init__(self, event_id: str):
        super().__init__(event_id)
        self.event_id = event_id


def create_event(conn: sqlite3.Connection, event: Event, guests: list[Guest]) -> int:
    """Save an event and all its guests in one transaction; return the event's row id.

    Raises EventExistsError if the Event ID is already taken. Existing events are
    never modified. If anything fails, nothing is saved.
    """
    now = clock.now_iso()
    with conn:  # commit on success, roll back on any exception
        try:
            cur = conn.execute(
                "INSERT INTO events (event_id, name, venue_capacity, host_email,"
                " reminder_gap_minutes, rsvp_window_minutes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (event.event_id, event.name, event.venue_capacity, event.host_email,
                 event.reminder_gap_minutes, event.rsvp_window_minutes, now),
            )
        except sqlite3.IntegrityError:
            raise EventExistsError(event.event_id) from None
        event_pk = cur.fetchone()[0]
        conn.executemany(
            "INSERT INTO guests (event_pk, guest_id, name, email, is_vip, status)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [(event_pk, g.guest_id, g.name, g.email, int(g.is_vip), STATUS_PENDING) for g in guests],
        )
    return event_pk


_DASHBOARD_SQL = """
SELECT e.id, e.event_id, e.name, e.host_email, e.venue_capacity,
       e.reminder_gap_minutes, e.rsvp_window_minutes, e.created_at,
       COUNT(g.id)                                   AS total_guests,
       COALESCE(SUM(g.is_vip), 0)                    AS vip_count,
       COALESCE(SUM(CASE WHEN g.status = 'PENDING' THEN 1 ELSE 0 END), 0)        AS pending_count,
       COALESCE(SUM(CASE WHEN g.invite_status = 'SENT' THEN 1 ELSE 0 END), 0)    AS invitations_sent,
       COALESCE(SUM(CASE WHEN g.invite_status = 'FAILED' THEN 1 ELSE 0 END), 0)  AS invitations_failed,
       COALESCE(SUM(CASE WHEN g.invite_status IN ('NOT_SENT', 'SENDING') THEN 1 ELSE 0 END), 0) AS invitations_pending,
       COALESCE(SUM(CASE WHEN g.status = 'YES' THEN 1 ELSE 0 END), 0)            AS yes_count,
       COALESCE(SUM(CASE WHEN g.status = 'NO' THEN 1 ELSE 0 END), 0)             AS no_count,
       COALESCE(SUM(CASE WHEN g.status = 'UNCLEAR' THEN 1 ELSE 0 END), 0)        AS unclear_count,
       COALESCE(SUM(CASE WHEN g.status = 'STOP' THEN 1 ELSE 0 END), 0)           AS stop_count,
       COALESCE(SUM(CASE WHEN g.status = 'PENDING' AND g.invite_status = 'SENT' THEN 1 ELSE 0 END), 0) AS responses_pending,
       COALESCE(SUM(CASE WHEN g.status = 'UNCLEAR_AFTER_CLARIFICATION' THEN 1 ELSE 0 END), 0) AS uac_count,
       COALESCE(SUM(CASE WHEN g.reminder_count >= 1 THEN 1 ELSE 0 END), 0)        AS reminders_1_sent,
       COALESCE(SUM(CASE WHEN g.reminder_count >= 2 THEN 1 ELSE 0 END), 0)        AS reminders_2_sent,
       COALESCE(SUM(CASE WHEN g.clarification_status != 'NONE' THEN 1 ELSE 0 END), 0) AS clarifications_sent,
       COALESCE(SUM(CASE WHEN g.final_status = 'ATTENDING' THEN 1 ELSE 0 END), 0)  AS attending_guests,
       COALESCE(SUM(g.seats), 0)                       AS attending_seats,
       COALESCE(SUM(CASE WHEN g.final_status = 'WAITLISTED' THEN 1 ELSE 0 END), 0) AS waitlisted_guests,
       COALESCE(SUM(CASE WHEN g.final_status = 'WAITLISTED' THEN g.seats_requested ELSE 0 END), 0) AS waitlisted_seats,
       COALESCE(SUM(CASE WHEN g.final_status = 'DECLINED' THEN 1 ELSE 0 END), 0)   AS declined_guests,
       COALESCE(SUM(CASE WHEN g.final_status = 'NO_REPLY' THEN 1 ELSE 0 END), 0)   AS no_reply_guests,
       COALESCE(SUM(CASE WHEN g.final_status = 'NO_REPLY' AND g.is_vip = 1 THEN 1 ELSE 0 END), 0) AS vip_no_reply_count,
       e.allocated_at,
       e.invitations_started_at
FROM events e LEFT JOIN guests g ON g.event_pk = e.id
{where}
GROUP BY e.id
{order}
"""


def _dashboard(row: sqlite3.Row) -> dict:
    closes = schedule_rules.window_closes_at(row["invitations_started_at"], row["rsvp_window_minutes"])
    return {
        "event_id": row["event_id"],
        "event_name": row["name"],
        "host_email": row["host_email"],
        "venue_capacity": row["venue_capacity"],
        "reminder_gap_minutes": row["reminder_gap_minutes"],
        "rsvp_window_minutes": row["rsvp_window_minutes"],
        "created_at": row["created_at"],
        "total_guests": row["total_guests"],
        "vip_count": row["vip_count"],
        "non_vip_count": row["total_guests"] - row["vip_count"],
        "pending_count": row["pending_count"],
        "invitations_sent": row["invitations_sent"],
        "invitations_pending": row["invitations_pending"],
        "invitations_failed": row["invitations_failed"],
        "invitations_started_at": row["invitations_started_at"],
        "yes_count": row["yes_count"],
        "no_count": row["no_count"],
        "unclear_count": row["unclear_count"],
        "stop_count": row["stop_count"],
        "unclear_after_clarification_count": row["uac_count"],
        "responses_received": (row["yes_count"] + row["no_count"] + row["unclear_count"]
                               + row["stop_count"] + row["uac_count"]),
        "responses_pending": row["responses_pending"],
        "reminders_1_sent": row["reminders_1_sent"],
        "reminders_2_sent": row["reminders_2_sent"],
        "clarifications_sent": row["clarifications_sent"],
        "unresolved_count": row["unclear_count"],  # replied, but not clearly, and not yet settled
        "rsvp_closes_at": closes.isoformat(timespec="seconds") if closes else None,
        "window_open": bool(closes and clock.now() < closes),
        "allocation_final": row["allocated_at"] is not None,
        "allocated_at": row["allocated_at"],
        "attending_guests": row["attending_guests"],
        "attending_seats": row["attending_seats"],
        "waitlisted_guests": row["waitlisted_guests"],
        "waitlisted_seats": row["waitlisted_seats"],
        "declined_guests": row["declined_guests"],
        "no_reply_guests": row["no_reply_guests"],
        "vip_no_reply_count": row["vip_no_reply_count"],
    }


def get_event_dashboard(conn: sqlite3.Connection, event_id: str) -> dict | None:
    row = conn.execute(
        _DASHBOARD_SQL.format(where="WHERE lower(e.event_id) = lower(?)", order=""), (event_id,)
    ).fetchone()
    return _dashboard(row) if row else None


def list_events(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(_DASHBOARD_SQL.format(where="", order="ORDER BY e.id DESC")).fetchall()
    return [_dashboard(r) for r in rows]


def list_guests(conn: sqlite3.Connection, event_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT g.guest_id, g.name, g.email, g.is_vip, g.status, g.invite_status, g.plus_ones, g.dietary,"
        " g.reminder_count, g.clarification_status, g.final_status, g.final_reason, g.seats,"
        " g.seats_requested, g.allocation_rank, g.first_yes_at"
        " FROM guests g JOIN events e ON e.id = g.event_pk"
        " WHERE lower(e.event_id) = lower(?) ORDER BY g.id",
        (event_id,),
    ).fetchall()
    return [
        {"guest_id": r["guest_id"], "name": r["name"], "email": r["email"],
         "is_vip": bool(r["is_vip"]), "status": r["status"], "invite_status": r["invite_status"],
         "plus_ones": r["plus_ones"], "dietary": json.loads(r["dietary"] or "[]"),
         "reminder_count": r["reminder_count"], "clarification_status": r["clarification_status"],
         "counts_as": _counts_as(r["status"]),
         "final_status": r["final_status"], "final_reason": r["final_reason"], "seats": r["seats"],
         "seats_requested": r["seats_requested"], "allocation_rank": r["allocation_rank"],
         "first_yes_at": r["first_yes_at"]}
        for r in rows
    ]


def _counts_as(status: str) -> str | None:
    outcome = policy.decided_outcome(status)
    return f"{outcome[0]} ({outcome[1]})" if outcome else None


# ---- invitations -------------------------------------------------------------

def _now() -> str:
    return clock.now_iso()


def get_event_row(conn: sqlite3.Connection, event_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM events WHERE lower(event_id) = lower(?)", (event_id,)).fetchone()


def guests_to_invite(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    """Guests with no successful invitation yet (never tried, or a previous attempt failed)."""
    return conn.execute(
        "SELECT * FROM guests WHERE event_pk = ? AND invite_status IN ('NOT_SENT', 'FAILED') ORDER BY id",
        (event_pk,),
    ).fetchall()


def mark_invitations_started(conn: sqlite3.Connection, event_pk: int) -> None:
    with conn:
        conn.execute(
            "UPDATE events SET invitations_started_at = ? WHERE id = ? AND invitations_started_at IS NULL",
            (_now(), event_pk),
        )


def claim_guest_for_invite(conn: sqlite3.Connection, guest_pk: int) -> bool:
    """Atomically move a guest to SENDING. False if another request already claimed or sent it."""
    with conn:
        cur = conn.execute(
            "UPDATE guests SET invite_status = 'SENDING', invite_claimed_at = ?"
            " WHERE id = ? AND invite_status IN ('NOT_SENT', 'FAILED')",
            (_now(), guest_pk),
        )
    return cur.rowcount == 1


def record_invitation_result(conn: sqlite3.Connection, *, event_pk: int, guest_pk: int, recipient: str,
                             subject: str, body: str, message_id: str, transport: str,
                             error: str | None) -> None:
    """Log the attempt and set the guest's invitation status together, in one transaction."""
    status = "FAILED" if error else "SENT"
    now = _now()
    with conn:
        conn.execute(
            "INSERT INTO email_logs (event_pk, guest_pk, direction, kind, status, error, transport,"
            " message_id, recipient, subject, body, created_at)"
            " VALUES (?, ?, 'OUT', 'INVITATION', ?, ?, ?, ?, ?, ?, ?, ?)",
            (event_pk, guest_pk, status, error, transport, message_id, recipient, subject, body, now),
        )
        conn.execute(
            "UPDATE guests SET invite_status = ?, invited_at = ? WHERE id = ?",
            (status, now if status == "SENT" else None, guest_pk),
        )


def list_email_logs(conn: sqlite3.Connection, event_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT l.id, l.direction, l.kind, l.status, l.error, l.transport, l.recipient, l.subject,"
        " l.body, l.created_at, g.guest_id, g.name AS guest_name"
        " FROM email_logs l JOIN events e ON e.id = l.event_pk LEFT JOIN guests g ON g.id = l.guest_pk"
        " WHERE lower(e.event_id) = lower(?) ORDER BY l.id",
        (event_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---- incoming email and RSVP responses -----------------------------------------

def get_inbox_row(conn: sqlite3.Connection, dedupe_key: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM inbox_messages WHERE dedupe_key = ?", (dedupe_key,)).fetchone()


def store_inbox_message(conn: sqlite3.Connection, key: str, msg) -> None:
    """Record an email that arrived through a real receiver (no-op if we already have it)."""
    with conn:
        conn.execute(
            "INSERT INTO inbox_messages (dedupe_key, message_id, from_address, subject, body,"
            " in_reply_to, refs, received_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NEW')"
            " ON CONFLICT (dedupe_key) DO NOTHING",
            (key, msg.message_id, msg.from_address, msg.subject, msg.body, msg.in_reply_to,
             " ".join(msg.references), msg.received_iso()),
        )


def claim_inbox_message(conn: sqlite3.Connection, inbox_id: int) -> bool:
    """NEW -> PROCESSING, atomically. False if someone else already took it (duplicate)."""
    with conn:
        cur = conn.execute("UPDATE inbox_messages SET status = 'PROCESSING' WHERE id = ? AND status = 'NEW'", (inbox_id,))
    return cur.rowcount == 1


def finish_inbox_message(conn: sqlite3.Connection, inbox_id: int, status: str, detail: str | None) -> None:
    with conn:
        conn.execute("UPDATE inbox_messages SET status = ?, detail = ?, processed_at = ? WHERE id = ?",
                     (status, detail, _now(), inbox_id))


def _window_closed_at(conn: sqlite3.Connection, guest_pk: int, moment: str) -> bool:
    """Was the event's RSVP window already closed at `moment`? (False if invitations never went out.)"""
    row = conn.execute("SELECT e.invitations_started_at AS started, e.rsvp_window_minutes AS minutes"
                       " FROM guests g JOIN events e ON e.id = g.event_pk WHERE g.id = ?", (guest_pk,)).fetchone()
    closes = schedule_rules.window_closes_at(row["started"], row["minutes"])
    return closes is not None and clock.parse(moment) >= closes


def save_response(conn: sqlite3.Connection, *, inbox_id: int, event_pk: int, guest_pk: int, msg,
                  interp, matched_by: str) -> None:
    """Store the reply with its interpretation and update the guest, in one transaction.

    A reply written after the RSVP window closed is stored (and shown) but does not change the guest's
    answer, so the final result stays what it was at close. The only exception is STOP, which is always honoured
    for contact purposes.
    """
    now = _now()
    received = msg.received_iso()
    audit = interp.audit()
    audit["matched_by"] = matched_by
    with conn:
        late = _window_closed_at(conn, guest_pk, received)
        if late:
            audit["after_window_closed"] = True
        conn.execute(
            "INSERT INTO rsvp_responses (guest_pk, event_pk, inbox_message_id, from_address, subject, raw_text,"
            " intent, plus_ones, dietary, ai_result, interpreter, received_at, processed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (guest_pk, event_pk, inbox_id, msg.from_address, msg.subject, msg.body, interp.intent,
             interp.plus_ones, json.dumps(interp.dietary), json.dumps(audit), interp.interpreter,
             received, now),
        )
        if late:
            if interp.intent == "STOP":
                conn.execute("UPDATE guests SET contact_blocked = 1 WHERE id = ?", (guest_pk,))
        else:
            _update_guest(conn, guest_pk, interp, now, received)
        conn.execute("UPDATE inbox_messages SET status = 'PROCESSED', detail = ?, processed_at = ? WHERE id = ?",
                     (f"matched by {matched_by}" + (" (after the RSVP window closed: not applied)" if late else ""),
                      now, inbox_id))


def _update_guest(conn: sqlite3.Connection, guest_pk: int, interp, now: str, received_at: str) -> None:
    """Apply one interpreted reply to the guest's RSVP status (rules in policy.py).

    * STOP overrides everything and is permanent.
    * YES / NO replace the previous answer (the latest clear answer wins), even after a clarification.
    * UNCLEAR only moves a guest who has not given a clear answer; it never erases an earlier YES or NO.
    * An UNCLEAR reply that arrives AFTER the clarification email was sent means the guest is still unclear:
      they become UNCLEAR_AFTER_CLARIFICATION (counted as not attending).
    * Dietary notes accumulate; the plus-one count is the latest YES's count.
    * Place in line (first_yes_at): set when the guest becomes YES, kept when they only change their
      plus-ones, cleared if they stop being YES.
    """
    g = conn.execute("SELECT status, plus_ones, dietary, clarification_status, clarification_sent_at, first_yes_at"
                     " FROM guests WHERE id = ?", (guest_pk,)).fetchone()
    if g["status"] == policy.STOP:
        return
    status, plus, first_yes = g["status"], g["plus_ones"], g["first_yes_at"]
    diet = json.loads(g["dietary"] or "[]")
    clarification = g["clarification_status"]
    answers_clarification = (
        clarification == policy.CLARIFICATION_SENT and g["clarification_sent_at"] is not None
        and clock.parse(received_at) >= clock.parse(g["clarification_sent_at"])
    )

    if interp.intent == "STOP":
        status, plus = policy.STOP, 0
    elif interp.intent == "YES":
        if status != policy.YES or not first_yes:
            first_yes = received_at
        status, plus = policy.YES, interp.plus_ones
    elif interp.intent == "NO":
        status, plus = policy.NO, 0
    elif answers_clarification:
        status = policy.UNCLEAR_AFTER_CLARIFICATION
    elif status in (policy.PENDING, policy.UNCLEAR):
        status = policy.UNCLEAR
    if status != policy.YES:
        first_yes = None

    if answers_clarification:
        clarification = (policy.CLARIFICATION_UNRESOLVED if interp.intent == "UNCLEAR"
                         else policy.CLARIFICATION_ANSWERED)
    if interp.intent in ("YES", "UNCLEAR"):
        known = {d.lower() for d in diet}
        diet += [d for d in interp.dietary if d.lower() not in known]
    conn.execute("UPDATE guests SET status = ?, plus_ones = ?, dietary = ?, responded_at = ?,"
                 " clarification_status = ?, first_yes_at = ?, contact_blocked = CASE WHEN ? = 1 THEN 1 ELSE contact_blocked END WHERE id = ?",
                 (status, plus, json.dumps(diet), now, clarification, first_yes,
                  1 if interp.intent == "STOP" else 0, guest_pk))


def list_responses(conn: sqlite3.Connection, event_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT r.id, r.from_address, r.subject, r.raw_text, r.intent, r.plus_ones, r.dietary, r.ai_result,"
        " r.interpreter, r.received_at, r.processed_at, g.guest_id, g.name AS guest_name"
        " FROM rsvp_responses r JOIN guests g ON g.id = r.guest_pk JOIN events e ON e.id = r.event_pk"
        " WHERE lower(e.event_id) = lower(?) ORDER BY r.id",
        (event_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["dietary"] = json.loads(d["dietary"] or "[]")
        d["ai_result"] = json.loads(d["ai_result"] or "{}")
        out.append(d)
    return out


def list_inbox(conn: sqlite3.Connection, status: str | None = None) -> list[dict]:
    sql = ("SELECT id, from_address, subject, body, received_at, status, detail, processed_at"
           " FROM inbox_messages")
    args: tuple = ()
    if status:
        sql += " WHERE status = ?"
        args = (status,)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args).fetchall()]


# ---- follow-up emails (reminders and clarification) ------------------------------

@contextmanager
def immediate(conn: sqlite3.Connection):
    """A write transaction that takes the database lock up front, so a re-check and the change
    that depends on it cannot be interleaved with another process's change."""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def events_with_open_invitations(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM events WHERE invitations_started_at IS NOT NULL ORDER BY id").fetchall()


def followup_candidates(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM guests WHERE event_pk = ? AND invite_status = 'SENT' AND status IN ('PENDING', 'UNCLEAR')"
        " ORDER BY id", (event_pk,)).fetchall()


def invitation_message_id(conn: sqlite3.Connection, guest_pk: int) -> str | None:
    row = conn.execute("SELECT message_id FROM email_logs WHERE guest_pk = ? AND kind = 'INVITATION'"
                       " AND status = 'SENT' ORDER BY id LIMIT 1", (guest_pk,)).fetchone()
    return row["message_id"] if row else None


def claim_followup(conn: sqlite3.Connection, *, event_pk: int, guest_pk: int, kind: str, message,
                   transport_name: str, now) -> int | None:
    """Reserve one follow-up email for a guest. Returns the email_logs id, or None if it must not be sent.

    Inside one locked transaction this re-checks that the follow-up is STILL due (the guest may have just
    replied, said STOP, or another scheduler may have sent it), then records the email as SENDING and
    updates the guest's counters. The database's unique index makes a second claim impossible.
    """
    stamp = now.isoformat(timespec="seconds")
    with immediate(conn):
        guest = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_pk,)).fetchone()
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_pk,)).fetchone()
        if schedule_rules.next_followup(guest, event, now) != kind:
            return None
        try:
            cur = conn.execute(
                "INSERT INTO email_logs (event_pk, guest_pk, direction, kind, status, transport, message_id,"
                " recipient, subject, body, created_at) VALUES (?, ?, 'OUT', ?, 'SENDING', ?, ?, ?, ?, ?, ?) RETURNING id",
                (event_pk, guest_pk, kind, transport_name, message.message_id, message.to, message.subject,
                 message.body, stamp))
        except sqlite3.IntegrityError:
            return None
        if kind == policy.KIND_REMINDER_1:
            conn.execute("UPDATE guests SET reminder_count = 1, first_reminder_at = ? WHERE id = ?", (stamp, guest_pk))
        elif kind == policy.KIND_REMINDER_2:
            conn.execute("UPDATE guests SET reminder_count = 2, second_reminder_at = ? WHERE id = ?", (stamp, guest_pk))
        else:
            conn.execute("UPDATE guests SET clarification_status = 'SENT', clarification_sent_at = ? WHERE id = ?",
                         (stamp, guest_pk))
        return cur.fetchone()[0]


STALE_SECONDS = 180


def release_stale_claims(conn: sqlite3.Connection, now) -> int:
    """Recover from a run that was killed half-way (serverless timeout, crash): anything still reserved
    (SENDING) after STALE_SECONDS is marked FAILED so the next run retries it instead of leaving it stuck forever.
    Returns how many reservations were released."""
    cutoff = (now - timedelta(seconds=STALE_SECONDS)).isoformat(timespec="seconds")
    released = 0
    # look first (no locks); lock only the specific stale rows, one at a time, so concurrent requests can't deadlock
    stale = conn.execute(
        "SELECT id FROM guests WHERE invite_status = 'SENDING'"
        " AND (invite_claimed_at IS NULL OR invite_claimed_at < ?) ORDER BY id", (cutoff,)).fetchall()
    for row in stale:
        with conn:
            cur = conn.execute(
                "UPDATE guests SET invite_status = 'FAILED' WHERE id = ? AND invite_status = 'SENDING'"
                " AND (invite_claimed_at IS NULL OR invite_claimed_at < ?)", (row["id"], cutoff))
        released += max(cur.rowcount, 0)
    rows = conn.execute(
        "SELECT id, event_pk, guest_pk, kind FROM email_logs WHERE direction = 'OUT' AND status = 'SENDING'"
        " AND created_at < ?", (cutoff,)).fetchall()
    note = "Interrupted before it finished; it will be retried."
    for r in rows:
        if r["kind"] in (policy.KIND_ESCALATION, policy.KIND_FINAL_HEADCOUNT):
            finish_host_email(conn, log_id=r["id"], event_pk=r["event_pk"], guest_pk=r["guest_pk"], kind=r["kind"],
                              error=note, now=now)
        elif r["guest_pk"] is not None:
            finish_followup(conn, log_id=r["id"], guest_pk=r["guest_pk"], kind=r["kind"], error=note, now=now)
        else:
            continue
        released += 1
    return released


def finish_followup(conn: sqlite3.Connection, *, log_id: int, guest_pk: int, kind: str, error: str | None, now) -> None:
    """Mark the reserved email SENT, or FAILED (releasing the reservation so it can be retried later)."""
    with conn:
        if error is None:
            conn.execute("UPDATE email_logs SET status = 'SENT' WHERE id = ?", (log_id,))
            conn.execute("UPDATE guests SET followup_failures = 0, followup_retry_at = NULL WHERE id = ?", (guest_pk,))
            return
        conn.execute("UPDATE email_logs SET status = 'FAILED', error = ? WHERE id = ?", (error, log_id))
        if kind == policy.KIND_REMINDER_1:
            undo = "reminder_count = 0, first_reminder_at = NULL, "
        elif kind == policy.KIND_REMINDER_2:
            undo = "reminder_count = 1, second_reminder_at = NULL, "
        elif kind == policy.KIND_CLARIFICATION:
            undo = "clarification_status = 'NONE', clarification_sent_at = NULL, "
        else:
            undo = ""   # waitlist notice: nothing was counted
        retry = (now + timedelta(minutes=schedule_rules.RETRY_DELAY_MINUTES)).isoformat(timespec="seconds")
        conn.execute(f"UPDATE guests SET {undo}followup_failures = followup_failures + 1,"
                     " followup_retry_at = ? WHERE id = ?", (retry, guest_pk))


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# ---- seat allocation at window close ------------------------------------------------

def allocation_inputs(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, guest_id, is_vip, status, plus_ones, first_yes_at, responded_at, invite_status,"
                        " contact_blocked FROM guests WHERE event_pk = ? ORDER BY id", (event_pk,)).fetchall()


def events_to_close(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Events whose invitations went out and whose allocation has not been made yet."""
    return conn.execute("SELECT * FROM events WHERE invitations_started_at IS NOT NULL AND allocated_at IS NULL"
                        " ORDER BY id").fetchall()


def events_allocated(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM events WHERE allocated_at IS NOT NULL ORDER BY id").fetchall()


def save_allocation(conn: sqlite3.Connection, event_pk: int, decisions: dict[int, object], now: str) -> bool:
    """Store the final result for every guest and mark the event allocated. Done once: returns False if
    the event was already allocated, in which case nothing is changed."""
    with immediate(conn):
        done = conn.execute("SELECT allocated_at FROM events WHERE id = ?", (event_pk,)).fetchone()
        if done is None or done["allocated_at"] is not None:
            return False
        for guest_pk, d in decisions.items():
            conn.execute(
                "UPDATE guests SET final_status = ?, final_reason = ?, seats = ?, seats_requested = ?,"
                " allocation_rank = ?, followup_failures = 0, followup_retry_at = NULL WHERE id = ?",
                (d.final_status, d.reason, d.seats, d.seats_requested, d.rank, guest_pk))
        conn.execute("UPDATE events SET allocated_at = ? WHERE id = ?", (now, event_pk))
    return True


def waitlisted_without_notice(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT g.* FROM guests g WHERE g.event_pk = ? AND g.final_status = 'WAITLISTED' AND g.contact_blocked = 0"
        " AND g.status != 'STOP' AND NOT EXISTS (SELECT 1 FROM email_logs l WHERE l.guest_pk = g.id"
        " AND l.kind = 'WAITLIST_NOTICE' AND l.status IN ('SENDING', 'SENT')) ORDER BY g.id", (event_pk,)).fetchall()


def claim_notice(conn: sqlite3.Connection, *, event_pk: int, guest_pk: int, message, transport_name: str, now) -> int | None:
    """Reserve the one waitlist notice for a guest (re-checked inside a locked transaction)."""
    with immediate(conn):
        g = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_pk,)).fetchone()
        if (g["final_status"] != policy.FINAL_WAITLISTED or g["contact_blocked"] or g["status"] == policy.STOP
                or g["followup_failures"] >= schedule_rules.MAX_FAILED_ATTEMPTS
                or (g["followup_retry_at"] and now < clock.parse(g["followup_retry_at"]))):
            return None
        try:
            cur = conn.execute(
                "INSERT INTO email_logs (event_pk, guest_pk, direction, kind, status, transport, message_id,"
                " recipient, subject, body, created_at) VALUES (?, ?, 'OUT', 'WAITLIST_NOTICE', 'SENDING', ?, ?, ?, ?, ?, ?) RETURNING id",
                (event_pk, guest_pk, transport_name, message.message_id, message.to, message.subject, message.body,
                 now.isoformat(timespec="seconds")))
        except sqlite3.IntegrityError:
            return None
        return cur.fetchone()[0]


# ---- emails to the host at window close ---------------------------------------------

def report_rows(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    """Guests in roster order with what the allocation stored; the only input to the final report."""
    return conn.execute("SELECT guest_id, final_status, seats, dietary FROM guests WHERE event_pk = ? ORDER BY id",
                        (event_pk,)).fetchall()


def silent_vips_without_escalation(conn: sqlite3.Connection, event_pk: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT g.* FROM guests g WHERE g.event_pk = ? AND g.is_vip = 1 AND g.final_status = 'NO_REPLY'"
        " AND NOT EXISTS (SELECT 1 FROM email_logs l WHERE l.guest_pk = g.id AND l.kind = 'ESCALATION'"
        " AND l.status IN ('SENDING', 'SENT')) ORDER BY g.id", (event_pk,)).fetchall()


def final_headcount_pending(conn: sqlite3.Connection, event_pk: int) -> bool:
    row = conn.execute("SELECT 1 FROM email_logs WHERE event_pk = ? AND kind = 'FINAL_HEADCOUNT'"
                       " AND status IN ('SENDING', 'SENT')", (event_pk,)).fetchone()
    return row is None


def claim_host_email(conn: sqlite3.Connection, *, event_pk: int, guest_pk: int | None, kind: str, message,
                     transport_name: str, now) -> int | None:
    """Reserve one email to the host (the final report, or an escalation). None if it must not be sent now."""
    with immediate(conn):
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_pk,)).fetchone()
        if event["allocated_at"] is None:
            return None                                   # never before the result is stored
        if kind == policy.KIND_FINAL_HEADCOUNT:
            failures, retry = event["report_failures"], event["report_retry_at"]
        else:
            g = conn.execute("SELECT * FROM guests WHERE id = ?", (guest_pk,)).fetchone()
            if not g["is_vip"] or g["final_status"] != policy.FINAL_NO_REPLY:
                return None
            failures, retry = g["followup_failures"], g["followup_retry_at"]
        if failures >= policy.MAX_HOST_EMAIL_ATTEMPTS or (retry and now < clock.parse(retry)):
            return None
        try:
            cur = conn.execute(
                "INSERT INTO email_logs (event_pk, guest_pk, direction, kind, status, transport, message_id,"
                " recipient, subject, body, created_at) VALUES (?, ?, 'OUT', ?, 'SENDING', ?, ?, ?, ?, ?, ?) RETURNING id",
                (event_pk, guest_pk, kind, transport_name, message.message_id, message.to, message.subject,
                 message.body, now.isoformat(timespec="seconds")))
        except sqlite3.IntegrityError:
            return None
        return cur.fetchone()[0]


def finish_host_email(conn: sqlite3.Connection, *, log_id: int, event_pk: int, guest_pk: int | None, kind: str,
                      error: str | None, now) -> None:
    with conn:
        if error is None:
            conn.execute("UPDATE email_logs SET status = 'SENT' WHERE id = ?", (log_id,))
            return
        conn.execute("UPDATE email_logs SET status = 'FAILED', error = ? WHERE id = ?", (error, log_id))
        retry = (now + timedelta(minutes=schedule_rules.RETRY_DELAY_MINUTES)).isoformat(timespec="seconds")
        if kind == policy.KIND_FINAL_HEADCOUNT:
            conn.execute("UPDATE events SET report_failures = report_failures + 1, report_retry_at = ? WHERE id = ?",
                         (retry, event_pk))
        else:
            conn.execute("UPDATE guests SET followup_failures = followup_failures + 1, followup_retry_at = ?"
                         " WHERE id = ?", (retry, guest_pk))


def host_report_status(conn: sqlite3.Connection, event_pk: int) -> dict:
    """What the dashboard shows about the emails to the host."""
    def row(kind, guest_pk=None):
        sql = ("SELECT status, created_at, error FROM email_logs WHERE event_pk = ? AND kind = ?"
               + (" AND guest_pk = ?" if guest_pk else "") + " ORDER BY id DESC LIMIT 1")
        return conn.execute(sql, (event_pk, kind) + ((guest_pk,) if guest_pk else ())).fetchone()
    final = row(policy.KIND_FINAL_HEADCOUNT)
    event = conn.execute("SELECT allocated_at, report_failures FROM events WHERE id = ?", (event_pk,)).fetchone()
    escalations = []
    for g in conn.execute("SELECT id, guest_id, name FROM guests WHERE event_pk = ? AND is_vip = 1"
                          " AND final_status = 'NO_REPLY' ORDER BY id", (event_pk,)).fetchall():
        e = row(policy.KIND_ESCALATION, g["id"])
        escalations.append({"guest_id": g["guest_id"], "name": g["name"],
                            "status": e["status"] if e else "PENDING", "sent_at": e["created_at"] if e else None})
    return {
        "final_headcount": {
            "status": final["status"] if final else ("PENDING" if event["allocated_at"] else "NOT_DUE"),
            "sent_at": final["created_at"] if final and final["status"] == "SENT" else None,
            "failed_attempts": event["report_failures"],
            "last_error": final["error"] if final and final["status"] == "FAILED" else None,
        },
        "escalations": escalations,
    }
