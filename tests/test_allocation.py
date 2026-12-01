"""Seat allocation at window close, the stored final result, and consistency between the database,
the allocation engine, the dashboard and the waitlist emails."""
import random
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from basil_brass import allocation, clock, closing as event_closing, policy, repository, scheduler
from basil_brass.allocation import ATTENDING, WAITLISTED, Party, allocate
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.mail import InboundMessage
from basil_brass.mail.inbox import SimulatedInbox
from tests.test_invitations import dash, invite, logs
from tests.test_roster import make

client = TestClient(app)
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
FINAL_STATUSES = {"ATTENDING", "DECLINED", "WAITLISTED", "NO_REPLY"}


def at(minutes=0, seconds=0):
    clock.set_fixed(T0 + timedelta(minutes=minutes, seconds=seconds))


def create_cap(event_id, capacity, guests, gap=30, window=120):
    event = [event_id, f"Event {event_id}", capacity, "host@example.com", gap, window]
    r = client.post("/api/events", files={"roster": ("r.xlsx", make(guests=guests, event=event))})
    assert r.status_code == 201, r.text


def reply(sender, text, event="EV-01", **kw):
    payload = {"from_address": sender, "subject": f"Re: [{event}] RSVP", "body": text}
    payload.update(kw)
    r = client.post("/api/inbox/simulate", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def event_data(event="EV-01"):
    return client.get("/api/event", params={"id": event}).json()


def guest(event, gid):
    return next(g for g in event_data(event)["guests"] if g["guest_id"] == gid)


def emails(event="EV-01", kind=None):
    return [m for m in logs(event) if kind is None or m["kind"] == kind]


def run_tick():
    result = scheduler.tick()
    assert result.error is None, result.error
    return result


def q(sql, *args):
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


# ===================== the allocation engine (pure) =====================

def P(key, seats, vip=False, order=0):
    return Party(key, vip, seats, (order, key))


def result(parties, capacity):
    return {k: (p.status, p.seats) for k, p in allocate(parties, capacity).items()}


def test_everyone_fits():
    assert result([P(1, 2), P(2, 1)], 10) == {1: (ATTENDING, 2), 2: (ATTENDING, 1)}


def test_exact_fit_uses_every_seat():
    assert result([P(1, 3, order=1), P(2, 2, order=2)], 5) == {1: (ATTENDING, 3), 2: (ATTENDING, 2)}


def test_a_party_that_does_not_fit_is_waitlisted_whole_never_split():
    r = result([P(1, 3, order=1), P(2, 2, order=2)], 4)
    assert r[2] == (WAITLISTED, 0)             # one seat was free, but the party of two is not split


def test_allocation_continues_past_a_skipped_party_so_seats_get_filled():
    r = result([P(1, 3, order=1), P(2, 2, order=2), P(3, 1, order=3)], 4)
    assert r == {1: (ATTENDING, 3), 2: (WAITLISTED, 0), 3: (ATTENDING, 1)}


def test_vips_come_first_even_when_they_replied_last():
    r = result([P(1, 2, order=1), P(2, 2, order=2), P(3, 2, vip=True, order=99)], 4)
    assert r == {3: (ATTENDING, 2), 1: (ATTENDING, 2), 2: (WAITLISTED, 0)}


def test_order_within_vips_and_within_others_is_first_yes():
    r = result([P(1, 1, vip=True, order=5), P(2, 1, vip=True, order=3), P(3, 1, order=2), P(4, 1, order=1)], 3)
    assert r[2] == (ATTENDING, 1) and r[1] == (ATTENDING, 1) and r[4] == (ATTENDING, 1) and r[3] == (WAITLISTED, 0)


def test_ties_are_broken_by_row_order():
    r = result([P(2, 1, order=7), P(1, 1, order=7)], 1)
    assert r[1] == (ATTENDING, 1) and r[2] == (WAITLISTED, 0)


def test_a_vip_party_that_does_not_fit_is_waitlisted_while_a_smaller_party_attends():
    r = result([P(1, 5, vip=True), P(2, 1, order=1)], 3)
    assert r == {1: (WAITLISTED, 0), 2: (ATTENDING, 1)}


def test_a_party_bigger_than_the_whole_venue_is_always_waitlisted():
    assert result([P(1, 9, vip=True)], 8) == {1: (WAITLISTED, 0)}


def test_ranks_follow_the_priority_order():
    ranks = {k: p.rank for k, p in allocate([P(1, 1, order=2), P(2, 1, vip=True, order=9), P(3, 1, order=1)], 9).items()}
    assert ranks == {2: 1, 3: 2, 1: 3}


def test_bad_input_is_rejected():
    with pytest.raises(ValueError):
        allocate([P(1, 0)], 5)
    with pytest.raises(ValueError):
        allocate([P(1, 1)], -1)


def test_random_allocations_always_respect_capacity_and_the_rules():
    rng = random.Random(7)
    for _ in range(500):
        capacity = rng.randint(1, 30)
        parties = [P(i, rng.randint(1, 6), vip=rng.random() < 0.3, order=rng.randint(0, 20)) for i in range(rng.randint(0, 14))]
        placed = allocate(parties, capacity)
        assert sum(p.seats for p in placed.values()) <= capacity            # never over capacity
        by_key = {p.key: p for p in parties}
        for k, pl in placed.items():
            assert pl.seats in (0, by_key[k].seats)                         # whole party or nothing
            assert (pl.status == ATTENDING) == (pl.seats > 0)
        # reference: walk the priority order by hand
        remaining = capacity
        for p in sorted(parties, key=lambda x: (not x.is_vip, x.order)):
            expect = ATTENDING if p.seats <= remaining else WAITLISTED
            remaining -= p.seats if expect == ATTENDING else 0
            assert placed[p.key].status == expect
        # nobody waitlisted could have fitted into what is left at the end AND outranks someone seated later
        for p in parties:
            if placed[p.key].status == WAITLISTED:
                assert p.seats > capacity - sum(
                    q_.seats for q_ in placed.values() if q_.rank < placed[p.key].rank)


# ===================== statuses and decisions (policy + decide_all) =====================

def test_outcomes_at_close_for_every_rsvp_status():
    assert policy.outcome_at_close("YES") is None
    assert policy.outcome_at_close("NO") == ("DECLINED", "EXPLICIT_NO")
    assert policy.outcome_at_close("STOP") == ("DECLINED", "STOP")
    assert policy.outcome_at_close("UNCLEAR_AFTER_CLARIFICATION") == ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION")
    assert policy.outcome_at_close("UNCLEAR") == ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION")   # owner-confirmed
    assert policy.outcome_at_close("PENDING") == ("NO_REPLY", None)


def test_decisions_before_and_at_close():
    rows = [dict(id=i, guest_id=f"G{i}", is_vip=0, status=s, plus_ones=0, first_yes_at=None, responded_at=None)
            for i, s in enumerate(["YES", "NO", "PENDING", "UNCLEAR"], start=1)]
    before = event_closing.decide_all(rows, 5, at_close=False)
    assert set(before) == {1, 2}                                   # pending and unclear are still open
    after = event_closing.decide_all(rows, 5, at_close=True)
    assert [after[i].final_status for i in (1, 2, 3, 4)] == ["ATTENDING", "DECLINED", "NO_REPLY", "DECLINED"]
    assert after[4].reason == "UNCLEAR_AFTER_CLARIFICATION" and after[3].reason is None
    assert after[1].final_status == before[1].final_status          # same rules before and at close


def test_place_in_line_is_the_time_of_the_yes_even_across_time_zones():
    early = dict(id=2, first_yes_at="2026-11-30T12:00:00+00:00", responded_at=None)
    late = dict(id=1, first_yes_at="2026-11-30T17:00:00+05:30", responded_at=None)   # 11:30 UTC: earlier
    assert event_closing.party_order(late) < event_closing.party_order(early)


# ===================== the full scenario, through the scheduler =====================

CAP = 6
GUESTS = [
    ["G001", "Ann", "ann@x.com", "No"],     # YES +1, replies first   -> party of 2
    ["G002", "Ben", "ben@x.com", "No"],     # YES +2                  -> party of 3
    ["G003", "Cat", "cat@x.com", "No"],     # YES alone               -> 1
    ["G004", "Dev", "dev@x.com", "Yes"],    # VIP, YES +1, replies LAST -> party of 2
    ["G005", "Eli", "eli@x.com", "No"],     # NO
    ["G006", "Fay", "fay@x.com", "Yes"],    # VIP, silent
    ["G007", "Gus", "gus@x.com", "No"],     # unclear, still unclear after the clarification
    ["G008", "Hal", "hal@x.com", "No"],     # STOP
    ["G009", "Ivy", "ivy@x.com", "No"],     # silent
    ["G010", "Jon", "jon@x.com", "No"],     # unclear, window closes before any clarification
]


@pytest.fixture
def scenario():
    """Capacity 6, ten guests. Closes at minute 120. Everything is replayed on the fake clock."""
    at(0)
    create_cap("EV-01", CAP, GUESTS)
    assert invite("EV-01").json()["sent"] == 10
    at(10); reply("ann@x.com", "Yes, bringing my wife")
    at(20); reply("ben@x.com", "Yes, coming with 2 friends")
    at(30); reply("cat@x.com", "Yes")
    at(5);  reply("gus@x.com", "Maybe")
    at(6);  run_tick()                                          # clarification goes to Gus
    at(8);  reply("gus@x.com", "Still not sure")
    at(15); reply("hal@x.com", "Please stop emailing me")
    at(18); reply("eli@x.com", "No, sorry I can't make it")
    at(50)                                                       # before the late VIP replies, preview only
    preview_before_vip = event_data()
    at(100); reply("dev@x.com", "Yes, bringing my husband")
    at(119, 30); reply("jon@x.com", "Maybe")
    return preview_before_vip


def test_no_seat_is_confirmed_before_the_window_closes(scenario):
    pre = scenario
    assert pre["allocation"]["final"] is False and pre["event"]["allocation_final"] is False
    assert pre["event"]["allocated_at"] is None
    # preview: Ann(2) + Ben(3) + Cat(1) = 6 would all fit if it closed at minute 50...
    prev = {g["guest_id"]: g for g in pre["guests"]}
    assert prev["G002"]["preview_status"] == "ATTENDING" and prev["G002"]["final_status"] is None
    # ...but nobody has been told, nothing is stored, and no email says so
    assert all(g["final_status"] is None and g["seats"] == 0 for g in pre["guests"])
    assert {m["kind"] for m in emails()} <= {"INVITATION", "REMINDER_1", "REMINDER_2", "CLARIFICATION"}
    assert all(r["final_status"] is None for r in q("SELECT final_status FROM guests"))


def test_late_vip_gets_priority_and_the_final_result_is_stored_once(scenario):
    at(119)
    assert run_tick().closing["events_allocated"] == 0               # still open: nothing decided
    assert event_data()["allocation"]["final"] is False
    at(120)
    res = run_tick()
    assert res.closing["events_allocated"] == 1
    data = event_data()
    a = data["allocation"]
    assert a["final"] is True and a["allocated_at"] == "2026-11-30T14:00:00+00:00"

    expected = {                      # guest: (final status, reason, seats)
        "G004": ("ATTENDING", None, 2),                                 # the VIP who replied last
        "G001": ("ATTENDING", None, 2),
        "G002": ("WAITLISTED", "PARTY_DOES_NOT_FIT", 0),                # party of 3: 2 seats left -> whole party waitlisted
        "G003": ("ATTENDING", None, 1),                                 # a later, smaller party still gets the seat
        "G005": ("DECLINED", "EXPLICIT_NO", 0),
        "G006": ("NO_REPLY", None, 0),                                  # silent VIP: not counted
        "G007": ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION", 0),
        "G008": ("DECLINED", "STOP", 0),
        "G009": ("NO_REPLY", None, 0),
        "G010": ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION", 0),         # unresolved at close: same tag
    }
    for g in data["guests"]:
        assert (g["final_status"], g["final_reason"], g["seats"]) == expected[g["guest_id"]], g["guest_id"]


def test_database_engine_dashboard_and_notices_all_agree(scenario):
    at(120)
    run_tick()
    data = event_data()
    d, a, guests = data["event"], data["allocation"], data["guests"]

    # 1. the database
    rows = q("SELECT guest_id, final_status, final_reason, seats FROM guests ORDER BY id")
    assert {r["final_status"] for r in rows} <= FINAL_STATUSES
    stored = {r["guest_id"]: (r["final_status"], r["final_reason"], r["seats"]) for r in rows}

    # 2. the allocation engine, run again on the same answers, gives exactly the stored result
    with closing(connect()) as conn:
        ev = repository.get_event_row(conn, "EV-01")
        decisions = event_closing.decide_all(repository.allocation_inputs(conn, ev["id"]), ev["venue_capacity"], at_close=True)
        names = {r["id"]: r["guest_id"] for r in conn.execute("SELECT id, guest_id FROM guests")}
    assert {names[k]: (v.final_status, v.reason, v.seats) for k, v in decisions.items()} == stored

    # 3. the dashboard: per-guest rows, event tiles and the allocation card all say the same thing
    assert {g["guest_id"]: (g["final_status"], g["final_reason"], g["seats"]) for g in guests} == stored
    count = lambda status: sum(1 for v in stored.values() if v[0] == status)
    assert (d["attending_guests"], d["waitlisted_guests"], d["declined_guests"], d["no_reply_guests"]) == (
        count("ATTENDING"), count("WAITLISTED"), count("DECLINED"), count("NO_REPLY")) == (3, 1, 4, 2)
    assert a["counts"] == {"ATTENDING": 3, "WAITLISTED": 1, "DECLINED": 4, "NO_REPLY": 2, "UNDECIDED": 0}
    seats = sum(v[2] for v in stored.values())
    assert seats == d["attending_seats"] == a["seats_taken"] == 5 and a["seats_remaining"] == 1 <= a["capacity"]
    assert d["waitlisted_seats"] == 3 and d["vip_no_reply_count"] == 1

    # 4. the emails: the only post-close email is the waitlist notice, and it goes to exactly the waitlisted guest
    notices = emails(kind="WAITLIST_NOTICE")
    assert [m["recipient"] for m in notices] == ["ben@x.com"]
    assert [g["email"] for g in guests if g["final_status"] == "WAITLISTED"] == ["ben@x.com"]
    close_time = "2026-11-30T14:00:00+00:00"
    after_close = [(m["kind"], m["recipient"]) for m in emails() if m["created_at"] >= close_time]
    assert sorted(after_close) == sorted([                    # host: escalation for the silent VIP + the one report
        ("ESCALATION", "host@example.com"), ("FINAL_HEADCOUNT", "host@example.com"), ("WAITLIST_NOTICE", "ben@x.com")])


def test_waitlist_notice_is_clear_and_sent_once(scenario):
    at(120)
    run_tick()
    [m] = emails(kind="WAITLIST_NOTICE")
    assert m["subject"] == "[EV-01] Waitlist – Event EV-01" and m["status"] == "SENT" and m["transport"] == "SIMULATED"
    assert "WAITLIST" in m["body"] and "3 people" in m["body"] and "does NOT mean you have a seat" in m["body"]
    for minute in (121, 130, 500):
        at(minute)
        assert run_tick().closing["notices_sent"] == 0
    assert len(emails(kind="WAITLIST_NOTICE")) == 1


def test_nothing_changes_after_the_result_is_stored(scenario):
    at(120)
    run_tick()
    before = q("SELECT guest_id, status, plus_ones, final_status, final_reason, seats FROM guests ORDER BY id")
    stamp = event_data()["allocation"]["allocated_at"]
    at(125)
    reply("ben@x.com", "Sorry, I can't make it after all")              # waitlisted guest declines: too late
    reply("ivy@x.com", "Yes I'll come!")                                # silent guest wakes up: too late
    reply("eli@x.com", "Actually yes, count me in")                     # decliner changes mind: too late
    reply("dev@x.com", "Sorry, I can't make it")                        # even a seated VIP cannot change the stored result
    run_tick()
    assert q("SELECT guest_id, status, plus_ones, final_status, final_reason, seats FROM guests ORDER BY id") == before
    assert event_data()["allocation"]["allocated_at"] == stamp
    # the late replies are still kept and visible, marked as not applied
    resp = client.get("/api/event/responses", params={"id": "EV-01"}).json()["responses"]
    late = [r for r in resp if r["ai_result"].get("after_window_closed")]
    assert len(late) == 4 and {r["guest_id"] for r in late} == {"G002", "G009", "G005", "G004"}
    assert len(emails(kind="WAITLIST_NOTICE")) == 1


def test_finalizing_twice_is_harmless(scenario):
    at(120)
    run_tick()
    with closing(connect()) as conn:
        ev = repository.get_event_row(conn, "EV-01")
        assert event_closing.finalize_event(conn, ev, clock.now()) is False
        assert repository.save_allocation(conn, ev["id"], {}, "2030-01-01T00:00:00+00:00") is False
    assert event_data()["allocation"]["allocated_at"] == "2026-11-30T14:00:00+00:00"


def test_preview_and_final_follow_the_same_rules(scenario):
    at(110)
    before = {g["guest_id"]: (g["preview_status"], g["preview_seats"]) for g in event_data()["guests"]}
    assert before["G004"] == ("ATTENDING", 2) and before["G002"] == ("WAITLISTED", 0)
    at(120)
    run_tick()
    after = {g["guest_id"]: (g["final_status"], g["seats"]) for g in event_data()["guests"]}
    for gid in ("G001", "G002", "G003", "G004"):                       # nothing changed in between
        assert before[gid] == after[gid]
    assert all(g["preview_status"] is None for g in event_data()["guests"])   # preview gone once final


# ===================== individual rules end to end =====================

def two_guest_event(capacity, guests, **kw):
    at(0)
    create_cap("EV-01", capacity, guests, **kw)
    invite("EV-01")


def close_and_get(event="EV-01"):
    at(121)
    run_tick()
    return {g["guest_id"]: g for g in event_data(event)["guests"]}


def test_a_vip_who_replies_late_takes_the_seat():
    two_guest_event(1, [["G001", "N", "n@x.com", "No"], ["G002", "V", "v@x.com", "Yes"]])
    at(10); reply("n@x.com", "Yes")
    at(90); reply("v@x.com", "Yes")
    g = close_and_get()
    assert (g["G002"]["final_status"], g["G001"]["final_status"]) == ("ATTENDING", "WAITLISTED")


def test_plus_ones_use_seats():
    two_guest_event(3, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"], ["G003", "C", "c@x.com", "No"]])
    at(10); reply("a@x.com", "Yes, bringing my wife")                  # 2 seats
    at(20); reply("b@x.com", "Yes, bringing my husband")               # 2 seats, only 1 left
    at(30); reply("c@x.com", "Yes")                                    # 1 seat
    g = close_and_get()
    assert [g[k]["final_status"] for k in ("G001", "G002", "G003")] == ["ATTENDING", "WAITLISTED", "ATTENDING"]
    assert event_data()["event"]["attending_seats"] == 3


def test_a_party_bigger_than_the_venue_is_waitlisted():
    two_guest_event(2, [["G001", "A", "a@x.com", "Yes"]])
    at(10); reply("a@x.com", "Yes, coming with 3 friends")
    assert close_and_get()["G001"]["final_status"] == "WAITLISTED"


def test_changing_plus_ones_keeps_the_place_in_line():
    two_guest_event(3, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    at(10); reply("a@x.com", "Yes")
    at(20); reply("b@x.com", "Yes, bringing my wife")                  # B: 2 seats
    at(30); reply("a@x.com", "Yes, bringing my wife")                  # A now needs 2 but keeps her earlier place
    g = close_and_get()
    assert (g["G001"]["final_status"], g["G002"]["final_status"]) == ("ATTENDING", "WAITLISTED")


def test_saying_no_and_then_yes_again_goes_to_the_back_of_the_line():
    two_guest_event(1, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    at(10); reply("a@x.com", "Yes")
    at(20); reply("b@x.com", "Yes")
    at(30); reply("a@x.com", "Sorry, I can't make it")
    at(40); reply("a@x.com", "Good news, I'll come after all, yes")
    g = close_and_get()
    assert (g["G002"]["final_status"], g["G001"]["final_status"]) == ("ATTENDING", "WAITLISTED")


def test_place_in_line_is_when_the_reply_was_written_not_when_it_was_processed():
    two_guest_event(1, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    at(30)
    reply("b@x.com", "Yes", received_at=None)                          # B's mail is processed first, written at 30
    with closing(connect()) as c:
        SimulatedInbox(c).deliver(InboundMessage("a@x.com", "Re: [EV-01] RSVP", "Yes", received_at=T0 + timedelta(minutes=5)))
    at(31)
    run_tick()                                                          # A's older email is only now processed
    g = close_and_get()
    assert (g["G001"]["final_status"], g["G002"]["final_status"]) == ("ATTENDING", "WAITLISTED")


def test_two_vips_are_ordered_by_their_yes():
    two_guest_event(1, [["G001", "V1", "v1@x.com", "Yes"], ["G002", "V2", "v2@x.com", "Yes"]])
    at(10); reply("v2@x.com", "Yes")
    at(20); reply("v1@x.com", "Yes")
    g = close_and_get()
    assert (g["G002"]["final_status"], g["G001"]["final_status"]) == ("ATTENDING", "WAITLISTED")


def test_unclear_with_no_clarification_ever_sent_is_declined_with_the_same_tag():
    two_guest_event(5, [["G001", "A", "a@x.com", "No"]])
    at(119, 30); reply("a@x.com", "Hmm maybe")
    g = close_and_get()
    assert (g["G001"]["final_status"], g["G001"]["final_reason"]) == ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION")
    assert emails(kind="CLARIFICATION") == []


def test_unclear_with_an_unanswered_clarification_is_declined_with_the_same_tag():
    two_guest_event(5, [["G001", "A", "a@x.com", "No"]])
    at(10); reply("a@x.com", "Maybe")
    at(11); run_tick()
    assert len(emails(kind="CLARIFICATION")) == 1
    g = close_and_get()
    assert (g["G001"]["final_status"], g["G001"]["final_reason"]) == ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION")


def test_a_silent_guest_is_no_reply_and_a_silent_vip_is_counted_for_the_host():
    two_guest_event(5, [["G001", "A", "a@x.com", "No"], ["G002", "V", "v@x.com", "Yes"]])
    g = close_and_get()
    assert (g["G001"]["final_status"], g["G002"]["final_status"]) == ("NO_REPLY", "NO_REPLY")
    assert g["G002"]["final_reason"] is None and event_data()["event"]["vip_no_reply_count"] == 1
    assert event_data()["allocation"]["seats_taken"] == 0


def test_a_stop_after_the_window_closed_blocks_contact_but_not_the_result():
    two_guest_event(1, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    at(10); reply("a@x.com", "Yes")
    at(20); reply("b@x.com", "Yes")                                     # B will be waitlisted
    at(125)
    reply("b@x.com", "Please stop emailing me")                        # after close, before the scheduler allocates
    run_tick()
    g = {x["guest_id"]: x for x in event_data()["guests"]}
    assert g["G002"]["final_status"] == "WAITLISTED" and g["G002"]["status"] == "YES"   # result is what it was at close
    assert emails(kind="WAITLIST_NOTICE") == []                                          # but B is never contacted
    assert q("SELECT contact_blocked FROM guests WHERE guest_id='G002'")[0][0] == 1


def test_a_stop_before_the_window_closed_makes_a_declined_guest_who_gets_no_notice():
    two_guest_event(1, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    at(10); reply("a@x.com", "Yes")
    at(20); reply("b@x.com", "Yes")
    at(30); reply("b@x.com", "Please stop emailing me")
    g = close_and_get()
    assert (g["G002"]["final_status"], g["G002"]["final_reason"]) == ("DECLINED", "STOP")
    assert emails(kind="WAITLIST_NOTICE") == []


def test_not_allocated_until_the_window_has_closed_and_never_without_invitations():
    at(0)
    create_cap("EV-01", 5, [["G001", "A", "a@x.com", "No"]])
    at(500)
    assert run_tick().closing["events_allocated"] == 0                  # invitations never sent: no window at all
    assert event_data()["allocation"]["final"] is False
    at(500)
    clock.reset()
    at(0)
    invite("EV-01")
    at(119, 59)
    assert run_tick().closing["events_allocated"] == 0
    at(120)
    assert run_tick().closing["events_allocated"] == 1


# ===================== several events =====================

def test_events_are_allocated_independently_with_their_own_capacity_and_timing():
    at(0)
    create_cap("EV-01", 1, [["G001", "A", "a1@x.com", "No"], ["G002", "B", "b1@x.com", "No"]], window=60)
    create_cap("EV-02", 2, [["G001", "A", "a2@x.com", "No"], ["G002", "B", "b2@x.com", "No"]], window=120)
    invite("EV-01"); invite("EV-02")
    at(10)
    for who, ev in (("a1@x.com", "EV-01"), ("b1@x.com", "EV-01"), ("a2@x.com", "EV-02"), ("b2@x.com", "EV-02")):
        reply(who, "Yes", event=ev)
    at(61)
    assert run_tick().closing["events_allocated"] == 1                  # only EV-01 has closed
    assert event_data("EV-01")["allocation"]["final"] and not event_data("EV-02")["allocation"]["final"]
    assert [m["recipient"] for m in emails("EV-01", "WAITLIST_NOTICE")] == ["b1@x.com"]
    at(121)
    assert run_tick().closing["events_allocated"] == 1
    g2 = event_data("EV-02")
    assert g2["event"]["attending_guests"] == 2 and g2["event"]["waitlisted_guests"] == 0
    assert emails("EV-02", "WAITLIST_NOTICE") == []
    assert event_data("EV-01")["event"]["attending_seats"] == 1


# ===================== failures, concurrency, configuration =====================

def test_a_failed_waitlist_notice_is_logged_and_retried(scenario, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", "ben@x.com")
    at(120)
    res = run_tick()
    assert res.closing["notices_failed"] == 1 and event_data()["allocation"]["final"] is True
    assert [m["status"] for m in emails(kind="WAITLIST_NOTICE")] == ["FAILED"]
    at(122)
    assert run_tick().closing["notices_sent"] == 0                      # waits before retrying
    monkeypatch.delenv("BASIL_BRASS_SIM_FAIL")
    at(126)
    assert run_tick().closing["notices_sent"] == 1
    assert [m["status"] for m in emails(kind="WAITLIST_NOTICE")] == ["FAILED", "SENT"]


def test_a_failed_notice_does_not_block_the_stored_result_and_gives_up_after_three_tries(scenario, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", "ben@x.com")
    for minute in (120, 126, 132, 138, 144):
        at(minute)
        run_tick()
    assert len(emails(kind="WAITLIST_NOTICE")) == 3
    assert guest("EV-01", "G002")["final_status"] == "WAITLISTED"


def test_concurrent_schedulers_allocate_once_and_notify_once(scenario):
    at(120)
    results = []
    threads = [threading.Thread(target=lambda: results.append(scheduler.tick())) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r.closing.get("events_allocated", 0) for r in results) == 1
    assert len(emails(kind="WAITLIST_NOTICE")) == 1
    assert event_data()["event"]["attending_seats"] == 5


def test_database_allows_one_waitlist_notice_per_guest(scenario):
    at(120)
    run_tick()
    row = q("SELECT event_pk, guest_pk FROM email_logs WHERE kind='WAITLIST_NOTICE'")[0]
    sql = ("INSERT INTO email_logs (event_pk,guest_pk,direction,kind,status,recipient,subject,body,created_at)"
           " VALUES (?,?,'OUT','WAITLIST_NOTICE',?,'x@y.com','s','b','t')")
    with closing(connect()) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql, (row[0], row[1], "SENT"))
        c.rollback()   # (Postgres, unlike SQLite, fails the whole transaction after a violation)
        c.execute(sql, (row[0], row[1], "FAILED"))


def test_nothing_is_allocated_if_replies_cannot_be_read(scenario, monkeypatch):
    at(121)
    monkeypatch.setenv("BASIL_BRASS_AI_MODE", "claude")                # no API key
    res = scheduler.tick()
    assert "Not configured" in res.error and event_data()["allocation"]["final"] is False
    monkeypatch.delenv("BASIL_BRASS_AI_MODE")
    assert scheduler.tick().closing["events_allocated"] == 1


def test_only_guests_and_the_host_are_emailed_never_a_caterer(scenario):
    at(120)
    run_tick()
    assert {m["recipient"] for m in emails()} <= {g[2] for g in GUESTS} | {"host@example.com"}
    assert not any("cater" in m["recipient"].lower() for m in emails())


def test_time_travel_closes_the_window_and_allocates_without_waiting():
    clock.reset()
    create_cap("EV-01", 1, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    invite("EV-01")
    reply("a@x.com", "Yes")
    client.post("/api/dev/advance-time", json={"minutes": 5})
    reply("b@x.com", "Yes")
    assert scheduler.tick().closing["events_allocated"] == 0
    client.post("/api/dev/advance-time", json={"minutes": 121})
    assert scheduler.tick().closing["events_allocated"] == 1
    d = event_data()
    assert (d["event"]["attending_guests"], d["event"]["waitlisted_guests"]) == (1, 1)
    assert [g["final_status"] for g in d["guests"]] == ["ATTENDING", "WAITLISTED"]


# ===================== older databases =====================

def test_a_stage_6_database_is_upgraded_in_place(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
    CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL, venue_capacity INTEGER NOT NULL, host_email TEXT NOT NULL,
        reminder_gap_minutes INTEGER NOT NULL, rsvp_window_minutes INTEGER NOT NULL, created_at TEXT NOT NULL,
        invitations_started_at TEXT);
    CREATE TABLE guests (id INTEGER PRIMARY KEY AUTOINCREMENT, event_pk INTEGER NOT NULL, guest_id TEXT NOT NULL,
        name TEXT NOT NULL, email TEXT NOT NULL, is_vip INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
        UNIQUE (event_pk, guest_id));
    INSERT INTO events VALUES (1,'EV-01','Old',10,'h@x.com',5,60,'t',NULL);
    INSERT INTO guests (event_pk,guest_id,name,email,is_vip,status) VALUES (1,'G001','A','a@x.com',0,'YES');
    """)
    c.commit()
    c.close()
    monkeypatch.setenv("BASIL_BRASS_DB", str(old))
    with closing(connect()) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(guests)")}
        assert {"final_status", "final_reason", "seats", "seats_requested", "first_yes_at", "contact_blocked",
                "allocation_rank"} <= cols
        assert "allocated_at" in {r[1] for r in conn.execute("PRAGMA table_info(events)")}
        g = conn.execute("SELECT status, final_status, seats, contact_blocked FROM guests").fetchone()
        assert tuple(g) == ("YES", None, 0, 0)
