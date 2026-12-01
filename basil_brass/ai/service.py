"""interpret_reply: the only way a guest reply becomes structured RSVP data.

  clean text -> interpreter -> strict validation -> grounding -> safety rules

Any failure ends in UNCLEAR (never a guess). The one deterministic exception is an explicit
"stop contacting me", which is still honoured when the interpreter fails.
"""
import os

from ..mail.config import ConfigError
from .base import Interpreter
from .claude import DEFAULT_MODEL, ClaudeInterpreter
from .guards import apply_guards, ground, has_explicit_stop
from .rules import RuleBasedInterpreter
from .schema import Interpretation, OutputError, validate_output
from .text import clean_reply


def ai_mode() -> str:
    mode = (os.environ.get("BASIL_BRASS_AI_MODE") or "simulated").strip().lower()
    if mode not in {"simulated", "claude"}:
        raise ConfigError(f'BASIL_BRASS_AI_MODE must be "simulated" or "claude", not "{mode}".')
    return mode


def get_interpreter() -> Interpreter:
    """Development rules by default. Claude only when BASIL_BRASS_AI_MODE=claude (needs ANTHROPIC_API_KEY)."""
    if ai_mode() == "claude":
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise ConfigError("AI mode is \"claude\" but ANTHROPIC_API_KEY is not set.")
        model = (os.environ.get("BASIL_BRASS_AI_MODEL") or DEFAULT_MODEL).strip()
        return ClaudeInterpreter(api_key=key, model=model)
    return RuleBasedInterpreter()


def _failure(interpreter: Interpreter, text: str, error: str, raw=None) -> Interpretation:
    result = Interpretation(intent="UNCLEAR", interpreter=interpreter.name, model=interpreter.model,
                            ok=False, error=error, raw_output=raw, flags=["interpretation_failed"])
    if has_explicit_stop(text):
        result.intent = "STOP"
        result.flags.append("stop_enforced")
    return result


def interpret_reply(body: str, interpreter: Interpreter) -> Interpretation:
    text = clean_reply(body)
    if not text:
        return Interpretation(intent="UNCLEAR", interpreter=interpreter.name, model=interpreter.model,
                              flags=["empty_reply"], notes="The reply had no text of its own.")
    try:
        raw = interpreter.interpret(text)
    except Exception as exc:
        return _failure(interpreter, text, f"{exc.__class__.__name__}: {exc}")
    try:
        clean = validate_output(raw)
    except OutputError as exc:
        return _failure(interpreter, text, f"Invalid interpreter output: {exc}", raw)
    result = Interpretation(**clean, interpreter=interpreter.name, model=interpreter.model, raw_output=raw)
    result = ground(text, result)
    return apply_guards(text, result)
