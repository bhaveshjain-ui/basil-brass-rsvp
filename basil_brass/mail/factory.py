import sqlite3

from .base import Receiver, Transport
from .config import SmtpSettings, email_mode
from .imap import ImapReceiver
from .inbox import SimulatedInbox
from .simulated import SimulatedTransport
from .smtp import SmtpTransport


def get_transport() -> Transport:
    """Simulated by default. Real SMTP only when BASIL_BRASS_EMAIL_MODE=smtp (raises ConfigError if incomplete)."""
    if email_mode() == "smtp":
        return SmtpTransport(SmtpSettings.from_env())
    return SimulatedTransport()


def get_receiver(conn: sqlite3.Connection) -> Receiver:
    """Simulated database inbox by default. Real IMAP only when BASIL_BRASS_EMAIL_MODE=smtp."""
    if email_mode() == "smtp":
        return ImapReceiver.from_env()
    return SimulatedInbox(conn)
