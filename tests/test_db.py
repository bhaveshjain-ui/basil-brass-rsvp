import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from basil_brass import repository
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.roster import Event, Guest
from tests.test_roster import make

client = TestClient(app)


def ev(event_id="EV-01", name="Dinner", guests=None, **kw):
    """Build a workbook for an event; guests default to G001..G003 (G001 is a VIP)."""
    guests = guests or [
        ["G001", f"{event_id} Asha", f"asha.{event_id}@example.com", "Yes"],
        ["G002", f"{event_id} Vikram", f"vikram.{event_id}@example.com", "No"],
        ["G003", f"{event_id} Meera", f"meera.{event_id}@example.com", "No"],
    ]
    return make(guests=guests, event=[event_id, name, kw.get("cap", 50), "host@example.com", 30, 120])


def create(buf, name="r.xlsx"):
    return client.post("/api/events", files={"roster": (name, buf)})


def q(sql, *args):
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


# ---- schema ----
def test_schema_has_all_four_entities():
    names = {r["name"] for r in q("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"events", "guests", "email_logs", "rsvp_responses"} <= names


def test_foreign_keys_enforced():
    with closing(connect()) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO guests (event_pk, guest_id, name, email, is_vip) VALUES (999,'G1','n','e@x.com',0)"
            )


# ---- creating events ----
def test_valid_upload_saves_event_and_guests():
    r = create(ev())
    assert r.status_code == 201
    body = r.json()
    assert body["created"] is True
    s = body["summary"]
    assert (s["event_id"], s["event_name"], s["venue_capacity"]) == ("EV-01", "Dinner", 50)
    assert (s["total_guests"], s["vip_count"], s["non_vip_count"], s["pending_count"]) == (3, 1, 2, 3)
    assert (s["rsvp_window_minutes"], s["reminder_gap_minutes"]) == (120, 30)
    assert len(q("SELECT * FROM events")) == 1
    guests = q("SELECT * FROM guests ORDER BY id")
    assert [g["guest_id"] for g in guests] == ["G001", "G002", "G003"]
    assert {g["status"] for g in guests} == {"PENDING"}
    assert [bool(g["is_vip"]) for g in guests] == [True, False, False]
    assert guests[0]["name"] == "EV-01 Asha" and guests[0]["email"] == "asha.EV-01@example.com"


def test_guests_linked_to_event_row():
    create(ev())
    ev_pk = q("SELECT id FROM events WHERE event_id='EV-01'")[0]["id"]
    assert {g["event_pk"] for g in q("SELECT event_pk FROM guests")} == {ev_pk}


def test_records_persist_across_connections_and_requests():
    create(ev())
    # brand-new client and connection, as after a browser refresh / server restart
    fresh = TestClient(app)
    data = fresh.get("/api/event", params={"id": "EV-01"}).json()
    assert data["event"]["total_guests"] == 3
    assert [g["guest_id"] for g in data["guests"]] == ["G001", "G002", "G003"]
    assert [e["event_id"] for e in fresh.get("/api/events").json()["events"]] == ["EV-01"]


def test_validate_endpoint_saves_nothing():
    assert client.post("/api/validate", files={"roster": ("r.xlsx", ev())}).status_code == 200
    assert q("SELECT * FROM events") == []


def test_invalid_file_is_not_saved():
    r = create(make(guests=[]))
    assert r.status_code == 422 and not r.json()["valid"]
    assert q("SELECT * FROM events") == [] and q("SELECT * FROM guests") == []


# ---- duplicates ----
def test_duplicate_event_id_rejected_and_original_untouched():
    create(ev("EV-01", "Original"))
    other = ev("EV-01", "Replacement", guests=[["X1", "New Person", "new@example.com", "No"]], cap=5)
    r = create(other)
    assert r.status_code == 409
    body = r.json()
    assert body["created"] is False and "already exists" in body["errors"][0] and "EV-01" in body["errors"][0]
    events = q("SELECT * FROM events")
    assert len(events) == 1 and events[0]["name"] == "Original" and events[0]["venue_capacity"] == 50
    assert [g["guest_id"] for g in q("SELECT guest_id FROM guests")] == ["G001", "G002", "G003"]


def test_duplicate_event_id_is_case_insensitive():
    create(ev("EV-01"))
    assert create(ev("ev-01")).status_code == 409
    assert len(q("SELECT * FROM events")) == 1


# ---- multiple events ----
def test_multiple_events_do_not_mix_guests():
    # both events reuse guest ID G001/G002; ids are unique only within an event
    a = ev("EV-01", "Dinner A", guests=[
        ["G001", "Alice", "alice@a.com", "Yes"], ["G002", "Bob", "bob@a.com", "No"]])
    b = ev("EV-02", "Offsite B", guests=[
        ["G001", "Carol", "carol@b.com", "No"], ["G002", "Dan", "dan@b.com", "No"],
        ["G003", "Eve", "eve@b.com", "Yes"], ["G004", "Fay", "fay@b.com", "No"]], cap=80)
    assert create(a).status_code == 201
    assert create(b).status_code == 201

    da = client.get("/api/event", params={"id": "EV-01"}).json()
    db_ = client.get("/api/event", params={"id": "EV-02"}).json()
    assert [g["name"] for g in da["guests"]] == ["Alice", "Bob"]
    assert [g["name"] for g in db_["guests"]] == ["Carol", "Dan", "Eve", "Fay"]
    assert (da["event"]["total_guests"], da["event"]["vip_count"], da["event"]["venue_capacity"]) == (2, 1, 50)
    assert (db_["event"]["total_guests"], db_["event"]["vip_count"], db_["event"]["venue_capacity"]) == (4, 1, 80)
    assert {g["email"].split("@")[1] for g in da["guests"]} == {"a.com"}
    assert {g["email"].split("@")[1] for g in db_["guests"]} == {"b.com"}
    assert len(q("SELECT * FROM guests")) == 6
    listing = client.get("/api/events").json()["events"]
    assert [e["event_id"] for e in listing] == ["EV-02", "EV-01"]  # newest first


def test_unknown_event_is_404():
    assert client.get("/api/event", params={"id": "NOPE"}).status_code == 404


def test_event_id_with_special_characters_round_trips():
    assert create(ev("EV/2026#1")).status_code == 201
    r = client.get("/api/event", params={"id": "EV/2026#1"})
    assert r.status_code == 200 and r.json()["event"]["event_id"] == "EV/2026#1"


# ---- repository ----
def test_failed_guest_insert_rolls_back_event():
    event = Event("EV-09", "X", 10, "h@x.com", 5, 60)
    dup_guests = [Guest("G1", "A", "a@x.com", False), Guest("G1", "B", "b@x.com", False)]
    with closing(connect()) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            repository.create_event(conn, event, dup_guests)
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_pages_are_served():
    assert client.get("/event").status_code == 200
    assert client.get("/static/event.js").status_code == 200
    assert client.get("/static/common.js").status_code == 200
