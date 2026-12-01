"""Check a THROW-AWAY mailbox before the real-email test. Sends nothing to anyone but that mailbox itself.

    python -m scripts.check_mailbox              checks the login for sending and for reading
    python -m scripts.check_mailbox --send-test  also sends ONE email to the mailbox itself and finds it again

It asks for the address and the (app) password; the password is typed hidden and is never printed or saved.
It reads the mailbox without marking anything as read. At the end it prints the settings to copy into PowerShell.
"""
import argparse
import getpass
import imaplib
import secrets
import smtplib
import sys
import time

from basil_brass.mail.config import ImapSettings, SmtpSettings
from basil_brass.mail.imap import parse_raw_email
from basil_brass.mail.message import OutgoingMessage
from basil_brass.mail.smtp import SmtpTransport
from basil_brass.mail.templates import new_message_id

# Common defaults; if one does not work, check your provider's help page for its SMTP/IMAP server names.
PRESETS = {
    "gmail.com": ("smtp.gmail.com", 587, "starttls", "imap.gmail.com", 993),
    "googlemail.com": ("smtp.gmail.com", 587, "starttls", "imap.gmail.com", 993),
    "outlook.com": ("smtp-mail.outlook.com", 587, "starttls", "outlook.office365.com", 993),
    "hotmail.com": ("smtp-mail.outlook.com", 587, "starttls", "outlook.office365.com", 993),
    "live.com": ("smtp-mail.outlook.com", 587, "starttls", "outlook.office365.com", 993),
    "yahoo.com": ("smtp.mail.yahoo.com", 587, "starttls", "imap.mail.yahoo.com", 993),
}

APP_PASSWORD_HINT = ("The login was refused. Most providers need an APP PASSWORD (not your normal password), "
                     "and that usually requires 2-step verification to be switched on. Check your provider's help page.")


def guess_servers(address: str):
    return PRESETS.get(address.rsplit("@", 1)[-1].lower())


def check_smtp(host, port, security, user, password) -> tuple[bool, str]:
    """Log in to the sending server (nothing is sent)."""
    try:
        client = smtplib.SMTP_SSL(host, port, timeout=30) if security == "ssl" else smtplib.SMTP(host, port, timeout=30)
        with client:
            if security == "starttls":
                client.starttls()
            if user and password:
                client.login(user, password)
        return True, f"Sending server {host}:{port} accepted the login."
    except smtplib.SMTPAuthenticationError:
        return False, APP_PASSWORD_HINT
    except (smtplib.SMTPException, OSError) as exc:
        return False, f"Could not use the sending server {host}:{port}: {exc}"


TEST_SUBJECT = "[TEST] Basil & Brass mailbox check"


def _count(data) -> int:
    return len(data[0].split()) if data and data[0] else 0


def check_imap(host, port, user, password) -> tuple[bool, str, int, int]:
    """Log in to the reading server and count UNREAD messages, without changing anything (read-only).

    Returns (ok, text, unread messages that are NOT ours, unread test emails left by earlier runs of this check).
    """
    try:
        conn = imaplib.IMAP4_SSL(host, port)
        try:
            conn.login(user, password)
            conn.select("INBOX", readonly=True)
            status, data = conn.search(None, "UNSEEN")
            total = _count(data) if status == "OK" else 0
            status, data = conn.search(None, "UNSEEN", "SUBJECT", f'"{TEST_SUBJECT}"')
            own = _count(data) if status == "OK" else 0
        finally:
            try:
                conn.logout()
            except Exception:
                pass
        others = max(total - own, 0)
        return True, f"Reading server {host}:{port} accepted the login ({others} unread message(s) of other kinds in the inbox).", others, own
    except imaplib.IMAP4.error:
        return False, APP_PASSWORD_HINT + " (Also check that IMAP access is switched on in the mailbox settings.)", 0, 0
    except OSError as exc:
        return False, f"Could not use the reading server {host}:{port}: {exc}", 0, 0


def round_trip(smtp: SmtpSettings, imap: ImapSettings, wait: float = 90, poll: float = 5) -> tuple[bool, str]:
    """Send one email to the mailbox itself and find it again by a unique word in its subject."""
    token = "check-" + secrets.token_hex(4)
    subject = f"{TEST_SUBJECT} {token}"
    message = OutgoingMessage(to=smtp.from_address, subject=subject,
                              body="This is a test message from Basil & Brass. You can delete it.",
                              message_id=new_message_id(smtp.from_address))
    try:
        SmtpTransport(smtp).send(message)
    except Exception as exc:
        return False, f"The test email could not be sent: {exc}"
    started = time.time()
    while True:
        try:
            conn = imaplib.IMAP4_SSL(imap.host, imap.port)
            try:
                conn.login(imap.user, imap.password)
                conn.select(imap.folder, readonly=True)
                status, data = conn.search(None, "SUBJECT", f'"{token}"')
                ids = data[0].split() if status == "OK" and data and data[0] else []
                for uid in ids:
                    status, parts = conn.fetch(uid, "(BODY.PEEK[])")
                    if status == "OK" and parts and isinstance(parts[0], tuple):
                        got = parse_raw_email(parts[0][1])
                        if token in got.subject:
                            return True, (f"Round trip works: the test email was sent and found again after "
                                          f"{time.time() - started:.0f} s (subject kept intact).")
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except (imaplib.IMAP4.error, OSError) as exc:
            return False, f"Could not read the mailbox to find the test email: {exc}"
        if time.time() - started >= wait:
            return False, ("The test email was sent but did not appear within the time limit. Look in the mailbox "
                           "(and its spam folder) yourself; it may just be slow.")
        time.sleep(poll)


def env_lines(address, smtp_host, smtp_port, security, imap_host, imap_port) -> list[str]:
    return [
        '$env:BASIL_BRASS_EMAIL_MODE = "smtp"',
        f'$env:BASIL_BRASS_FROM_ADDRESS = "{address}"',
        f'$env:BASIL_BRASS_SMTP_HOST = "{smtp_host}"',
        f'$env:BASIL_BRASS_SMTP_PORT = "{smtp_port}"',
        f'$env:BASIL_BRASS_SMTP_SECURITY = "{security}"',
        f'$env:BASIL_BRASS_SMTP_USER = "{address}"',
        "$env:BASIL_BRASS_SMTP_PASSWORD = 'PASTE-THE-APP-PASSWORD-HERE'",
        f'$env:BASIL_BRASS_IMAP_HOST = "{imap_host}"',
        f'$env:BASIL_BRASS_IMAP_PORT = "{imap_port}"',
        f'$env:BASIL_BRASS_IMAP_USER = "{address}"',
        "$env:BASIL_BRASS_IMAP_PASSWORD = 'PASTE-THE-APP-PASSWORD-HERE'",
        '$env:BASIL_BRASS_SCHEDULER_SMTP = "on"',
        '$env:BASIL_BRASS_SCHEDULER_INTERVAL = "15"',
    ]


def main(argv=None, ask=input, secret=getpass.getpass, wait: float = 90, poll: float = 5) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--send-test", action="store_true", help="send one email to the mailbox itself and find it again")
    args = parser.parse_args(argv)

    address = ask("Address of the THROW-AWAY mailbox the system will send from and read: ").strip()
    if "@" not in address:
        print("That does not look like an email address.")
        return 1
    servers = guess_servers(address)
    if servers:
        smtp_host, smtp_port, security, imap_host, imap_port = servers
        print(f"Using the usual servers for {address.rsplit('@', 1)[-1]}: send via {smtp_host}, read via {imap_host}.")
    else:
        smtp_host = ask("Sending (SMTP) server name: ").strip()
        smtp_port = int(ask("Sending port [587]: ").strip() or 587)
        security = (ask("Security: starttls or ssl [starttls]: ").strip() or "starttls").lower()
        imap_host = ask("Reading (IMAP) server name: ").strip()
        imap_port = int(ask("Reading port [993]: ").strip() or 993)
    password = secret("App password for that mailbox (typing is hidden): ").strip()
    if not password:
        print("No password entered.")
        return 1

    print()
    problems = 0
    ok, text = check_smtp(smtp_host, smtp_port, security, address, password)
    print(("OK       " if ok else "PROBLEM  ") + text)
    problems += not ok
    ok, text, others, own = check_imap(imap_host, imap_port, address, password)
    print(("OK       " if ok else "PROBLEM  ") + text)
    problems += not ok
    if ok and others:
        print(f"PROBLEM  This mailbox already has {others} unread message(s). The system reads and marks as read EVERY unread "
              "message in it, so use a mailbox that is empty or brand new.")
        problems += 1
    leftovers = own
    if ok and own:
        print(f"WARNING  {own} unread test email(s) from an earlier run of this check are in the mailbox. They do not fail the check, "
              "but delete them before you start the app (otherwise the app lists them as unrelated mail).")
    if args.send_test and not problems:
        ok, text = round_trip(SmtpSettings(smtp_host, smtp_port, address, password, security, address),
                              ImapSettings(imap_host, imap_port, address, password, "INBOX"), wait=wait, poll=poll)
        print(("OK       " if ok else "PROBLEM  ") + text)
        problems += not ok
        leftovers += 1 if ok else 0
    elif args.send_test:
        print("SKIPPED  The send test was skipped because of the problems above.")

    print()
    if problems:
        print("Fix the problems above and run this again before starting the real-email test.")
        return 2
    print("The mailbox is ready. Copy these lines into the PowerShell window you will start the app from, "
          "replacing the two password placeholders with the app password (keep the single quotes; type the "
          "password without spaces):\n")
    print("\n".join(env_lines(address, smtp_host, smtp_port, security, imap_host, imap_port)))
    if leftovers:
        print("\nIMPORTANT: open the mailbox now and DELETE the test email(s) with the subject "
              f"\"{TEST_SUBJECT} ...\". The app reads every unread message, so a leftover test email would show up as unrelated mail.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
