"""Generate sample workbooks (one valid, several invalid) in sample_data/ for manual testing.

Run from the project root:  python -m scripts.make_samples
"""
from pathlib import Path

from openpyxl import Workbook

from basil_brass.roster import EVENT_COLUMNS, EVENT_SHEET, GUEST_COLUMNS, GUEST_SHEET
from basil_brass.template import SAMPLE_EVENT as EVENT
from basil_brass.template import SAMPLE_GUESTS as GUESTS
from basil_brass.template import build_workbook

OUT = Path(__file__).resolve().parent.parent / "sample_data"


def build(path, guests, event, guest_sheet=True, event_sheet=True, guest_cols=None):
    wb = Workbook()
    wb.remove(wb.active)
    if guest_sheet:
        ws = wb.create_sheet(GUEST_SHEET)
        ws.append(guest_cols or GUEST_COLUMNS)
        for g in guests:
            ws.append(g)
    if event_sheet:
        ws = wb.create_sheet(EVENT_SHEET)
        ws.append(EVENT_COLUMNS)
        if event:
            ws.append(event)
    if not wb.worksheets:
        wb.create_sheet("Sheet1")
    wb.save(OUT / path)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    build_workbook().save(OUT / "valid_roster.xlsx")
    # A second, different event (reuses guest IDs G001.. on purpose; IDs are unique per event only)
    build("valid_roster_EV-02.xlsx", [
        ["G001", "Priya Nair", "priya@example.com", "No"],
        ["G002", "Karan Mehta", "karan@example.com", "Yes"],
        ["G003", "Isha Verma", "isha@example.com", "No"],
        ["G004", "Aman Gupta", "aman@example.com", "No"],
    ], ["EV-02", "Product Offsite", 80, "events@example.com", 45, 90])
    build("invalid_missing_sheet.xlsx", GUESTS, EVENT, event_sheet=False)
    build("invalid_missing_column.xlsx", GUESTS, EVENT, guest_cols=["ID", "Name", "Email"])
    build("invalid_empty_guests.xlsx", [], EVENT)
    build("invalid_missing_name_email.xlsx",
          GUESTS[:2] + [["G003", None, "meera@example.com", "No"], ["G004", "Rohan Desai", None, "Yes"]], EVENT)
    build("invalid_email_format.xlsx", GUESTS[:2] + [["G003", "Meera Iyer", "meera-at-example", "No"]], EVENT)
    build("invalid_no_host_email.xlsx", GUESTS, EVENT[:3] + [None] + EVENT[4:])
    build("invalid_capacity_timing.xlsx", GUESTS, ["EV-01", "Dinner", 0, "host@example.com", "soon", -5])
    build("invalid_duplicate_ids.xlsx", GUESTS + [["G002", "Another Person", "x@example.com", "No"]], EVENT)
    print("Wrote sample files to", OUT)
