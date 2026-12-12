"""A run that is cut short (time budget, killed request) must neither lose nor double-send anything."""
from datetime import timedelta

from fastapi.testclient import TestClient

from basil_brass import budget, clock, repository, scheduler
from basil_brass.api import app
from basil_brass.db import connect
from tests.test_invitations import create, logs

client = TestClient(app)


def test_budget_stops_sending_and_the_next_press_finishes_without_duplicates(monkeypatch):
    create(guests=[[f"G{i:03d}", f"G {i}", f"g{i}@example.com", "No"] for i in range(1, 31)], event_id="EV-BUD")
    calls = {"n": 0}
    real = budget.exhausted

    def after_ten():
        calls["n"] += 1
        return calls["n"] > 10          # budget "runs out" after ten guests

    monkeypatch.setattr(budget, "exhausted", after_ten)
    first = client.post("/api/event/invitations", params={"id": "EV-BUD"}).json()
    assert first["sent"] == 10 and first["remaining"] == 20
    monkeypatch.setattr(budget, "exhausted", real)
    second = client.post("/api/event/invitations", params={"id": "EV-BUD"}).json()
    assert second["sent"] == 20 and second["remaining"] == 0
    third = client.post("/api/event/invitations", params={"id": "EV-BUD"}).json()
    assert third["attempted"] == 0
    sent = [m for m in client.get("/api/event/emails", params={"id": "EV-BUD"}).json()["emails"] if m["kind"] == "INVITATION"]
    assert len(sent) == 30 and len({m["recipient"] for m in sent}) == 30


def test_an_interrupted_send_is_recovered_not_stuck_forever():
    create(guests=[["G001", "A", "a@example.com", "No"], ["G002", "B", "b@example.com", "No"]], event_id="EV-STALE")
    conn = connect()
    try:
        pk = repository.get_event_row(conn, "EV-STALE")["id"]
        g = conn.execute("SELECT id FROM guests WHERE event_pk = ? ORDER BY id", (pk,)).fetchall()
        # simulate a request that was killed right after reserving the first guest
        assert repository.claim_guest_for_invite(conn, g[0]["id"])
        assert conn.execute("SELECT invite_status FROM guests WHERE id = ?", (g[0]["id"],)).fetchone()[0] == "SENDING"
        # not stale yet: left alone
        assert repository.release_stale_claims(conn, clock.now()) == 0
        # three minutes later it is released and the next run sends it
        assert repository.release_stale_claims(conn, clock.now() + timedelta(seconds=repository.STALE_SECONDS + 5)) == 1
    finally:
        conn.close()
    run = client.post("/api/event/invitations", params={"id": "EV-STALE"}).json()
    assert run["sent"] == 2 and run["remaining"] == 0


def test_the_scheduler_also_releases_stale_reservations():
    create(guests=[["G001", "A", "a@example.com", "No"]], event_id="EV-STALE2")
    conn = connect()
    try:
        pk = repository.get_event_row(conn, "EV-STALE2")["id"]
        gid = conn.execute("SELECT id FROM guests WHERE event_pk = ?", (pk,)).fetchone()[0]
        repository.claim_guest_for_invite(conn, gid)
    finally:
        conn.close()
    clock.set_fixed(clock.now() + timedelta(minutes=10))
    try:
        scheduler.tick()
        conn = connect()
        try:
            assert conn.execute("SELECT invite_status FROM guests WHERE id = ?", (gid,)).fetchone()[0] == "FAILED"
        finally:
            conn.close()
    finally:
        clock.reset()
