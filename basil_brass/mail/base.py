"""Interfaces every email backend implements."""
from abc import ABC, abstractmethod

from .message import InboundMessage, OutgoingMessage


class TransportError(Exception):
    """Raised when a message could not be sent."""


class Transport(ABC):
    """Sends email. `name` is stored in email_logs so we know how each email was sent."""

    name: str = "UNKNOWN"
    is_simulated: bool = False

    @abstractmethod
    def send(self, message: OutgoingMessage) -> None:
        """Send one message; raise TransportError (or any exception) on failure."""


class Receiver(ABC):
    """Reads incoming email (guest replies)."""

    name: str = "UNKNOWN"

    @abstractmethod
    def fetch_new(self) -> list[InboundMessage]:
        """Return messages that have not been handled yet."""

    def mark_processed(self, message: InboundMessage) -> None:
        """Tell the mailbox a message was handled (e.g. mark it as read). Optional."""
