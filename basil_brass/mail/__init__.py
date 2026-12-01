"""Email service: transports (simulated, SMTP), receiver interface (IMAP), templates, reply matching."""
from .base import Receiver, Transport, TransportError
from .config import ConfigError
from .factory import get_receiver, get_transport
from .message import InboundMessage, OutgoingMessage

__all__ = [
    "ConfigError", "InboundMessage", "OutgoingMessage",
    "Receiver", "Transport", "TransportError", "get_receiver", "get_transport",
]
