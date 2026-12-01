"""Real SMTP sending. Only used when BASIL_BRASS_EMAIL_MODE=smtp."""
import smtplib
from email.message import EmailMessage

from .base import Transport, TransportError
from .config import SmtpSettings
from .message import OutgoingMessage


class SmtpTransport(Transport):
    name = "SMTP"

    def __init__(self, settings: SmtpSettings):
        self.settings = settings

    def send(self, message: OutgoingMessage) -> None:
        s = self.settings
        mail = EmailMessage()
        mail["From"] = s.from_address
        mail["To"] = message.to
        mail["Subject"] = message.subject
        mail["Message-ID"] = message.message_id
        if message.in_reply_to:
            mail["In-Reply-To"] = message.in_reply_to
            mail["References"] = message.in_reply_to
        mail.set_content(message.body)
        try:
            client = (smtplib.SMTP_SSL(s.host, s.port, timeout=30) if s.security == "ssl"
                      else smtplib.SMTP(s.host, s.port, timeout=30))
            with client:
                if s.security == "starttls":
                    client.starttls()
                if s.user and s.password:
                    client.login(s.user, s.password)
                client.send_message(mail)
        except (smtplib.SMTPException, OSError) as exc:
            raise TransportError(f"SMTP error: {exc}") from exc
