"""Dress rehearsal of REAL_EMAIL_TEST_PLAN.md in real-email (smtp) mode.

The application runs its real SMTP and IMAP code paths, but against in-memory fake mail servers, and any
attempt to open a real network connection fails the test. So: no real email is sent, and we learn what the
real-email test will do before running it.
"""
import imaplib
import smtplib
import socket
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import formatdate
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from basil_brass import clock, scheduler
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.mail.inbox import SimulatedInbox
from basil_brass.mail.simulated import SimulatedTransport
from tests.test_roster import make

client = TestClient(app)
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SYSTEM, PASSWORD = "rsvp.system@gmail.example", "app-password-123"
HOST, A, B, C = "host@mail.example", "guest.a@mail.example", "guest.b@mail.example", "guest.c@mail.example"
EV = "EV-LIVE1"


# ------------------------------------------------------------------ a fake mail world

class World:
    def __init__(self):
        self.boxes: dict[str, list[dict]] = {}
        self.rewrite_ids_for: set[str] = set()      # providers that replace the Message-ID of what they relay
        self.counter = 0
        self.smtp_logins, self.imap_logins, self.stores = [], [], []
        self.imap_down = False

    def box(self, address):
        return self.boxes.setdefault(address.lower(), [])

    def put(self, address, message):
        self.box(address).append({"raw": message.as_bytes(), "seen": False})


WORLD = World()


def parsed(entry):
    return message_from_bytes(entry["raw"], policy=policy.default)


def subjects(address):
    return [parsed(e)["Subject"] for e in WORLD.box(address)]


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        WORLD.smtp_logins.append((user, password))
        if (user, password) != (SYSTEM, PASSWORD):
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

    def send_message(self, msg):
        for rcpt in [a.strip() for a in msg["To"].split(",")]:
            m = EmailMessage()
            for k, v in msg.items():
                m[k] = v
            m.set_content(msg.get_content())
            if rcpt.lower() in WORLD.rewrite_ids_for:
                WORLD.counter += 1
                del m["Message-ID"]
                m["Message-ID"] = f"<rewritten-{WORLD.counter}@mail.gmail.example>"
            WORLD.put(rcpt, m)


class FakeIMAP:
    def __init__(self, host, port):
        if WORLD.imap_down:
            raise OSError("connection refused")

    def login(self, user, password):
        WORLD.imap_logins.append((user, password))
        if (user, password) != (SYSTEM, PASSWORD):
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, folder, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        box = WORLD.box(SYSTEM)
        wanted = [i for i, e in enumerate(box, start=1)
                  if ("UNSEEN" not in criteria or not e["seen"])
                  and ("SUBJECT" not in criteria or criteria[criteria.index("SUBJECT") + 1].strip('"') in parsed(e)["Subject"])]
        return "OK", [b" ".join(b"%d" % i for i in wanted)]

    def fetch(self, uid, spec):
        assert spec == "(BODY.PEEK[])", spec         # peek only: reading must not mark mail as read
        return "OK", [(b"%s (RFC822)" % uid, WORLD.box(SYSTEM)[int(uid) - 1]["raw"]), b")"]

    def store(self, uid, op, flag):
        assert not self.readonly
        WORLD.stores.append((uid, op, flag))
        WORLD.box(SYSTEM)[int(uid) - 1]["seen"] = True
        return "OK", []

    def logout(self):
        pass


def guest_reply(address, text, *, html=False, keep_subject=True, thread=True):
    """What a normal mail app does when a guest presses Reply to the latest email from the system."""
    original = parsed([e for e in WORLD.box(address) if SYSTEM in (parsed(e)["From"] or "")][-1])
    WORLD.counter += 1
    r = EmailMessage()
    r["From"] = f"Guest <{address}>"
    r["To"] = SYSTEM
    r["Date"] = formatdate(clock.now().timestamp())
    r["Subject"] = ("Re: " + original["Subject"]) if keep_subject else "Quick question"
    r["Message-ID"] = f"<reply-{WORLD.counter}@guest.example>"
    if thread:
        r["In-Reply-To"] = original["Message-ID"]
        r["References"] = original["Message-ID"]
    quoted = "\n".join("> " + line for line in original.get_body().get_content().splitlines())
    r.set_content(f"{text}\n\nOn Tue, 1 Dec 2026 at 12:03, Basil & Brass <{SYSTEM}> wrote:\n{quoted}")
    if html:
        r.add_alternative(f"<div>{text}</div><br><blockquote>{quoted}</blockquote>", subtype="html")
    WORLD.put(SYSTEM, r)


def stranger_mail(sender, subject, body):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, SYSTEM, subject, formatdate()
    m["Message-ID"] = f"<stranger-{WORLD.counter}@elsewhere.example>"
    WORLD.counter += 1
    m.set_content(body)
    WORLD.put(SYSTEM, m)


# ------------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def real_mode(monkeypatch):
    global WORLD
    WORLD = World()
    clock.set_fixed(T0)
    for name, value in {
        "EMAIL_MODE": "smtp", "FROM_ADDRESS": SYSTEM, "SMTP_HOST": "smtp.gmail.example", "SMTP_PORT": "587",
        "SMTP_SECURITY": "starttls", "SMTP_USER": SYSTEM, "SMTP_PASSWORD": PASSWORD,
        "IMAP_HOST": "imap.gmail.example", "IMAP_PORT": "993", "IMAP_USER": SYSTEM, "IMAP_PASSWORD": PASSWORD,
        "SCHEDULER_INTERVAL": "15",
    }.items():
        monkeypatch.setenv("BASIL_BRASS_" + name, value)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)

    real_connect, real_create = socket.socket.connect, socket.create_connection

    def is_local(address):
        return isinstance(address, tuple) and str(address[0]) in ("127.0.0.1", "::1", "localhost")

    def guarded_connect(self, address, *a, **kw):
        if not is_local(address):          # loopback is Python's own plumbing; everything else would be the internet
            raise AssertionError(f"a real network connection was attempted: {address}")
        return real_connect(self, address, *a, **kw)

    def guarded_create(address, *a, **kw):
        if not is_local(address):
            raise AssertionError(f"a real network connection was attempted: {address}")
        return real_create(address, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", guarded_create)

    def forbidden(*a, **kw):
        raise AssertionError("the SIMULATED transport/inbox was used while in smtp mode (silent fallback)")

    monkeypatch.setattr(SimulatedTransport, "send", forbidden)
    monkeypatch.setattr(SimulatedInbox, "fetch_new", forbidden)
    monkeypatch.setattr(SimulatedInbox, "deliver", forbidden)


def at(minutes, seconds=0):
    clock.set_fixed(T0 + timedelta(minutes=minutes, seconds=seconds))


def tick():
    result = scheduler.tick()
    assert result.error is None, result.error
    return result


def create_event(guests=None, capacity=2):
    guests = guests or [["G001", "Guest A", A, "Yes"], ["G002", "Guest B", B, "Yes"], ["G003", "Guest C", C, "No"]]
    event = [EV, "Live Test", capacity, HOST, 5, 20]
    r = client.post("/api/events", files={"roster": ("r.xlsx", make(guests=guests, event=event))})
    assert r.status_code == 201, r.text


def invite():
    return client.post("/api/event/invitations", params={"id": EV})


def dash():
    return client.get("/api/event", params={"id": EV}).json()


def logs():
    return client.get("/api/event/emails", params={"id": EV}).json()["emails"]


def q(sql, *args):
    with closing(connect()) as c:
        return c.execute(sql, args).fetchall()


# ------------------------------------------------------------------ the plan, step by step

def test_the_plans_whole_scenario_in_real_email_mode():
    create_event()
    page = dash()
    assert page["email_mode"] == "smtp"                                   # the dashboard says so (Step 3 check)
    assert page["clock"]["can_advance"] is False                          # time travel is off in real mode

    # minute 0: invitations. Each guest's mailbox gets exactly one.
    WORLD.rewrite_ids_for = {C.lower()}                                   # a provider that replaces C's Message-ID
    assert invite().json()["sent"] == 3
    for who in (A, B, C):
        assert subjects(who) == [f"[{EV}] RSVP Confirmation – Live Test"]
    assert {m["transport"] for m in logs()} == {"SMTP"}                   # sent by SMTP, never the simulation
    assert WORLD.smtp_logins and set(WORLD.smtp_logins) == {(SYSTEM, PASSWORD)}

    # unrelated mail already sitting in the system mailbox (what the plan warns about)
    stranger_mail("newsletter@shop.example", "50% off everything", "Buy now!")
    stranger_mail("MAILER-DAEMON@gmail.example", "Delivery Status Notification (Failure)", "Your message could not be delivered")
    stranger_mail(SYSTEM, "[TEST] Basil & Brass mailbox check check-abcd1234", "This is a test message")

    # minutes 1-3: A replies from a real mail app (HTML + quoted text), C says maybe
    at(1)
    guest_reply(A, "Yes, bringing my wife. We are both vegetarian", html=True)
    guest_reply(C, "Maybe, let me check")
    res = tick()
    assert res.replies_processed == 5
    g = {x["guest_id"]: x for x in dash()["guests"]}
    assert (g["G001"]["status"], g["G001"]["plus_ones"], g["G001"]["dietary"]) == ("YES", 1, ["Vegetarian"])
    assert g["G003"]["status"] == "UNCLEAR"
    assert res.followups["clarifications"] == 1 and subjects(C)[-1] == f"[{EV}] RSVP Clarification – Live Test"
    # the unrelated mail was stored as unmatched, marked as read, and nothing was sent back to anyone
    unmatched = {r["from_address"]: r["detail"] for r in client.get("/api/inbox", params={"status": "UNMATCHED"}).json()["messages"]}
    assert set(unmatched) == {"newsletter@shop.example", "MAILER-DAEMON@gmail.example", SYSTEM}
    assert all(e["seen"] for e in WORLD.box(SYSTEM))
    for outsider in ("newsletter@shop.example", "mailer-daemon@gmail.example"):
        assert WORLD.box(outsider) == []
    # how the two replies were matched: A through the email thread, C (Message-ID replaced) through subject + sender
    by = {r["gid"]: r["ai_result"] for r in client.get("/api/event/responses", params={"id": EV}).json()["responses"]
          for r in [{**r, "gid": r["guest_id"]}]}
    assert by["G001"]["matched_by"] in ("message-id", "message-id+subject")
    assert by["G003"]["matched_by"] == "subject+sender"

    at(4)
    guest_reply(C, "Yes, count me in")
    tick()
    assert {x["guest_id"]: x["status"] for x in dash()["guests"]}["G003"] == "YES"

    # minute 5-6: B (silent) gets reminder 1; A and C do not
    at(5, 30)
    assert tick().followups["reminders_1"] == 1
    assert subjects(B)[-1] == f"[{EV}] RSVP Reminder – Live Test"
    assert [s for s in subjects(A) if "Reminder" in s] == [] and [s for s in subjects(C) if "Reminder" in s] == []
    # minute 10-11: B gets the final reminder, and never a third
    at(10, 45)
    assert tick().followups["reminders_2"] == 1
    assert subjects(B)[-1] == f"[{EV}] Final RSVP Reminder – Live Test"
    at(15)
    assert tick().followups["sent"] == 0

    # still open at 19:59 -> nothing for the host
    at(19, 59)
    tick()
    assert WORLD.box(HOST) == []

    # minute 20: the window closes
    at(20, 5)
    res = tick()
    assert res.closing["escalations_sent"] == 1 and res.closing["final_reports_sent"] == 1
    assert subjects(HOST) == [f"[{EV}] ESCALATION [G002]", f"[{EV}] Final headcount"]          # escalation first
    report = parsed(WORLD.box(HOST)[1]).get_content()
    assert report.splitlines()[0] == "Final headcount for Live Test (EV-LIVE1)"
    assert report.strip().split("\n\n")[1] == "G001 | ATTENDING | 2\nG002 | NO_REPLY | 0\nG003 | WAITLISTED | 0"
    assert "Total confirmed headcount (including plus-ones): 2" in report
    assert report.rstrip().endswith("Dietary requirements:\nVegetarian: 1")
    esc = parsed(WORLD.box(HOST)[0]).get_content()
    assert "Guest B" in esc and B in esc and "did not respond" in esc and "excluded from the final headcount" in esc
    assert subjects(C)[-1] == f"[{EV}] Waitlist – Live Test"
    assert subjects(A) == [f"[{EV}] RSVP Confirmation – Live Test"]                          # A: only the invitation
    assert [s for s in subjects(B) if "Waitlist" in s or "Final headcount" in s] == []

    # nothing more, ever (even over several later passes and a "restart")
    before = {a: len(WORLD.box(a)) for a in (A, B, C, HOST)}
    for minute in (21, 25, 40):
        at(minute)
        tick()
    assert {a: len(WORLD.box(a)) for a in (A, B, C, HOST)} == before

    # per-guest tallies agree with the plan's checklist
    kinds = {}
    for m in logs():
        kinds.setdefault((m["guest_id"], m["kind"]), 0)
        kinds[(m["guest_id"], m["kind"])] += 1
    assert kinds[("G001", "INVITATION")] == kinds[("G002", "INVITATION")] == kinds[("G003", "INVITATION")] == 1
    assert kinds[("G002", "REMINDER_1")] == kinds[("G002", "REMINDER_2")] == 1
    assert ("G001", "REMINDER_1") not in kinds and ("G003", "REMINDER_1") not in kinds
    assert kinds[("G003", "CLARIFICATION")] == 1 and kinds[("G003", "WAITLIST_NOTICE")] == 1
    assert {m["status"] for m in logs()} == {"SENT"}
    assert WORLD.stores and all(op == "+FLAGS" and flag == "\\Seen" for _, op, flag in WORLD.stores)   # only "mark as read"


# ------------------------------------------------------------------ real-mode safety: no silent fallback

def test_real_mode_refuses_the_simulation_tools():
    create_event()
    assert client.post("/api/inbox/simulate", json={"from_address": A, "subject": "x", "body": "y"}).status_code == 409
    assert client.post("/api/dev/advance-time", json={"minutes": 10}).status_code == 409


def test_wrong_password_means_failed_emails_not_simulated_ones(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SMTP_PASSWORD", "wrong")
    create_event()
    body = invite().json()
    assert (body["sent"], body["failed"]) == (0, 3)
    assert all(m["status"] == "FAILED" and "not accepted" in m["error"] for m in logs())
    assert {m["transport"] for m in logs()} == {"SMTP"} and all(WORLD.box(a) == [] for a in (A, B, C))


def test_a_misspelt_mode_sends_nothing_at_all(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smpt")
    create_event()
    r = invite()
    assert r.status_code == 503 and "not configured" in r.json()["error"] and logs() == []
    assert scheduler.tick().error and all(WORLD.box(a) == [] for a in (A, B, C))


def test_missing_smtp_settings_send_nothing(monkeypatch):
    monkeypatch.delenv("BASIL_BRASS_SMTP_HOST")
    create_event()
    assert invite().status_code == 503 and logs() == []


def test_missing_imap_settings_stop_the_scheduler_from_sending(monkeypatch):
    create_event()
    assert invite().json()["sent"] == 3
    monkeypatch.delenv("BASIL_BRASS_IMAP_PASSWORD")
    at(6)
    res = scheduler.tick()
    assert "Not configured" in res.error and res.followups == {}                  # replies could not be read: nothing sent
    assert [s for s in subjects(B) if "Reminder" in s] == []


def test_an_unreachable_mailbox_stops_the_scheduler_from_sending(monkeypatch):
    create_event()
    invite()
    WORLD.imap_down = True
    at(6)
    res = scheduler.tick()
    assert "Could not read the inbox, so nothing was sent" in res.error
    assert [s for s in subjects(B) if "Reminder" in s] == []
    WORLD.imap_down = False
    assert tick().followups["reminders_1"] == 3                                    # recovers by itself


def test_the_background_scheduler_stays_paused_in_real_mode_until_allowed(monkeypatch):
    assert scheduler.automatic_sending_allowed() is False
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER_SMTP", "on")
    assert scheduler.automatic_sending_allowed() is True


def test_an_unset_mode_is_simulated_and_the_dashboard_says_so(monkeypatch):
    monkeypatch.delenv("BASIL_BRASS_EMAIL_MODE")
    create_event()
    assert dash()["email_mode"] == "simulated"            # (this is the "settings pasted in the wrong window" case)


# ------------------------------------------------------------------ real mail behaviour the plan warns about

def test_a_changed_subject_and_a_replaced_message_id_leaves_the_reply_unmatched():
    create_event()
    WORLD.rewrite_ids_for = {A.lower()}
    invite()
    at(1)
    guest_reply(A, "Yes I will come", keep_subject=False)
    tick()
    [m] = [r for r in client.get("/api/inbox", params={"status": "UNMATCHED"}).json()["messages"] if r["from_address"].startswith("Guest")]
    assert m["detail"] == "no_event_info" and {x["guest_id"]: x["status"] for x in dash()["guests"]}["G001"] == "PENDING"


def test_a_changed_subject_is_fine_when_the_thread_survives():
    create_event()
    invite()
    at(1)
    guest_reply(A, "Yes I will come", keep_subject=False)
    tick()
    assert {x["guest_id"]: x["status"] for x in dash()["guests"]}["G001"] == "YES"


def test_the_system_mailbox_must_not_be_a_guest_or_the_host():
    """If the system mailbox is also a guest, its own invitation lands in the mailbox and is read as a reply."""
    create_event(guests=[["G001", "Self", SYSTEM, "No"], ["G002", "B", B, "No"]])
    invite()
    at(1)
    tick()
    self_guest = {x["guest_id"]: x for x in dash()["guests"]}["G001"]
    assert self_guest["status"] != "PENDING"          # the system "answered" its own invitation: the plan forbids this setup
