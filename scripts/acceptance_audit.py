"""End-to-end acceptance audit against a LIVE server (simulated email only).

    python -m scripts.acceptance_audit

It starts the application as a separate process on port 8765 with a throw-away database, drives it only
through HTTP (real Excel uploads, simulated replies, simulated time), restarts it twice, then checks the
result by reading the database directly and re-deriving the expected answers independently of the
application's own code. It sends no real email. Every check prints PASS or FAIL; nothing is assumed.
"""
import io
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
TMP = Path(tempfile.mkdtemp(prefix="bb_audit_"))
DB = TMP / "audit.db"
LOG = TMP / "server.log"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail and not ok else ""))
    return bool(ok)


# ------------------------------------------------------------------ server and HTTP

class Server:
    proc = None

    def start(self, interval: int):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("BASIL_BRASS_") and k not in ("ANTHROPIC_API_KEY",)}
        env.update(BASIL_BRASS_DB=str(DB), BASIL_BRASS_SCHEDULER_INTERVAL=str(interval), PYTHONUNBUFFERED="1")
        self.log = open(LOG, "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(PORT), "--log-level", "warning"],
                                     cwd=ROOT, env=env, stdout=self.log, stderr=self.log)
        for _ in range(60):
            try:
                if httpx.get(BASE + "/", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.25)
        raise RuntimeError("server did not start; see " + str(LOG))

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.log.close()
            self.proc = None


SERVER = Server()
http = httpx.Client(base_url=BASE, timeout=60)


def get(path, **params):
    r = http.get(path, params=params)
    return r.status_code, (r.json() if "json" in r.headers.get("content-type", "") else r.text)


def post(path, **kw):
    r = http.post(path, **kw)
    return r.status_code, (r.json() if "json" in r.headers.get("content-type", "") else r.text)


def db():
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def q(sql, *args):
    con = db()
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def t(iso):
    d = datetime.fromisoformat(iso)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ simulated time

def app_now():
    return t(get("/api/scheduler")[1]["clock"]["now"])


def goto(start: datetime, minute: float):
    """Move the application clock forward until it is at least `minute` minutes after `start`."""
    need = (start + timedelta(minutes=minute) - app_now()).total_seconds()
    if need > 0:
        post("/api/dev/advance-time", json={"minutes": math.ceil(need / 60)})


def run_scheduler():
    code, body = post("/api/scheduler/run")
    assert code == 200, body
    return body


# ------------------------------------------------------------------ roster files

def roster(event, guests):
    wb = Workbook()
    wb.remove(wb.active)
    g = wb.create_sheet("Guests")
    g.append(["ID", "Name", "Email", "VIP"])
    for row in guests:
        g.append(row)
    e = wb.create_sheet("Event")
    e.append(["Event ID", "Event Name", "Venue Capacity", "Host Email", "Reminder Gap (minutes)", "RSVP Window (minutes)"])
    e.append(event)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def upload(path, data, name="roster.xlsx"):
    return post(path, files={"roster": (name, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})


def reply(event, sender, text, **kw):
    code, body = post("/api/inbox/simulate", json={"from_address": sender, "subject": f"Re: [{event}] RSVP", "body": text, **kw})
    assert code == 200, body
    return body


HOST1, HOST2 = "priya.host@example.com", "rahul.host@example.com"
AUD, AUD2 = "EV-AUD", "EV-AUD2"

# main event: capacity 12, reminder gap 30, window 120
AUD_GUESTS = [
    ["G001", "Vikram Rao", "vikram@example.com", "Yes"], ["G002", "Veena Shah", "veena@example.com", "Yes"],
    ["G003", "Vivek Iyer", "vivek@example.com", "Yes"], ["G004", "Vani Desai", "vani@example.com", "Yes"],
    ["G005", "Varun Joshi", "varun@example.com", "Yes"], ["G006", "Vidya Nair", "vidya@example.com", "Yes"],
    ["G007", "Anil Kulkarni", "anil@example.com", "No"], ["G008", "Bina Mehta", "bina@example.com", "No"],
    ["G009", "Chetan Gupta", "chetan@example.com", "No"], ["G010", "Deepa Rane", "deepa@example.com", "No"],
    ["G011", "Esha Verma", "esha@example.com", "No"], ["G012", "Farhan Khan", "farhan@example.com", "No"],
    ["G013", "Gita Pillai", "gita@example.com", "No"], ["G014", "Harsh Patel", "harsh@example.com", "No"],
    ["G015", "Ira Bose", "ira@example.com", "No"], ["G016", "Jay Menon", "jay@example.com", "No"],
    ["G017", "Kiran Das", "kiran@example.com", "No"], ["G018", "Lata Sen", "lata@example.com", "No"],
    ["G019", "Mohan Roy", "mohan@example.com", "No"], ["G020", "Neel Shetty", "neel@example.com", "No"],
]
# second event, independent: capacity 3, gap 20, window 60; Vikram is invited to both events with the same address
AUD2_GUESTS = [
    ["G001", "Vikram Rao", "vikram@example.com", "Yes"], ["G002", "Wendy Fox", "wendy@example.com", "No"],
    ["G003", "Xavier Lobo", "xavier@example.com", "No"], ["G004", "Yash Anand", "yash@example.com", "Yes"],
    ["G005", "Zoya Qadri", "zoya@example.com", "No"], ["G006", "Zara Bhat", "zara@example.com", "No"],
]
EXPECT_AUD = {   # guest: (final status, reason, seats)
    "G001": ("ATTENDING", None, 2), "G002": ("NO_REPLY", None, 0), "G003": ("ATTENDING", None, 3),
    "G004": ("DECLINED", "EXPLICIT_NO", 0), "G005": ("NO_REPLY", None, 0), "G006": ("ATTENDING", None, 1),
    "G007": ("ATTENDING", None, 1), "G008": ("ATTENDING", None, 2), "G009": ("WAITLISTED", "PARTY_DOES_NOT_FIT", 0),
    "G010": ("ATTENDING", None, 1), "G011": ("ATTENDING", None, 2), "G012": ("WAITLISTED", "PARTY_DOES_NOT_FIT", 0),
    "G013": ("DECLINED", "EXPLICIT_NO", 0), "G014": ("DECLINED", "STOP", 0),
    "G015": ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION", 0), "G016": ("DECLINED", "UNCLEAR_AFTER_CLARIFICATION", 0),
    "G017": ("NO_REPLY", None, 0), "G018": ("NO_REPLY", None, 0), "G019": ("WAITLISTED", "PARTY_DOES_NOT_FIT", 0),
    "G020": ("DECLINED", "EXPLICIT_NO", 0),
}
EXPECT_AUD2 = {"G001": ("ATTENDING", None, 2), "G002": ("WAITLISTED", "PARTY_DOES_NOT_FIT", 0),
               "G003": ("ATTENDING", None, 1), "G004": ("NO_REPLY", None, 0), "G005": ("NO_REPLY", None, 0),
               "G006": ("DECLINED", "EXPLICIT_NO", 0)}


def email_rows(event_id):
    return q("SELECT l.*, g.guest_id AS gid FROM email_logs l JOIN events e ON e.id = l.event_pk"
             " LEFT JOIN guests g ON g.id = l.guest_pk WHERE e.event_id = ? ORDER BY l.id", event_id)


def sent(event_id, kind=None):
    return [r for r in email_rows(event_id) if r["status"] == "SENT" and (kind is None or r["kind"] == kind)]


def snapshot():
    return [(r["id"], r["status"]) for r in q("SELECT id, status FROM email_logs ORDER BY id")]


# ------------------------------------------------------------------ the lifecycle

def phase_upload():
    print("\n== 1. Upload and validate ==")
    good = roster([AUD, "Annual Client Dinner", 12, HOST1, 30, 120], AUD_GUESTS)
    bad = {
        "missing guest email": roster(["EV-BAD1", "x", 5, HOST1, 30, 120], [["G001", "A", None, "No"]]),
        "duplicate guest IDs": roster(["EV-BAD2", "x", 5, HOST1, 30, 120], [["G001", "A", "a@x.com", "No"], ["G001", "B", "b@x.com", "No"]]),
        "empty guest list": roster(["EV-BAD3", "x", 5, HOST1, 30, 120], []),
        "missing host email": roster(["EV-BAD4", "x", 5, None, 30, 120], [["G001", "A", "a@x.com", "No"]]),
        "capacity 0": roster(["EV-BAD5", "x", 0, HOST1, 30, 120], [["G001", "A", "a@x.com", "No"]]),
    }
    for label, data in bad.items():
        code, body = upload("/api/validate", data)
        check(f"invalid file rejected: {label}", code == 422 and not body["valid"] and body["errors"], str(body)[:120])
        code, _ = upload("/api/events", data)
        check(f"invalid file creates nothing: {label}", code == 422)
    check("no event exists after the invalid uploads", get("/api/events")[1]["events"] == [])
    code, body = upload("/api/validate", good)
    check("valid roster validates with the right summary",
          code == 200 and body["summary"]["total_guests"] == 20 and body["summary"]["vip_count"] == 6
          and body["summary"]["venue_capacity"] == 12 and body["summary"]["rsvp_window_minutes"] == 120, str(body)[:150])
    check("validation alone saves nothing", get("/api/events")[1]["events"] == [])
    code, body = upload("/api/events", good)
    check("event created (201)", code == 201 and body["created"], str(body)[:120])
    code, body = upload("/api/events", good)
    check("same Event ID again is refused (409) and changes nothing", code == 409 and len(q("SELECT * FROM events")) == 1)
    code, body = upload("/api/events", roster([AUD2, "Offsite", 3, HOST2, 20, 60], AUD2_GUESTS))
    check("second event created independently (201)", code == 201)


def phase_persist():
    print("\n== 2. Persistence ==")
    ev = q("SELECT * FROM events ORDER BY id")
    check("two events stored", [e["event_id"] for e in ev] == [AUD, AUD2])
    check("event details stored correctly", (ev[0]["venue_capacity"], ev[0]["reminder_gap_minutes"], ev[0]["rsvp_window_minutes"],
                                              ev[0]["host_email"]) == (12, 30, 120, HOST1))
    g1 = q("SELECT g.* FROM guests g JOIN events e ON e.id = g.event_pk WHERE e.event_id = ?", AUD)
    g2 = q("SELECT g.* FROM guests g JOIN events e ON e.id = g.event_pk WHERE e.event_id = ?", AUD2)
    check("every guest stored under the right event", (len(g1), len(g2)) == (20, 6))
    check("all guests start PENDING and not invited", {g["status"] for g in g1 + g2} == {"PENDING"}
          and {g["invite_status"] for g in g1 + g2} == {"NOT_SENT"})
    check("VIP flags stored", sum(g["is_vip"] for g in g1) == 6 and sum(g["is_vip"] for g in g2) == 2)
    check("nothing has been emailed yet", q("SELECT COUNT(*) FROM email_logs")[0][0] == 0)


def phase_invite():
    print("\n== 3. Invitations ==")
    code, body = post(f"/api/event/invitations?id={AUD}")
    check("20 invitations sent for the main event", code == 200 and body["sent"] == 20 and body["failed"] == 0, str(body)[:100])
    code, body = post(f"/api/event/invitations?id={AUD2}")
    check("6 invitations sent for the second event", body["sent"] == 6)
    for ev, n in ((AUD, 20), (AUD2, 6)):
        rows = sent(ev, "INVITATION")
        check(f"{ev}: exactly one invitation per guest", len(rows) == n and len({r["gid"] for r in rows}) == n)
        check(f"{ev}: invitation subjects start with the event id", all(r["subject"].startswith(f"[{ev}]") for r in rows))
        check(f"{ev}: invitation asks the three questions",
              all("Are you attending?" in r["body"] and "bringing anyone" in r["body"] and "dietary" in r["body"] for r in rows))
    code, body = post(f"/api/event/invitations?id={AUD}")
    check("triggering invitations again sends nothing", body["attempted"] == 0 and len(sent(AUD, "INVITATION")) == 20)
    check("every email so far went through the SIMULATED transport",
          {r["transport"] for r in q("SELECT transport FROM email_logs")} == {"SIMULATED"})


def phase_lifecycle():
    t0 = t(q("SELECT invitations_started_at FROM events WHERE event_id = ?", AUD)[0][0])
    print("\n== 4-5. Replies, reminders and clarification (simulated time) ==")
    goto(t0, 5)
    reply(AUD, "vikram@example.com", "Yes, bringing my wife. We are both vegetarian")
    reply(AUD, "vani@example.com", "No, sorry, I can't come")
    reply(AUD, "gita@example.com", "Sorry, I can't make it")
    reply(AUD, "harsh@example.com", "Please stop emailing me")
    reply(AUD, "vidya@example.com", "Maybe, let me check")
    reply(AUD, "ira@example.com", "Not sure yet")
    reply(AUD, "neel@example.com", "Perhaps")
    reply(AUD, "stranger@example.com", "Yes I am coming")                       # not a guest
    reply(AUD, "veena.personal@example.com", "Hi, this is Veena Rao from G002, yes I will attend")   # a name, wrong address
    reply(AUD2, "vikram@example.com", "Yes, bringing my wife", )                # same person, other event
    reply(AUD2, "wendy@example.com", "Yes, bringing my husband")
    reply(AUD2, "xavier@example.com", "Yes")
    reply(AUD2, "zara@example.com", "No, I can't make it")
    check("unknown sender and name-only reply kept as UNMATCHED, applied to nobody",
          len(get("/api/inbox", status="UNMATCHED")[1]["messages"]) == 2
          and q("SELECT status FROM guests WHERE guest_id='G002' AND event_pk=(SELECT id FROM events WHERE event_id='EV-AUD')")[0][0] == "PENDING")
    goto(t0, 6)
    run_scheduler()
    clar = sent(AUD, "CLARIFICATION")
    check("clarification sent to exactly the three unclear guests, once each",
          sorted(r["gid"] for r in clar) == ["G006", "G015", "G020"], str([r["gid"] for r in clar]))
    check("no reminders yet (first one is due after 30 minutes)", sent(AUD, "REMINDER_1") == [])

    for minute, who, text in [
        (10, "anil@example.com", "Yes, I'll be there. I have a nut allergy"),
        (12, "bina@example.com", "Yes, bringing my husband. He eats halal"),
        (15, "chetan@example.com", "Yes, coming with 3 friends. We are jain"),
        (20, "ira@example.com", "Still not sure"),
        (20, "deepa@example.com", "Yes, count me in"),
        (22, "neel@example.com", "Sorry, I can't make it"),
        (25, "esha@example.com", "Yes, bringing my husband. We are vegetarian"),
        (26, "farhan@example.com", "Yes, coming with 2 friends"),
    ]:
        goto(t0, minute)
        reply(AUD, who, text)
    goto(t0, 28)
    run_scheduler()
    check("still no reminders before the gap has passed", sent(AUD, "REMINDER_1") == [])
    run_scheduler()
    check("second event's reminders follow ITS OWN gap (20 min), main event's do not",
          len(sent(AUD2, "REMINDER_1")) >= 1 and sent(AUD, "REMINDER_1") == [], f"AUD2 R1={len(sent(AUD2,'REMINDER_1'))}")
    goto(t0, 31)
    run_scheduler()
    r1 = sent(AUD, "REMINDER_1")
    check("first reminders go only to guests who had not replied",
          sorted(r["gid"] for r in r1) == ["G002", "G003", "G005", "G016", "G017", "G018", "G019"], str(sorted(r["gid"] for r in r1)))
    mohan_r1 = [r for r in r1 if r["gid"] == "G019"][0]
    goto(t0, 40)
    post("/api/inbox/simulate", json={"from_address": "mohan@example.com", "subject": "Re: reminder",
                                      "body": "Yes, I'll come", "in_reply_to": mohan_r1["message_id"]})
    goto(t0, 45)
    run_scheduler()
    goto(t0, 50)
    reply(AUD, "vidya@example.com", "Yes, I'll be there. Gluten free please")      # the answer to her clarification
    run_scheduler()
    goto(t0, 61)
    run_scheduler()                                                                # second event closed at minute 60
    return t0


def phase_second_event_closed(t0):
    print("\n== second event closes first, independently ==")
    a2 = get("/api/event", id=AUD2)[1]
    check("second event allocated at its own close", a2["allocation"]["final"] and a2["event"]["allocated_at"] is not None)
    check("main event is NOT affected: still open, not allocated, nothing sent to its host",
          not get("/api/event", id=AUD)[1]["allocation"]["final"] and sent(AUD, "FINAL_HEADCOUNT") == [] and sent(AUD, "ESCALATION") == [])
    check("second event: host got its report and one escalation (to ITS host)",
          [r["recipient"] for r in sent(AUD2, "FINAL_HEADCOUNT")] == [HOST2] and [r["gid"] for r in sent(AUD2, "ESCALATION")] == ["G004"])
    check("second event: Wendy (party of 2, one seat left) waitlisted whole, Xavier still seated",
          {g["guest_id"]: g["final_status"] for g in get("/api/event", id=AUD2)[1]["guests"]}["G002"] == "WAITLISTED"
          and {g["guest_id"]: g["final_status"] for g in get("/api/event", id=AUD2)[1]["guests"]}["G003"] == "ATTENDING")
    goto(t0, 65)
    run_scheduler()
    r2 = sent(AUD, "REMINDER_2")
    check("second reminders only to guests still silent",
          sorted(r["gid"] for r in r2) == ["G002", "G003", "G005", "G016", "G017", "G018"], str(sorted(r["gid"] for r in r2)))


def phase_restart_1(t0):
    print("\n== restart #1 (mid-window) ==")
    before = snapshot()
    off_before = get("/api/scheduler")[1]["clock"]["offset_minutes"]
    SERVER.stop()
    SERVER.start(interval=3600)          # from now on the scheduler only runs when this script asks
    check("simulated clock survived the restart", get("/api/scheduler")[1]["clock"]["offset_minutes"] >= off_before)
    for _ in range(3):
        run_scheduler()
    check("restart + repeated scheduler runs created no emails", snapshot() == before)
    goto(t0, 100)
    reply(AUD, "vivek@example.com", "Yes, coming with 2 friends. I am vegan")       # the late VIP
    close_at = t0 + timedelta(minutes=120)
    need = (close_at - app_now()).total_seconds() - 50
    if need >= 60:
        post("/api/dev/advance-time", json={"minutes": int(need // 60)})
    left = (close_at - app_now()).total_seconds()
    check("setup: about a minute left before the window closes", 0 < left < 120, f"{left:.0f}s left")
    reply(AUD, "jay@example.com", "Maybe")                                           # unclear, no time to clarify
    check("an unclear reply in the last moments gets no clarification before the close",
          sent(AUD, "CLARIFICATION") and "G016" not in [r["gid"] for r in sent(AUD, "CLARIFICATION")])
    return close_at


def phase_close(close_at):
    print("\n== 6-9. Close the window ==")
    post("/api/dev/advance-time", json={"minutes": math.ceil(max(0, (close_at - app_now()).total_seconds()) / 60) + 3})
    check("application time is now past the window close", app_now() > close_at)
    r = run_scheduler()
    check("scheduler pass allocated the event and sent the host emails", r["closing"]["events_allocated"] == 1
          and r["closing"]["final_reports_sent"] == 1 and r["closing"]["escalations_sent"] == 2, str(r["closing"]))
    # replies after the close must change nothing
    reply(AUD, "veena@example.com", "Sorry for the delay, yes I will come")
    reply(AUD, "chetan@example.com", "Sorry, I can't make it after all")
    reply(AUD, "harsh@example.com", "Actually yes I will come")
    run_scheduler()


def phase_restart_2():
    print("\n== restart #2 (after close) ==")
    before = snapshot()
    SERVER.stop()
    SERVER.start(interval=2)             # background scheduler back on, racing with explicit runs
    for _ in range(3):
        run_scheduler()
    time.sleep(5)
    check("restart + background scheduler + explicit runs after close created no new emails", snapshot() == before)


# ------------------------------------------------------------------ the checks

def independent_allocation(event_id):
    """Re-derive the allocation from the stored answers with code that does not use the application's."""
    ev = q("SELECT * FROM events WHERE event_id = ?", event_id)[0]
    rows = q("SELECT * FROM guests WHERE event_pk = ?", ev["id"])
    yes = [r for r in rows if r["status"] == "YES"]
    yes.sort(key=lambda r: (0 if r["is_vip"] else 1, t(r["first_yes_at"]), r["id"]))
    left, out = ev["venue_capacity"], {}
    for r in yes:
        size = 1 + r["plus_ones"]
        if size <= left:
            left -= size
            out[r["guest_id"]] = ("ATTENDING", size)
        else:
            out[r["guest_id"]] = ("WAITLISTED", 0)
    return out


def parse_report(body):
    return [(g, s, int(n)) for g, s, n in re.findall(r"^(G\d+) \| (ATTENDING|DECLINED|WAITLISTED|NO_REPLY) \| (\d+)$", body, re.M)]


def audit_event(event_id, expected, capacity, host, expected_waitlisted, expected_vip_silent, dietary):
    print(f"\n== Audit of {event_id} ==")
    ev = q("SELECT * FROM events WHERE event_id = ?", event_id)[0]
    close_at = t(ev["invitations_started_at"]) + timedelta(minutes=ev["rsvp_window_minutes"])
    guests = {g["guest_id"]: g for g in q("SELECT * FROM guests WHERE event_pk = ?", ev["id"])}
    stored = {k: (g["final_status"], g["final_reason"], g["seats"]) for k, g in guests.items()}
    check(f"{event_id}: stored outcomes match the expected outcomes for every guest", stored == expected,
          str({k: (stored[k], expected[k]) for k in expected if stored.get(k) != expected[k]}))
    check(f"{event_id}: allocation done once, at or after the window closed",
          ev["allocated_at"] is not None and t(ev["allocated_at"]) >= close_at)
    check(f"{event_id}: only the four final statuses exist", {v[0] for v in stored.values()} <= {"ATTENDING", "DECLINED", "WAITLISTED", "NO_REPLY"})

    seats = sum(v[2] for v in stored.values())
    check(f"{event_id}: seated people ({seats}) never exceed capacity ({capacity})", seats <= capacity)
    ind = independent_allocation(event_id)
    check(f"{event_id}: independently re-derived allocation (VIP first, reply order, whole parties) equals the stored one",
          all((stored[k][0], stored[k][2]) == v for k, v in ind.items()), str(ind))
    check(f"{event_id}: every waitlisted party was larger than the seats left at its turn (nobody split, nobody skipped unfairly)",
          all(stored[k][2] == 0 for k, v in ind.items() if v[0] == "WAITLISTED"))
    check(f"{event_id}: guests with plus-ones are seated as a whole party",
          all(g["seats"] in (0, 1 + g["plus_ones"]) for g in guests.values()))
    check(f"{event_id}: STOP is kept as a distinct internal status",
          all(g["status"] == "STOP" for g in guests.values() if g["final_reason"] == "STOP") and
          (event_id != AUD or guests["G014"]["status"] == "STOP"))

    # emails
    mails = email_rows(event_id)
    done = [m for m in mails if m["status"] == "SENT"]
    by = {}
    for m in done:
        by.setdefault((m["guest_pk"], m["kind"]), []).append(m)
    for kind in ("INVITATION", "REMINDER_1", "REMINDER_2", "CLARIFICATION", "WAITLIST_NOTICE", "ESCALATION"):
        dup = [(k, len(v)) for k, v in by.items() if k[1] == kind and len(v) > 1]
        check(f"{event_id}: no guest got more than one {kind}", not dup, str(dup))
    finals = [m for m in done if m["kind"] == "FINAL_HEADCOUNT"]
    check(f"{event_id}: the host received exactly one Final headcount email, to the right address",
          len(finals) == 1 and finals[0]["recipient"] == host and finals[0]["subject"] == f"[{event_id}] Final headcount")
    wl = sorted(m["gid"] for m in done if m["kind"] == "WAITLIST_NOTICE")
    check(f"{event_id}: waitlist notices went to exactly the waitlisted guests", wl == sorted(expected_waitlisted), str(wl))
    esc = sorted(m["gid"] for m in done if m["kind"] == "ESCALATION")
    check(f"{event_id}: exactly one escalation per unresponsive VIP", esc == sorted(expected_vip_silent), str(esc))
    check(f"{event_id}: escalation subjects, recipient and content",
          all(m["subject"] == f"[{event_id}] ESCALATION [{m['gid']}]" and m["recipient"] == host
              and guests[m["gid"]]["name"] in m["body"] and guests[m["gid"]]["email"] in m["body"]
              and "did not respond" in m["body"] and "excluded from the final headcount" in m["body"] for m in done if m["kind"] == "ESCALATION"))
    silent_vips = sorted(k for k, g in guests.items() if g["is_vip"] and g["final_status"] == "NO_REPLY")
    check(f"{event_id}: escalations equal the VIPs the database says never replied", silent_vips == esc)
    check(f"{event_id}: every subject starts with the event id", all(m["subject"].startswith(f"[{event_id}]") for m in mails))
    allowed = {g["email"] for g in guests.values()} | {host}
    check(f"{event_id}: emails went only to guests and the host (never a caterer)",
          all(m["recipient"] in allowed for m in mails) and not any("cater" in (m["recipient"] + m["body"]).lower() for m in mails))
    after_close = {m["kind"] for m in mails if t(m["created_at"]) > close_at}
    check(f"{event_id}: after the window closed only waitlist notices and host emails were sent",
          after_close <= {"WAITLIST_NOTICE", "FINAL_HEADCOUNT", "ESCALATION"}, str(after_close))

    # no contact after a decision
    resp = q("SELECT r.*, g.guest_id AS gid FROM rsvp_responses r JOIN guests g ON g.id = r.guest_pk WHERE r.event_pk = ? ORDER BY r.id", ev["id"])
    bad = []
    for g in guests.values():
        decisive = [r for r in resp if r["gid"] == g["guest_id"] and r["intent"] in ("NO", "STOP", "YES")
                    and t(r["received_at"]) < close_at]
        if not decisive:
            continue
        first = min(t(r["received_at"]) for r in decisive)
        for m in mails:
            if m["guest_pk"] == g["id"] and m["status"] == "SENT" and t(m["created_at"]) > first and m["kind"] in ("REMINDER_1", "REMINDER_2", "CLARIFICATION"):
                bad.append((g["guest_id"], m["kind"]))
    check(f"{event_id}: nobody got a reminder or clarification after giving a clear YES / NO / STOP", not bad, str(bad))
    stoppers = [g for g in guests.values() if g["status"] == "STOP"]
    check(f"{event_id}: STOP guests received nothing after their STOP",
          all(not [m for m in mails if m["guest_pk"] == g["id"] and t(m["created_at"]) > min(t(r["received_at"]) for r in resp
                  if r["guest_pk"] == g["id"] and r["intent"] == "STOP")] for g in stoppers))
    decliners = [g for g in guests.values() if g["final_reason"] == "EXPLICIT_NO"]
    check(f"{event_id}: declined guests received nothing after saying no",
          all(not [m for m in mails if m["guest_pk"] == g["id"] and m["kind"] != "INVITATION" and t(m["created_at"]) >
                   min(t(r["received_at"]) for r in resp if r["guest_pk"] == g["id"] and r["intent"] == "NO")] for g in decliners))
    check(f"{event_id}: reminders per guest never exceed two and clarifications never exceed one",
          all(g["reminder_count"] <= 2 for g in guests.values())
          and all(sum(1 for m in done if m["guest_pk"] == g["id"] and m["kind"] == "CLARIFICATION") <= 1 for g in guests.values()))
    gap = timedelta(minutes=ev["reminder_gap_minutes"])
    ok_timing = True
    for g in guests.values():
        r1 = [m for m in done if m["guest_pk"] == g["id"] and m["kind"] == "REMINDER_1"]
        r2 = [m for m in done if m["guest_pk"] == g["id"] and m["kind"] == "REMINDER_2"]
        if r1 and t(r1[0]["created_at"]) < t(g["invited_at"]) + gap:
            ok_timing = False
        if r2 and (not r1 or t(r2[0]["created_at"]) < t(r1[0]["created_at"]) + gap):
            ok_timing = False
        if r2 and t(r2[0]["created_at"]) >= close_at:
            ok_timing = False
    check(f"{event_id}: reminders obey the configured gap ({ev['reminder_gap_minutes']} min) and the window", ok_timing)

    # the report email
    if not finals:
        check(f"{event_id}: a Final headcount email exists to inspect", False)
        return {"close_at": close_at, "stored": stored}
    body = finals[0]["body"]
    lines = parse_report(body)
    check(f"{event_id}: the report has one line per guest in roster order",
          [l[0] for l in lines] == list(guests.keys()), str([l[0] for l in lines]))
    check(f"{event_id}: every line agrees with the database (STOP shown as DECLINED, non-attending = 0)",
          all(l[1] == stored[l[0]][0] and l[2] == (stored[l[0]][2] if l[1] == "ATTENDING" else 0) for l in lines))
    m = re.search(r"Total confirmed headcount \(including plus-ones\): (\d+)", body)
    total = int(m.group(1)) if m else -1
    check(f"{event_id}: total confirmed headcount ({total}) = sum of attending parties = seats in the database and <= capacity",
          total == sum(l[2] for l in lines) == seats and total <= capacity)
    shown = dict(re.findall(r"^([A-Za-z][\w \-]*): (\d+)$", body.split("Dietary requirements")[1], re.M)) if "Dietary requirements:" in body else {}
    check(f"{event_id}: dietary counts equal the expected counts among CONFIRMED attendees only",
          {k: int(v) for k, v in shown.items()} == dietary, f"report={shown} expected={dietary}")

    # dashboard and API
    api = get("/api/event", id=event_id)[1]
    guests_api = {g["guest_id"]: (g["final_status"], g["final_reason"], g["seats"]) for g in api["guests"]}
    check(f"{event_id}: dashboard guest outcomes equal the database", guests_api == stored)
    d = api["event"]
    counts = {s: sum(1 for v in stored.values() if v[0] == s) for s in ("ATTENDING", "WAITLISTED", "DECLINED", "NO_REPLY")}
    check(f"{event_id}: dashboard totals equal the database and the email",
          (d["attending_guests"], d["waitlisted_guests"], d["declined_guests"], d["no_reply_guests"], d["attending_seats"])
          == (counts["ATTENDING"], counts["WAITLISTED"], counts["DECLINED"], counts["NO_REPLY"], total)
          and api["final_report"]["total_headcount"] == total and api["allocation"]["seats_taken"] == total)
    check(f"{event_id}: dashboard shows the report and every escalation as SENT",
          api["host_report"]["final_headcount"]["status"] == "SENT"
          and sorted(e["guest_id"] for e in api["host_report"]["escalations"] if e["status"] == "SENT") == sorted(expected_vip_silent))
    return {"close_at": close_at, "stored": stored}


def audit_main_extras():
    print("\n== Extra checks on the main event ==")
    resp = q("SELECT r.*, g.guest_id AS gid FROM rsvp_responses r JOIN guests g ON g.id = r.guest_pk"
             " JOIN events e ON e.id = r.event_pk WHERE e.event_id = ?", AUD)
    late = [r for r in resp if '"after_window_closed": true' in (r["ai_result"] or "")]
    check("replies after the close were stored but applied to nobody (Veena, Chetan, Harsh)",
          sorted(r["gid"] for r in late) == ["G002", "G009", "G014"], str(sorted(r["gid"] for r in late)))
    g = {x["guest_id"]: x for x in q("SELECT g.* FROM guests g JOIN events e ON e.id = g.event_pk WHERE e.event_id = ?", AUD)}
    check("the silent VIP who replied after the close is still NO_REPLY and was still escalated",
          g["G002"]["final_status"] == "NO_REPLY" and "G002" in [m["gid"] for m in sent(AUD, "ESCALATION")])
    check("a waitlisted guest cancelling after close does not free a seat or change the result", g["G009"]["final_status"] == "WAITLISTED")
    check("STOP stayed STOP after a late 'yes'", g["G014"]["status"] == "STOP" and g["G014"]["final_reason"] == "STOP")
    check("Vidya's place in line is her YES after the clarification (so the late VIP, Vivek, ranks after her)",
          t(g["G006"]["first_yes_at"]) > t(g["G006"]["clarification_sent_at"]) and t(g["G006"]["first_yes_at"]) < t(g["G003"]["first_yes_at"]))
    check("clarification was sent exactly once to each of Vidya, Ira, Neel and nobody else",
          sorted(m["gid"] for m in sent(AUD, "CLARIFICATION")) == ["G006", "G015", "G020"])
    check("Ira (unclear after the clarification) and Jay (unclear at the close) are both DECLINED / UNCLEAR_AFTER_CLARIFICATION",
          g["G015"]["final_reason"] == g["G016"]["final_reason"] == "UNCLEAR_AFTER_CLARIFICATION")
    check("Mohan's reply to the reminder was matched through the email thread",
          any('"matched_by": "message-id' in (r["ai_result"] or "") for r in resp if r["gid"] == "G019"))
    check("Chetan (party of 4) waitlisted while the later smaller parties Deepa and Esha were seated",
          g["G009"]["final_status"] == "WAITLISTED" and g["G010"]["final_status"] == g["G011"]["final_status"] == "ATTENDING")
    stray = [m for m in q("SELECT l.*, e.event_id FROM email_logs l JOIN events e ON e.id = l.event_pk")
             if m["event_id"] == AUD2 and m["recipient"] == "vikram@example.com" and m["subject"].startswith("[EV-AUD]")]
    check("emails of one event never carry the other event's id (shared guest address)", stray == [])
    v1 = q("SELECT g.status, g.plus_ones FROM guests g JOIN events e ON e.id = g.event_pk WHERE e.event_id = ? AND g.guest_id = 'G001'", AUD)[0]
    v2 = q("SELECT g.status, g.plus_ones FROM guests g JOIN events e ON e.id = g.event_pk WHERE e.event_id = ? AND g.guest_id = 'G001'", AUD2)[0]
    check("the same person's answers stayed separate in the two events", (v1[0], v1[1], v2[0], v2[1]) == ("YES", 1, "YES", 1))
    check("every email in the whole database used the SIMULATED transport",
          {r["transport"] for r in q("SELECT transport FROM email_logs")} == {"SIMULATED"})
    check("no email is stuck in SENDING or FAILED", q("SELECT COUNT(*) FROM email_logs WHERE status IN ('SENDING','FAILED')")[0][0] == 0)
    all_sent = q("SELECT guest_pk, kind, COUNT(*) AS n FROM email_logs WHERE status = 'SENT' AND guest_pk IS NOT NULL GROUP BY guest_pk, kind HAVING n > 1")
    check("across both events no guest has two SENT emails of the same kind", not all_sent, str([tuple(r) for r in all_sent]))
    check("the host of each event received exactly one report and nobody else did",
          q("SELECT COUNT(*) FROM email_logs WHERE kind = 'FINAL_HEADCOUNT' AND status = 'SENT'")[0][0] == 2)


def run():
    print(f"Audit workspace: {TMP}\nServer log: {LOG}")
    SERVER.start(interval=2)
    try:
        phase_upload()
        phase_persist()
        phase_invite()
        t0 = phase_lifecycle()
        phase_second_event_closed(t0)
        close_at = phase_restart_1(t0)
        phase_close(close_at)
        phase_restart_2()
        audit_event(AUD, EXPECT_AUD, 12, HOST1, ["G009", "G012", "G019"], ["G002", "G005"],
                    {"Vegetarian": 2, "Gluten-free": 1, "Halal": 1, "Nut allergy": 1, "Vegan": 1})
        audit_event(AUD2, EXPECT_AUD2, 3, HOST2, ["G002"], ["G004"], {})
        audit_main_extras()
    finally:
        pass  # the server is left running on purpose so the dashboard can be inspected
    failed = [r for r in RESULTS if not r[1]]
    return failed


if __name__ == "__main__":
    start = time.time()
    failures = run()
    print(f"\nRESULT: {len(RESULTS) - len(failures)} passed, {len(failures)} failed, {len(RESULTS)} checks, {time.time() - start:.0f}s")
    for name, _, detail in failures:
        print("  FAILED:", name, "|", detail[:300])
    print(f"Server still running at {BASE} (database {DB}); stop it when done.")
    sys.exit(1 if failures else 0)
