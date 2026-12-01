"""The emails to the host at window close: the Final headcount report and the VIP ESCALATION emails."""
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from basil_brass import clock, policy, repository, scheduler
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.mail.templates import build_escalation, build_final_headcount
from basil_brass.report import FinalReport, ReportLine, ReportNotReady, build_report, requirement_key
from tests.test_invitations import dash, invite, logs
from tests.test_roster import make

client = TestClient(app)
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
HOST = "host@example.com"
LINE = re.compile(r"^(G\d+) \| (ATTENDING|DECLINED|WAITLISTED|NO_REPLY) \| (\d+)$", re.M)


def at(minutes=0, seconds=0):
    clock.set_fixed(T0 + timedelta(minutes=minutes, seconds=seconds))


def create_cap(event_id, capacity, guests, gap=30, window=120, host=HOST):
    event = [event_id, f"Event {event_id}", capacity, host, gap, window]
    r = client.post("/api/events", files={"roster": ("r.xlsx", make(guests=guests, event=event))})
    assert r.status_code == 201, r.text


def reply(sender, text, event="EV-01", **kw):
    r = client.post("/api/inbox/simulate", json={"from_address": sender, "subject": f"Re: [{event}] RSVP", "body": text, **kw})
    assert r.status_code == 200, r.text


def event_data(event="EV-01"):
    return client.get("/api/event", params={"id": event}).json()


def emails(event="EV-01", kind=None):
    return [m for m in logs(event) if kind is None or m["kind"] == kind]


def run_tick():
    res = scheduler.tick()
    assert res.error is None, res.error
    return res


def q(sql, *args):
    with closing(connect()) as c:
        return c.execute(sql, args).fetchall()


def parse(body):
    return [(g, s, int(n)) for g, s, n in LINE.findall(body)]


def row(gid, status, seats=0, dietary="[]"):
    return {"guest_id": gid, "final_status": status, "seats": seats, "dietary": dietary}


# ===================== the report builder =====================

def test_lines_total_and_format():
    rep = build_report([row("G001", "ATTENDING", 2), row("G002", "DECLINED"), row("G003", "WAITLISTED"),
                        row("G004", "NO_REPLY"), row("G005", "ATTENDING", 1)])
    assert [l.text() for l in rep.lines] == ["G001 | ATTENDING | 2", "G002 | DECLINED | 0", "G003 | WAITLISTED | 0",
                                             "G004 | NO_REPLY | 0", "G005 | ATTENDING | 1"]
    assert rep.total_headcount == 3


def test_headcount_is_zero_for_everyone_who_is_not_attending_even_if_seats_linger():
    rep = build_report([row("G001", "WAITLISTED", 5), row("G002", "DECLINED", 3)])
    assert rep.total_headcount == 0 and all(l.headcount == 0 for l in rep.lines)


def test_dietary_counts_only_attending_guests_and_merges_spellings():
    rep = build_report([
        row("G001", "ATTENDING", 2, '["Vegan", "Nut allergy"]'),
        row("G002", "ATTENDING", 1, '["vegan"]'),
        row("G003", "ATTENDING", 1, '["Gluten-free"]'),
        row("G004", "ATTENDING", 1, '["gluten free", "Gluten free"]'),   # twice in one record: counted once
        row("G005", "WAITLISTED", 0, '["Vegan", "Halal"]'),                # not attending: not counted
        row("G006", "DECLINED", 0, '["Kosher"]'),
        row("G007", "NO_REPLY", 0, "[]"),
    ])
    assert rep.dietary == [("Gluten-free", 2), ("Vegan", 2), ("Nut allergy", 1)]


def test_requirement_key():
    assert requirement_key(" Gluten-Free ") == requirement_key("gluten  free") == "gluten free"


def test_report_needs_a_stored_allocation():
    with pytest.raises(ReportNotReady):
        build_report([row("G001", None)])


def test_email_subjects_and_body_layout():
    rep = FinalReport([ReportLine("G001", "ATTENDING", 2), ReportLine("G002", "NO_REPLY", 0)], 2, [("Vegan", 1)])
    m = build_final_headcount(event_id="EV-01", event_name="Dinner", host_email=HOST, report=rep, from_address="rsvp@x.com")
    assert m.subject == "[EV-01] Final headcount" and m.to == HOST
    lines = m.body.splitlines()
    assert lines[2:4] == ["G001 | ATTENDING | 2", "G002 | NO_REPLY | 0"]
    assert "Total confirmed headcount (including plus-ones): 2" in m.body
    assert m.body.rstrip().endswith("Dietary requirements:\nVegan: 1")
    none = build_final_headcount(event_id="EV-01", event_name="Dinner", host_email=HOST,
                                 report=FinalReport([ReportLine("G001", "NO_REPLY", 0)], 0, []), from_address="a@b.c")
    assert none.body.rstrip().endswith("Dietary requirements: none")
    esc = build_escalation(event_id="EV-01", event_name="Dinner", host_email=HOST, guest_id="G004",
                           guest_name="Dev", guest_email="dev@x.com", from_address="rsvp@x.com")
    assert esc.subject == "[EV-01] ESCALATION [G004]" and "NOT counted" in esc.body and esc.to == HOST


# ===================== a full event, end to end =====================

GUESTS = [
    ["G001", "Ann", "ann@x.com", "No"],
    ["G002", "Ben", "ben@x.com", "No"],
    ["G003", "Cat", "cat@x.com", "No"],
    ["G004", "Dev", "dev@x.com", "Yes"],
    ["G005", "Eli", "eli@x.com", "No"],
    ["G006", "Fay", "fay@x.com", "Yes"],     # silent VIP
    ["G007", "Gus", "gus@x.com", "No"],
    ["G008", "Hal", "hal@x.com", "No"],
    ["G009", "Ivy", "ivy@x.com", "No"],      # silent, not a VIP
    ["G010", "Jon", "jon@x.com", "No"],
]


@pytest.fixture
def event():
    """Capacity 6; closes at minute 120. Same story as the allocation tests, with dietary requirements."""
    at(0)
    create_cap("EV-01", 6, GUESTS)
    assert invite("EV-01").json()["sent"] == 10
    at(10); reply("ann@x.com", "Yes, bringing my wife. We are both vegetarian")
    at(20); reply("ben@x.com", "Yes, coming with 2 friends. One is vegan")        # will be waitlisted
    at(30); reply("cat@x.com", "Yes, gluten free please")
    at(5);  reply("gus@x.com", "Maybe")
    at(6);  run_tick()
    at(8);  reply("gus@x.com", "Still not sure")
    at(15); reply("hal@x.com", "Please stop emailing me")
    at(18); reply("eli@x.com", "No, sorry I can't make it")
    at(100); reply("dev@x.com", "Yes, bringing my husband, he is vegetarian")
    at(119, 30); reply("jon@x.com", "Maybe")


def close():
    at(120)
    return run_tick()


EXPECTED = [("G001", "ATTENDING", 2), ("G002", "WAITLISTED", 0), ("G003", "ATTENDING", 1), ("G004", "ATTENDING", 2),
            ("G005", "DECLINED", 0), ("G006", "NO_REPLY", 0), ("G007", "DECLINED", 0), ("G008", "DECLINED", 0),
            ("G009", "NO_REPLY", 0), ("G010", "DECLINED", 0)]


def test_nothing_goes_to_the_host_before_the_window_closes(event):
    at(119, 59)
    res = run_tick()
    assert res.closing["final_reports_sent"] == 0 and res.closing["escalations_sent"] == 0
    assert [m for m in emails() if m["recipient"] == HOST] == []
    assert event_data()["host_report"]["final_headcount"]["status"] == "NOT_DUE"
    assert event_data()["final_report"] is None


def test_the_host_gets_exactly_one_final_headcount_email_when_the_window_closes(event):
    res = close()
    assert res.closing["final_reports_sent"] == 1
    [m] = emails(kind="FINAL_HEADCOUNT")
    assert m["subject"] == "[EV-01] Final headcount"
    assert (m["recipient"], m["status"], m["transport"], m["direction"]) == (HOST, "SENT", "SIMULATED", "OUT")
    assert m["created_at"] == "2026-11-30T14:00:00+00:00" and m["guest_id"] is None


def test_the_email_has_one_line_per_guest_the_total_and_the_dietary_counts(event):
    close()
    body = emails(kind="FINAL_HEADCOUNT")[0]["body"]
    assert parse(body) == EXPECTED                                      # one line per guest, roster order
    assert "Total confirmed headcount (including plus-ones): 5" in body
    below = body.split("Total confirmed headcount")[1]
    assert "Dietary requirements:\nVegetarian: 2\nGluten-free: 1" in below
    assert "Vegan" not in body                                          # Ben is waitlisted: not counted
    # structure: guest lines come first, then the total, then the dietary counts
    assert body.index("G010 |") < body.index("Total confirmed headcount") < body.index("Dietary requirements")


def test_email_database_dashboard_and_engine_all_agree(event):
    close()
    data = event_data()
    from_email = parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])
    from_db = [(r["guest_id"], r["final_status"], r["seats"] if r["final_status"] == "ATTENDING" else 0)
               for r in q("SELECT guest_id, final_status, seats FROM guests ORDER BY id")]
    from_dashboard = [(l["guest_id"], l["final_status"], l["headcount"]) for l in data["final_report"]["lines"]]
    from_guest_table = [(g["guest_id"], g["final_status"], g["seats"]) for g in data["guests"]]
    assert from_email == from_db == from_dashboard == from_guest_table == EXPECTED

    total = int(re.search(r"Total confirmed headcount \(including plus-ones\): (\d+)", emails(kind="FINAL_HEADCOUNT")[0]["body"]).group(1))
    assert total == sum(n for _, _, n in from_email) == data["final_report"]["total_headcount"] \
        == data["event"]["attending_seats"] == data["allocation"]["seats_taken"] == 5
    assert total <= data["allocation"]["capacity"]

    with closing(connect()) as c:                                        # rebuilt from the stored result: identical
        ev = repository.get_event_row(c, "EV-01")
        rebuilt = build_report(repository.report_rows(c, ev["id"]))
    assert [l.text() for l in rebuilt.lines] == [f"{g} | {s} | {n}" for g, s, n in from_email]
    assert data["final_report"]["dietary"] == [{"requirement": "Vegetarian", "count": 2}, {"requirement": "Gluten-free", "count": 1}]


def test_every_final_status_in_the_email_is_one_of_the_four(event):
    close()
    assert {s for _, s, _ in parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])} <= {"ATTENDING", "DECLINED", "WAITLISTED", "NO_REPLY"}


def test_stopped_and_unclear_guests_appear_as_declined(event):
    close()
    got = {g: s for g, s, _ in parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])}
    assert got["G008"] == "DECLINED" and got["G007"] == "DECLINED" and got["G010"] == "DECLINED" and got["G005"] == "DECLINED"
    reasons = {r["guest_id"]: r["final_reason"] for r in q("SELECT guest_id, final_reason FROM guests")}
    assert reasons["G007"] == reasons["G010"] == "UNCLEAR_AFTER_CLARIFICATION" and reasons["G008"] == "STOP"   # kept internally


# ===================== VIP escalation =====================

def test_a_silent_vip_triggers_one_escalation_straight_away(event):
    res = close()
    assert res.closing["escalations_sent"] == 1
    [m] = emails(kind="ESCALATION")
    assert m["subject"] == "[EV-01] ESCALATION [G006]" and m["recipient"] == HOST and m["status"] == "SENT"
    assert m["guest_id"] == "G006" and "Fay" in m["body"] and "NOT counted" in m["body"] and "your decision" in m["body"]
    # a separate email, sent before the final report, in the same scheduler pass that closed the event
    ids = {x["kind"]: x["id"] for x in emails() if x["kind"] in ("ESCALATION", "FINAL_HEADCOUNT")}
    assert ids["ESCALATION"] < ids["FINAL_HEADCOUNT"] and m["created_at"] == "2026-11-30T14:00:00+00:00"


def test_only_silent_vips_are_escalated(event):
    close()
    assert [m["guest_id"] for m in emails(kind="ESCALATION")] == ["G006"]       # not Ivy (silent, not VIP), not Dev (replied)
    got = {g: s for g, s, _ in parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])}
    assert got["G006"] == "NO_REPLY" and got["G004"] == "ATTENDING"             # and Fay is not counted
    assert event_data()["event"]["vip_no_reply_count"] == 1


def test_several_silent_vips_get_one_escalation_each():
    at(0)
    create_cap("EV-01", 5, [["G001", "V1", "v1@x.com", "Yes"], ["G002", "V2", "v2@x.com", "Yes"],
                            ["G003", "V3", "v3@x.com", "Yes"], ["G004", "N", "n@x.com", "No"]])
    invite("EV-01")
    at(10); reply("v3@x.com", "Yes")
    close()
    assert sorted(m["subject"] for m in emails(kind="ESCALATION")) == ["[EV-01] ESCALATION [G001]", "[EV-01] ESCALATION [G002]"]
    assert len(emails(kind="FINAL_HEADCOUNT")) == 1


def test_no_escalation_when_every_vip_replied():
    at(0)
    create_cap("EV-01", 5, [["G001", "V1", "v1@x.com", "Yes"], ["G002", "N", "n@x.com", "No"]])
    invite("EV-01")
    at(10); reply("v1@x.com", "Sorry, I can't make it")
    close()
    assert emails(kind="ESCALATION") == [] and len(emails(kind="FINAL_HEADCOUNT")) == 1


def test_a_vip_who_replies_after_the_close_is_still_escalated_once(event):
    at(125)
    reply("fay@x.com", "Sorry for the late reply, yes I'll come")
    run_tick()
    assert len(emails(kind="ESCALATION")) == 1
    assert {g: s for g, s, _ in parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])}["G006"] == "NO_REPLY"


# ===================== exactly once =====================

def test_repeated_passes_never_send_the_host_emails_again(event):
    close()
    for minute in (121, 125, 180, 600):
        at(minute)
        res = run_tick()
        assert res.closing["final_reports_sent"] == 0 and res.closing["escalations_sent"] == 0
    assert len(emails(kind="FINAL_HEADCOUNT")) == 1 and len(emails(kind="ESCALATION")) == 1


def test_concurrent_schedulers_send_each_host_email_once(event):
    at(120)
    results = []
    threads = [threading.Thread(target=lambda: results.append(scheduler.tick())) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r.closing.get("final_reports_sent", 0) for r in results) == 1
    assert len(emails(kind="FINAL_HEADCOUNT")) == 1 and len(emails(kind="ESCALATION")) == 1


def test_restart_does_not_resend(event):
    close()
    # a brand new scheduler process on the same database
    t = scheduler.SchedulerThread(0.05)
    t.start()
    import time
    time.sleep(0.5)
    t.stop()
    assert len(emails(kind="FINAL_HEADCOUNT")) == 1


def test_database_allows_one_final_headcount_and_one_escalation_per_vip(event):
    close()
    ev = q("SELECT event_pk, guest_pk FROM email_logs WHERE kind = 'ESCALATION'")[0]
    sql = ("INSERT INTO email_logs (event_pk,guest_pk,direction,kind,status,recipient,subject,body,created_at)"
           " VALUES (?,?,'OUT',?,?,'h@x.com','s','b','t')")
    with closing(connect()) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql, (ev[0], None, "FINAL_HEADCOUNT", "SENT"))
        c.rollback()   # (Postgres, unlike SQLite, fails the whole transaction after a violation)
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql, (ev[0], ev[1], "ESCALATION", "SENDING"))
        c.rollback()
        c.execute(sql, (ev[0], None, "FINAL_HEADCOUNT", "FAILED"))              # failed attempts do not count


def test_the_host_email_cannot_be_claimed_before_the_result_is_stored(event):
    at(60)
    from basil_brass.mail.templates import build_final_headcount as b
    with closing(connect()) as c:
        ev = repository.get_event_row(c, "EV-01")
        msg = b(event_id="EV-01", event_name="x", host_email=HOST, report=FinalReport(), from_address="a@b.c")
        assert repository.claim_host_email(c, event_pk=ev["id"], guest_pk=None, kind="FINAL_HEADCOUNT", message=msg,
                                           transport_name="SIMULATED", now=clock.now()) is None


# ===================== nothing else changes, nobody else is emailed =====================

def test_late_replies_do_not_change_the_report(event):
    close()
    body = emails(kind="FINAL_HEADCOUNT")[0]["body"]
    at(130)
    reply("ben@x.com", "Actually I can't come")
    reply("ivy@x.com", "Yes I'll come!")
    run_tick()
    assert emails(kind="FINAL_HEADCOUNT")[0]["body"] == body and len(emails(kind="FINAL_HEADCOUNT")) == 1
    assert event_data()["final_report"]["total_headcount"] == 5


def test_only_the_host_gets_the_report_emails_and_never_a_caterer(event):
    close()
    host_mail = [m for m in emails() if m["kind"] in ("FINAL_HEADCOUNT", "ESCALATION")]
    assert {m["recipient"] for m in host_mail} == {HOST}
    guest_addresses = {g[2] for g in GUESTS}
    assert all(m["recipient"] in guest_addresses | {HOST} for m in emails())
    assert not any("cater" in m["recipient"].lower() or "cater" in m["body"].lower() for m in emails())
    assert not any(m["recipient"] == HOST for m in emails() if m["kind"] not in ("FINAL_HEADCOUNT", "ESCALATION"))


def test_every_email_subject_starts_with_the_event_id(event):
    close()
    assert all(m["subject"].startswith("[EV-01]") for m in emails())


def test_guests_still_only_get_the_waitlist_notice_at_close(event):
    close()
    after = [m for m in emails() if m["created_at"] >= "2026-11-30T14:00:00+00:00" and m["recipient"] != HOST]
    assert [(m["kind"], m["recipient"]) for m in after] == [("WAITLIST_NOTICE", "ben@x.com")]


# ===================== failures =====================

def test_a_failed_report_is_recorded_and_retried_until_it_arrives(event, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", HOST)
    res = close()
    assert res.closing["final_reports_sent"] == 0 and res.closing["host_emails_failed"] == 2     # escalation + report
    assert [m["status"] for m in emails(kind="FINAL_HEADCOUNT")] == ["FAILED"]
    status = event_data()["host_report"]
    assert status["final_headcount"]["status"] == "FAILED" and status["final_headcount"]["failed_attempts"] == 1
    assert "Simulated delivery failure" in status["final_headcount"]["last_error"]
    assert event_data()["allocation"]["final"] is True                      # the stored result is unaffected
    at(122)
    assert run_tick().closing["final_reports_sent"] == 0                    # waits before retrying
    monkeypatch.delenv("BASIL_BRASS_SIM_FAIL")
    at(126)
    res = run_tick()
    assert res.closing["final_reports_sent"] == 1 and res.closing["escalations_sent"] == 1
    assert [m["status"] for m in emails(kind="FINAL_HEADCOUNT")] == ["FAILED", "SENT"]
    assert event_data()["host_report"]["final_headcount"]["status"] == "SENT"
    assert event_data()["host_report"]["escalations"] == [
        {"guest_id": "G006", "name": "Fay", "status": "SENT", "sent_at": "2026-11-30T14:06:00+00:00"}]
    for minute in (200, 300):
        at(minute)
        run_tick()
    assert len(emails(kind="FINAL_HEADCOUNT")) == 2                          # one failed + one sent, nothing more


def test_the_report_is_retried_many_times_before_giving_up(event, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", HOST)
    for i in range(14):
        at(120 + 6 * i)
        run_tick()
    assert len(emails(kind="FINAL_HEADCOUNT")) == policy.MAX_HOST_EMAIL_ATTEMPTS
    assert all(m["status"] == "FAILED" for m in emails(kind="FINAL_HEADCOUNT"))


def test_an_escalation_failure_does_not_block_the_report(event, monkeypatch):
    # fail only the escalation by making just that send raise
    from basil_brass.mail.simulated import SimulatedTransport

    class FailEscalations(SimulatedTransport):
        def send(self, message):
            if "ESCALATION" in message.subject:
                raise RuntimeError("escalation boom")

    at(120)
    res = scheduler.tick(transport=FailEscalations())
    assert res.closing["final_reports_sent"] == 1 and res.closing["host_emails_failed"] == 1
    assert [m["status"] for m in emails(kind="ESCALATION")] == ["FAILED"] and len(emails(kind="FINAL_HEADCOUNT")) == 1


# ===================== other shapes of event =====================

def test_dietary_none_and_zero_headcount():
    at(0)
    create_cap("EV-01", 5, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    invite("EV-01")
    close()
    body = emails(kind="FINAL_HEADCOUNT")[0]["body"]
    assert parse(body) == [("G001", "NO_REPLY", 0), ("G002", "NO_REPLY", 0)]
    assert "Total confirmed headcount (including plus-ones): 0" in body and "Dietary requirements: none" in body


def test_each_event_gets_its_own_report_to_its_own_host_at_its_own_close():
    at(0)
    create_cap("EV-01", 1, [["G001", "A", "a1@x.com", "No"], ["G002", "B", "b1@x.com", "No"]], window=60, host="one@host.com")
    create_cap("EV-02", 5, [["G001", "A", "a2@x.com", "Yes"], ["G002", "B", "b2@x.com", "No"]], window=120, host="two@host.com")
    invite("EV-01"); invite("EV-02")
    at(10)
    reply("a1@x.com", "Yes, I'm vegan", event="EV-01")
    reply("b1@x.com", "Yes", event="EV-01")
    reply("b2@x.com", "Yes, bringing my wife, she is halal", event="EV-02")
    at(61)
    run_tick()
    assert len(emails("EV-01", "FINAL_HEADCOUNT")) == 1 and emails("EV-02", "FINAL_HEADCOUNT") == []
    one = emails("EV-01", "FINAL_HEADCOUNT")[0]
    assert one["recipient"] == "one@host.com" and parse(one["body"]) == [("G001", "ATTENDING", 1), ("G002", "WAITLISTED", 0)]
    assert "Vegan: 1" in one["body"] and "Halal" not in one["body"] and emails("EV-01", "ESCALATION") == []
    at(121)
    run_tick()
    two = emails("EV-02", "FINAL_HEADCOUNT")[0]
    assert two["recipient"] == "two@host.com" and parse(two["body"]) == [("G001", "NO_REPLY", 0), ("G002", "ATTENDING", 2)]
    assert "Halal: 1" in two["body"] and "Vegan" not in two["body"]
    assert [m["subject"] for m in emails("EV-02", "ESCALATION")] == ["[EV-02] ESCALATION [G001]"]
    assert len(emails("EV-01", "FINAL_HEADCOUNT")) == 1                       # still exactly one each


def test_time_travel_produces_the_report_without_waiting():
    clock.reset()
    create_cap("EV-01", 1, [["G001", "A", "a@x.com", "Yes"], ["G002", "B", "b@x.com", "No"]])
    invite("EV-01")
    reply("b@x.com", "Yes, gluten free")
    assert scheduler.tick().closing["final_reports_sent"] == 0
    client.post("/api/dev/advance-time", json={"minutes": 121})
    res = scheduler.tick()
    assert (res.closing["final_reports_sent"], res.closing["escalations_sent"]) == (1, 1)
    d = event_data()
    assert d["host_report"]["final_headcount"]["status"] == "SENT" and d["final_report"]["total_headcount"] == 1


def test_a_stage_7_database_is_upgraded_in_place(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
    CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL, venue_capacity INTEGER NOT NULL, host_email TEXT NOT NULL,
        reminder_gap_minutes INTEGER NOT NULL, rsvp_window_minutes INTEGER NOT NULL, created_at TEXT NOT NULL,
        invitations_started_at TEXT, allocated_at TEXT);
    INSERT INTO events VALUES (1,'EV-01','Old',10,'h@x.com',5,60,'t',NULL,NULL);
    """)
    c.commit()
    c.close()
    monkeypatch.setenv("BASIL_BRASS_DB", str(old))
    with closing(connect()) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
        assert {"report_failures", "report_retry_at"} <= cols
        assert tuple(conn.execute("SELECT report_failures FROM events").fetchone()) == (0,)


# ===================== explicit checks for the Stage 8 brief =====================

def test_the_escalation_names_the_vip_and_explains_the_exclusion(event):
    close()
    [m] = emails(kind="ESCALATION")
    assert "Fay" in m["body"] and "G006" in m["body"] and "fay@x.com" in m["body"]          # name, id, email
    assert "did not respond" in m["body"] and "excluded from the final headcount" in m["body"]
    assert m["recipient"] == HOST and m["subject"] == "[EV-01] ESCALATION [G006]"


def test_plus_ones_are_part_of_the_confirmed_headcount():
    at(0)
    create_cap("EV-01", 10, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    invite("EV-01")
    at(10); reply("a@x.com", "Yes, bringing my wife and 2 kids")      # party of 4
    at(20); reply("b@x.com", "Yes")                                   # party of 1
    close()
    body = emails(kind="FINAL_HEADCOUNT")[0]["body"]
    assert parse(body) == [("G001", "ATTENDING", 4), ("G002", "ATTENDING", 1)]
    assert "Total confirmed headcount (including plus-ones): 5" in body


def test_waitlisted_guests_are_not_in_the_confirmed_headcount_or_the_dietary_counts():
    at(0)
    create_cap("EV-01", 2, [["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"]])
    invite("EV-01")
    at(10); reply("a@x.com", "Yes, bringing my wife. We are vegetarian")     # fills the venue
    at(20); reply("b@x.com", "Yes, vegan please")                            # waitlisted
    close()
    body = emails(kind="FINAL_HEADCOUNT")[0]["body"]
    assert parse(body) == [("G001", "ATTENDING", 2), ("G002", "WAITLISTED", 0)]
    assert "Total confirmed headcount (including plus-ones): 2" in body
    assert "Vegetarian: 1" in body and "Vegan" not in body


def test_stop_stays_a_distinct_internal_status_but_the_report_says_declined(event):
    close()
    hal = next(g for g in event_data()["guests"] if g["guest_id"] == "G008")
    assert hal["status"] == "STOP"                                           # distinct internally
    assert (hal["final_status"], hal["final_reason"]) == ("DECLINED", "STOP")
    assert q("SELECT status FROM guests WHERE guest_id = 'G008'")[0][0] == "STOP"
    assert ("G008", "DECLINED", 0) in parse(emails(kind="FINAL_HEADCOUNT")[0]["body"])
    assert "STOP" not in emails(kind="FINAL_HEADCOUNT")[0]["body"]          # never shown in the four-status report


def test_the_dashboard_shows_whether_the_report_and_escalations_were_sent(event):
    before = event_data()["host_report"]
    assert before["final_headcount"]["status"] == "NOT_DUE"
    close()
    after = event_data()["host_report"]
    assert after["final_headcount"]["status"] == "SENT" and after["final_headcount"]["sent_at"]
    assert [(e["guest_id"], e["status"]) for e in after["escalations"]] == [("G006", "SENT")]


def test_a_real_process_restart_between_passes_cannot_duplicate_the_host_emails(event, monkeypatch):
    close()
    clock.reset()                                  # forget everything held in memory, as a restarted server would
    at(300)
    with TestClient(app) as restarted:             # a new application instance on the same database
        assert restarted.post("/api/scheduler/run").json()["closing"]["final_reports_sent"] == 0
    assert len(emails(kind="FINAL_HEADCOUNT")) == 1 and len(emails(kind="ESCALATION")) == 1
