"""Builds the sample roster template (.xlsx) in memory.

The template is generated from the same column constants the validator uses,
so the two can never drift apart. It contains a few example rows that pass validation.
"""
import io

from openpyxl import Workbook

from .roster import EVENT_COLUMNS, EVENT_SHEET, GUEST_COLUMNS, GUEST_SHEET

SAMPLE_GUESTS = [
    ["G001", "Neha Joshi", "neha.joshi@example.com", "Yes"],
    ["G002", "Vikram Shah", "vikram@example.com", "No"],
    ["G003", "Meera Iyer", "meera@example.com", "No"],
    ["G004", "Rohan Desai", "rohan@example.com", "Yes"],
    ["G005", "Isha Kulkarni", "isha@example.com", "No"],
    ["G006", "Sameer Joshi", "sameer@example.com", "No"],
]
SAMPLE_EVENT = ["EV-01", "Annual Client Dinner", 60, "host@example.com", 15, 45]


def build_workbook(guests=SAMPLE_GUESTS, event=SAMPLE_EVENT) -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet(GUEST_SHEET)
    ws.append(GUEST_COLUMNS)
    for row in guests:
        ws.append(row)
    for col, width in zip("ABCD", (10, 26, 34, 8)):
        ws.column_dimensions[col].width = width
    ws = wb.create_sheet(EVENT_SHEET)
    ws.append(EVENT_COLUMNS)
    ws.append(event)
    for col in "ABCDEF":
        ws.column_dimensions[col].width = 24
    return wb


def template_bytes() -> bytes:
    buf = io.BytesIO()
    build_workbook().save(buf)
    return buf.getvalue()
