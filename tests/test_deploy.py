"""Deployment protection (password, fail-closed on Vercel), the cron endpoint and the health check."""
import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from basil_brass import clock, db, scheduler
from basil_brass.api import app
from tests.test_invitations import create, invite, logs

client = TestClient(app)
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def basic(password, user="anyone"):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def bearer(secret):
    return {"Authorization": f"Bearer {secret}"}


# ---- locally nothing changes ----
def test_open_locally_when_no_password_is_set():
    assert client.get("/").status_code == 200
    assert client.get("/api/events").status_code == 200
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["database_backend"] == db.backend()
    assert r.json()["on_vercel"] is False and r.json()["access_protection"] is False


# ---- password ----
def test_a_password_protects_every_page_and_api_except_health_and_cron(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "correct-horse-battery")
    for path in ("/", "/event?id=EV-1", "/api/events", "/api/event?id=EV-1", "/api/template", "/static/app.js",
                 "/docs", "/openapi.json", "/api/scheduler", "/api/inbox"):
        r = client.get(path)
        assert r.status_code == 401, path
        assert r.headers["www-authenticate"].startswith("Basic")
    for path in ("/api/events", "/api/validate", "/api/inbox/simulate", "/api/scheduler/run", "/api/dev/advance-time",
                 "/api/inbox/process"):
        assert client.post(path).status_code == 401, path


def test_the_right_password_gets_in_with_any_user_name(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "correct-horse-battery")
    for user in ("anyone", "host", ""):
        assert client.get("/", headers=basic("correct-horse-battery", user)).status_code == 200
    assert client.get("/api/events", headers=basic("correct-horse-battery")).json() == {"events": []}


@pytest.mark.parametrize("header", [
    {"Authorization": "Basic " + base64.b64encode(b"anyone:wrong").decode()},
    {"Authorization": "Bearer correct-horse-battery"},
    {"Authorization": "Basic !!!not-base64!!!"},
    {"Authorization": "Basic"},
    {},
])
def test_wrong_or_malformed_credentials_are_refused(monkeypatch, header):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "correct-horse-battery")
    assert client.get("/", headers=header).status_code == 401


def test_the_password_is_compared_exactly(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "Correct-Horse")
    assert client.get("/", headers=basic("correct-horse")).status_code == 401
    assert client.get("/", headers=basic("Correct-Horse ")).status_code == 401
    assert client.get("/", headers=basic("Correct-Horse")).status_code == 200


# ---- fail closed on Vercel ----
def test_on_vercel_nothing_is_served_without_a_password(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    for path in ("/", "/api/events", "/static/app.js", "/docs"):
        r = client.get(path)
        assert r.status_code == 503 and "BASIL_BRASS_ACCESS_PASSWORD" in r.text, path
    assert client.post("/api/events").status_code == 503


def test_on_vercel_with_a_password_but_no_database_says_so(monkeypatch):
    monkeypatch.delenv("BASIL_BRASS_DATABASE_URL", raising=False)
    monkeypatch.delenv("BASIL_BRASS_DB", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "pw-pw-pw")
    assert client.get("/").status_code == 401                                    # still asks for the password first
    r = client.get("/", headers=basic("pw-pw-pw"))
    assert r.status_code == 503 and "DATABASE_URL" in r.text and "Neon" in r.text


# ---- health check ----
def test_health_check_is_public_reports_flags_and_never_leaks_secrets(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "very-secret-password")
    monkeypatch.setenv("CRON_SECRET", "very-secret-cron")
    r = client.get("/healthz")
    body = r.text
    data = r.json()
    assert r.status_code == 200 and data["access_protection"] is True and data["cron_secret_set"] is True
    assert set(data) >= {"ok", "on_vercel", "database_backend", "database_configured", "database_reachable",
                         "static_files_present", "access_protection", "cron_secret_set", "email_mode",
                         "background_scheduler_thread"}
    assert "very-secret" not in body and "guest" not in body.lower()
    assert data["email_mode"] == "simulated" and data["static_files_present"] is True


def test_health_check_on_vercel_without_a_database_is_503(monkeypatch):
    monkeypatch.delenv("BASIL_BRASS_DATABASE_URL", raising=False)
    monkeypatch.delenv("BASIL_BRASS_DB", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    r = client.get("/healthz")
    assert r.status_code == 503 and r.json()["ok"] is False and r.json()["database_configured"] is False
    assert r.json()["background_scheduler_thread"] is False


# ---- the cron endpoint ----
def test_cron_is_disabled_until_a_secret_is_set():
    r = client.get("/api/cron/tick")
    assert r.status_code == 503 and "CRON_SECRET" in r.json()["error"]
    assert client.get("/api/cron/tick", headers=bearer("anything")).status_code == 503


def test_cron_requires_the_exact_secret(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cron-secret-123")
    for headers in ({}, bearer("nope"), bearer("cron-secret-123 "), {"Authorization": "cron-secret-123"}):
        assert client.get("/api/cron/tick", headers=headers).status_code == 401
    r = client.get("/api/cron/tick", headers=bearer("cron-secret-123"))
    assert r.status_code == 200 and {"ran_at", "replies_processed", "followups", "closing"} <= set(r.json())


def test_cron_works_even_when_the_site_password_is_set(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "site-password")
    monkeypatch.setenv("CRON_SECRET", "cron-secret-123")
    assert client.get("/api/cron/tick", headers=bearer("cron-secret-123")).status_code == 200
    assert client.get("/api/cron/tick").status_code == 401                         # the site password does not open it


def test_cron_does_the_schedulers_work(monkeypatch):
    """Invitations go out, time passes, one cron call closes the window: report, escalation and waitlist notice."""
    monkeypatch.setenv("CRON_SECRET", "cron-secret-123")
    clock.set_fixed(T0)
    create("EV-01")                                      # 3 guests, gap 30, window 120
    assert invite("EV-01").json()["sent"] == 3
    clock.set_fixed(T0 + timedelta(minutes=31))
    first = client.get("/api/cron/tick", headers=bearer("cron-secret-123")).json()
    assert first["followups"]["reminders_1"] == 3
    clock.set_fixed(T0 + timedelta(minutes=121))
    closing = client.get("/api/cron/tick", headers=bearer("cron-secret-123")).json()["closing"]
    assert closing["events_allocated"] == 1 and closing["final_reports_sent"] == 1
    kinds = [m["kind"] for m in logs("EV-01")]
    assert kinds.count("FINAL_HEADCOUNT") == 1 and kinds.count("REMINDER_1") == 3
    again = client.get("/api/cron/tick", headers=bearer("cron-secret-123")).json()["closing"]     # a repeated call changes nothing
    assert again["final_reports_sent"] == 0 and [m["kind"] for m in logs("EV-01")].count("FINAL_HEADCOUNT") == 1


def test_cron_refuses_real_email_mode_unless_automatic_sending_is_allowed(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cron-secret-123")
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    r = client.get("/api/cron/tick", headers=bearer("cron-secret-123"))
    assert r.status_code == 409 and "SCHEDULER_SMTP" in r.json()["error"]
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER_SMTP", "on")
    r = client.get("/api/cron/tick", headers=bearer("cron-secret-123"))
    assert r.status_code == 200 and "Not configured" in r.json()["error"]       # allowed, but no SMTP settings: sends nothing


# ---- no background thread on Vercel ----
def test_the_background_thread_never_starts_on_vercel(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER", "on")
    assert scheduler.scheduler_enabled() is True
    monkeypatch.setenv("VERCEL", "1")
    assert scheduler.scheduler_enabled() is False
    with TestClient(app):                                  # starting the app starts no thread
        pass


def test_open_access_is_an_explicit_opt_out_of_the_password(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_ACCESS_PASSWORD", "correct-horse-battery")
    assert client.get("/").status_code == 401
    monkeypatch.setenv("BASIL_BRASS_OPEN_ACCESS", "on")
    assert client.get("/").status_code == 200
    assert client.get("/healthz").json()["open_access"] is True
    monkeypatch.setenv("BASIL_BRASS_OPEN_ACCESS", "off")
    assert client.get("/").status_code == 401


def test_sample_events_are_added_once_and_listed():
    first = client.post("/api/samples").json()
    again = client.post("/api/samples").json()
    assert len(first["created"]) + len(first["already_there"]) == 3
    assert again["created"] == [] and len(again["already_there"]) == 3
    ids = {e["event_id"] for e in client.get("/api/events").json()["events"]}
    assert {"SAMPLE-01", "SAMPLE-02", "SAMPLE-03"} <= ids


def test_a_sample_event_can_be_reset_to_fresh_and_real_events_cannot():
    client.post("/api/samples")
    client.post("/api/event/invitations", params={"id": "SAMPLE-03"})
    client.post("/api/inbox/simulate", json={"from_address": "ritu@example.com", "subject": "Re: [SAMPLE-03] RSVP", "body": "Yes"})
    scheduler.tick()
    assert client.get("/api/event", params={"id": "SAMPLE-03"}).json()["event"]["invitations_sent"] == 10
    assert client.post("/api/samples/reset", params={"id": "SAMPLE-03"}).status_code == 200
    e = client.get("/api/event", params={"id": "SAMPLE-03"}).json()["event"]
    assert (e["invitations_sent"], e["responses_received"], e["total_guests"]) == (0, 0, 10)
    assert client.get("/api/event/emails", params={"id": "SAMPLE-03"}).json()["emails"] == []
    # the same reply text can be sent again (its old inbox row is gone, so it is not treated as a duplicate)
    client.post("/api/event/invitations", params={"id": "SAMPLE-03"})
    assert client.post("/api/inbox/simulate", json={"from_address": "ritu@example.com", "subject": "Re: [SAMPLE-03] RSVP", "body": "Yes"}).status_code == 200
    assert client.post("/api/samples/reset", params={"id": "EV-01"}).status_code == 400
