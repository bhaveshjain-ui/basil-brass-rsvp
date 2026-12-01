"""Reminders, clarification emails and the scheduler, driven by a controllable clock (no real waiting)."""
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from basil_brass import clock, policy, repository, schedule_rules, scheduler
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.mail import InboundMessage
from basil_brass.mail.inbox import SimulatedInbox
from tests.test_db import ev
from tests.test_invitations import create, dash, invite, logs
from tests.test_roster import make

client = TestClient(app)
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

# ev("EV-01") has guests G001..G003 with these addresses; gap 30 min, window 120 min
ASHA, VIK, MEERA = "asha.EV-01@example.com", "vikram.EV-01@example.com", "meera.EV-01@example.com"


def at(minutes=0, seconds=0):
    clock.set_fixed(T0 + timedelta(minutes=minutes, seconds=seconds))


def reply(sender, text, event="EV-01", **kw):
    payload = {"from_address": sender, "subject": f"Re: [{event}] RSVP", "body": text}
    payload.update(kw)
    r = client.post("/api/inbox/simulate", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def guest(event, gid):
    return next(g for g in client.get("/api/event", params={"id": event}).json()["guests"] if g["guest_id"] == gid)


def emails(event="EV-01", kind=None):
    rows = logs(event)
    return [m for m in rows if kind is None or m["kind"] == kind]


def tick():
    result = scheduler.tick()
    assert result.error is None, result.error
    return result.followups


def create_custom(event_id, gap, window, guests):
    event = [event_id, f"Event {event_id}", 50, "host@example.com", gap, window]
    r = client.post("/api/events", files={"roster": ("r.xlsx", make(guests=guests, event=event))})
    assert r.status_code == 201, r.text


@pytest.fixture
def started():
    """EV-01 created and invited at T0 (the RSVP window runs T0 .. T0+120)."""
    at(0)
    create("EV-01")
    assert invite("EV-01").json()["sent"] == 3


# ---- first reminder ----
def test_first_reminder_is_sent_only_after_the_gap(started):
    at(29)
    assert tick()["sent"] == 0
    at(30)
    run = tick()
    assert (run["reminders_1"], run["reminders_2"], run["clarifications"]) == (3, 0, 0)
    mails = emails(kind="REMINDER_1")
    assert len(mails) == 3 and {m["recipient"] for m in mails} == {ASHA, VIK, MEERA}
    for m in mails:
        assert m["subject"] == "[EV-01] RSVP Reminder – Dinner"
        assert m["status"] == "SENT" and m["transport"] == "SIMULATED"
    g = guest("EV-01", "G001")
    assert g["reminder_count"] == 1
    with closing(connect()) as c:
        assert c.execute("SELECT first_reminder_at FROM guests WHERE guest_id='G001'").fetchone()[0] == "2026-11-30T12:30:00+00:00"


def test_the_gap_is_counted_from_each_guests_own_invitation():
    at(0)
    create("EV-01")
    invite("EV-01")
    at(10)
    with closing(connect()) as c:  # pretend G003's invitation only went out 10 minutes later
        c.execute("UPDATE guests SET invited_at = ? WHERE guest_id = 'G003'", (clock.now_iso(),))
        c.commit()
    at(30)
    assert tick()["reminders_1"] == 2
    at(40)
    assert tick()["reminders_1"] == 1
    assert emails(kind="REMINDER_1")[-1]["recipient"] == MEERA


# ---- second reminder ----
def test_second_reminder_one_gap_after_the_first(started):
    at(30)
    tick()
    at(59)
    assert tick()["sent"] == 0
    at(60)
    run = tick()
    assert run["reminders_2"] == 3 and run["reminders_1"] == 0
    for m in emails(kind="REMINDER_2"):
        assert m["subject"] == "[EV-01] Final RSVP Reminder – Dinner"
        assert "final reminder" in m["body"].lower()
    assert guest("EV-01", "G002")["reminder_count"] == 2


def test_second_reminder_gap_is_counted_from_when_the_first_was_actually_sent(started):
    at(50)                 # the scheduler was "down" until minute 50
    assert tick()["reminders_1"] == 3
    at(79)
    assert tick()["sent"] == 0
    at(80)
    assert tick()["reminders_2"] == 3


def test_never_more_than_two_reminders(started):
    for minute in (30, 31, 60, 61, 75, 90, 100, 115, 119):
        at(minute)
        tick()
    assert len(emails(kind="REMINDER_1")) == 3 and len(emails(kind="REMINDER_2")) == 3
    for gid in ("G001", "G002", "G003"):
        assert guest("EV-01", gid)["reminder_count"] == 2
    assert dash("EV-01")["reminders_1_sent"] == 3 and dash("EV-01")["reminders_2_sent"] == 3


def test_no_second_reminder_when_there_is_not_enough_time_left():
    at(0)
    create_custom("EV-LATE", gap=70, window=120, guests=[["G001", "A", "a@x.com", "No"]])
    invite("EV-LATE")
    at(70)
    assert tick()["reminders_1"] == 1
    at(119)
    assert tick()["sent"] == 0      # second one would be due at minute 140, after the window closes
    assert len(emails("EV-LATE", "REMINDER_2")) == 0


def test_gap_longer_than_the_window_means_no_reminders():
    at(0)
    create_custom("EV-LONG", gap=200, window=120, guests=[["G001", "A", "a@x.com", "No"]])
    invite("EV-LONG")
    for minute in (60, 119, 121, 250):
        at(minute)
        assert tick()["sent"] == 0


def test_nothing_is_sent_in_the_last_minute_before_closing():
    at(0)
    # a reminder that only falls due 30 seconds before the window closes is not sent
    create_custom("EV-EDGE", gap=119, window=120, guests=[["G001", "A", "a@x.com", "No"]])
    invite("EV-EDGE")
    at(119, 30)
    assert tick()["sent"] == 0
    assert emails("EV-EDGE", "REMINDER_1") == []


# ---- reminders stop ----
def test_no_reminders_after_yes_no_or_stop(started):
    at(10)
    reply(ASHA, "Yes, I'll be there")
    reply(VIK, "Sorry, I can't make it")
    reply(MEERA, "Please stop emailing me")
    at(30)
    assert tick()["sent"] == 0
    at(60)
    assert tick()["sent"] == 0
    assert emails(kind="REMINDER_1") == [] and emails(kind="REMINDER_2") == []


def test_only_silent_guests_are_reminded(started):
    at(10)
    reply(ASHA, "Yes")
    at(30)
    run = tick()
    assert run["reminders_1"] == 2
    assert {m["recipient"] for m in emails(kind="REMINDER_1")} == {VIK, MEERA}


def test_reminders_stop_immediately_after_a_reply_between_the_two(started):
    at(30)
    tick()
    at(40)
    reply(VIK, "Yes, count me in")
    at(60)
    run = tick()
    assert run["reminders_2"] == 2
    assert VIK not in {m["recipient"] for m in emails(kind="REMINDER_2")}


def test_a_reply_waiting_in_the_inbox_is_read_before_any_reminder_goes_out(started):
    with closing(connect()) as c:
        SimulatedInbox(c).deliver(InboundMessage(ASHA, "Re: [EV-01] RSVP", "Yes, see you there"))
    at(30)
    result = scheduler.tick()
    assert result.replies_processed == 1
    assert result.followups["reminders_1"] == 2
    assert ASHA not in {m["recipient"] for m in emails(kind="REMINDER_1")}


def test_unclear_guests_get_a_clarification_not_reminders(started):
    at(5)
    reply(ASHA, "Maybe, let me check")
    at(30)
    run = tick()
    assert (run["reminders_1"], run["clarifications"]) == (2, 1)
    assert ASHA not in {m["recipient"] for m in emails(kind="REMINDER_1")}


def test_guests_whose_invitation_never_went_out_are_not_followed_up(monkeypatch):
    at(0)
    create("EV-01")
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", VIK)
    invite("EV-01")
    monkeypatch.delenv("BASIL_BRASS_SIM_FAIL")
    at(30)
    run = tick()
    assert run["reminders_1"] == 2
    assert VIK not in {m["recipient"] for m in emails(kind="REMINDER_1")}


# ---- window closed ----
def test_no_reminders_or_clarifications_after_the_window_closes(started):
    for minute in (120, 121, 500):
        at(minute)
        run = tick()
        assert run["sent"] == 0 and run["skipped_closed_events"] == 1
    assert emails(kind="REMINDER_1") == []
    d = dash("EV-01")
    assert d["window_open"] is False and d["rsvp_closes_at"] == "2026-11-30T14:00:00+00:00"


def test_no_clarification_after_the_window_closes(started):
    at(121)
    reply(ASHA, "Maybe")          # written after the window closed: stored, but it no longer changes anything
    assert tick()["sent"] == 0
    assert guest("EV-01", "G001")["status"] == "PENDING" and emails(kind="CLARIFICATION") == []
    # an unclear reply that arrived while the window was still open, but was never followed up, stays unclear
    at(0)
    create("EV-02", guests=[["G001", "Zed", "zed@example.com", "No"]])
    invite("EV-02")
    at(100)
    reply("zed@example.com", "Maybe", event="EV-02")
    at(130)                       # event window is 120: clarification can no longer be sent
    assert tick()["sent"] == 0 and emails("EV-02", "CLARIFICATION") == []
    assert guest("EV-02", "G001")["status"] == "UNCLEAR"


def test_no_clarification_in_the_final_minute(started):
    at(119, 30)
    reply(ASHA, "Not sure")
    assert tick()["clarifications"] == 0


def test_window_is_open_flag_follows_the_clock(started):
    at(60)
    assert dash("EV-01")["window_open"] is True
    at(120)
    assert dash("EV-01")["window_open"] is False


# ---- clarification ----
def test_unclear_reply_gets_exactly_one_clarification(started):
    at(5)
    reply(ASHA, "Maybe, let me check")
    at(6)
    assert tick()["clarifications"] == 1
    [m] = emails(kind="CLARIFICATION")
    assert m["recipient"] == ASHA and m["subject"] == "[EV-01] RSVP Clarification – Dinner"
    assert "only clarification" in m["body"]
    g = guest("EV-01", "G001")
    assert (g["status"], g["clarification_status"]) == ("UNCLEAR", "SENT")
    for minute in (7, 20, 50, 100):
        at(minute)
        assert tick()["clarifications"] == 0
    assert len(emails(kind="CLARIFICATION")) == 1
    assert dash("EV-01")["clarifications_sent"] == 1


def test_still_unclear_after_clarification_means_not_attending(started):
    at(5)
    reply(ASHA, "Maybe")
    at(6)
    tick()
    at(10)
    reply(ASHA, "Hmm, I'll try to see")
    g = guest("EV-01", "G001")
    assert g["status"] == policy.UNCLEAR_AFTER_CLARIFICATION
    assert g["clarification_status"] == "UNRESOLVED"
    assert g["counts_as"] == "DECLINED (UNCLEAR_AFTER_CLARIFICATION)"
    d = dash("EV-01")
    assert (d["unclear_after_clarification_count"], d["unresolved_count"], d["unclear_count"]) == (1, 0, 0)
    for minute in (30, 60, 100):                  # no second clarification, no reminders
        at(minute)
        tick()
    assert len(emails(kind="CLARIFICATION")) == 1
    assert ASHA not in {m["recipient"] for m in emails() if m["kind"].startswith("REMINDER")}


def test_a_dietary_only_answer_to_the_clarification_is_still_unclear(started):
    at(5)
    reply(ASHA, "maybe")
    at(6)
    tick()
    at(8)
    reply(ASHA, "By the way I'm vegan")
    g = guest("EV-01", "G001")
    assert g["status"] == policy.UNCLEAR_AFTER_CLARIFICATION and g["dietary"] == ["Vegan"]


def test_clear_yes_after_clarification_is_processed_normally(started):
    at(5)
    reply(ASHA, "Possibly")
    at(6)
    tick()
    at(9)
    reply(ASHA, "Yes, I'll be there with my wife. She is vegetarian.")
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"], g["dietary"], g["clarification_status"]) == ("YES", 1, ["Vegetarian"], "ANSWERED")
    assert dash("EV-01")["unresolved_count"] == 0
    at(60)
    assert tick()["reminders_1"] == 2         # still no reminder for her


def test_clear_no_after_clarification_is_processed_normally(started):
    at(5)
    reply(VIK, "Not sure")
    at(6)
    tick()
    at(9)
    reply(VIK, "Sorry, I won't be able to attend")
    g = guest("EV-01", "G002")
    assert (g["status"], g["clarification_status"], g["counts_as"]) == ("NO", "ANSWERED", "DECLINED (EXPLICIT_NO)")


def test_a_late_clear_yes_can_still_replace_unclear_after_clarification(started):
    at(5)
    reply(ASHA, "Maybe")
    at(6)
    tick()
    at(8)
    reply(ASHA, "Still not sure")
    assert guest("EV-01", "G001")["status"] == policy.UNCLEAR_AFTER_CLARIFICATION
    at(20)
    reply(ASHA, "Great news, yes I'm coming!")
    assert guest("EV-01", "G001")["status"] == "YES"


def test_stop_overrides_everything(started):
    at(5)
    reply(ASHA, "Maybe")
    at(6)
    tick()
    at(8)
    reply(ASHA, "Please stop emailing me")
    assert guest("EV-01", "G001")["status"] == "STOP"
    at(9)
    reply(ASHA, "Actually yes, I'll come")
    at(10)
    reply(ASHA, "Maybe")
    assert guest("EV-01", "G001")["status"] == "STOP"
    at(60)
    tick()
    assert [m["kind"] for m in emails() if m["recipient"] == ASHA and m["kind"] != "INVITATION"] == ["CLARIFICATION"]


def test_stop_before_the_clarification_cancels_it(started):
    at(5)
    reply(ASHA, "Maybe")
    at(6)
    reply(ASHA, "Don't contact me again")
    assert tick()["clarifications"] == 0 and emails(kind="CLARIFICATION") == []


def test_an_unclear_reply_sent_before_the_clarification_does_not_count_as_the_answer(started):
    at(5)
    reply(ASHA, "Maybe")
    at(10)
    tick()                                         # clarification goes out at minute 10
    with closing(connect()) as c:                  # an unclear email written at minute 7 only now gets processed
        SimulatedInbox(c).deliver(InboundMessage(ASHA, "Re: [EV-01] RSVP", "Not sure yet",
                                                 received_at=T0 + timedelta(minutes=7)))
    at(11)
    scheduler.tick()
    g = guest("EV-01", "G001")
    assert (g["status"], g["clarification_status"]) == ("UNCLEAR", "SENT")
    at(12)
    reply(ASHA, "Still unsure")
    assert guest("EV-01", "G001")["status"] == policy.UNCLEAR_AFTER_CLARIFICATION


def test_a_reply_to_a_reminder_or_clarification_is_matched_by_thread(started):
    at(30)
    tick()
    with closing(connect()) as c:
        mid = c.execute("SELECT message_id FROM email_logs WHERE kind='REMINDER_1' AND recipient=?", (VIK,)).fetchone()[0]
    r = client.post("/api/inbox/simulate", json={"from_address": VIK, "subject": "Re: reminder", "body": "Yes!",
                                                  "in_reply_to": mid}).json()
    assert r["result"]["status"] == "PROCESSED" and guest("EV-01", "G002")["status"] == "YES"


def test_followups_thread_under_the_invitation(started):
    at(30)
    tick()
    with closing(connect()) as c:
        inv = c.execute("SELECT message_id FROM email_logs WHERE kind='INVITATION' AND recipient=?", (VIK,)).fetchone()[0]
        assert repository.invitation_message_id(c, c.execute("SELECT id FROM guests WHERE guest_id='G002'").fetchone()[0]) == inv


# ---- restart, duplicates, concurrency ----
def test_restart_does_not_repeat_or_skip_reminders(started):
    at(30)
    tick()
    before = [(m["kind"], m["recipient"]) for m in emails()]
    # "restart": a brand new connection and a fresh process state, same database file
    for _ in range(3):
        assert scheduler.tick().followups["sent"] == 0
    assert [(m["kind"], m["recipient"]) for m in emails()] == before
    at(60)
    assert scheduler.tick().followups["reminders_2"] == 3      # the schedule carries on from the stored timestamps
    assert len(emails(kind="REMINDER_2")) == 3


def test_background_thread_restart_persistence(started):
    at(30)
    t1 = scheduler.SchedulerThread(0.05)
    t1.start()
    deadline = time.time() + 5
    while time.time() < deadline and len(emails(kind="REMINDER_1")) < 3:
        time.sleep(0.05)
    t1.stop()
    assert len(emails(kind="REMINDER_1")) == 3
    t2 = scheduler.SchedulerThread(0.05)       # the "restarted" application
    t2.start()
    time.sleep(0.5)
    t2.stop()
    assert len(emails(kind="REMINDER_1")) == 3 and len(emails(kind="REMINDER_2")) == 0
    at(60)
    t3 = scheduler.SchedulerThread(0.05)
    t3.start()
    deadline = time.time() + 5
    while time.time() < deadline and len(emails(kind="REMINDER_2")) < 3:
        time.sleep(0.05)
    t3.stop()
    assert len(emails(kind="REMINDER_2")) == 3


def test_two_schedulers_running_at_once_send_each_email_once(started):
    at(30)
    results = []

    def run():
        results.append(scheduler.tick())

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r.followups["reminders_1"] for r in results) == 3
    assert len(emails(kind="REMINDER_1")) == 3
    assert all(m["status"] == "SENT" for m in emails(kind="REMINDER_1"))


def test_claiming_the_same_followup_twice_is_refused(started):
    at(30)
    from basil_brass.mail.templates import build_reminder
    with closing(connect()) as c:
        g = c.execute("SELECT * FROM guests WHERE guest_id='G001'").fetchone()
        msg = build_reminder(number=1, event_id="EV-01", event_name="Dinner", minutes_left=90, guest_name="A",
                             guest_email=ASHA, from_address="rsvp@basilbrass.local")
        args = dict(event_pk=g["event_pk"], guest_pk=g["id"], kind="REMINDER_1", message=msg,
                    transport_name="SIMULATED", now=clock.now())
        assert repository.claim_followup(c, **args) is not None
        assert repository.claim_followup(c, **args) is None


def test_database_allows_one_of_each_followup_per_guest(started):
    at(30)
    tick()
    import sqlite3
    with closing(connect()) as c:
        row = c.execute("SELECT event_pk, guest_pk FROM email_logs WHERE kind='REMINDER_1' LIMIT 1").fetchone()
        sql = ("INSERT INTO email_logs (event_pk,guest_pk,direction,kind,status,recipient,subject,body,created_at)"
               " VALUES (?,?,'OUT',?,?,'x@y.com','s','b','t')")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql, (row[0], row[1], "REMINDER_1", "SENT"))
        c.rollback()   # (Postgres, unlike SQLite, fails the whole transaction after a violation)
        c.execute(sql, (row[0], row[1], "REMINDER_1", "FAILED"))       # a failed attempt does not count
        c.execute(sql, (row[0], row[1], "REMINDER_2", "SENT"))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql, (row[0], row[1], "REMINDER_2", "SENDING"))


# ---- several events at once ----
def test_events_with_different_intervals_run_independently():
    at(0)
    create_custom("EV-A", gap=30, window=120, guests=[["G001", "A", "a@a.com", "No"]])
    create_custom("EV-B", gap=45, window=90, guests=[["G001", "B", "b@b.com", "No"]])
    invite("EV-A")
    invite("EV-B")
    at(30)
    tick()
    assert (len(emails("EV-A", "REMINDER_1")), len(emails("EV-B", "REMINDER_1"))) == (1, 0)
    at(45)
    tick()
    assert (len(emails("EV-A", "REMINDER_1")), len(emails("EV-B", "REMINDER_1"))) == (1, 1)
    at(60)
    tick()
    assert (len(emails("EV-A", "REMINDER_2")), len(emails("EV-B", "REMINDER_2"))) == (1, 0)
    at(90)           # B's window closes; its second reminder (due at 90) is never sent
    tick()
    at(100)
    tick()
    assert len(emails("EV-B", "REMINDER_2")) == 0
    assert dash("EV-B")["window_open"] is False and dash("EV-A")["window_open"] is True


def test_an_event_with_no_invitations_yet_is_left_alone():
    at(0)
    create("EV-01")
    at(500)
    assert tick()["sent"] == 0 and logs("EV-01") == []


def test_a_closed_event_does_not_stop_other_events():
    at(0)
    create_custom("EV-OLD", gap=10, window=20, guests=[["G001", "A", "a@a.com", "No"]])
    invite("EV-OLD")
    at(25)
    create_custom("EV-NEW", gap=10, window=60, guests=[["G001", "B", "b@b.com", "No"]])
    invite("EV-NEW")
    at(36)
    run = tick()
    assert run["reminders_1"] == 1 and run["skipped_closed_events"] == 1
    assert emails("EV-OLD", "REMINDER_1") == [] and len(emails("EV-NEW", "REMINDER_1")) == 1


def test_followups_never_cross_between_events():
    at(0)
    create("EV-01")
    create("EV-02", guests=[["G001", "Zed", "zed@example.com", "No"]])
    invite("EV-01")
    invite("EV-02")
    reply(ASHA, "Yes")                          # EV-01 only
    at(30)
    tick()
    assert {m["recipient"] for m in emails("EV-02", "REMINDER_1")} == {"zed@example.com"}
    assert {m["recipient"] for m in emails("EV-01", "REMINDER_1")} == {VIK, MEERA}
    assert all(m["subject"].startswith("[EV-02]") for m in emails("EV-02", "REMINDER_1"))


# ---- failures ----
def test_failed_reminder_is_recorded_released_and_retried_later(started, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", VIK)
    at(30)
    run = tick()
    assert (run["reminders_1"], run["failed"]) == (2, 1)
    failed = [m for m in emails(kind="REMINDER_1") if m["status"] == "FAILED"]
    assert len(failed) == 1 and failed[0]["recipient"] == VIK and "Simulated delivery failure" in failed[0]["error"]
    assert guest("EV-01", "G002")["reminder_count"] == 0          # nothing counted for an unsent email
    at(32)
    assert tick()["sent"] == 0                                    # waits before retrying
    monkeypatch.delenv("BASIL_BRASS_SIM_FAIL")
    at(36)
    assert tick()["reminders_1"] == 1
    rows = [(m["recipient"], m["status"]) for m in emails(kind="REMINDER_1")]
    assert rows.count((VIK, "FAILED")) == 1 and rows.count((VIK, "SENT")) == 1


def test_gives_up_after_three_failed_attempts(started, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", VIK)
    for minute in (30, 36, 42, 48, 54, 60):
        at(minute)
        tick()
    assert len([m for m in emails(kind="REMINDER_1") if m["recipient"] == VIK]) == 3
    assert guest("EV-01", "G002")["reminder_count"] == 0


def test_inbox_problems_stop_the_tick_so_nobody_is_reminded_by_mistake(started, monkeypatch):
    at(30)
    monkeypatch.setenv("BASIL_BRASS_AI_MODE", "claude")        # no API key: replies cannot be read
    result = scheduler.tick()
    assert "Not configured" in result.error and result.followups == {}
    assert emails(kind="REMINDER_1") == []
    monkeypatch.delenv("BASIL_BRASS_AI_MODE")
    assert scheduler.tick().followups["reminders_1"] == 3


# ---- rules and policy ----
def row(**kw):
    base = dict(invite_status="SENT", invited_at="2026-11-30T12:00:00+00:00", followup_failures=0,
                followup_retry_at=None, status="PENDING", reminder_count=0, first_reminder_at=None,
                clarification_status="NONE", contact_blocked=0)
    base.update(kw)
    return base


EVENT = dict(invitations_started_at="2026-11-30T12:00:00+00:00", rsvp_window_minutes=120, reminder_gap_minutes=30)


def test_next_followup_rules():
    nf = schedule_rules.next_followup
    assert nf(row(), EVENT, T0 + timedelta(minutes=29)) is None
    assert nf(row(), EVENT, T0 + timedelta(minutes=30)) == "REMINDER_1"
    assert nf(row(reminder_count=1, first_reminder_at="2026-11-30T12:30:00+00:00"), EVENT, T0 + timedelta(minutes=60)) == "REMINDER_2"
    assert nf(row(reminder_count=2), EVENT, T0 + timedelta(minutes=100)) is None
    for status in ("YES", "NO", "STOP", "UNCLEAR_AFTER_CLARIFICATION"):
        assert nf(row(status=status), EVENT, T0 + timedelta(minutes=45)) is None
    assert nf(row(status="UNCLEAR"), EVENT, T0 + timedelta(minutes=1)) == "CLARIFICATION"
    assert nf(row(status="UNCLEAR", clarification_status="SENT"), EVENT, T0 + timedelta(minutes=45)) is None
    assert nf(row(invite_status="FAILED"), EVENT, T0 + timedelta(minutes=45)) is None
    assert nf(row(), dict(EVENT, invitations_started_at=None), T0 + timedelta(minutes=45)) is None
    assert nf(row(), EVENT, T0 + timedelta(minutes=121)) is None


def test_policy_outcomes_for_settled_guests():
    assert policy.decided_outcome("UNCLEAR_AFTER_CLARIFICATION") == ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION")
    assert policy.decided_outcome("NO") == ("DECLINED", "EXPLICIT_NO")
    assert policy.decided_outcome("STOP") == ("DECLINED", "STOP")
    assert policy.decided_outcome("YES") is None and policy.decided_outcome("PENDING") is None


# ---- dashboard and inspection ----
def test_dashboard_tracks_every_kind_of_communication(started):
    at(5)
    reply(ASHA, "Maybe")
    at(30)
    tick()                          # clarification to Asha, first reminders to Vikram and Meera
    at(60)
    tick()                          # second reminders to Vikram and Meera
    d = dash("EV-01")
    assert (d["invitations_sent"], d["reminders_1_sent"], d["reminders_2_sent"], d["clarifications_sent"]) == (3, 2, 2, 1)
    assert (d["responses_pending"], d["unresolved_count"]) == (2, 1)
    by_kind = {}
    for m in emails():
        by_kind[m["kind"]] = by_kind.get(m["kind"], 0) + 1
    assert by_kind == {"INVITATION": 3, "REMINDER_1": 2, "REMINDER_2": 2, "CLARIFICATION": 1}   # matches the counters
    assert all(m["subject"].startswith("[EV-01]") and m["transport"] == "SIMULATED" for m in emails())


def test_every_outgoing_email_can_be_inspected(started):
    at(30)
    tick()
    for m in emails():
        assert m["body"] and m["recipient"] and m["created_at"] and m["status"] == "SENT"


def test_nothing_is_sent_to_the_host_or_caterer(started):
    at(30)
    tick()
    at(60)
    tick()
    assert {m["recipient"] for m in emails()} <= {ASHA, VIK, MEERA}


# ---- scheduler API, thread and clock ----
def test_scheduler_endpoints(started):
    at(30)
    r = client.post("/api/scheduler/run").json()
    assert r["error"] is None and r["followups"]["reminders_1"] == 3
    status = client.get("/api/scheduler").json()
    assert status["enabled"] is False and status["last_tick"]["followups"]["reminders_1"] == 3
    assert status["clock"]["now"].startswith("2026-11-30T12:30:00")


def test_the_background_thread_starts_with_the_app(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER", "on")
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER_INTERVAL", "1")
    with TestClient(app) as c:
        deadline = time.time() + 6
        last = None
        while time.time() < deadline and not last:
            time.sleep(0.2)
            last = c.get("/api/scheduler").json()["last_tick"]
        assert last is not None and last["error"] is None


def test_real_email_mode_pauses_the_automatic_scheduler(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    assert scheduler.automatic_sending_allowed() is False
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER_SMTP", "on")
    assert scheduler.automatic_sending_allowed() is True
    monkeypatch.delenv("BASIL_BRASS_EMAIL_MODE")
    monkeypatch.delenv("BASIL_BRASS_SCHEDULER_SMTP")
    assert scheduler.automatic_sending_allowed() is True


def test_simulated_time_advance_is_persisted_and_resettable():
    clock.reset()
    real = datetime.now(timezone.utc)
    r = client.post("/api/dev/advance-time", json={"minutes": 45})
    assert r.status_code == 200 and r.json()["offset_minutes"] == 45 and r.json()["simulated"] is True
    assert clock.now() - real >= timedelta(minutes=44)
    clock.reset()                                  # forget the in-memory value, as after a restart
    assert clock.now() - real < timedelta(minutes=1)
    with closing(connect()):                       # connecting reloads the stored offset
        pass
    assert clock.offset_minutes() == 45
    assert client.post("/api/dev/advance-time", json={"reset": True}).json()["offset_minutes"] == 0
    assert client.post("/api/dev/advance-time", json={"minutes": 0}).status_code == 422


def test_time_travel_is_refused_in_real_email_mode(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    assert client.post("/api/dev/advance-time", json={"minutes": 10}).status_code == 409


def test_time_travel_drives_the_whole_flow_without_waiting():
    clock.reset()
    create("EV-01")
    invite("EV-01")
    assert scheduler.tick().followups["sent"] == 0
    client.post("/api/dev/advance-time", json={"minutes": 31})
    assert scheduler.tick().followups["reminders_1"] == 3
    client.post("/api/dev/advance-time", json={"minutes": 31})
    assert scheduler.tick().followups["reminders_2"] == 3
    client.post("/api/dev/advance-time", json={"minutes": 90})
    assert scheduler.tick().followups["sent"] == 0 and dash("EV-01")["window_open"] is False
