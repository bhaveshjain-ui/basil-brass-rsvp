import sqlite3

from .base import Receiver, Transport
from .config import ConfigError, GmailSettings, ResendSettings, SmtpSettings, email_mode
from .gmail import GmailReceiver, GmailTransport
from .imap import ImapReceiver
from .inbox import SimulatedInbox
from .resend import ResendTransport
from .simulated import SimulatedTransport
from .smtp import SmtpTransport


def get_transport() -> Transport:
    """Simulated by default. Real SMTP only when BASIL_BRASS_EMAIL_MODE=smtp (raises ConfigError if incomplete)."""
    if email_mode() == "smtp":
        return SmtpTransport(SmtpSettings.from_env())
    if email_mode() == "resend":
        return ResendTransport(ResendSettings.from_env())
    if email_mode() == "gmail":
        return GmailTransport(GmailSettings.from_env())
    return SimulatedTransport()


def get_receiver(conn: sqlite3.Connection) -> Receiver:
    """Simulated database inbox by default. Real IMAP only when BASIL_BRASS_EMAIL_MODE=smtp."""
    if email_mode() == "smtp":
        return ImapReceiver.from_env()
    if email_mode() == "gmail":
        return GmailReceiver.from_env()
    if email_mode() == "resend":
        try:
            return ImapReceiver.from_env()      # real replies, if a mailbox is configured
        except ConfigError:
            return SimulatedInbox(conn)         # otherwise replies are pasted in on the dashboard
    return SimulatedInbox(conn)
