from abc import ABC, abstractmethod


class InterpreterError(Exception):
    """The interpreter could not produce an answer (network error, refusal, bad JSON...)."""


class Interpreter(ABC):
    name: str = "UNKNOWN"
    model: str | None = None

    @abstractmethod
    def interpret(self, text: str) -> dict:
        """Return {"intent", "plus_ones", "dietary", "notes"} for the guest's reply text.

        The result is untrusted: the service validates it strictly before using it.
        """
