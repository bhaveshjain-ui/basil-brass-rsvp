"""PostgreSQL (Neon) support.

The rest of the application was written against the sqlite3 connection API. Rather than rewrite all of it,
this module makes a psycopg connection look the same where it matters:

  * rows can be read by name (row["id"]), by position (row[0]), as dict(row) and tuple(row)
  * `?` placeholders work
  * `with conn:` commits or rolls back (and does NOT close the connection)
  * a unique-constraint violation raises sqlite3.IntegrityError, which the code already handles
  * "BEGIN IMMEDIATE" (SQLite's way of taking the write lock up front) becomes a transaction-level
    advisory lock, so "re-check, then claim" sequences cannot interleave across processes

SQL written for the application must stay portable: no literal percent signs, no SQLite-only functions.
"""
import sqlite3
from decimal import Decimal

import psycopg
from psycopg import errors as pgerrors
from psycopg.pq import TransactionStatus

# One application-wide lock number. Holding it for the length of a transaction serialises the
# "claim" sequences (invitations, reminders, waitlist notices, host emails), as BEGIN IMMEDIATE does in SQLite.
WRITE_LOCK_KEY = 7294017
SCHEMA_LOCK_KEY = 7294018


class Row:
    """Behaves like sqlite3.Row."""

    __slots__ = ("_names", "_values")

    def __init__(self, names, values):
        self._names = names
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return self._values[self._names.index(key)]
            except ValueError:
                raise IndexError(f"No item with that key: {key}") from None
        return self._values[key]

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        return tuple(self) == tuple(other) if isinstance(other, (Row, tuple)) else NotImplemented

    def __hash__(self):
        return hash(self._values)

    def __repr__(self):
        return f"Row({dict(zip(self._names, self._values))})"


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []

    def make(values):
        return Row(names, [_plain(v) for v in values])

    return make


class PgConnection:
    """A psycopg connection with the small slice of the sqlite3 API the application uses."""

    def __init__(self, raw: psycopg.Connection, schema: str | None = None):
        self.raw = raw
        self.schema = schema

    def _cursor(self):
        """A cursor positioned inside a transaction that already uses the application's schema.

        The schema is chosen with SET LOCAL at the start of EVERY transaction, not once per connection: pooled
        connections (Neon's pgbouncer in transaction mode) may hand a different server connection to the next
        transaction, which would silently forget a session-level SET.
        """
        cur = self.raw.cursor(row_factory=_row_factory)
        if self.schema and self.raw.info.transaction_status == TransactionStatus.IDLE:
            cur.execute(f'SET LOCAL search_path TO "{self.schema}"')
        return cur

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("?", "%s")

    def execute(self, sql: str, params=()):
        cur = self._cursor()
        if sql.strip().upper().startswith("BEGIN IMMEDIATE"):
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK_KEY,))
            return cur
        try:
            cur.execute(self._sql(sql), tuple(params))
        except pgerrors.IntegrityError as exc:
            # Postgres marks the transaction as failed; the caller's `with conn:` / rollback handles it
            raise sqlite3.IntegrityError(str(exc)) from exc
        return cur

    def executemany(self, sql: str, seq):
        cur = self._cursor()
        try:
            cur.executemany(self._sql(sql), [tuple(p) for p in seq])
        except pgerrors.IntegrityError as exc:
            raise sqlite3.IntegrityError(str(exc)) from exc
        return cur

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        try:
            self.raw.close()
        except Exception:
            pass

    @property
    def in_transaction(self) -> bool:
        return self.raw.info.transaction_status != TransactionStatus.IDLE

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.raw.commit()
        else:
            self.raw.rollback()
        return False


def connect(url: str, schema: str | None = None) -> PgConnection:
    # prepare_threshold=None: no server-side prepared statements, so pooled (pgbouncer) Neon URLs work
    raw = psycopg.connect(url, prepare_threshold=None, connect_timeout=15)
    return PgConnection(raw, schema)
