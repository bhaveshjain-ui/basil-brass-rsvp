"""The scheduler: one `tick` that handles new replies and then sends whatever follow-ups are due,
plus a background thread that runs a tick at regular intervals.

All state lives in the database (timestamps, counters, unique indexes), so:
  * stopping and restarting the app never repeats or skips a reminder
  * two ticks running at the same moment cannot send the same email twice
  * events run independently, each with its own reminder gap and window

Once an event's RSVP window has closed, the tick also allocates its seats (once) and sends the waitlist notices.

Every tick first reads the inbox, so a guest who has just replied is never sent a reminder.
If the inbox cannot be read or interpreted, the tick sends nothing and reports the error.
"""
import json
import logging
import os
import threading
from contextlib import closing
from dataclasses import dataclass, field

from . import budget, clock, repository
from .ai import get_interpreter
from .db import connect
from .closing import finalize_due_events
from .followups import FollowupRun, run_followups
from .mail import ConfigError, get_receiver, get_transport
from .mail.config import email_mode
from .responses import process_inbox

log = logging.getLogger("basil_brass.scheduler")
DEFAULT_INTERVAL_SECONDS = 30
LAST_TICK_KEY = "scheduler_last_tick"


@dataclass
class TickResult:
    ran_at: str = ""
    replies_processed: int = 0
    followups: dict = field(default_factory=dict)
    closing: dict = field(default_factory=dict)
    error: str | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def tick(conn=None, *, transport=None, receiver=None, interpreter=None) -> TickResult:
    """Run one scheduler pass. Dependencies can be injected (tests); otherwise they come from configuration."""
    own = conn is None
    conn = conn or connect()
    now = clock.now()
    budget.start()
    result = TickResult(ran_at=now.isoformat(timespec="seconds"))
    try:
        try:
            repository.release_stale_claims(conn, now)
        except Exception:
            pass
        try:
            transport = transport or get_transport()
            receiver = receiver or get_receiver(conn)
            interpreter = interpreter or get_interpreter()
            result.replies_processed = len(process_inbox(conn, receiver, interpreter))
        except ConfigError as exc:
            result.error = f"Not configured: {exc}"
            return result
        except Exception as exc:
            result.error = f"Could not read the inbox, so nothing was sent: {exc}"
            return result
        run: FollowupRun = run_followups(conn, transport, now)
        result.followups = run.as_dict()
        closing = finalize_due_events(conn, transport, now)
        result.closing = closing.as_dict()
        errors = run.errors + closing.errors
        if errors:
            result.error = "; ".join(errors[:3])
        return result
    finally:
        try:
            repository.set_setting(conn, LAST_TICK_KEY, json.dumps(result.as_dict()))
        finally:
            if own:
                conn.close()


def last_tick(conn) -> dict | None:
    raw = repository.get_setting(conn, LAST_TICK_KEY)
    return json.loads(raw) if raw else None


# ---- background thread ----------------------------------------------------------

def scheduler_enabled() -> bool:
    """Whether the background thread runs. It never does on Vercel (functions are short-lived there);
    the cron endpoint /api/cron/tick does the same work on a schedule instead."""
    if os.environ.get("VERCEL"):
        return False
    return (os.environ.get("BASIL_BRASS_SCHEDULER") or "on").strip().lower() not in {"off", "0", "false", "no"}


def interval_seconds() -> float:
    try:
        return max(1.0, float(os.environ.get("BASIL_BRASS_SCHEDULER_INTERVAL") or DEFAULT_INTERVAL_SECONDS))
    except ValueError:
        return float(DEFAULT_INTERVAL_SECONDS)


def automatic_sending_allowed() -> bool:
    """In real-email mode the background thread stays paused unless explicitly allowed."""
    try:
        if email_mode() not in ("smtp", "resend", "gmail"):
            return True
    except ConfigError:
        return False
    return (os.environ.get("BASIL_BRASS_SCHEDULER_SMTP") or "").strip().lower() in {"on", "yes", "true", "1"}


class SchedulerThread:
    def __init__(self, interval: float):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="basil-brass-scheduler", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            if automatic_sending_allowed():
                try:
                    tick()
                except Exception:  # never let the thread die
                    log.exception("scheduler tick failed")
            self._stop.wait(self.interval)
