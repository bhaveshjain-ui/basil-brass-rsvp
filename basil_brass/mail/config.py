"""Email settings, all read from environment variables (nothing is hard-coded).

BASIL_BRASS_EMAIL_MODE     simulated (default) | smtp | resend | gmail
BASIL_BRASS_FROM_ADDRESS   sender address (smtp mode: defaults to the SMTP user)
BASIL_BRASS_SIM_FAIL       simulated mode only: comma-separated addresses that should fail (for testing)

Resend (sending): BASIL_BRASS_RESEND_API_KEY, BASIL_BRASS_FROM_ADDRESS (default: Basil & Brass <onboarding@resend.dev>),
                  BASIL_BRASS_RESEND_ALLOWED_TO (optional comma-separated list; anyone else is refused before sending)
Gmail (send + receive, Google OAuth): BASIL_BRASS_GMAIL_CLIENT_ID, _CLIENT_SECRET, _REFRESH_TOKEN, optional
                  BASIL_BRASS_GMAIL_ADDRESS (the account) and BASIL_BRASS_GMAIL_FROM_NAME
SMTP (sending):   BASIL_BRASS_SMTP_HOST, _PORT (587), _USER, _PASSWORD, _SECURITY (starttls | ssl | none)
IMAP (receiving): BASIL_BRASS_IMAP_HOST, _PORT (993), _USER, _PASSWORD, _FOLDER (INBOX)
"""
import os
from dataclasses import dataclass

DEFAULT_FROM = "rsvp@basilbrass.local"


class ConfigError(Exception):
    """Email settings are missing or invalid."""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(f"BASIL_BRASS_{name}")
    return value.strip() if value and value.strip() else default


def email_mode() -> str:
    mode = (_env("EMAIL_MODE", "simulated") or "simulated").lower()
    if mode not in {"simulated", "smtp", "resend", "gmail"}:
        raise ConfigError(f'BASIL_BRASS_EMAIL_MODE must be "simulated", "smtp", "resend" or "gmail", not "{mode}".')
    return mode


def sim_fail_addresses() -> set[str]:
    raw = _env("SIM_FAIL", "") or ""
    return {a.strip().lower() for a in raw.split(",") if a.strip()}


@dataclass
class SmtpSettings:
    host: str
    port: int
    user: str | None
    password: str | None
    security: str
    from_address: str

    @classmethod
    def from_env(cls) -> "SmtpSettings":
        host = _env("SMTP_HOST")
        user = _env("SMTP_USER")
        from_address = _env("FROM_ADDRESS", user)
        missing = [n for n, v in [("BASIL_BRASS_SMTP_HOST", host),
                                  ("BASIL_BRASS_FROM_ADDRESS (or BASIL_BRASS_SMTP_USER)", from_address)] if not v]
        if missing:
            raise ConfigError("SMTP mode is selected but these settings are missing: " + ", ".join(missing) + ".")
        security = (_env("SMTP_SECURITY", "starttls") or "starttls").lower()
        if security not in {"starttls", "ssl", "none"}:
            raise ConfigError('BASIL_BRASS_SMTP_SECURITY must be "starttls", "ssl" or "none".')
        try:
            port = int(_env("SMTP_PORT", "465" if security == "ssl" else "587"))
        except ValueError:
            raise ConfigError("BASIL_BRASS_SMTP_PORT must be a number.") from None
        return cls(host, port, user, _env("SMTP_PASSWORD"), security, from_address)


DEFAULT_RESEND_FROM = "Basil & Brass <onboarding@resend.dev>"


@dataclass
class ResendSettings:
    api_key: str
    from_address: str
    allowed_to: set[str] | None   # None = no restriction

    @classmethod
    def from_env(cls) -> "ResendSettings":
        key = _env("RESEND_API_KEY")
        if not key:
            raise ConfigError("Resend mode is selected but BASIL_BRASS_RESEND_API_KEY is missing.")
        raw = _env("RESEND_ALLOWED_TO")
        allowed = {a.strip().lower() for a in raw.split(",") if a.strip()} if raw else None
        return cls(key, _env("FROM_ADDRESS", DEFAULT_RESEND_FROM), allowed)


@dataclass
class GmailSettings:
    client_id: str
    client_secret: str
    refresh_token: str
    sender: str | None
    from_name: str | None

    @classmethod
    def from_env(cls) -> "GmailSettings":
        cid, secret, token = _env("GMAIL_CLIENT_ID"), _env("GMAIL_CLIENT_SECRET"), _env("GMAIL_REFRESH_TOKEN")
        missing = [n for n, v in [("BASIL_BRASS_GMAIL_CLIENT_ID", cid), ("BASIL_BRASS_GMAIL_CLIENT_SECRET", secret),
                                  ("BASIL_BRASS_GMAIL_REFRESH_TOKEN", token)] if not v]
        if missing:
            raise ConfigError("Gmail mode is selected but these settings are missing: " + ", ".join(missing) + ".")
        return cls(cid, secret, token, _env("GMAIL_ADDRESS"), _env("GMAIL_FROM_NAME", "Basil & Brass Events"))


@dataclass
class ImapSettings:
    host: str
    port: int
    user: str
    password: str
    folder: str

    @classmethod
    def from_env(cls) -> "ImapSettings":
        host, user, password = _env("IMAP_HOST"), _env("IMAP_USER"), _env("IMAP_PASSWORD")
        missing = [n for n, v in [("BASIL_BRASS_IMAP_HOST", host), ("BASIL_BRASS_IMAP_USER", user),
                                  ("BASIL_BRASS_IMAP_PASSWORD", password)] if not v]
        if missing:
            raise ConfigError("IMAP settings are missing: " + ", ".join(missing) + ".")
        try:
            port = int(_env("IMAP_PORT", "993"))
        except ValueError:
            raise ConfigError("BASIL_BRASS_IMAP_PORT must be a number.") from None
        return cls(host, port, user, password, _env("IMAP_FOLDER", "INBOX"))


def from_address() -> str:
    """The From address used on outgoing mail in the current mode."""
    if email_mode() == "smtp":
        return SmtpSettings.from_env().from_address
    if email_mode() == "resend":
        return ResendSettings.from_env().from_address
    if email_mode() == "gmail":
        g = GmailSettings.from_env()
        return f"{g.from_name} <{g.sender}>" if g.sender else (g.from_name or "")
    return _env("FROM_ADDRESS", DEFAULT_FROM)
