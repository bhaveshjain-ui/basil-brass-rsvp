"""Resend transport: request shape, allow-list, errors, mode switching. No network."""
import json
import urllib.error

import pytest

from basil_brass.mail import ConfigError, OutgoingMessage, TransportError, get_receiver, get_transport
from basil_brass.mail.config import email_mode, from_address
from basil_brass.mail.inbox import SimulatedInbox
from basil_brass.mail import resend as resend_mod
from basil_brass.db import connect

MSG = OutgoingMessage(to="guest@example.com", subject="[EV-1] Invitation", body="Hello", message_id="<a@b>", in_reply_to="<c@d>")


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def resend_env(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "resend")
    monkeypatch.setenv("BASIL_BRASS_RESEND_API_KEY", "re_test_key")
    monkeypatch.delenv("BASIL_BRASS_RESEND_ALLOWED_TO", raising=False)
    for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"):
        monkeypatch.delenv("BASIL_BRASS_" + k, raising=False)


def test_mode_is_accepted_and_needs_a_key(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_EMAIL_MODE", "resend")
    monkeypatch.delenv("BASIL_BRASS_RESEND_API_KEY", raising=False)
    assert email_mode() == "resend"
    with pytest.raises(ConfigError):
        get_transport()


def test_request_shape(resend_env, monkeypatch):
    seen = {}

    def fake(req, timeout):
        seen["url"], seen["auth"], seen["body"] = req.full_url, req.get_header("Authorization"), json.loads(req.data)
        seen["ua"] = req.get_header("User-agent")
        return FakeResponse(200)

    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", fake)
    t = get_transport()
    assert t.name == "RESEND" and not t.is_simulated
    t.send(MSG)
    assert seen["url"] == "https://api.resend.com/emails" and seen["auth"] == "Bearer re_test_key" and seen["ua"]
    b = seen["body"]
    assert b["to"] == ["guest@example.com"] and b["subject"] == "[EV-1] Invitation" and b["text"] == "Hello"
    assert b["headers"]["Message-ID"] == "<a@b>" and b["headers"]["In-Reply-To"] == "<c@d>"
    assert from_address() == "Basil & Brass <onboarding@resend.dev>"


def test_allow_list_blocks_before_any_request(resend_env, monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_RESEND_ALLOWED_TO", "me@example.com")
    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", lambda *a, **k: pytest.fail("a request was made"))
    with pytest.raises(TransportError):
        get_transport().send(MSG)


def test_api_errors_become_transport_errors(resend_env, monkeypatch):
    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, __import__("io").BytesIO(b'{"message":"only your own address"}'))

    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", boom)
    with pytest.raises(TransportError, match="only your own address"):
        get_transport().send(MSG)
    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("no network")))
    with pytest.raises(TransportError, match="could not be reached"):
        get_transport().send(MSG)


def test_replies_use_the_simulated_inbox_without_imap(resend_env):
    conn = connect()
    try:
        assert isinstance(get_receiver(conn), SimulatedInbox)
    finally:
        conn.close()


def test_rate_limit_429_waits_and_retries(resend_env, monkeypatch):
    calls = []
    sleeps = []

    def flaky(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "2"}, __import__("io").BytesIO(b"{}"))
        return FakeResponse(200)

    monkeypatch.setenv("BASIL_BRASS_RESEND_MIN_INTERVAL", "0")
    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", flaky)
    monkeypatch.setattr(resend_mod.time, "sleep", lambda s: sleeps.append(s))
    get_transport().send(MSG)
    assert len(calls) == 2 and sleeps == [2.0]


def test_gives_up_after_two_retries(resend_env, monkeypatch):
    def always(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, __import__("io").BytesIO(b'{"message":"slow down"}'))

    monkeypatch.setenv("BASIL_BRASS_RESEND_MIN_INTERVAL", "0")
    monkeypatch.setattr(resend_mod.urllib.request, "urlopen", always)
    monkeypatch.setattr(resend_mod.time, "sleep", lambda s: None)
    with pytest.raises(TransportError, match="slow down"):
        get_transport().send(MSG)
