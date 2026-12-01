"""Real sending through the Resend HTTPS API (https://resend.com). Only used when BASIL_BRASS_EMAIL_MODE=resend.

No extra dependency: plain urllib. Replies are not read by this module (Resend inbound needs a verified domain);
in resend mode guest replies still arrive through the simulated inbox, or through IMAP if IMAP settings are present.
"""
import json
import urllib.error
import urllib.request

from .base import Transport, TransportError
from .config import ResendSettings
from .message import OutgoingMessage

API_URL = "https://api.resend.com/emails"


class ResendTransport(Transport):
    name = "RESEND"

    def __init__(self, settings: ResendSettings):
        self.settings = settings

    def send(self, message: OutgoingMessage) -> None:
        s = self.settings
        if s.allowed_to is not None and message.to.strip().lower() not in s.allowed_to:
            # safety net while testing: nothing leaves the building for an address that is not on the list
            raise TransportError(f"{message.to} is not in BASIL_BRASS_RESEND_ALLOWED_TO; nothing was sent.")
        headers = {"Message-ID": message.message_id}
        if message.in_reply_to:
            headers["In-Reply-To"] = message.in_reply_to
            headers["References"] = message.in_reply_to
        payload = {"from": s.from_address, "to": [message.to], "subject": message.subject,
                   "text": message.body, "headers": headers}
        req = urllib.request.Request(
            API_URL, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json",
                     "User-Agent": "basil-brass-rsvp/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status not in (200, 201, 202):
                    raise TransportError(f"Resend answered HTTP {resp.status}.")
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("message", "")
            except Exception:
                detail = ""
            raise TransportError(f"Resend error {exc.code}: {detail or exc.reason}") from exc
        except OSError as exc:
            raise TransportError(f"Resend could not be reached: {exc}") from exc
