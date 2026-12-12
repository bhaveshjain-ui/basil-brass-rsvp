"""Sending and receiving through the Gmail API with Google OAuth 2.0 (BASIL_BRASS_EMAIL_MODE=gmail).

One Google account is the system's mailbox: invitations, reminders and reports are sent from it, and guests' replies
are read from its inbox. Authorisation is a long-lived refresh token created once (scripts/gmail_authorize.py); the
short-lived access token is requested from Google when needed. Plain urllib, no extra dependency.
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from .base import Receiver, Transport, TransportError
from .config import GmailSettings
from .imap import parse_raw_email
from .message import InboundMessage, OutgoingMessage

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
_cache: dict = {"token": None, "expires": 0.0}


def _post_form(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def access_token(s: GmailSettings) -> str:
    if _cache["token"] and time.time() < _cache["expires"] - 60:
        return _cache["token"]
    try:
        data = _post_form(TOKEN_URL, {"client_id": s.client_id, "client_secret": s.client_secret,
                                      "refresh_token": s.refresh_token, "grant_type": "refresh_token"})
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error_description", "")
        except Exception:
            detail = ""
        raise TransportError(f"Google sign-in failed ({exc.code}): {detail or exc.reason}. "
                             "The Gmail authorisation may have been revoked; run scripts/gmail_authorize.py again.") from exc
    except OSError as exc:
        raise TransportError(f"Google could not be reached: {exc}") from exc
    _cache["token"] = data["access_token"]
    _cache["expires"] = time.time() + int(data.get("expires_in", 3600))
    return _cache["token"]


def _call(s: GmailSettings, method: str, path: str, body: dict | None = None, retries: int = 2) -> dict:
    url = API + path
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {access_token(s)}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            if exc.code == 401:
                _cache["token"] = None
            try:
                detail = json.loads(exc.read()).get("error", {}).get("message", "")
            except Exception:
                detail = ""
            raise TransportError(f"Gmail error {exc.code}: {detail or exc.reason}") from exc
        except OSError as exc:
            if attempt < retries:
                time.sleep(1.5)
                continue
            raise TransportError(f"Gmail could not be reached: {exc}") from exc
    raise TransportError("Gmail did not answer.")


class GmailTransport(Transport):
    name = "GMAIL"

    def __init__(self, settings: GmailSettings):
        self.settings = settings

    def send(self, message: OutgoingMessage) -> None:
        mail = EmailMessage()
        mail["To"] = message.to
        mail["Subject"] = message.subject
        mail["Message-ID"] = message.message_id
        if self.settings.from_name:
            mail["From"] = f'{self.settings.from_name} <{self.settings.sender}>' if self.settings.sender else self.settings.from_name
        if message.in_reply_to:
            mail["In-Reply-To"] = message.in_reply_to
            mail["References"] = message.in_reply_to
        mail.set_content(message.body)
        raw = base64.urlsafe_b64encode(mail.as_bytes()).decode()
        _call(self.settings, "POST", "/messages/send", {"raw": raw})


class GmailReceiver(Receiver):
    name = "GMAIL"

    def __init__(self, settings: GmailSettings):
        self.settings = settings

    @classmethod
    def from_env(cls) -> "GmailReceiver":
        return cls(GmailSettings.from_env())

    def fetch_new(self) -> list[InboundMessage]:
        """Unread inbox mail that looks like a reply to us: a subject carrying an [EVENT-ID], or a reply to one of
        our messages. Everything else in the mailbox is left completely alone (not read, not marked)."""
        import re
        q = urllib.parse.quote("in:inbox is:unread -from:me newer_than:30d (subject:RSVP OR subject:Waitlist OR subject:Re)")
        out, page = [], ""
        for _ in range(4):                                   # at most 4 pages of 100 per run
            listing = _call(self.settings, "GET", f"/messages?q={q}&maxResults=100{page}")
            refs = listing.get("messages", [])
            from concurrent.futures import ThreadPoolExecutor

            def check(ref):
                head = _call(self.settings, "GET", f"/messages/{ref['id']}?format=metadata"
                                                   "&metadataHeaders=Subject&metadataHeaders=In-Reply-To")
                h = {x["name"].lower(): x["value"] for x in head.get("payload", {}).get("headers", [])}
                subj = h.get("subject", "")
                ours = "basilbrass" in h.get("in-reply-to", "").lower()
                reply_with_id = re.search(r"\[[^\]]+\]", subj)   # our subjects always carry [EVENT-ID]; clients may drop the "Re:"
                if not (ours or reply_with_id):
                    return None
                msg = _call(self.settings, "GET", f"/messages/{ref['id']}?format=raw")
                raw = base64.urlsafe_b64decode(msg["raw"] + "=" * (-len(msg["raw"]) % 4))
                return parse_raw_email(raw, handle=ref["id"])

            with ThreadPoolExecutor(8) as pool:
                out.extend(m for m in pool.map(check, refs) if m is not None)
            if not listing.get("nextPageToken") or len(out) >= 100:
                break
            page = "&pageToken=" + listing["nextPageToken"]
        return out

    def mark_processed(self, message: InboundMessage) -> None:
        if message.handle:
            _call(self.settings, "POST", f"/messages/{message.handle}/modify", {"removeLabelIds": ["UNREAD"]})
