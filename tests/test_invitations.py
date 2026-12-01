import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from basil_brass import repository
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.invitations import EventNotFoundError, send_invitations
from basil_brass.mail.simulated import SimulatedTransport
from tests.test_db import ev

client = TestClient(app)


def create(event_id, **kw):
    r = client.post("/api/events", files={"roster": ("r.xlsx", ev(event_id, **kw))})
    assert r.status_code == 201, r.text


def invite(event_id):
    return client.post("/api/event/invitations", params={"id": event_id})


def logs(event_id):
    return client.get("/api/event/emails", params={"id": event_id}).json()["emails"]


def dash(event_id):
    return client.get("/api/event", params={"id": event_id}).json()["event"]


def q(sql, *args):
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


# ---- dashboard before sending ----
def test_new_event_has_all_invitations_pending():
    create("EV-01")
    d = dash("EV-01")
    assert (d["total_guests"], d["invitations_sent"], d["invitations_pending"], d["invitations_failed"]) == (3, 0, 3, 0)
    assert logs("EV-01") == []
    assert {g["invite_status"] for g in client.get("/api/event", params={"id": "EV-01"}).json()["guests"]} == {"NOT_SENT"}


def test_creating_an_event_sends_nothing():
    create("EV-01")
    assert q("SELECT * FROM email_logs") == []


# ---- sending ----
def test_send_invitations_one_per_guest_and_logged():
    create("EV-01")
    r = invite("EV-01")
    body = r.json()
    assert r.status_code == 200 and body["mode"] == "SIMULATED"
    assert (body["attempted"], body["sent"], body["failed"]) == (3, 3, 0)
    d = body["event"]
    assert (d["invitations_sent"], d["invitations_pending"], d["invitations_failed"]) == (3, 0, 0)
    assert d["invitations_started_at"]

    emails = logs("EV-01")
    assert len(emails) == 3
    assert sorted(m["guest_id"] for m in emails) == ["G001", "G002", "G003"]
    assert {m["recipient"] for m in emails} == {
        "asha.EV-01@example.com", "vikram.EV-01@example.com", "meera.EV-01@example.com"}
    for m in emails:
        assert m["subject"].startswith("[EV-01]")
        assert m["status"] == "SENT" and m["direction"] == "OUT" and m["kind"] == "INVITATION"
        assert m["transport"] == "SIMULATED" and "Are you attending?" in m["body"]
    # each log row points at the right event AND the right guest row
    rows = q("SELECT l.recipient, g.email, g.event_pk AS gev, l.event_pk AS lev FROM email_logs l "
             "JOIN guests g ON g.id = l.guest_pk")
    assert len(rows) == 3 and all(r["recipient"] == r["email"] and r["gev"] == r["lev"] for r in rows)
    assert {g["invite_status"] for g in client.get("/api/event", params={"id": "EV-01"}).json()["guests"]} == {"SENT"}
    assert all(r["invited_at"] for r in q("SELECT invited_at FROM guests"))


def test_triggering_twice_sends_no_duplicates():
    create("EV-01")
    invite("EV-01")
    again = invite("EV-01").json()
    assert (again["attempted"], again["sent"], again["failed"], again["already_sent"]) == (0, 0, 0, 3)
    assert len(logs("EV-01")) == 3
    third = invite("EV-01").json()
    assert third["attempted"] == 0 and len(logs("EV-01")) == 3
    assert dash("EV-01")["invitations_sent"] == 3


def test_database_refuses_a_second_sent_invitation_for_a_guest():
    create("EV-01")
    invite("EV-01")
    with closing(connect()) as conn:
        row = conn.execute("SELECT event_pk, guest_pk FROM email_logs LIMIT 1").fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO email_logs (event_pk,guest_pk,direction,kind,status,recipient,subject,"
                         "body,created_at) VALUES (?,?,'OUT','INVITATION','SENT','x@y.com','s','b','t')",
                         (row["event_pk"], row["guest_pk"]))


def test_claim_is_atomic_second_claim_loses():
    create("EV-01")
    with closing(connect()) as conn:
        gid = conn.execute("SELECT id FROM guests ORDER BY id").fetchone()["id"]
        assert repository.claim_guest_for_invite(conn, gid) is True
        assert repository.claim_guest_for_invite(conn, gid) is False  # another request already has it


def test_guest_claimed_by_another_request_is_skipped_not_emailed():
    create("EV-01")
    with closing(connect()) as conn:
        first = conn.execute("SELECT id FROM guests ORDER BY id").fetchone()["id"]
        repository.claim_guest_for_invite(conn, first)  # simulate a concurrent request mid-send...
    with closing(connect()) as conn:
        run = send_invitations(conn, "EV-01", SimulatedTransport())
    assert run.sent == 2  # the SENDING guest is left to the other request
    assert len(logs("EV-01")) == 2
    assert dash("EV-01")["invitations_pending"] == 1  # still counted pending, not lost


# ---- failures ----
def test_individual_failure_is_recorded_and_does_not_stop_others(monkeypatch):
    create("EV-01")
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", "vikram.EV-01@example.com")
    body = invite("EV-01").json()
    assert (body["attempted"], body["sent"], body["failed"]) == (3, 2, 1)
    d = body["event"]
    assert (d["invitations_sent"], d["invitations_failed"], d["invitations_pending"]) == (2, 1, 0)
    emails = logs("EV-01")
    assert len(emails) == 3  # the failure is logged too
    failed = [m for m in emails if m["status"] == "FAILED"]
    assert len(failed) == 1 and failed[0]["guest_id"] == "G002" and "Simulated delivery failure" in failed[0]["error"]
    guests = {g["guest_id"]: g["invite_status"]
              for g in client.get("/api/event", params={"id": "EV-01"}).json()["guests"]}
    assert guests == {"G001": "SENT", "G002": "FAILED", "G003": "SENT"}


def test_retry_sends_only_to_failed_guests_and_keeps_history(monkeypatch):
    create("EV-01")
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", "vikram.EV-01@example.com")
    invite("EV-01")
    monkeypatch.delenv("BASIL_BRASS_SIM_FAIL")  # problem fixed
    retry = invite("EV-01").json()
    assert (retry["attempted"], retry["sent"], retry["failed"], retry["already_sent"]) == (1, 1, 0, 2)
    d = retry["event"]
    assert (d["invitations_sent"], d["invitations_failed"], d["invitations_pending"]) == (3, 0, 0)
    emails = logs("EV-01")
    assert [m["status"] for m in emails].count("SENT") == 3  # exactly one SENT per guest
    assert [m["status"] for m in emails].count("FAILED") == 1  # history of the failed attempt kept
    assert len({m["guest_id"] for m in emails if m["status"] == "SENT"}) == 3


def test_transport_raising_any_exception_is_captured():
    create("EV-01")

    class Exploding(SimulatedTransport):
        def send(self, message):
            raise RuntimeError("boom")

    with closing(connect()) as conn:
        run = send_invitations(conn, "EV-01", Exploding())
    assert (run.sent, run.failed) == (0, 3)
    assert all(m["status"] == "FAILED" and m["error"] == "boom" for m in logs("EV-01"))


# ---- multiple events ----
def test_invitations_stay_inside_their_own_event():
    create("EV-01")
    create("EV-02", name="Offsite", guests=[["G001", "Zed", "zed@example.com", "No"],
                                            ["G002", "Yan", "yan@example.com", "Yes"]])
    invite("EV-02")
    assert dash("EV-01")["invitations_sent"] == 0 and dash("EV-01")["invitations_pending"] == 3
    assert dash("EV-02")["invitations_sent"] == 2
    assert logs("EV-01") == []
    assert {m["recipient"] for m in logs("EV-02")} == {"zed@example.com", "yan@example.com"}
    assert all(m["subject"].startswith("[EV-02]") for m in logs("EV-02"))
    invite("EV-01")
    assert len(logs("EV-01")) == 3 and len(logs("EV-02")) == 2


# ---- errors and config ----
def test_unknown_event_404():
    assert invite("NOPE").status_code == 404
    assert client.get("/api/event/emails", params={"id": "NOPE"}).status_code == 404
    with closing(connect()) as conn:
        with pytest.raises(EventNotFoundError):
            send_invitations(conn, "NOPE", SimulatedTransport())


def test_smtp_mode_without_config_is_refused_and_changes_nothing(monkeypatch):
    create("EV-01")
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    r = invite("EV-01")
    assert r.status_code == 503 and "not configured" in r.json()["error"]
    assert q("SELECT * FROM email_logs") == []
    assert dash("EV-01")["invitations_pending"] == 3
    assert client.get("/api/event", params={"id": "EV-01"}).json()["email_mode"] == "smtp"


def test_event_api_reports_simulated_mode_by_default():
    create("EV-01")
    assert client.get("/api/event", params={"id": "EV-01"}).json()["email_mode"] == "simulated"
