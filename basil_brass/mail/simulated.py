"""Development transport: nothing leaves this machine.

The outgoing email itself is recorded in the email_logs table by the invitation
service (with transport = SIMULATED), which is where you inspect it.
Addresses listed in BASIL_BRASS_SIM_FAIL are made to fail so error handling can be tried out.
"""
from .base import Transport, TransportError
from .config import sim_fail_addresses
from .message import OutgoingMessage


class SimulatedTransport(Transport):
    name = "SIMULATED"
    is_simulated = True

    def __init__(self, fail_addresses: set[str] | None = None):
        self.fail_addresses = {a.lower() for a in (fail_addresses or set())} | sim_fail_addresses()

    def send(self, message: OutgoingMessage) -> None:
        if message.to.lower() in self.fail_addresses:
            raise TransportError(f"Simulated delivery failure for {message.to}")
