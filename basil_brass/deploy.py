"""Deployment support (Vercel + Neon): access protection, the cron endpoint's secret, and a health check.

The application has no user accounts, so when it runs on Vercel it FAILS CLOSED:

  * no BASIL_BRASS_ACCESS_PASSWORD set  -> every page answers 503 (nothing is served, no data is exposed)
  * password set                        -> HTTP Basic authentication is required (any user name)
  * no database configured              -> every page answers 503 with a clear message

Two paths are never behind the password: /healthz (reports configuration flags only, no data) and
/api/cron/tick (protected by its own CRON_SECRET bearer token, which is how Vercel Cron authenticates).

Running locally (no VERCEL environment variable) nothing changes unless you set the password yourself.
"""
import base64
import hmac
import os
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from . import scheduler
from .db import backend, connect, database_url
from .mail import ConfigError
from .mail.config import email_mode

CRON_PATH = "/api/cron/tick"
HEALTH_PATH = "/healthz"
PUBLIC_PATHS = (CRON_PATH, HEALTH_PATH)


def on_vercel() -> bool:
    return bool(os.environ.get("VERCEL"))


def access_password() -> str:
    return os.environ.get("BASIL_BRASS_ACCESS_PASSWORD") or ""


def open_access() -> bool:
    """Deliberate opt-out of the password (BASIL_BRASS_OPEN_ACCESS=on). Anyone with the link can then use the site."""
    return (os.environ.get("BASIL_BRASS_OPEN_ACCESS") or "").strip().lower() in ("on", "1", "true", "yes")


def cron_secret() -> str:
    return os.environ.get("CRON_SECRET") or ""


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _basic_password_ok(header: str, password: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except Exception:
        return False
    _user, _, supplied = decoded.partition(":")      # the user name is ignored
    return _same(supplied, password)


async def access_control(request: Request, call_next):
    if request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    password = "" if open_access() else access_password()
    if open_access():
        pass
    elif password:
        if not _basic_password_ok(request.headers.get("authorization", ""), password):
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Basil & Brass", charset="UTF-8"'})
    elif on_vercel():
        return PlainTextResponse(
            "Access is not configured. Set BASIL_BRASS_ACCESS_PASSWORD in the Vercel project's environment "
            "variables and redeploy. Nothing is served until then.", status_code=503)
    if on_vercel() and not database_url():
        return PlainTextResponse(
            "The database is not configured. Add the Neon integration (it provides DATABASE_URL) to the Vercel "
            "project and redeploy.", status_code=503)
    return await call_next(request)


def check_cron_request(request: Request) -> JSONResponse | None:
    """None if the caller may run the scheduler; otherwise the error response to return."""
    secret = cron_secret()
    if not secret:
        return JSONResponse({"error": "CRON_SECRET is not set, so the cron endpoint is disabled."}, status_code=503)
    if not _same(request.headers.get("authorization", ""), f"Bearer {secret}"):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if on_vercel() and not database_url():
        return JSONResponse({"error": "The database is not configured."}, status_code=503)
    if not scheduler.automatic_sending_allowed():
        return JSONResponse({"error": "Real-email mode is on, so automatic sending is paused. "
                                      "Set BASIL_BRASS_SCHEDULER_SMTP=on to allow it."}, status_code=409)
    return None


def health(static_dir: Path) -> tuple[dict, int]:
    """Configuration flags only. Never any guest data, never any secret value."""
    try:
        mode = email_mode()
    except ConfigError:
        mode = "invalid"
    configured = bool(database_url()) or not on_vercel()
    info = {
        "on_vercel": on_vercel(),
        "database_backend": backend(),
        "database_configured": configured,
        "static_files_present": (static_dir / "index.html").is_file(),
        "access_protection": bool(access_password()) and not open_access(),
        "open_access": open_access(),
        "cron_secret_set": bool(cron_secret()),
        "email_mode": mode,
        "background_scheduler_thread": scheduler.scheduler_enabled(),
    }
    info["database_reachable"] = False
    if configured:
        try:
            conn = connect()
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
            info["database_reachable"] = True
        except Exception as exc:                      # only the type of the error is reported
            info["database_error"] = exc.__class__.__name__
    info["ok"] = info["database_reachable"] and info["static_files_present"]
    return info, (200 if info["ok"] else 503)
