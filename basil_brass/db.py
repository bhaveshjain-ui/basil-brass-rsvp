"""SQLite connection and schema.

By default the database is a SQLite file at data/basil_brass.db (BASIL_BRASS_DB points elsewhere).
Set DATABASE_URL (or BASIL_BRASS_DATABASE_URL) to a Postgres connection string, for example a Neon
database, to use PostgreSQL instead; the same tables are created automatically.

Relationships:
  events 1 --- * guests          (guests.event_pk -> events.id)
  events 1 --- * email_logs      (email_logs.event_pk -> events.id)
  guests 1 --- * email_logs      (email_logs.guest_pk -> guests.id, optional)
  guests 1 --- * rsvp_responses  (rsvp_responses.guest_pk -> guests.id)

Event IDs are unique (case-insensitive). Guest IDs are unique only within their
own event, so two events may both have a guest "G001".

Two separate statuses live on a guest:
  guests.status         the RSVP answer (see policy.py): PENDING until the guest replies, then
                        YES | NO | UNCLEAR | UNCLEAR_AFTER_CLARIFICATION | STOP
  guests.invite_status  the invitation email: NOT_SENT -> SENDING -> SENT | FAILED

Databases created by earlier stages are upgraded in place (see COLUMN_UPGRADES).
"""
import os
import re
import sqlite3
import threading
from pathlib import Path

from . import clock

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "basil_brass.db"

STATUS_PENDING = "PENDING"

INVITE_NOT_SENT = "NOT_SENT"
INVITE_SENDING = "SENDING"
INVITE_SENT = "SENT"
INVITE_FAILED = "FAILED"

TABLES = """
CREATE TABLE IF NOT EXISTS events (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id                TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    name                    TEXT    NOT NULL,
    venue_capacity          INTEGER NOT NULL CHECK (venue_capacity > 0),
    host_email              TEXT    NOT NULL,
    reminder_gap_minutes    INTEGER NOT NULL CHECK (reminder_gap_minutes > 0),
    rsvp_window_minutes     INTEGER NOT NULL CHECK (rsvp_window_minutes > 0),
    created_at              TEXT    NOT NULL,
    invitations_started_at  TEXT,
    allocated_at            TEXT,     -- set once, when the window closed and seats were allocated (final)
    report_failures         INTEGER NOT NULL DEFAULT 0,   -- failed attempts to send the Final headcount email
    report_retry_at         TEXT
);

CREATE TABLE IF NOT EXISTS guests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_pk       INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    guest_id       TEXT    NOT NULL,
    name           TEXT    NOT NULL,
    email          TEXT    NOT NULL,
    is_vip         INTEGER NOT NULL CHECK (is_vip IN (0, 1)),
    status         TEXT    NOT NULL DEFAULT 'PENDING',
    invite_status  TEXT    NOT NULL DEFAULT 'NOT_SENT',
    invited_at     TEXT,
    invite_claimed_at TEXT,                 -- when the invitation was reserved (to recover an interrupted send)
    plus_ones      INTEGER NOT NULL DEFAULT 0,
    dietary        TEXT    NOT NULL DEFAULT '[]',   -- JSON list, accumulated over the guest's replies
    responded_at   TEXT,
    reminder_count         INTEGER NOT NULL DEFAULT 0,
    first_reminder_at      TEXT,
    second_reminder_at     TEXT,
    clarification_status   TEXT    NOT NULL DEFAULT 'NONE',
    clarification_sent_at  TEXT,
    followup_failures      INTEGER NOT NULL DEFAULT 0,   -- failed sends of the follow-up currently due
    followup_retry_at      TEXT,                         -- do not retry before this time
    first_yes_at           TEXT,                         -- when the guest's current YES was given (place in line)
    contact_blocked        INTEGER NOT NULL DEFAULT 0,   -- 1 once the guest has said STOP (even after close)
    final_status           TEXT,                         -- ATTENDING | DECLINED | WAITLISTED | NO_REPLY (set at close)
    final_reason           TEXT,                         -- internal reason behind the final status
    seats                  INTEGER NOT NULL DEFAULT 0,   -- seats granted (guest + plus-ones) if ATTENDING
    seats_requested        INTEGER NOT NULL DEFAULT 0,   -- guest + plus-ones the guest asked for (YES guests)
    allocation_rank        INTEGER,                      -- position in the priority order
    UNIQUE (event_pk, guest_id)
);

-- Small key/value store (the simulated-clock offset, the scheduler's last run).
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per email attempt (sent or failed) so nothing is silently lost.
CREATE TABLE IF NOT EXISTS email_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_pk   INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    guest_pk   INTEGER REFERENCES guests(id) ON DELETE CASCADE,
    direction  TEXT    NOT NULL DEFAULT 'OUT',
    kind       TEXT    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'SENT',
    error      TEXT,
    transport  TEXT,
    message_id TEXT,
    recipient  TEXT    NOT NULL,
    subject    TEXT    NOT NULL,
    body       TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);

-- Every email that arrives (real or simulated), whether or not it could be matched.
CREATE TABLE IF NOT EXISTS inbox_messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key    TEXT    NOT NULL UNIQUE,          -- Message-ID, or a hash when there is none
    message_id    TEXT,
    from_address  TEXT    NOT NULL,
    subject       TEXT    NOT NULL,
    body          TEXT    NOT NULL,
    in_reply_to   TEXT,
    refs          TEXT,                              -- References header, space separated
    received_at   TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'NEW',    -- NEW | PROCESSING | PROCESSED | UNMATCHED
    detail        TEXT,                              -- why a message could not be matched
    processed_at  TEXT
);

-- One row per matched guest reply, with the original text and how it was interpreted.
CREATE TABLE IF NOT EXISTS rsvp_responses (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_pk          INTEGER NOT NULL REFERENCES guests(id) ON DELETE CASCADE,
    event_pk          INTEGER REFERENCES events(id) ON DELETE CASCADE,
    inbox_message_id  INTEGER REFERENCES inbox_messages(id),
    from_address      TEXT,
    subject           TEXT,
    raw_text          TEXT    NOT NULL,             -- the original email body, untouched
    intent            TEXT,                         -- YES | NO | UNCLEAR | STOP
    plus_ones         INTEGER NOT NULL DEFAULT 0 CHECK (plus_ones >= 0),
    dietary           TEXT,                         -- JSON list
    ai_result         TEXT,                         -- JSON: raw interpreter output, validation result, guard flags
    interpreter       TEXT,                         -- CLAUDE | RULES
    received_at       TEXT    NOT NULL,
    processed_at      TEXT
);
"""

# Columns added after Stage 3; applied to databases that were created before.
COLUMN_UPGRADES = {
    "events": {
        "invitations_started_at": "TEXT",
        "allocated_at": "TEXT",
        "report_failures": "INTEGER NOT NULL DEFAULT 0",
        "report_retry_at": "TEXT",
    },
    "guests": {
        "invite_status": "TEXT NOT NULL DEFAULT 'NOT_SENT'",
        "invited_at": "TEXT",
        "invite_claimed_at": "TEXT",
        "plus_ones": "INTEGER NOT NULL DEFAULT 0",
        "dietary": "TEXT NOT NULL DEFAULT '[]'",
        "responded_at": "TEXT",
        "reminder_count": "INTEGER NOT NULL DEFAULT 0",
        "first_reminder_at": "TEXT",
        "second_reminder_at": "TEXT",
        "clarification_status": "TEXT NOT NULL DEFAULT 'NONE'",
        "clarification_sent_at": "TEXT",
        "followup_failures": "INTEGER NOT NULL DEFAULT 0",
        "followup_retry_at": "TEXT",
        "first_yes_at": "TEXT",
        "contact_blocked": "INTEGER NOT NULL DEFAULT 0",
        "final_status": "TEXT",
        "final_reason": "TEXT",
        "seats": "INTEGER NOT NULL DEFAULT 0",
        "seats_requested": "INTEGER NOT NULL DEFAULT 0",
        "allocation_rank": "INTEGER",
    },
    "rsvp_responses": {
        "event_pk": "INTEGER",
        "inbox_message_id": "INTEGER",
        "from_address": "TEXT",
        "subject": "TEXT",
        "intent": "TEXT",
        "ai_result": "TEXT",
        "interpreter": "TEXT",
        "processed_at": "TEXT",
    },
    "email_logs": {
        "direction": "TEXT NOT NULL DEFAULT 'OUT'",
        "status": "TEXT NOT NULL DEFAULT 'SENT'",
        "error": "TEXT",
        "transport": "TEXT",
        "message_id": "TEXT",
    },
}

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_guests_event ON guests(event_pk);
CREATE INDEX IF NOT EXISTS idx_email_logs_event ON email_logs(event_pk);
CREATE INDEX IF NOT EXISTS idx_email_logs_message_id ON email_logs(message_id);
CREATE INDEX IF NOT EXISTS idx_rsvp_guest ON rsvp_responses(guest_pk);
CREATE INDEX IF NOT EXISTS idx_rsvp_event ON rsvp_responses(event_pk);
CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox_messages(status);
-- The database itself guarantees each guest gets at most one first reminder, one second reminder
-- and one clarification (a FAILED attempt does not count, so it can be retried).
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_followup_per_kind
    ON email_logs(guest_pk, kind)
    WHERE kind IN ('REMINDER_1', 'REMINDER_2', 'CLARIFICATION') AND status IN ('SENDING', 'SENT');
-- ...and at most one waitlist notice.
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_waitlist_notice
    ON email_logs(guest_pk) WHERE kind = 'WAITLIST_NOTICE' AND status IN ('SENDING', 'SENT');
-- The host receives exactly one Final headcount email per event, and one escalation per silent VIP.
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_final_headcount
    ON email_logs(event_pk) WHERE kind = 'FINAL_HEADCOUNT' AND status IN ('SENDING', 'SENT');
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_escalation_per_vip
    ON email_logs(guest_pk) WHERE kind = 'ESCALATION' AND status IN ('SENDING', 'SENT');
-- One stored response per incoming email, ever.
CREATE UNIQUE INDEX IF NOT EXISTS uq_response_per_message
    ON rsvp_responses(inbox_message_id) WHERE inbox_message_id IS NOT NULL;
-- The database itself guarantees at most ONE successfully sent invitation per guest.
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_invitation_sent
    ON email_logs(guest_pk)
    WHERE kind = 'INVITATION' AND direction = 'OUT' AND status = 'SENT';
"""


def db_path() -> Path:
    return Path(os.environ.get("BASIL_BRASS_DB", DEFAULT_DB_PATH))


def database_url() -> str | None:
    """The Postgres (Neon) connection string, if one is configured; otherwise None (use SQLite).

    Order: BASIL_BRASS_DATABASE_URL, then an explicit SQLite file (BASIL_BRASS_DB), then the standard
    DATABASE_URL / POSTGRES_URL that the Vercel + Neon integration sets.
    """
    explicit = (os.environ.get("BASIL_BRASS_DATABASE_URL") or "").strip()
    if explicit:
        return explicit
    if (os.environ.get("BASIL_BRASS_DB") or "").strip():
        return None
    for name in ("DATABASE_URL", "POSTGRES_URL"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


def backend() -> str:
    return "postgres" if database_url() else "sqlite"


_SCHEMA_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")


def pg_schema() -> str | None:
    """The Postgres schema that holds this application's tables (BASIL_BRASS_PG_SCHEMA), created if missing.

    Setting it lets the app share a database (for example one Neon database used by several apps) safely:
    its tables live in their own schema and never touch anyone else's. Unset = the database's default schema.
    """
    name = (os.environ.get("BASIL_BRASS_PG_SCHEMA") or "").strip()
    if not name:
        return None
    if not _SCHEMA_NAME.fullmatch(name):
        raise ValueError("BASIL_BRASS_PG_SCHEMA may only contain letters, digits and underscores (and must not start with a digit).")
    return name


# ---- SQLite ---------------------------------------------------------------------------------

def _upgrade_columns(conn: sqlite3.Connection) -> None:
    for table, columns in COLUMN_UPGRADES.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _connect_sqlite() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(TABLES)
    _upgrade_columns(conn)
    conn.executescript(INDEXES)
    conn.commit()
    return conn


# ---- PostgreSQL -----------------------------------------------------------------------------

_PG_READY: set[tuple[str, str | None]] = set()
_PG_LOCK = threading.Lock()


def _statements(script: str) -> list[str]:
    """Split a SQL script into statements (comments removed)."""
    cleaned = "\n".join(line.split("--", 1)[0] for line in script.splitlines())
    return [part.strip() for part in cleaned.split(";") if part.strip()]


def _to_postgres(statement: str) -> str:
    out = statement.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
    # event ids are unique ignoring case: done with an expression index below instead of SQLite's NOCASE collation
    out = re.sub(r"event_id(\s+)TEXT(\s+)NOT NULL UNIQUE COLLATE NOCASE", r"event_id\1TEXT\2NOT NULL", out)
    return out


PG_EXTRA_INDEXES = ["CREATE UNIQUE INDEX IF NOT EXISTS uq_events_event_id_lower ON events (lower(event_id))"]


def _init_postgres(conn) -> None:
    from .pgcompat import SCHEMA_LOCK_KEY
    key = (database_url() or "", pg_schema())
    if key in _PG_READY:
        return
    with _PG_LOCK:
        if key in _PG_READY:
            return
        conn.execute("SELECT pg_advisory_xact_lock(?)", (SCHEMA_LOCK_KEY,))   # one process creates tables at a time
        if pg_schema():
            conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{pg_schema()}"')
        for statement in _statements(TABLES):
            conn.execute(_to_postgres(statement))
        # ALTER TABLE takes an exclusive table lock even when the column already exists, which stalls (and can
        # deadlock with) requests that are running on other instances. Only alter when a column is really missing.
        present = {(r[0], r[1]) for r in conn.execute(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = current_schema()")}
        for table, columns in COLUMN_UPGRADES.items():
            for name, ddl in columns.items():
                if (table, name) not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {ddl}")
        for statement in _statements(INDEXES) + PG_EXTRA_INDEXES:
            conn.execute(statement)
        conn.commit()
        _PG_READY.add(key)


def _connect_postgres(url: str):
    from . import pgcompat
    conn = pgcompat.connect(url, pg_schema())
    _init_postgres(conn)
    return conn


def connect():
    """Open a connection to the configured database (Postgres if a URL is set, otherwise the SQLite file),
    creating or upgrading the tables if needed."""
    url = database_url()
    conn = _connect_postgres(url) if url else _connect_sqlite()
    clock.load_offset(conn)
    return conn
