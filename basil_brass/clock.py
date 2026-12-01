"""The application's clock. Everything time-related (invitations, reminders, replies) reads it from here.

Normally this is the real UTC time. Two controls exist so timing can be tested and demonstrated
without waiting:

  * set_fixed(dt) / advance(...)   in-process control, used by the tests
  * the simulated-time offset      stored in the database (settings table) so it survives a restart
                                   and is shared by the web server and the background scheduler;
                                   changed from the dashboard in simulated email mode only
"""
import sqlite3
from datetime import datetime, timedelta, timezone

_fixed: datetime | None = None
_offset = timedelta(0)
_OFFSET_KEY = "clock_offset_seconds"


def now() -> datetime:
    if _fixed is not None:
        return _fixed
    return datetime.now(timezone.utc) + _offset


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def parse(value: str) -> datetime:
    when = datetime.fromisoformat(value)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


# ---- in-process control (tests) -------------------------------------------------

def set_fixed(when: datetime) -> None:
    global _fixed
    _fixed = when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def advance(delta: timedelta) -> None:
    """Move a fixed clock forward (only meaningful after set_fixed)."""
    global _fixed
    if _fixed is None:
        raise RuntimeError("advance() needs a fixed clock; call set_fixed() first")
    _fixed = _fixed + delta


def reset() -> None:
    """Back to real time with no offset (used between tests)."""
    global _fixed, _offset
    _fixed, _offset = None, timedelta(0)


# ---- simulated-time offset stored in the database -------------------------------

def load_offset(conn: sqlite3.Connection) -> None:
    global _offset
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (_OFFSET_KEY,)).fetchone()
    _offset = timedelta(seconds=int(row["value"])) if row else timedelta(0)


def offset_minutes() -> int:
    return int(_offset.total_seconds() // 60)


def advance_persisted(conn: sqlite3.Connection, minutes: int) -> None:
    global _offset
    load_offset(conn)
    _offset += timedelta(minutes=minutes)
    with conn:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (_OFFSET_KEY, str(int(_offset.total_seconds()))))


def reset_persisted(conn: sqlite3.Connection) -> None:
    global _offset
    _offset = timedelta(0)
    with conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (_OFFSET_KEY,))
