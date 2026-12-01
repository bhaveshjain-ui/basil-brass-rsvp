import sqlite3
from contextlib import closing

import pytest

from basil_brass.db import connect
from basil_brass.mail import (ConfigError, InboundMessage, OutgoingMessage, TransportError, get_transport)
from basil_brass.mail.config import ImapSettings, SmtpSettings
from basil_brass.mail.imap import ImapReceiver
from basil_brass.mail.matching import event_id_from_subject, match_inbound, resolve
from basil_brass.mail.simulated import SimulatedTransport
from basil_brass.mail.smtp import SmtpTransport
from basil_brass.mail.templates import build_invitation


def invite(**kw):
    args = dict(event_id="EV-01", event_name="Annual Dinner", rsvp_window_minutes=120,
                guest_name="Asha Rao", guest_email="asha@example.com", from_address="rsvp@basilbrass.local")
    args.update(kw)
    return build_invitation(**args)


# ---- invitation wording ----
def test_subject_starts_with_event_id():
    m = invite()
    assert m.subject == "[EV-01] RSVP Confirmation – Annual Dinner"
    assert m.subject.startswith("[EV-01]")


def test_invitation_asks_the_three_questions_and_says_reply():
    b = invite().body
    assert "Dear Asha Rao" in b and "Annual Dinner" in b
    assert "Are you attending?" in b
    assert "Are you bringing anyone? If yes, how many" in b
    assert "dietary requirements" in b
    assert "reply directly to this email" in b
    assert "2 h" in b  # RSVP window


def test_message_ids_are_unique_and_use_sender_domain():
    a, b = invite(), invite()
    assert a.message_id != b.message_id
    assert a.message_id.startswith("<") and a.message_id.endswith("@basilbrass.local>")


# ---- transports and config ----
def test_default_transport_is_simulated_without_credentials():
    t = get_transport()
    assert t.is_simulated and t.name == "SIMULATED"
    t.send(invite())  # does nothing, raises nothing


def test_simulated_failure_list(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SIM_FAIL", "Bad@Example.com, other@x.com")
    t = get_transport()
    with pytest.raises(TransportError):
        t.send(invite(guest_email="bad@example.com"))
    t.send(invite(guest_email="fine@example.com"))


def test_invalid_mode_is_a_config_error(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "banana")
    with pytest.raises(ConfigError):
        get_transport()


def test_smtp_mode_without_settings_is_a_config_error(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    with pytest.raises(ConfigError) as e:
        get_transport()
    assert "BASIL_BRASS_SMTP_HOST" in str(e.value)


def test_smtp_settings_from_env(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("BASIL_BRASS_SMTP_USER", "me@example.com")
    monkeypatch.setenv("BASIL_BRASS_SMTP_PASSWORD", "secret")
    s = SmtpSettings.from_env()
    assert (s.host, s.port, s.security, s.from_address) == ("smtp.example.com", 587, "starttls", "me@example.com")
    monkeypatch.setenv("BASIL_BRASS_SMTP_SECURITY", "ssl")
    assert SmtpSettings.from_env().port == 465


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls, self.sent = host, port, [], []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user, pw))

    def send_message(self, msg):
        self.sent.append(msg)


def test_smtp_transport_builds_and_sends_message(monkeypatch):
    import smtplib
    FakeSMTP.instances = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    t = SmtpTransport(SmtpSettings("smtp.example.com", 587, "me@example.com", "pw", "starttls", "me@example.com"))
    m = invite()
    t.send(m)
    c = FakeSMTP.instances[0]
    assert c.calls == ["starttls", ("login", "me@example.com", "pw")]
    sent = c.sent[0]
    assert sent["To"] == "asha@example.com" and sent["Subject"] == m.subject
    assert sent["From"] == "me@example.com" and sent["Message-ID"] == m.message_id


def test_smtp_errors_become_transport_errors(monkeypatch):
    import smtplib

    class Boom(FakeSMTP):
        def send_message(self, msg):
            raise smtplib.SMTPRecipientsRefused({})

    monkeypatch.setattr(smtplib, "SMTP", Boom)
    t = SmtpTransport(SmtpSettings("h", 587, None, None, "none", "me@example.com"))
    with pytest.raises(TransportError):
        t.send(invite())


def test_imap_receiver_requires_settings(monkeypatch):
    with pytest.raises(ConfigError):
        ImapReceiver.from_env()


RAW = (
    b"From: Asha <asha@example.com>\r\nTo: rsvp@x.com\r\nSubject: Re: [EV-01] RSVP\r\n"
    b"Message-ID: <r1@example.com>\r\nIn-Reply-To: <abc@x>\r\nReferences: <abc@x>\r\n"
    b"Date: Mon, 30 Nov 2026 10:00:00 +0000\r\n\r\nYes, I will be there.\r\n"
)


class FakeIMAP:
    stored = []

    def __init__(self, host, port):
        self.host, self.stored = host, []
        FakeIMAP.last = self

    def login(self, u, p):
        pass

    def select(self, folder):
        self.folder = folder
        return "OK", [b"1"]

    def search(self, charset, criterion):
        assert criterion == "UNSEEN"
        return "OK", [b"7"]

    def fetch(self, uid, spec):
        assert spec == "(BODY.PEEK[])"  # peek: does not mark the mail as read
        return "OK", [(b"7 (RFC822 {10}", RAW), b")"]

    def store(self, uid, op, flag):
        self.stored.append((uid, op, flag))
        return "OK", []

    def logout(self):
        pass


def test_imap_receiver_fetches_parses_and_marks_read(monkeypatch):
    import imaplib
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    r = ImapReceiver(ImapSettings("imap.example.com", 993, "u", "p", "INBOX"))
    msgs = r.fetch_new()
    assert len(msgs) == 1
    m = msgs[0]
    assert (m.from_address, m.subject, m.message_id, m.in_reply_to) == (
        "Asha <asha@example.com>", "Re: [EV-01] RSVP", "<r1@example.com>", "<abc@x>")
    assert m.body.strip() == "Yes, I will be there." and m.references == ["<abc@x>"]
    assert m.handle == "7"
    r.mark_processed(m)
    assert FakeIMAP.last.stored == [("7", "+FLAGS", "\\Seen")]


def test_imap_errors_become_transport_errors(monkeypatch):
    import imaplib

    def boom(*a):
        raise OSError("no route")

    monkeypatch.setattr(imaplib, "IMAP4_SSL", boom)
    with pytest.raises(TransportError):
        ImapReceiver(ImapSettings("h", 993, "u", "p", "INBOX")).fetch_new()


def test_receiver_factory_defaults_to_simulated_inbox(monkeypatch):
    from basil_brass.mail import get_receiver
    with closing(connect()) as c:
        assert get_receiver(c).name == "SIMULATED"
        monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
        with pytest.raises(ConfigError):
            get_receiver(c)


# ---- matching replies to event and guest ----
def seed(conn):
    conn.execute("INSERT INTO events (event_id,name,venue_capacity,host_email,reminder_gap_minutes,"
                 "rsvp_window_minutes,created_at) VALUES ('EV-01','A',10,'h@x.com',5,60,'t'),"
                 "('EV-02','B',10,'h@x.com',5,60,'t')")
    conn.executemany("INSERT INTO guests (event_pk,guest_id,name,email,is_vip) VALUES (?,?,?,?,0)", [
        (1, "G001", "Asha", "asha@example.com"),
        (1, "G002", "Vik", "vik@example.com"),
        (2, "G001", "Asha again", "asha@example.com"),   # same person invited to both events
        (2, "G002", "Shared1", "shared@example.com"),
        (2, "G003", "Shared2", "shared@example.com"),    # one address, two guests
    ])
    conn.execute("INSERT INTO email_logs (event_pk,guest_pk,direction,kind,status,message_id,recipient,subject,"
                 "body,created_at) VALUES (1,2,'OUT','INVITATION','SENT','<abc@x>','vik@example.com','s','b','t')")
    conn.commit()


@pytest.fixture
def conn():
    with closing(connect()) as c:
        seed(c)
        yield c


def test_event_id_from_subject():
    assert event_id_from_subject("Re: [EV-01] RSVP Confirmation") == "EV-01"
    assert event_id_from_subject("RSVP please") is None


def test_match_by_subject_and_sender(conn):
    m = match_inbound(conn, InboundMessage("Asha <ASHA@example.com>", "Re: [EV-01] RSVP", "yes"))
    assert (m.event_pk, m.guest_pk, m.how) == (1, 1, "subject+sender")


def test_same_sender_resolves_to_the_event_in_the_subject(conn):
    m = match_inbound(conn, InboundMessage("asha@example.com", "Re: [EV-02] RSVP", "yes"))
    assert (m.event_pk, m.guest_pk) == (2, 3)


def test_match_by_thread_without_subject_tag(conn):
    m = match_inbound(conn, InboundMessage("Vik <vik@example.com>", "no tag here", "yes", in_reply_to="<abc@x>"))
    assert (m.event_pk, m.guest_pk, m.how) == (1, 2, "message-id")


def test_thread_from_a_different_sender_is_not_matched(conn):
    msg = InboundMessage("other-address@example.com", "no tag here", "yes", in_reply_to="<abc@x>")
    assert resolve(conn, msg) == (None, "sender_mismatch")


def test_thread_and_subject_pointing_to_different_events_conflict(conn):
    msg = InboundMessage("vik@example.com", "Re: [EV-02] RSVP", "yes", in_reply_to="<abc@x>")
    assert resolve(conn, msg) == (None, "conflict")


def test_unmatched_reasons(conn):
    assert resolve(conn, InboundMessage("asha@example.com", "hello", "x"))[1] == "no_event_info"
    assert resolve(conn, InboundMessage("asha@example.com", "[EV-99] x", "x"))[1] == "unknown_event"
    assert resolve(conn, InboundMessage("nobody@example.com", "[EV-01] x", "x"))[1] == "unknown_sender"
    assert resolve(conn, InboundMessage("shared@example.com", "[EV-02] x", "x"))[1] == "ambiguous_sender"


def test_unmatched_replies_are_not_guessed(conn):
    assert match_inbound(conn, InboundMessage("stranger@example.com", "Re: [EV-01] RSVP", "yes")) is None
    assert match_inbound(conn, InboundMessage("asha@example.com", "Re: [EV-99] RSVP", "yes")) is None
    assert match_inbound(conn, InboundMessage("asha@example.com", "no event tag", "yes")) is None
    assert match_inbound(conn, InboundMessage("shared@example.com", "Re: [EV-02] RSVP", "yes")) is None  # ambiguous


# ---- schema upgrade of a Stage 3 database ----
def test_old_database_is_upgraded_in_place(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
    CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL, venue_capacity INTEGER NOT NULL, host_email TEXT NOT NULL,
        reminder_gap_minutes INTEGER NOT NULL, rsvp_window_minutes INTEGER NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE guests (id INTEGER PRIMARY KEY AUTOINCREMENT, event_pk INTEGER NOT NULL REFERENCES events(id),
        guest_id TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, is_vip INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDING', UNIQUE (event_pk, guest_id));
    CREATE TABLE email_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, event_pk INTEGER NOT NULL,
        guest_pk INTEGER, kind TEXT NOT NULL, recipient TEXT NOT NULL, subject TEXT NOT NULL,
        body TEXT NOT NULL, created_at TEXT NOT NULL);
    INSERT INTO events VALUES (1,'EV-01','Old',10,'h@x.com',5,60,'t');
    INSERT INTO guests (event_pk,guest_id,name,email,is_vip) VALUES (1,'G001','A','a@x.com',0);
    """)
    c.commit()
    c.close()
    monkeypatch.setenv("BASIL_BRASS_DB", str(old))
    with closing(connect()) as conn:
        g = conn.execute("SELECT status, invite_status FROM guests").fetchone()
        assert (g["status"], g["invite_status"]) == ("PENDING", "NOT_SENT")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(email_logs)")}
        assert {"direction", "status", "error", "transport", "message_id"} <= cols
        assert conn.execute("SELECT name FROM events").fetchone()[0] == "Old"
