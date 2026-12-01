import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import basil_brass.api as api_module
from basil_brass import repository
from basil_brass.ai import Interpreter
from basil_brass.ai.rules import RuleBasedInterpreter
from basil_brass.api import app
from basil_brass.db import connect
from basil_brass.mail import InboundMessage, Receiver
from basil_brass.mail.inbox import SimulatedInbox
from basil_brass.responses import process_inbox, process_message
from tests.test_db import ev
from tests.test_invitations import create, dash, invite, logs

client = TestClient(app)
RULES = RuleBasedInterpreter()

# ev() builds guests G001..G003 with addresses  asha.<EV>@example.com, vikram.<EV>@..., meera.<EV>@...
ASHA = "asha.EV-01@example.com"
VIK = "vikram.EV-01@example.com"
MEERA = "meera.EV-01@example.com"


def reply(sender, text, event="EV-01", **kw):
    payload = {"from_address": sender, "subject": f"Re: [{event}] RSVP Confirmation – Dinner", "body": text}
    payload.update(kw)
    r = client.post("/api/inbox/simulate", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def guest(event, gid):
    guests = client.get("/api/event", params={"id": event}).json()["guests"]
    return next(g for g in guests if g["guest_id"] == gid)


def responses(event):
    return client.get("/api/event/responses", params={"id": event}).json()["responses"]


def q(sql, *args):
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


@pytest.fixture(autouse=True)
def one_event():
    create("EV-01")


# ---- receiving and interpreting ----
def test_yes_reply_updates_the_guest_and_is_stored_in_full():
    body = "Yes, I'll be there with my wife and two kids. We're vegetarian."
    result = reply(ASHA, body)
    assert result["result"]["status"] == "PROCESSED"
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"], g["dietary"]) == ("YES", 3, ["Vegetarian"])
    [r] = responses("EV-01")
    assert r["raw_text"] == body                       # original content kept untouched
    assert (r["guest_id"], r["intent"], r["plus_ones"], r["dietary"]) == ("G001", "YES", 3, ["Vegetarian"])
    assert r["interpreter"] == "RULES" and r["from_address"] == ASHA and r["received_at"]
    ai = r["ai_result"]
    assert ai["valid"] is True and ai["raw_output"]["intent"] == "YES" and ai["final"]["plus_ones"] == 3
    assert ai["matched_by"] == "subject+sender"
    row = q("SELECT e.event_id, g.guest_id FROM rsvp_responses r JOIN events e ON e.id=r.event_pk "
            "JOIN guests g ON g.id=r.guest_pk")[0]
    assert (row["event_id"], row["guest_id"]) == ("EV-01", "G001")


def test_no_reply():
    reply(VIK, "Sorry, I won't be able to attend.")
    g = guest("EV-01", "G002")
    assert (g["status"], g["plus_ones"]) == ("NO", 0)


def test_maybe_reply_is_unclear():
    reply(MEERA, "Maybe, let me check.")
    assert guest("EV-01", "G003")["status"] == "UNCLEAR"


def test_stop_reply():
    reply(ASHA, "Please don't contact me again.")
    assert guest("EV-01", "G001")["status"] == "STOP"


def test_dietary_only_reply_leaves_attendance_unclear():
    reply(ASHA, "I'm vegan.")
    g = guest("EV-01", "G001")
    assert (g["status"], g["dietary"]) == ("UNCLEAR", ["Vegan"])


def test_replies_are_matched_by_thread_after_real_invitations():
    invite("EV-01")
    mid = next(m for m in client.get("/api/event/emails", params={"id": "EV-01"}).json()["emails"]
               if m["recipient"] == VIK)
    with closing(connect()) as c:
        message_id = c.execute("SELECT message_id FROM email_logs WHERE recipient = ?", (VIK,)).fetchone()[0]
    reply(VIK, "Yes, coming!", event="EV-01", in_reply_to=message_id)
    assert guest("EV-01", "G002")["status"] == "YES"
    assert responses("EV-01")[0]["ai_result"]["matched_by"] == "message-id+subject"


# ---- how later replies change a guest ----
def test_later_replies_follow_the_rules():
    reply(ASHA, "Yes, bringing my wife")
    reply(ASHA, "Also, I'm vegan and she has a nut allergy")        # dietary only: keeps YES, adds notes
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"]) == ("YES", 1) and set(g["dietary"]) == {"Vegan", "Nut allergy"}
    reply(ASHA, "Maybe I'll see")                                      # unclear never erases a YES
    assert guest("EV-01", "G001")["status"] == "YES"
    reply(ASHA, "Actually, bringing 2 friends instead. Yes definitely.")
    assert (guest("EV-01", "G001")["status"], guest("EV-01", "G001")["plus_ones"]) == ("YES", 2)
    reply(ASHA, "Sorry, I can't make it after all.")                   # latest explicit answer wins
    assert (guest("EV-01", "G001")["status"], guest("EV-01", "G001")["plus_ones"]) == ("NO", 0)
    reply(ASHA, "Good news, I'll come after all!")
    assert guest("EV-01", "G001")["status"] == "YES"
    assert len(responses("EV-01")) == 6


def test_stop_is_permanent():
    reply(ASHA, "Unsubscribe please")
    reply(ASHA, "Yes I'll come with my wife")
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"]) == ("STOP", 0)
    assert len(responses("EV-01")) == 2  # both replies are still stored


# ---- duplicates ----
def test_same_email_delivered_twice_is_processed_once():
    first = reply(ASHA, "Yes, see you there", message_id="<dup-1@mail.example.com>")
    second = reply(ASHA, "Yes, see you there", message_id="<dup-1@mail.example.com>")
    assert first["delivered"] is True and second["delivered"] is False
    assert second["result"]["status"] == "DUPLICATE"
    assert len(responses("EV-01")) == 1 and len(q("SELECT * FROM inbox_messages")) == 1


def test_duplicate_is_ignored_even_if_the_text_differs():
    reply(ASHA, "Yes, see you there", message_id="<dup-2@mail.example.com>")
    reply(ASHA, "No, I can't come", message_id="<DUP-2@mail.example.com>")   # same Message-ID (case-insensitive)
    assert guest("EV-01", "G001")["status"] == "YES" and len(responses("EV-01")) == 1


def test_same_wording_with_different_message_ids_are_two_emails():
    reply(ASHA, "Yes")
    reply(ASHA, "Yes")
    assert len(responses("EV-01")) == 2


def test_reprocessing_an_already_processed_message_does_nothing():
    reply(ASHA, "Yes, bringing my wife", message_id="<once@x>")
    with closing(connect()) as conn:
        msg = InboundMessage(ASHA, "Re: [EV-01] RSVP", "Yes, bringing my wife", message_id="<once@x>")
        for _ in range(3):
            assert process_message(conn, msg, RULES).status == "DUPLICATE"
        assert conn.execute("SELECT COUNT(*) FROM rsvp_responses").fetchone()[0] == 1


def test_database_allows_only_one_response_per_incoming_email():
    reply(ASHA, "Yes")
    with closing(connect()) as conn:
        r = conn.execute("SELECT guest_pk, event_pk, inbox_message_id FROM rsvp_responses").fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO rsvp_responses (guest_pk,event_pk,inbox_message_id,raw_text,received_at)"
                         " VALUES (?,?,?,?,?)", (r[0], r[1], r[2], "again", "t"))


def test_a_receiver_that_returns_the_same_mail_again_causes_no_duplicates():
    class Flaky(Receiver):
        def __init__(self):
            self.marked = []

        def fetch_new(self):
            m = InboundMessage(f"Asha <{ASHA}>", "Re: [EV-01] RSVP", "Yes, with my wife", message_id="<imap-1@x>")
            return [m, m]  # e.g. IMAP re-delivering a message that was not marked as read

        def mark_processed(self, message):
            self.marked.append(message.message_id)

    rec = Flaky()
    with closing(connect()) as conn:
        outcomes = process_inbox(conn, rec, RULES)
        assert [o.status for o in outcomes] == ["PROCESSED", "DUPLICATE"]
        assert process_inbox(conn, rec, RULES)[0].status == "DUPLICATE"
    assert len(responses("EV-01")) == 1 and rec.marked == ["<imap-1@x>"] * 4


# ---- unknown senders and unmatched mail ----
def test_reply_from_an_unknown_address_is_not_applied_to_anyone():
    r = reply("stranger@example.com", "Yes I'm coming with my wife")
    assert r["result"]["status"] == "UNMATCHED" and r["result"]["detail"] == "unknown_sender"
    assert responses("EV-01") == []
    assert {g["status"] for g in client.get("/api/event", params={"id": "EV-01"}).json()["guests"]} == {"PENDING"}
    [m] = client.get("/api/inbox", params={"status": "UNMATCHED"}).json()["messages"]
    assert m["from_address"] == "stranger@example.com" and m["detail"] == "unknown_sender"


def test_a_name_alone_never_matches_a_guest():
    r = reply("someone-else@example.com", "Hi, this is Asha Rao from G001. Yes I'm coming.")
    assert r["result"]["status"] == "UNMATCHED"
    assert guest("EV-01", "G001")["status"] == "PENDING"


def test_reply_without_event_id_or_thread_is_unmatched():
    r = client.post("/api/inbox/simulate", json={"from_address": ASHA, "subject": "Dinner", "body": "Yes"}).json()
    assert r["result"]["status"] == "UNMATCHED" and r["result"]["detail"] == "no_event_info"


def test_reply_naming_an_unknown_event_is_unmatched():
    assert reply(ASHA, "Yes", event="EV-99")["result"]["detail"] == "unknown_event"


def test_reply_from_the_wrong_address_for_a_thread_is_unmatched():
    invite("EV-01")
    with closing(connect()) as c:
        message_id = c.execute("SELECT message_id FROM email_logs WHERE recipient = ?", (VIK,)).fetchone()[0]
    r = client.post("/api/inbox/simulate", json={"from_address": "intruder@example.com", "subject": "re: hi",
                                                  "body": "Yes", "in_reply_to": message_id}).json()
    assert r["result"]["detail"] == "sender_mismatch" and guest("EV-01", "G002")["status"] == "PENDING"


# ---- the same address invited to several events ----
def test_replies_for_multiple_events_go_to_the_right_event():
    shared = [["G001", "Asha", "shared.asha@example.com", "Yes"], ["G002", "Bob", "bob@example.com", "No"]]
    create("EV-02", guests=shared)
    create("EV-03", guests=[["G001", "Asha Again", "shared.asha@example.com", "No"]])

    reply("shared.asha@example.com", "Yes, bringing my wife", event="EV-02")
    reply("shared.asha@example.com", "Sorry, can't make it", event="EV-03")

    assert (guest("EV-02", "G001")["status"], guest("EV-02", "G001")["plus_ones"]) == ("YES", 1)
    assert guest("EV-03", "G001")["status"] == "NO"
    assert guest("EV-02", "G002")["status"] == "PENDING"
    assert {g["status"] for g in client.get("/api/event", params={"id": "EV-01"}).json()["guests"]} == {"PENDING"}
    assert [r["guest_id"] for r in responses("EV-02")] == ["G001"] and [r["intent"] for r in responses("EV-03")] == ["NO"]
    assert responses("EV-01") == []


def test_ambiguous_reply_from_a_multi_event_guest_without_event_id_is_not_guessed():
    create("EV-02", guests=[["G001", "Asha", "shared.asha@example.com", "No"]])
    create("EV-03", guests=[["G001", "Asha", "shared.asha@example.com", "No"]])
    r = client.post("/api/inbox/simulate", json={"from_address": "shared.asha@example.com",
                                                  "subject": "Dinner?", "body": "Yes!"}).json()
    assert r["result"]["status"] == "UNMATCHED"
    assert guest("EV-02", "G001")["status"] == "PENDING" and guest("EV-03", "G001")["status"] == "PENDING"


def test_thread_reply_identifies_the_event_when_the_subject_has_no_tag():
    create("EV-02", guests=[["G001", "Asha", "shared.asha@example.com", "No"]])
    create("EV-03", guests=[["G001", "Asha", "shared.asha@example.com", "No"]])
    invite("EV-03")
    with closing(connect()) as c:
        mid = c.execute("SELECT l.message_id FROM email_logs l JOIN events e ON e.id=l.event_pk "
                        "WHERE e.event_id='EV-03'").fetchone()[0]
    client.post("/api/inbox/simulate", json={"from_address": "shared.asha@example.com", "subject": "Re: Dinner",
                                              "body": "Yes", "in_reply_to": mid})
    assert guest("EV-03", "G001")["status"] == "YES" and guest("EV-02", "G001")["status"] == "PENDING"


# ---- AI failure and safety, end to end ----
class Fixed(Interpreter):
    name = "FIXED"

    def __init__(self, result):
        self.result = result

    def interpret(self, text):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_invalid_ai_output_is_saved_as_unclear_with_the_reason(monkeypatch):
    monkeypatch.setattr(api_module, "get_interpreter", lambda: Fixed({"intent": "DEFINITELY", "plus_ones": 99}))
    reply(ASHA, "Yes, I'll be there!")
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"], g["dietary"]) == ("UNCLEAR", 0, [])
    [r] = responses("EV-01")
    assert r["intent"] == "UNCLEAR" and r["raw_text"] == "Yes, I'll be there!"
    assert r["ai_result"]["valid"] is False and "Invalid interpreter output" in r["ai_result"]["error"]
    assert r["ai_result"]["raw_output"] == {"intent": "DEFINITELY", "plus_ones": 99}


def test_ai_crash_is_saved_as_unclear(monkeypatch):
    monkeypatch.setattr(api_module, "get_interpreter", lambda: Fixed(RuntimeError("API down")))
    reply(ASHA, "Yes!")
    assert guest("EV-01", "G001")["status"] == "UNCLEAR"


def test_ai_cannot_confirm_someone_who_declined(monkeypatch):
    monkeypatch.setattr(api_module, "get_interpreter",
                        lambda: Fixed({"intent": "YES", "plus_ones": 4, "dietary": [], "notes": ""}))
    reply(ASHA, "I'm sorry, I cannot attend.")
    g = guest("EV-01", "G001")
    assert (g["status"], g["plus_ones"]) == ("NO", 0)


def test_ai_cannot_override_stop(monkeypatch):
    monkeypatch.setattr(api_module, "get_interpreter",
                        lambda: Fixed({"intent": "YES", "plus_ones": 0, "dietary": [], "notes": ""}))
    reply(ASHA, "Stop emailing me")
    assert guest("EV-01", "G001")["status"] == "STOP"


# ---- dashboard ----
def test_dashboard_summary_counts():
    invite("EV-01")
    reply(ASHA, "Yes, bringing my wife")
    reply(VIK, "No, sorry")
    reply(MEERA, "Maybe")
    d = dash("EV-01")
    assert (d["invitations_sent"], d["responses_received"]) == (3, 3)
    assert (d["yes_count"], d["no_count"], d["unclear_count"], d["stop_count"], d["responses_pending"]) == (1, 1, 1, 0, 0)

    create("EV-02", guests=[["G001", "A", "a@x.com", "No"], ["G002", "B", "b@x.com", "No"],
                             ["G003", "C", "c@x.com", "No"], ["G004", "D", "d@x.com", "No"]])
    invite("EV-02")
    client.post("/api/inbox/simulate", json={"from_address": "d@x.com", "subject": "Re: [EV-02] x", "body": "stop emailing me"})
    d2 = dash("EV-02")
    assert (d2["invitations_sent"], d2["responses_received"], d2["stop_count"], d2["responses_pending"]) == (4, 1, 1, 3)
    assert dash("EV-01")["responses_received"] == 3  # untouched


def test_pending_means_invited_but_silent():
    assert dash("EV-01")["responses_pending"] == 0           # nobody invited yet
    invite("EV-01")
    assert dash("EV-01")["responses_pending"] == 3
    reply(ASHA, "Yes")
    assert dash("EV-01")["responses_pending"] == 2


# ---- API behaviour ----
def test_process_endpoint_handles_everything_waiting_in_the_inbox():
    with closing(connect()) as conn:
        inbox = SimulatedInbox(conn)
        inbox.deliver(InboundMessage(ASHA, "Re: [EV-01] x", "Yes"))
        inbox.deliver(InboundMessage(VIK, "Re: [EV-01] x", "No, can't make it"))
    data = client.post("/api/inbox/process").json()
    assert data["interpreter"] == "RULES" and data["counts"] == {"PROCESSED": 2}
    assert client.post("/api/inbox/process").json()["counts"] == {}


def test_claude_mode_without_a_key_changes_nothing(monkeypatch):
    with closing(connect()) as conn:
        SimulatedInbox(conn).deliver(InboundMessage(ASHA, "Re: [EV-01] x", "Yes"))
    monkeypatch.setenv("BASIL_BRASS_AI_MODE", "claude")
    r = client.post("/api/inbox/process")
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["error"]
    assert q("SELECT status FROM inbox_messages")[0][0] == "NEW"    # still waiting, not lost
    assert guest("EV-01", "G001")["status"] == "PENDING"
    monkeypatch.delenv("BASIL_BRASS_AI_MODE")
    assert client.post("/api/inbox/process").json()["counts"] == {"PROCESSED": 1}


def test_simulated_inbox_is_refused_in_smtp_mode(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "smtp")
    r = client.post("/api/inbox/simulate", json={"from_address": ASHA, "subject": "x", "body": "y"})
    assert r.status_code == 409


def test_unknown_event_responses_404_and_dashboard_reports_ai_mode():
    assert client.get("/api/event/responses", params={"id": "NOPE"}).status_code == 404
    assert client.get("/api/event", params={"id": "EV-01"}).json()["ai_mode"] == "simulated"


def test_replies_do_not_send_any_email():
    before = len(logs("EV-01"))
    reply(ASHA, "Yes")
    reply(VIK, "Maybe")
    reply(MEERA, "stop emailing me")
    assert len(logs("EV-01")) == before == 0
    assert q("SELECT COUNT(*) FROM email_logs")[0][0] == 0


def test_old_stage3_response_table_is_upgraded(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
    CREATE TABLE rsvp_responses (id INTEGER PRIMARY KEY AUTOINCREMENT, guest_pk INTEGER NOT NULL,
        raw_text TEXT NOT NULL, plus_ones INTEGER NOT NULL DEFAULT 0, dietary TEXT, received_at TEXT NOT NULL);
    """)
    c.commit()
    c.close()
    monkeypatch.setenv("BASIL_BRASS_DB", str(old))
    with closing(connect()) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(rsvp_responses)")}
        assert {"event_pk", "inbox_message_id", "intent", "ai_result", "interpreter"} <= cols
        gcols = {r[1] for r in conn.execute("PRAGMA table_info(guests)")}
        assert {"plus_ones", "dietary", "responded_at"} <= gcols
