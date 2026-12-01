"""Stage 1: parse and validate the event roster workbook.

Pure logic, no web or email code, so later stages can reuse it as-is.

Workbook layout (also documented in README.md):
  Sheet "Guests": columns  guest_id | name | email | vip
  Sheet "Event":  columns  event_id | event_name | venue_capacity | host_email |
                           reminder_gap_minutes | rsvp_window_minutes
                  with exactly one data row under the header.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import BinaryIO

from openpyxl import load_workbook

GUEST_SHEET = "Guests"
EVENT_SHEET = "Event"
# Column names follow the official BasilBrass_Input_Template.xlsx. Older spellings ("ID", "Event ID",
# "Reminder Gap (minutes)" ...) are still accepted, see _key() and _ALIASES.
GUEST_COLUMNS = ["guest_id", "name", "email", "vip"]
EVENT_COLUMNS = [
    "event_id",
    "event_name",
    "venue_capacity",
    "host_email",
    "reminder_gap_minutes",
    "rsvp_window_minutes",
]

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TRUE = {"yes", "y", "true", "1", "vip"}
_FALSE = {"no", "n", "false", "0"}


@dataclass
class Guest:
    guest_id: str
    name: str
    email: str
    is_vip: bool


@dataclass
class Event:
    event_id: str
    name: str
    venue_capacity: int
    host_email: str
    reminder_gap_minutes: int
    rsvp_window_minutes: int


@dataclass
class RosterResult:
    errors: list[str] = field(default_factory=list)
    event: Event | None = None
    guests: list[Guest] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def vip_count(self) -> int:
        return sum(g.is_vip for g in self.guests)

    @property
    def non_vip_count(self) -> int:
        return len(self.guests) - self.vip_count


def _norm(value) -> str:
    return re.sub(r"\s+", " ", str(value)).strip().lower() if value is not None else ""


def _text(value) -> str:
    return str(value).strip() if value is not None else ""


def _find_sheet(wb, wanted: str):
    for ws in wb.worksheets:
        if _norm(ws.title) == wanted.lower():
            return ws
    return None


def _key(value) -> str:
    """Header comparison key: 'Event ID', 'event_id' and 'EVENT-ID' all match; so do
    'Reminder Gap (minutes)' and 'reminder_gap_minutes'."""
    s = _norm(value).replace("(", " ").replace(")", " ")
    return re.sub(r"[\s_\-]+", " ", s).strip()


# Extra accepted spellings (after _key), e.g. the official template uses guest_id for "ID".
_ALIASES = {"guest_id": ["id"]}


def _header_map(ws, required: list[str]) -> tuple[dict[str, int], list[str]]:
    """Return ({column name: 0-based index}, missing column names)."""
    first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    present = {}
    for i, v in enumerate(first):
        if _key(v):
            present.setdefault(_key(v), i)
    cols = {}
    for c in required:
        for k in [_key(c)] + _ALIASES.get(c, []):
            if k in present:
                cols[c] = present[k]
                break
    return cols, [c for c in required if c not in cols]


def _positive_int(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() and value > 0 else None
    s = str(value).strip()
    return int(s) if s.isdigit() and int(s) > 0 else None


def _parse_event(ws, result: RosterResult) -> None:
    cols, missing = _header_map(ws, EVENT_COLUMNS)
    if missing:
        result.errors.append(
            f'Sheet "{EVENT_SHEET}" is missing required column(s): {", ".join(missing)}.'
        )
        return
    rows = [
        r for r in ws.iter_rows(min_row=2, values_only=True)
        if any(_text(c) for c in r)
    ]
    if not rows:
        result.errors.append(f'Sheet "{EVENT_SHEET}" has no event row under the header.')
        return
    if len(rows) > 1:
        result.errors.append(
            f'Sheet "{EVENT_SHEET}" must contain exactly one event row, found {len(rows)}.'
        )
        return
    row = rows[0]

    def get(col):
        i = cols[col]
        return row[i] if i < len(row) else None

    errs = result.errors
    start = len(errs)
    event_id, name = _text(get("event_id")), _text(get("event_name"))
    host = _text(get("host_email"))
    if not event_id:
        errs.append("Event ID is missing.")
    elif re.search(r"\s", event_id):
        errs.append(f'Event ID "{event_id}" must not contain spaces.')
    if not name:
        errs.append("Event Name is missing.")
    if not host:
        errs.append("Host Email is missing.")
    elif not _EMAIL_RE.match(host):
        errs.append(f'Host Email "{host}" is not a valid email address.')

    numbers = {}
    for col, label in [
        ("venue_capacity", "Venue Capacity"),
        ("reminder_gap_minutes", "Reminder Gap"),
        ("rsvp_window_minutes", "RSVP Window"),
    ]:
        raw = get(col)
        n = _positive_int(raw)
        if n is None:
            shown = "missing" if _text(raw) == "" else f'"{_text(raw)}"'
            errs.append(f"{label} is invalid ({shown}); it must be a whole number greater than 0.")
        numbers[col] = n
    if len(errs) == start:
        result.event = Event(
            event_id, name, numbers["venue_capacity"], host,
            numbers["reminder_gap_minutes"], numbers["rsvp_window_minutes"],
        )


def _parse_guests(ws, result: RosterResult) -> None:
    cols, missing = _header_map(ws, GUEST_COLUMNS)
    if missing:
        result.errors.append(
            f'Sheet "{GUEST_SHEET}" is missing required column(s): {", ".join(missing)}.'
        )
        return
    seen: dict[str, int] = {}
    guests: list[Guest] = []
    errs = result.errors
    data_rows = 0
    for excel_row, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not any(_text(c) for c in row):
            continue  # fully blank row
        data_rows += 1

        def get(col):
            i = cols[col]
            return row[i] if i < len(row) else None

        gid, name = _text(get("guest_id")), _text(get("name"))
        email, vip_raw = _text(get("email")), _norm(get("vip"))
        where = f"Guests row {excel_row}" + (f" ({gid})" if gid else "")
        ok = True
        if not gid:
            errs.append(f"Guests row {excel_row}: ID is missing.")
            ok = False
        elif gid.lower() in seen:
            errs.append(
                f'{where}: duplicate guest ID "{gid}" (first used in row {seen[gid.lower()]}).'
            )
            ok = False
        else:
            seen[gid.lower()] = excel_row
        if not name:
            errs.append(f"{where}: Name is missing.")
            ok = False
        if not email:
            errs.append(f"{where}: Email is missing.")
            ok = False
        elif not _EMAIL_RE.match(email):
            errs.append(f'{where}: Email "{email}" is not a valid email address.')
            ok = False
        if vip_raw in _TRUE:
            is_vip = True
        elif vip_raw in _FALSE:
            is_vip = False
        elif vip_raw == "":
            errs.append(f"{where}: VIP value is missing; it must be Yes or No.")
            ok = False
            is_vip = False
        else:
            errs.append(f'{where}: VIP value "{_text(get("vip"))}" must be Yes or No.')
            ok = False
            is_vip = False
        if ok:
            guests.append(Guest(gid, name, email, is_vip))
    if data_rows == 0:
        errs.append(f'Sheet "{GUEST_SHEET}" has no guests; the guest list is empty.')
    result.guests = guests


def validate_roster(source: str | BinaryIO) -> RosterResult:
    """Parse and validate a roster workbook (path or file-like object)."""
    result = RosterResult()
    try:
        wb = load_workbook(source, read_only=True, data_only=True)
    except Exception:
        result.errors.append(
            "The file could not be read as an Excel workbook. Please upload a valid .xlsx file."
        )
        return result
    try:
        guest_ws = _find_sheet(wb, GUEST_SHEET)
        event_ws = _find_sheet(wb, EVENT_SHEET)
        if event_ws is None:
            result.errors.append(f'Required sheet "{EVENT_SHEET}" is missing.')
        if guest_ws is None:
            result.errors.append(f'Required sheet "{GUEST_SHEET}" is missing.')
        if event_ws is not None:
            _parse_event(event_ws, result)
        if guest_ws is not None:
            _parse_guests(guest_ws, result)
    finally:
        wb.close()
    if result.errors:
        result.event = None
        result.guests = []
    return result


def format_duration(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{minutes} minutes ({h} h {m} min)"
    if h:
        return f"{minutes} minutes ({h} h)"
    return f"{minutes} minutes"
