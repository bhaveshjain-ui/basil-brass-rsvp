import base64
import json
import urllib.error
import urllib.request

import pytest

from basil_brass.mail import gmail as g
from basil_brass.mail.base import TransportError
from basil_brass.mail.config import ConfigError, GmailSettings
from basil_brass.mail.message import OutgoingMessage


@pytest.fixture
def settings(monkeypatch):
    for k, v in {"CLIENT_ID": "cid", "CLIENT_SECRET": "sec", "REFRESH_TOKEN": "rt", "ADDRESS": "me@example.com"}.items():
        monkeypatch.setenv(f"BASIL_BRASS_GMAIL_{k}", v)
    g._cache.update(token=None, expires=0.0)
    return GmailSettings.from_env()


class Resp:
    def __init__(self, data): self.data = json.dumps(data).encode()
    def read(self): return self.data
    def __enter__(self): return self
    def __exit__(self, *a): return False


def fake(routes, seen):
    def urlopen(req, timeout=0):
        seen.append((req.get_method(), req.full_url, req.data))
        for key, val in routes.items():
            if key in req.full_url:
                return Resp(val() if callable(val) else val)
        raise AssertionError(req.full_url)
    return urlopen


def test_missing_settings(monkeypatch):
    monkeypatch.delenv("BASIL_BRASS_GMAIL_CLIENT_ID", raising=False)
    with pytest.raises(ConfigError):
        GmailSettings.from_env()


def test_send_refreshes_token_then_posts_raw_mail(settings, monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "urlopen", fake({"oauth2": {"access_token": "AT", "expires_in": 3600}, "messages/send": {"id": "1"}}, seen))
    g.GmailTransport(settings).send(OutgoingMessage(to="a@b.com", subject="[EV-1] Hi", body="hello", message_id="<x@y>", in_reply_to="<p@q>"))
    assert "refresh_token" in seen[0][2].decode()
    raw = base64.urlsafe_b64decode(json.loads(seen[1][2])["raw"]).decode()
    assert "To: a@b.com" in raw and "Subject: [EV-1] Hi" in raw and "In-Reply-To: <p@q>" in raw


def test_token_is_reused(settings, monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "urlopen", fake({"oauth2": {"access_token": "AT", "expires_in": 3600}, "messages/send": {}}, seen))
    t = g.GmailTransport(settings)
    for _ in range(3):
        t.send(OutgoingMessage(to="a@b.com", subject="s", body="b", message_id="<1@2>"))
    assert sum("oauth2" in u for _, u, _ in seen) == 1


def test_receiver_only_takes_replies_and_marks_read(settings, monkeypatch):
    raw = base64.urlsafe_b64encode(b"From: Guest <guest@x.com>\r\nSubject: Re: [EV-1] RSVP\r\nMessage-ID: <r1@x>\r\n\r\nYes!").decode()
    heads = {"m1": "[EV-1] RSVP Confirmation", "m2": "Newsletter without id", "m3": "Lunch?"}
    seen = []

    def urlopen(req, timeout=0):
        url = req.full_url; seen.append((req.get_method(), url))
        if "oauth2" in url: return Resp({"access_token": "AT", "expires_in": 3600})
        if "/messages?q=" in url: return Resp({"messages": [{"id": i} for i in heads]})
        if "format=metadata" in url:
            mid = url.split("/messages/")[1].split("?")[0]
            hs = [{"name": "Subject", "value": heads[mid]}]
            if mid == "m3": hs.append({"name": "In-Reply-To", "value": "<abc@basilbrass.local>"})
            return Resp({"payload": {"headers": hs}})
        if "format=raw" in url: return Resp({"raw": raw})
        return Resp({})
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    r = g.GmailReceiver(settings)
    got = r.fetch_new()
    assert [m.handle for m in got] == ["m1", "m3"] and "Yes!" in got[0].body
    r.mark_processed(got[0])
    assert ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/m1/modify") in seen


def test_revoked_token_gives_clear_error(settings, monkeypatch):
    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, __import__("io").BytesIO(b'{"error_description":"Token has been expired or revoked."}'))
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(TransportError, match="revoked"):
        g.GmailTransport(settings).send(OutgoingMessage(to="a@b.com", subject="s", body="b", message_id="<1@2>"))
