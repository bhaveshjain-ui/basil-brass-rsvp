import imaplib
import smtplib

import pytest

from scripts import check_mailbox as cm


class FakeSMTP:
    refuse = False
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, pw):
        if FakeSMTP.refuse:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        FakeSMTP.logged_in = (user, pw)

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)
        # the "mailbox" receives it
        FakeIMAP.mailbox.append(msg.as_bytes())


class FakeIMAP:
    mailbox = []
    unseen = 0
    refuse = False
    delay_polls = 0
    stored = []

    def __init__(self, host, port):
        self.polls = 0

    def login(self, user, pw):
        if FakeIMAP.refuse:
            raise imaplib.IMAP4.error("login failed")

    def select(self, folder, readonly=False):
        assert readonly is True                       # the check must never change anything in the mailbox
        return "OK", [b"1"]

    own_unseen = 0

    def search(self, charset, *criteria):
        if criteria == ("UNSEEN",):
            return "OK", [b" ".join(b"%d" % i for i in range(1, FakeIMAP.unseen + FakeIMAP.own_unseen + 1))]
        if criteria[:3] == ("UNSEEN", "SUBJECT", '"[TEST] Basil & Brass mailbox check"'):
            return "OK", [b" ".join(b"%d" % i for i in range(1, FakeIMAP.own_unseen + 1))]
        FakeIMAP.searches = getattr(FakeIMAP, "searches", 0) + 1
        if FakeIMAP.searches <= FakeIMAP.delay_polls or not FakeIMAP.mailbox:
            return "OK", [b""]
        return "OK", [b"1"]

    def fetch(self, uid, spec):
        assert spec == "(BODY.PEEK[])"
        return "OK", [(b"1 (RFC822)", FakeIMAP.mailbox[-1]), b")"]

    def store(self, *a):                              # reading must never mark anything as read
        raise AssertionError("the check must not change flags")

    def logout(self):
        pass


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    FakeSMTP.refuse = False
    FakeSMTP.sent = []
    FakeIMAP.mailbox, FakeIMAP.unseen, FakeIMAP.refuse, FakeIMAP.delay_polls, FakeIMAP.searches = [], 0, False, 0, 0
    FakeIMAP.own_unseen = 0
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)


def run(answers, password="s3cret-app-pw", args=()):
    it = iter(answers)
    return cm.main(list(args), ask=lambda prompt: next(it), secret=lambda prompt: password, wait=0.3, poll=0)


def test_known_provider_is_recognised_and_the_settings_are_printed_without_the_password(capsys):
    code = run(["thro@gmail.com"])
    out = capsys.readouterr().out
    assert code == 0
    assert "smtp.gmail.com" in out and "imap.gmail.com" in out
    assert '$env:BASIL_BRASS_EMAIL_MODE = "smtp"' in out and '$env:BASIL_BRASS_SCHEDULER_SMTP = "on"' in out
    assert "PASTE-THE-APP-PASSWORD-HERE" in out and "s3cret-app-pw" not in out          # the password is never shown


def test_unknown_provider_asks_for_the_server_names(capsys):
    code = run(["me@company.example", "smtp.company.example", "465", "ssl", "imap.company.example", "993"])
    out = capsys.readouterr().out
    assert code == 0 and 'BASIL_BRASS_SMTP_HOST = "smtp.company.example"' in out and 'SECURITY = "ssl"' in out


def test_wrong_password_gets_a_plain_hint(capsys):
    FakeSMTP.refuse = True
    code = run(["thro@gmail.com"])
    out = capsys.readouterr().out
    assert code == 2 and "PROBLEM" in out and "APP PASSWORD" in out and "s3cret-app-pw" not in out


def test_reading_login_failure_is_reported(capsys):
    FakeIMAP.refuse = True
    code = run(["thro@gmail.com"])
    assert code == 2 and "IMAP access is switched on" in capsys.readouterr().out


def test_a_mailbox_with_unread_mail_is_warned_about(capsys):
    FakeIMAP.unseen = 4
    code = run(["thro@gmail.com"])
    out = capsys.readouterr().out
    assert code == 2 and "4 unread" in out and "EVERY unread" in out


def test_send_test_finds_its_own_message_without_touching_the_mailbox(capsys):
    code = run(["thro@gmail.com"], args=["--send-test"])
    out = capsys.readouterr().out
    assert code == 0 and "Round trip works" in out
    [msg] = FakeSMTP.sent
    assert msg["To"] == "thro@gmail.com" and msg["Subject"].startswith("[TEST] Basil & Brass mailbox check check-")


def test_send_test_waits_for_a_slow_message(capsys):
    FakeIMAP.delay_polls = 2
    code = run(["thro@gmail.com"], args=["--send-test"])
    assert code == 0 and "Round trip works" in capsys.readouterr().out


def test_send_test_reports_a_message_that_never_arrives(capsys, monkeypatch):
    monkeypatch.setattr(FakeSMTP, "send_message", lambda self, msg: FakeSMTP.sent.append(msg))   # accepted but never delivered
    code = run(["thro@gmail.com"], args=["--send-test"])
    assert code == 2 and "did not appear" in capsys.readouterr().out


def test_send_test_is_skipped_when_the_login_already_failed(capsys):
    FakeSMTP.refuse = True
    code = run(["thro@gmail.com"], args=["--send-test"])
    assert code == 2 and "SKIPPED" in capsys.readouterr().out and FakeSMTP.sent == []


def test_a_bad_address_stops_early(capsys):
    assert run(["not-an-address"]) == 1


def test_empty_password_stops_early(capsys):
    assert run(["thro@gmail.com"], password="  ") == 1


def test_leftover_test_emails_from_an_earlier_run_do_not_fail_a_rerun_but_must_be_deleted(capsys):
    FakeIMAP.own_unseen = 1                         # the test email from the previous run is still unread
    code = run(["thro@gmail.com"])
    out = capsys.readouterr().out
    assert code == 0 and "WARNING" in out and "earlier run" in out and "DELETE the test email" in out


def test_after_a_successful_send_test_the_user_is_told_to_delete_the_test_email(capsys):
    code = run(["thro@gmail.com"], args=["--send-test"])
    out = capsys.readouterr().out
    assert code == 0 and "IMPORTANT: open the mailbox now and DELETE" in out


def test_real_unread_mail_is_still_a_problem_even_when_a_test_email_is_also_there(capsys):
    FakeIMAP.unseen, FakeIMAP.own_unseen = 2, 1
    code = run(["thro@gmail.com"])
    assert code == 2 and "already has 2 unread" in capsys.readouterr().out


def test_password_placeholders_are_single_quoted_so_powershell_does_not_expand_symbols(capsys):
    run(["thro@gmail.com"])
    out = capsys.readouterr().out
    assert "$env:BASIL_BRASS_SMTP_PASSWORD = 'PASTE-THE-APP-PASSWORD-HERE'" in out
    assert "$env:BASIL_BRASS_IMAP_PASSWORD = 'PASTE-THE-APP-PASSWORD-HERE'" in out
