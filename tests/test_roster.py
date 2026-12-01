import io

import pytest
from openpyxl import Workbook

from basil_brass.roster import EVENT_COLUMNS, GUEST_COLUMNS, validate_roster
from fastapi.testclient import TestClient

from basil_brass.api import app

GUESTS = [
    ["G001", "Asha", "asha@example.com", "Yes"],
    ["G002", "Vikram", "vikram@example.com", "No"],
    ["G003", "Meera", "meera@example.com", "No"],
]
EVENT = ["EV-01", "Dinner", 50, "host@example.com", 30, 120]


def make(guests=GUESTS, event=EVENT, guest_sheet=True, event_sheet=True,
         guest_cols=GUEST_COLUMNS, event_cols=EVENT_COLUMNS, guest_title="Guests"):
    wb = Workbook()
    wb.remove(wb.active)
    if guest_sheet:
        ws = wb.create_sheet(guest_title)
        ws.append(guest_cols)
        for g in guests:
            ws.append(g)
    if event_sheet:
        ws = wb.create_sheet("Event")
        ws.append(event_cols)
        if event is not None:
            ws.append(event)
    if not wb.worksheets:
        wb.create_sheet("Other")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def errors(**kw):
    r = validate_roster(make(**kw))
    assert not r.ok
    return r.errors


def test_valid_file():
    r = validate_roster(make())
    assert r.ok and r.errors == []
    assert r.event.event_id == "EV-01"
    assert r.event.venue_capacity == 50
    assert r.event.rsvp_window_minutes == 120
    assert len(r.guests) == 3
    assert (r.vip_count, r.non_vip_count) == (1, 2)


def test_sheet_names_case_insensitive_and_float_numbers():
    r = validate_roster(make(guest_title="guests", event=["EV-01", "D", 50.0, "h@x.com", 30.0, 120.0]))
    assert r.ok


def test_missing_event_sheet():
    assert any('"Event" is missing' in e for e in errors(event_sheet=False))


def test_missing_guest_sheet():
    assert any('"Guests" is missing' in e for e in errors(guest_sheet=False))


def test_both_sheets_missing():
    assert len(errors(guest_sheet=False, event_sheet=False)) == 2


def test_missing_guest_column():
    e = errors(guest_cols=["ID", "Name", "Email"])
    assert any("missing required column(s): VIP" in x for x in e)


def test_missing_event_column():
    e = errors(event_cols=EVENT_COLUMNS[:-1], event=EVENT[:-1])
    assert any("RSVP Window (minutes)" in x for x in e)


def test_empty_guest_list():
    assert any("guest list is empty" in e for e in errors(guests=[]))


def test_missing_guest_email():
    e = errors(guests=[["G001", "Asha", None, "Yes"]])
    assert any("G001" in x and "Email is missing" in x for x in e)


def test_invalid_guest_email_and_vip():
    e = errors(guests=[["G001", "Asha", "not-an-email", "maybe"]])
    assert any("not a valid email" in x for x in e)
    assert any("must be Yes or No" in x for x in e)


def test_missing_host_email():
    e = errors(event=EVENT[:3] + [None] + EVENT[4:])
    assert any("Host Email is missing" in x for x in e)


def test_invalid_capacity_and_timing():
    e = errors(event=["EV-01", "D", 0, "h@x.com", "soon", -5])
    assert any("Venue Capacity is invalid" in x for x in e)
    assert any("Reminder Gap is invalid" in x for x in e)
    assert any("RSVP Window is invalid" in x for x in e)


def test_fractional_capacity_rejected():
    assert any("Venue Capacity" in x for x in errors(event=["EV-01", "D", 10.5, "h@x.com", 30, 120]))


def test_duplicate_guest_ids():
    e = errors(guests=GUESTS + [["g002", "Dup", "d@example.com", "No"]])
    assert any("duplicate guest ID" in x for x in e)


def test_no_event_row_and_multiple_event_rows():
    assert any("no event row" in x for x in errors(event=None))
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Guests"); ws.append(GUEST_COLUMNS); ws.append(GUESTS[0])
    ws = wb.create_sheet("Event"); ws.append(EVENT_COLUMNS); ws.append(EVENT); ws.append(EVENT)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    assert any("exactly one event row" in x for x in validate_roster(buf).errors)


def test_not_an_excel_file():
    r = validate_roster(io.BytesIO(b"this is not excel"))
    assert not r.ok and "could not be read" in r.errors[0]


def test_all_errors_reported_together():
    e = errors(guests=[["G001", "A", None, "Yes"], ["G001", "B", "b@x.com", "No"]],
               event=["EV-01", "D", 0, None, 30, 120])
    assert len(e) >= 4


def test_missing_guest_name():
    e = errors(guests=[["G001", None, "a@example.com", "Yes"]])
    assert any("G001" in x and "Name is missing" in x for x in e)


def test_blank_vip_is_an_error_not_a_silent_default():
    e = errors(guests=[["G001", "Asha", "a@example.com", None]])
    assert any("VIP value is missing" in x for x in e)


# ---- web layer ----
@pytest.fixture
def client():
    return TestClient(app)


def post(client, buf, name="roster.xlsx"):
    return client.post("/api/validate", files={"roster": (name, buf)})


def test_web_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "Upload guest roster" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_web_valid_upload(client):
    r = post(client, make())
    body = r.json()
    assert r.status_code == 200 and body["valid"] and body["errors"] == []
    s = body["summary"]
    assert (s["event_id"], s["event_name"], s["venue_capacity"]) == ("EV-01", "Dinner", 50)
    assert (s["total_guests"], s["vip_count"], s["non_vip_count"]) == (3, 1, 2)
    assert (s["rsvp_window_minutes"], s["reminder_gap_minutes"]) == (120, 30)


def test_web_invalid_upload_lists_all_errors(client):
    r = post(client, make(guests=[["G001", None, None, "Yes"]], event=["EV-01", "D", 0, None, 30, 120]))
    body = r.json()
    assert r.status_code == 422 and not body["valid"] and body["summary"] is None
    assert len(body["errors"]) >= 4


def test_web_wrong_extension_and_no_file(client):
    assert post(client, io.BytesIO(b"x"), "notes.txt").status_code == 400
    assert client.post("/api/validate").status_code == 400


def test_web_too_large(client):
    r = post(client, io.BytesIO(b"0" * (5 * 1024 * 1024 + 10)))
    assert r.status_code == 413


def test_web_corrupt_xlsx(client):
    r = post(client, io.BytesIO(b"not excel"))
    assert r.status_code == 422 and "could not be read" in r.json()["errors"][0]


def test_template_download_is_valid_and_has_required_structure(client):
    r = client.get("/api/template")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    res = validate_roster(io.BytesIO(r.content))
    assert res.ok, res.errors
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Guests", "Event"]
    assert [c.value for c in wb["Guests"][1]] == GUEST_COLUMNS
    assert [c.value for c in wb["Event"][1]] == EVENT_COLUMNS


def test_official_template_headers_are_accepted():
    """BasilBrass_Input_Template.xlsx uses snake_case headers (guest_id, event_name, reminder_gap_minutes ...)."""
    import io
    import openpyxl
    from basil_brass import roster

    wb = openpyxl.Workbook()
    g = wb.active
    g.title = "Guests"
    g.append(["guest_id", "name", "email", "vip"])
    g.append(["G001", "Neha Joshi", "neha.joshi@example.com", "Yes"])
    e = wb.create_sheet("Event")
    e.append(["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"])
    e.append(["EV-01", "Annual Client Dinner", 60, "host@example.com", 15, 45])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = roster.validate_roster(buf)
    assert r.errors == []
    assert r.event.event_id == "EV-01" and r.event.rsvp_window_minutes == 45
    assert r.guests[0].guest_id == "G001" and r.guests[0].is_vip
