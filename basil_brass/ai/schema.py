"""The fixed shape of an interpretation, and strict validation of whatever an interpreter returns.

The interpreter (Claude or the development stand-in) only ever reports what the guest SAID:
intent, number of companions, dietary requirements. It never sees or decides capacity or seats.
"""
from dataclasses import dataclass, field
from typing import Any

INTENTS = ("YES", "NO", "UNCLEAR", "STOP")
MAX_PLUS_ONES = 10
MAX_DIETARY_ITEMS = 10
MAX_DIETARY_LEN = 60
MAX_NOTES_LEN = 500
FIELDS = ("intent", "plus_ones", "dietary", "notes")

# JSON Schema sent to Claude as the required output format.
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "plus_ones": {"type": "integer"},
        "dietary": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
    },
    "required": list(FIELDS),
    "additionalProperties": False,
}


class OutputError(ValueError):
    """The interpreter's output does not match the schema."""


@dataclass
class Interpretation:
    intent: str = "UNCLEAR"
    plus_ones: int = 0
    dietary: list[str] = field(default_factory=list)
    notes: str = ""
    interpreter: str = ""
    model: str | None = None
    ok: bool = True                 # False when the interpreter failed or returned invalid output
    error: str | None = None
    flags: list[str] = field(default_factory=list)   # safety rules that changed or checked the result
    raw_output: Any = None          # exactly what the interpreter returned, kept for audit

    def final(self) -> dict:
        return {"intent": self.intent, "plus_ones": self.plus_ones, "dietary": self.dietary, "notes": self.notes}

    def audit(self) -> dict:
        """What is stored in rsvp_responses.ai_result."""
        return {
            "interpreter": self.interpreter, "model": self.model, "valid": self.ok, "error": self.error,
            "raw_output": self.raw_output, "flags": self.flags, "final": self.final(),
        }


def validate_output(raw: Any) -> dict:
    """Strictly check an interpreter's output. Returns a clean dict or raises OutputError."""
    if not isinstance(raw, dict):
        raise OutputError("output is not a JSON object")
    missing = [k for k in FIELDS if k not in raw]
    extra = [k for k in raw if k not in FIELDS]
    if missing:
        raise OutputError("missing field(s): " + ", ".join(missing))
    if extra:
        raise OutputError("unexpected field(s): " + ", ".join(extra))

    intent = raw["intent"]
    if not isinstance(intent, str) or intent not in INTENTS:
        raise OutputError(f"intent must be one of {', '.join(INTENTS)}")

    plus = raw["plus_ones"]
    if isinstance(plus, bool) or not isinstance(plus, int):
        raise OutputError("plus_ones must be a whole number")
    if not 0 <= plus <= MAX_PLUS_ONES:
        raise OutputError(f"plus_ones must be between 0 and {MAX_PLUS_ONES}")

    diet = raw["dietary"]
    if not isinstance(diet, list) or not all(isinstance(d, str) for d in diet):
        raise OutputError("dietary must be a list of strings")
    cleaned, seen = [], set()
    for item in diet:
        item = " ".join(item.split())
        if not item:
            continue
        if len(item) > MAX_DIETARY_LEN:
            raise OutputError("a dietary item is too long")
        if item.lower() not in seen:
            seen.add(item.lower())
            cleaned.append(item)
    if len(cleaned) > MAX_DIETARY_ITEMS:
        raise OutputError("too many dietary items")

    notes = raw["notes"]
    if not isinstance(notes, str):
        raise OutputError("notes must be a string")
    return {"intent": intent, "plus_ones": plus, "dietary": cleaned, "notes": " ".join(notes.split())[:MAX_NOTES_LEN]}
