"""FastAPI app: roster validation, event creation and the event dashboard.

No emails, no AI, no reminders yet.
"""
import os
import re
import time
import io
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import FastAPI, File, Query, Request, UploadFile
from pydantic import BaseModel
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import budget, clock, deploy, repository, scheduler
from . import closing as event_closing
from .ai import ai_mode, get_interpreter
from .db import connect
from .invitations import EventNotFoundError, send_invitations
from .mail import ConfigError, InboundMessage, get_receiver, get_transport
from .mail.inbox import SimulatedInbox
from .mail.config import email_mode
from .report import build_report
from .responses import process_inbox
from .roster import RosterResult, validate_roster
from .template import template_bytes

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BYTES = 5 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

@asynccontextmanager
async def lifespan(_app):
    """Start the background scheduler with the server (set BASIL_BRASS_SCHEDULER=off to disable)."""
    thread = None
    if scheduler.scheduler_enabled():
        thread = scheduler.SchedulerThread(scheduler.interval_seconds())
        thread.start()
    yield
    if thread:
        thread.stop()


app = FastAPI(title="Basil & Brass RSVP", lifespan=lifespan)
app.middleware("http")(deploy.access_control)   # password / fail-closed protection (see deploy.py)


def _summary(result: RosterResult) -> dict:
    e = result.event
    return {
        "event_id": e.event_id,
        "event_name": e.name,
        "host_email": e.host_email,
        "venue_capacity": e.venue_capacity,
        "reminder_gap_minutes": e.reminder_gap_minutes,
        "rsvp_window_minutes": e.rsvp_window_minutes,
        "total_guests": len(result.guests),
        "vip_count": result.vip_count,
        "non_vip_count": result.non_vip_count,
    }


def _problem(message: str, status: int, filename: str | None = None) -> JSONResponse:
    return JSONResponse(
        {"valid": False, "filename": filename, "errors": [message], "summary": None},
        status_code=status,
    )


async def _read_and_validate(roster: UploadFile | None) -> tuple[RosterResult | None, JSONResponse | None]:
    """Shared by validate and create: returns (result, None) or (None, error response)."""
    if roster is None or not roster.filename:
        return None, _problem("No file was selected. Please choose an .xlsx file.", 400)
    if not roster.filename.lower().endswith(".xlsx"):
        return None, _problem("Unsupported file type. Please upload an Excel .xlsx file.", 400, roster.filename)
    data = await roster.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None, _problem("The file is too large (limit 5 MB).", 413, roster.filename)
    return validate_roster(io.BytesIO(data)), None


def _invalid_response(result: RosterResult, filename: str) -> JSONResponse:
    return JSONResponse(
        {"valid": False, "filename": filename, "errors": result.errors, "summary": None},
        status_code=422,
    )


@app.post("/api/validate")
async def validate(roster: UploadFile | None = File(None)):
    """Check a roster only. Nothing is saved."""
    result, error = await _read_and_validate(roster)
    if error:
        return error
    if not result.ok:
        return _invalid_response(result, roster.filename)
    return JSONResponse(
        {"valid": True, "filename": roster.filename, "errors": [], "summary": _summary(result)}
    )


@app.post("/api/events")
async def create_event(roster: UploadFile | None = File(None)):
    """Validate a roster and, if valid and the Event ID is new, save the event and its guests."""
    result, error = await _read_and_validate(roster)
    if error:
        return error
    if not result.ok:
        return _invalid_response(result, roster.filename)
    with closing(connect()) as conn:
        try:
            repository.create_event(conn, result.event, result.guests)
        except repository.EventExistsError:
            return JSONResponse(
                {
                    "valid": True,
                    "created": False,
                    "filename": roster.filename,
                    "errors": [
                        f'An event with ID "{result.event.event_id}" already exists. '
                        "Nothing was saved and the existing event was not changed. "
                        "Use a different Event ID to create a new event."
                    ],
                    "summary": None,
                },
                status_code=409,
            )
        dashboard = repository.get_event_dashboard(conn, result.event.event_id)
    return JSONResponse(
        {"valid": True, "created": True, "filename": roster.filename, "errors": [], "summary": dashboard},
        status_code=201,
    )


def _tick_on_read() -> None:
    """On hosts with no background thread (Vercel) the scheduler is also nudged whenever someone looks at the
    dashboard, so reminders, replies and window closing never wait for the outside timer. At most one nudge per
    20 seconds; any failure here is ignored (the page must still load)."""
    if not (os.environ.get("VERCEL") or os.environ.get("BASIL_BRASS_TICK_ON_READ")):
        return
    try:
        if not scheduler.automatic_sending_allowed():
            return
        with closing(connect()) as conn:
            now = time.time()
            if now < float(repository.get_setting(conn, "tick_lock_until") or 0):
                return
            repository.set_setting(conn, "tick_lock_until", str(now + 20))
        scheduler.tick()
    except Exception:
        pass


@app.get("/api/events")
def list_events():
    _tick_on_read()
    with closing(connect()) as conn:
        return {"events": repository.list_events(conn)}


@app.post("/api/samples")
def add_sample_events():
    """Create the three sample events (idempotent). Nothing is emailed."""
    from . import samples
    with closing(connect()) as conn:
        return samples.add_samples(conn)


@app.post("/api/samples/reset")
def reset_sample_event(id: str = Query(...)):
    """Restore one ready-made event (EVENT-01/02/03) to its fresh state. Other events cannot be reset."""
    from . import samples
    with closing(connect()) as conn:
        if not samples.reset_sample(conn, id):
            return JSONResponse({"error": "Only the three ready-made events (EVENT-01 to EVENT-03) can be reset."}, status_code=400)
    return {"reset": id}


@app.post("/api/event/delete")
def delete_event(id: str = Query(..., min_length=1)):
    """Delete one event with its guests, emails and replies (the three ready-made events can only be reset)."""
    if re.fullmatch(r"EVENT-0[1-3]", id.strip().upper()):
        return JSONResponse({"error": "The three ready-made events cannot be deleted; use reset instead."}, status_code=400)
    with closing(connect()) as conn:
        with conn:
            cur = conn.execute("DELETE FROM events WHERE lower(event_id) = lower(?)", (id.strip(),))
            conn.execute("DELETE FROM inbox_messages WHERE subject LIKE ?", (f"%[{id.strip()}]%",))
    if cur.rowcount == 0:
        return JSONResponse({"error": f'No event with ID "{id}" was found.'}, status_code=404)
    return {"deleted": id}


@app.get("/api/event")
def event_dashboard(id: str = Query(..., min_length=1)):
    """Dashboard data and guest list for one event (query parameter, so any Event ID is safe)."""
    _tick_on_read()
    with closing(connect()) as conn:
        dashboard = repository.get_event_dashboard(conn, id)
        if dashboard is None:
            return JSONResponse({"error": f'No event with ID "{id}" was found.'}, status_code=404)
        guests = repository.list_guests(conn, dashboard["event_id"])
        event_row = repository.get_event_row(conn, dashboard["event_id"])
        allocation = event_closing.summary(conn, event_row)
        host_report = repository.host_report_status(conn, event_row["id"])
        final_report = (build_report(repository.report_rows(conn, event_row["id"])).as_dict()
                        if allocation["final"] else None)
    for g in guests:  # before the window closes, show the clearly-marked preview next to each guest
        view = allocation["guests"].get(g["guest_id"], {})
        g["preview_status"] = view.get("final_status") if not allocation["final"] else None
        g["preview_seats"] = view.get("seats", 0) if not allocation["final"] else 0
    return {"allocation": allocation, "host_report": host_report, "final_report": final_report,
            "host_email": dashboard["host_email"],"event": dashboard, "guests": guests, "email_mode": _email_mode(), "ai_mode": _ai_mode(),
            "clock": {"now": clock.now_iso(), "offset_minutes": clock.offset_minutes(),
                      "can_advance": _email_mode() == "simulated"}}


def _ai_mode() -> str:
    try:
        return ai_mode()
    except ConfigError:
        return "invalid"


def _email_mode() -> str:
    try:
        return email_mode()
    except ConfigError:
        return "invalid"


@app.post("/api/event/invitations")
def send_event_invitations(id: str = Query(..., min_length=1)):
    """Send the invitation to every guest who has not received one (retries failed ones)."""
    try:
        transport = get_transport()
    except ConfigError as exc:
        return JSONResponse({"error": f"Email is not configured: {exc}"}, status_code=503)
    budget.start()
    run = dashboard = None
    for attempt in range(3):
        try:
            with closing(connect()) as conn:
                run = send_invitations(conn, id, transport)
                dashboard = repository.get_event_dashboard(conn, id)
            break
        except EventNotFoundError:
            return JSONResponse({"error": f'No event with ID "{id}" was found.'}, status_code=404)
        except Exception as exc:   # e.g. a database lock clash while several people press Send together
            if attempt == 2:
                return JSONResponse({"error": "The system is busy sending to this event right now; "
                                              "please press Send again in a few seconds.",
                                     "detail": exc.__class__.__name__}, status_code=503)
            time.sleep(0.4 * (attempt + 1))
    return {
        "mode": transport.name,
        "attempted": run.attempted,
        "sent": run.sent,
        "failed": run.failed,
        "already_sent": run.already_sent,
        "skipped_busy": run.skipped_busy,
        "remaining": run.remaining,
        "event": dashboard,
    }


@app.get("/api/event/emails")
def event_emails(id: str = Query(..., min_length=1)):
    """Every email the system has logged for this event (including simulated ones), oldest first."""
    with closing(connect()) as conn:
        if repository.get_event_row(conn, id) is None:
            return JSONResponse({"error": f'No event with ID "{id}" was found.'}, status_code=404)
        return {"emails": repository.list_email_logs(conn, id)}


@app.get("/api/event/responses")
def event_responses(id: str = Query(..., min_length=1)):
    """Original guest replies for this event next to how each was interpreted."""
    with closing(connect()) as conn:
        if repository.get_event_row(conn, id) is None:
            return JSONResponse({"error": f'No event with ID "{id}" was found.'}, status_code=404)
        return {"responses": repository.list_responses(conn, id)}


class SimulatedReply(BaseModel):
    from_address: str
    subject: str
    body: str
    in_reply_to: str | None = None
    message_id: str | None = None
    process: bool = True


def _outcomes(conn):
    """Run the receiver and interpreter over everything waiting in the mailbox."""
    receiver = get_receiver(conn)
    interpreter = get_interpreter()
    return process_inbox(conn, receiver, interpreter), interpreter


@app.post("/api/inbox/simulate")
def simulate_reply(reply: SimulatedReply):
    """Test helper: drop a guest reply into the simulated inbox (and, by default, process it)."""
    try:
        if email_mode() not in ("simulated", "resend"):
            return JSONResponse({"error": "The simulated inbox is only available in simulated or resend email mode."},
                                status_code=409)
        interpreter = get_interpreter() if reply.process else None
    except ConfigError as exc:
        return JSONResponse({"error": f"AI is not configured: {exc}"}, status_code=503)
    message = InboundMessage(from_address=reply.from_address, subject=reply.subject, body=reply.body,
                             message_id=reply.message_id, in_reply_to=reply.in_reply_to)
    with closing(connect()) as conn:
        inbox_id, new = SimulatedInbox(conn).deliver(message)
        outcomes = []
        if reply.process:
            outcomes = [o.as_dict() for o in process_inbox(conn, SimulatedInbox(conn), interpreter)]
    mine = next((o for o in outcomes if o["inbox_id"] == inbox_id), None)
    if mine is None and not new:
        mine = {"status": "DUPLICATE", "detail": "This email was already received.", "inbox_id": inbox_id}
    return {"delivered": new, "inbox_id": inbox_id, "message_id": message.message_id, "result": mine,
            "processed_count": len(outcomes)}


@app.post("/api/inbox/process")
def process_incoming():
    """Fetch new email (simulated inbox, or IMAP in smtp mode), interpret it and update guests."""
    try:
        interpreter = get_interpreter()
        with closing(connect()) as conn:
            outcomes = process_inbox(conn, get_receiver(conn), interpreter)
    except ConfigError as exc:
        return JSONResponse({"error": f"Not configured: {exc}"}, status_code=503)
    except Exception as exc:  # mailbox unreachable
        return JSONResponse({"error": f"Could not read the mailbox: {exc}"}, status_code=502)
    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    return {"interpreter": interpreter.name, "counts": counts, "outcomes": [o.as_dict() for o in outcomes]}


@app.get("/api/inbox")
def list_inbox(status: str | None = None):
    """Every email received, including ones that could not be matched to a guest."""
    with closing(connect()) as conn:
        return {"messages": repository.list_inbox(conn, status)}


@app.post("/api/inbox/clear-unmatched")
def clear_unmatched():
    """Dismiss every reply that could not be matched to an event and guest (they were never applied to anyone)."""
    with closing(connect()) as conn:
        with conn:
            cur = conn.execute("DELETE FROM inbox_messages WHERE status = 'UNMATCHED'")
    return {"cleared": max(cur.rowcount, 0)}


def _clock_info(conn) -> dict:
    return {"now": clock.now_iso(), "offset_minutes": clock.offset_minutes(),
            "simulated": clock.offset_minutes() != 0,
            "can_advance": _email_mode() == "simulated"}


@app.get("/api/scheduler")
def scheduler_status():
    """Whether the background scheduler is on, when it last ran, and what it did."""
    with closing(connect()) as conn:
        return {
            "enabled": scheduler.scheduler_enabled(),
            "automatic_sending": scheduler.automatic_sending_allowed(),
            "interval_seconds": scheduler.interval_seconds(),
            "last_tick": scheduler.last_tick(conn),
            "clock": _clock_info(conn),
        }


@app.post("/api/scheduler/run")
def scheduler_run_now():
    """Run one scheduler pass immediately (reads new replies, then sends whatever follow-ups are due)."""
    result = scheduler.tick()
    return result.as_dict()


class AdvanceTime(BaseModel):
    minutes: int | None = None
    reset: bool = False


@app.post("/api/dev/advance-time")
def advance_time(body: AdvanceTime):
    """Test helper (simulated email mode only): move the application's clock forward, or reset it."""
    if _email_mode() != "simulated":
        return JSONResponse({"error": "Time travel is only available in simulated email mode."}, status_code=409)
    with closing(connect()) as conn:
        if body.reset:
            clock.reset_persisted(conn)
        elif body.minutes and 0 < body.minutes <= 7 * 24 * 60:
            clock.advance_persisted(conn, body.minutes)
        else:
            return JSONResponse({"error": "Give minutes between 1 and 10080, or reset: true."}, status_code=422)
        return _clock_info(conn)


@app.get(deploy.HEALTH_PATH)
def healthz():
    """Public configuration check: flags only, no data and no secrets."""
    info, status = deploy.health(STATIC_DIR)
    return JSONResponse(info, status_code=status)


@app.get(deploy.CRON_PATH)
def cron_tick(request: Request):
    """The scheduler for hosts without a background thread (Vercel Cron, or any external pinger).

    Requires `Authorization: Bearer $CRON_SECRET`. Does exactly what the background thread does each time it wakes:
    read new replies, send due reminders/clarifications, allocate seats and email the host for closed events.
    """
    refused = deploy.check_cron_request(request)
    if refused is not None:
        return refused
    return scheduler.tick().as_dict()


@app.get("/api/template")
def download_template():
    return Response(
        template_bytes(),
        media_type=XLSX,
        headers={"Content-Disposition": 'attachment; filename="basil_brass_roster_template.xlsx"'},
    )


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/event")
def event_page():
    return FileResponse(STATIC_DIR / "event.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
