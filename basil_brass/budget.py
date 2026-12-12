"""A time budget for one request / scheduler run.

Serverless hosts kill a request after a fixed time (Vercel: 60 s here). Sending many real emails can take longer, so
every send loop asks `exhausted()` and stops cleanly when the budget is used up; whatever is left is picked up by the
next press of the button or the next scheduler run (every send is claimed first, so nothing is sent twice).

BASIL_BRASS_RUN_BUDGET_SECONDS  seconds per run; default 40 on Vercel, unlimited elsewhere; 0 = unlimited.
"""
import os
import threading
import time

_state = threading.local()


def seconds() -> float | None:
    raw = os.environ.get("BASIL_BRASS_RUN_BUDGET_SECONDS")
    if raw is not None and raw.strip() != "":
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        return value if value > 0 else None
    return 40.0 if os.environ.get("VERCEL") else None


def start() -> None:
    s = seconds()
    _state.deadline = (time.monotonic() + s) if s else None


def exhausted() -> bool:
    deadline = getattr(_state, "deadline", None)
    return deadline is not None and time.monotonic() >= deadline
