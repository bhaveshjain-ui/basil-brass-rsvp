# Basil & Brass RSVP Management System

Upload a guest list for an event; the system emails the guests, reads their free-text replies, chases and clarifies, allocates seats when the RSVP window closes, and sends the host a reliable **Final headcount** and dietary summary. It never contacts the caterer. Email and AI run in **simulated mode by default** (no real email, no API calls, no cost).

Stack: Python + FastAPI, HTML/CSS/JavaScript frontend, OpenPyXL, SQLite, Anthropic SDK (Claude).

## Run

```powershell
pip install -r requirements.txt
python app.py          # then open http://127.0.0.1:8000  (the scheduler starts with the server)
python -m pytest -q    # 396 tests: temporary database, simulated email, fake clock, no network
python -m scripts.make_samples   # sample roster files in sample_data/
```

## Cloud deployment (Vercel + Neon Postgres)

The same code runs on SQLite locally and on PostgreSQL in the cloud (set `DATABASE_URL`). On Vercel there is no background thread: `GET /api/cron/tick` (protected by `CRON_SECRET`) does the scheduler's work, and the site refuses to serve anything until `BASIL_BRASS_ACCESS_PASSWORD` is set. See **[DEPLOY.md](DEPLOY.md)** for the steps you must do yourself (add Neon, set the two secrets, set up a per-minute pinger on the free Vercel plan). Public health check: `/healthz`.

Tests: `python -m pytest -q` (SQLite) and `BASIL_BRASS_TEST_BACKEND=postgres python -m pytest -q` (embedded Postgres; `pip install -r requirements-dev.txt`).

## The whole flow

1. **Upload** the Excel roster (template on the page): sheets `Guests` (ID, Name, Email, VIP) and `Event` (Event ID, Event Name, Venue Capacity, Host Email, Reminder Gap (minutes), RSVP Window (minutes)). Problems are listed clearly and nothing goes out. **Create event** saves it.
2. **Send invitations**: one email per guest asking: attending? bringing anyone? dietary needs? The RSVP window runs from this moment. Every subject starts with the event ID, e.g. `[EV-01] RSVP Confirmation – Annual Dinner`.
3. **Replies** are matched to the event and guest (by thread, event ID in the subject, and sender address; never by name) and understood in plain language: YES / NO / UNCLEAR / STOP, number of plus-ones, dietary requirements (Claude when enabled; offline rules by default).
4. **Reminders and clarification** (background scheduler): at most two reminders, one clarification, nothing after the window closes, STOP respected.
5. **At close** the seats are allocated once and stored; waitlisted guests are told; the host gets the **ESCALATION** emails and the **Final headcount** email.

## How replies are read (built-in rules by default)

The default reader is the built-in rules in `basil_brass/ai/rules.py`: no key, no cost, no internet, fully predictable. They understand yes / no / maybe / stop, plus-ones ("my wife and two kids" = 3, "plus one", "Aaunga, bhai ke saath"), dietary requirements, and common Hindi/Marathi written in English letters. Safety rules (`ai/guards.py`) apply on top: an instruction hidden in a reply is ignored, a reply that reverses itself ("Yes... actually no") is unclear, a group of unstated size is unclear (never guessed), and a reply that only gives dietary details does not confirm attendance. Anything the rules cannot read becomes **UNCLEAR**, which triggers the one clarification email.

Known limits: replies in other languages or in Devanagari script are only partly understood and will usually become UNCLEAR; unusual phrasing the rules have not seen is read as UNCLEAR rather than guessed.

To check how the reader does on a set of tricky replies: `python -m scripts.try_claude --offline` (12 of 12 pass). Claude can be switched on later with `BASIL_BRASS_AI_MODE=claude` (see Settings) and tried with `python -m scripts.try_claude`.

## What the host receives at close

Two kinds of email, to the host only:

**`[EV-01] Final headcount`** (exactly one per event)

```
Final headcount for Annual Dinner (EV-01)

G001 | ATTENDING | 2
G002 | DECLINED | 0
G003 | WAITLISTED | 0
G004 | NO_REPLY | 0

Total confirmed headcount (including plus-ones): 2

Dietary requirements:
Vegetarian: 1
```

- One line per guest, in roster order. The number is the people attending (the guest plus plus-ones), 0 otherwise. The total is their sum and never exceeds capacity.
- Dietary counts cover **attending guests only** (a waitlisted or declined guest's requirements are not counted). Spellings are merged ("Gluten-free" / "gluten free"). A requirement is counted once per attending guest record; how many people inside one party share it is not known.

**`[EV-01] ESCALATION [G004]`** (one per VIP who never replied; sent first, at close). That VIP is not counted; whether to include them is the host's call.

Both are built from the stored allocation, retried if sending fails (the report up to 10 times), and the database guarantees no duplicates.

## Rules (owner-confirmed; defined once in `policy.py`, `allocation.py`, `report.py`)

| Guest at close | Final status | Internal reason |
|---|---|---|
| YES, seated | ATTENDING | |
| YES, party does not fit | WAITLISTED | PARTY_DOES_NOT_FIT |
| NO | DECLINED | EXPLICIT_NO |
| STOP | DECLINED | STOP |
| Unclear after the clarification, or still unclear at close | DECLINED | UNCLEAR_AFTER_CLARIFICATION |
| Never replied | NO_REPLY | |

Plus-ones take seats. VIPs first, then others by the time of their first YES. A party that does not fit is waitlisted whole, and allocation carries on so smaller later parties can fill the remaining seats. No seat is confirmed before the window closes (the dashboard shows a clearly marked preview), so a late VIP can still take priority. The result is frozen at close: later replies are stored but change nothing (a late STOP only blocks contact).

## Seeing it work without waiting (simulated mode)

Event dashboard: **Simulate a guest reply** to feed in replies; **Advance +15 min / +1 hour / +3 hours** moves the application clock (stored in the database), then **Run scheduler now**. Everything sent is in the **Email log**, including the report to the host. **Report to the host** shows what was sent and its exact contents.

## Settings (environment variables)

`BASIL_BRASS_EMAIL_MODE` (`simulated` default | `smtp`), `_SMTP_HOST/_PORT/_USER/_PASSWORD/_SECURITY`, `_IMAP_*`, `_FROM_ADDRESS`, `_SIM_FAIL` (addresses that should fail, for testing); `BASIL_BRASS_AI_MODE` (`simulated` default | `claude`), `ANTHROPIC_API_KEY`, `BASIL_BRASS_AI_MODEL` (default `claude-opus-5-5`); `BASIL_BRASS_SCHEDULER` (`on`/`off`), `BASIL_BRASS_SCHEDULER_INTERVAL` (seconds, default 30), `BASIL_BRASS_SCHEDULER_SMTP=on` (needed to let the background scheduler send REAL email); `BASIL_BRASS_DB`.

**Before using real email:** nothing real is sent unless you set `BASIL_BRASS_EMAIL_MODE=smtp` with valid SMTP settings, and the background scheduler stays paused in that mode until you also set `BASIL_BRASS_SCHEDULER_SMTP=on`. SMTP and IMAP have only been tested against fakes, and Claude only against a fake client.

## Layout

`roster.py` (validation), `template.py`, `db.py` + `repository.py` (SQLite, all SQL), `invitations.py`, `responses.py` + `ai/` (reply understanding and safety rules), `mail/` (transports, inbox, IMAP, templates, matching), `clock.py`, `schedule_rules.py`, `followups.py`, `scheduler.py`, `allocation.py` (pure seat engine), `closing.py` (decisions, freeze, notices, host emails), `report.py` (final report), `policy.py` (statuses), `api.py`, `static/`, `tests/`.

## API

`POST /api/validate`, `POST /api/events`, `GET /api/events`, `GET /api/event?id=` (dashboard, guests, allocation, `host_report`, `final_report`, clock), `POST /api/event/invitations?id=`, `GET /api/event/emails?id=`, `GET /api/event/responses?id=`, `POST /api/inbox/simulate`, `POST /api/inbox/process`, `GET /api/inbox`, `GET /api/scheduler`, `POST /api/scheduler/run`, `POST /api/dev/advance-time`, `GET /api/template`.
