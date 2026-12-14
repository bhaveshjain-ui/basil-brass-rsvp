"""Deterministic safety rules applied AFTER the interpreter, so the AI can never talk its way past them.

  grounding   plus-ones and dietary items must be backed by words in the reply, otherwise they are removed
  stop        an explicit "stop contacting me" is always STOP
  decline     an explicit "I can't come" is never turned into YES
  tentative   hesitation ("maybe", "let me check") is never turned into YES
  evidence    YES needs some affirmative wording ("I'm vegan" alone does not confirm attendance)

Every rule that fires is recorded in Interpretation.flags.
"""
import re

from .schema import Interpretation
from .text import (DECLINE_RE, INJECTION_RE, MAYBE_RE, NO_CUE_RE, PLUS_CUE_RE, REVERSAL_RE, STOP_RE, YES_RE,
                   strip_matches)

# Words too generic to prove that a dietary item was actually mentioned.
_GENERIC = {"free", "allergy", "allergic", "allergies", "intolerant", "intolerance", "diet", "dietary",
            "requirement", "restriction", "only", "food", "meal", "preference"}


def _dietary_grounded(item: str, text: str) -> bool:
    low = text.lower()
    words = [w for w in re.findall(r"[a-z]+", item.lower()) if w not in _GENERIC and len(w) >= 3]
    return any(w[:3] in low or any(a in low for a in _ALIASES.get(w[:3], ())) for w in words) if words else False


# The same requirement written in Hindi / Marathi (English letters or Devanagari), keyed by the first
# three letters of the English label's word.
_ALIASES = {
    "veg": ("shakahari", "shaakahari", "sakahari", "शाकाहारी", "शाकाहार"),
    "non": ("masahari", "maasahari", "मांसाहारी"),
}


def ground(text: str, interp: Interpretation) -> Interpretation:
    if interp.plus_ones > 0 and not PLUS_CUE_RE.search(text):
        interp.plus_ones = 0
        interp.flags.append("plus_ones_ungrounded")
    kept = [d for d in interp.dietary if _dietary_grounded(d, text)]
    if len(kept) != len(interp.dietary):
        interp.flags.append("dietary_ungrounded_removed")
        interp.dietary = kept
    return interp


def has_explicit_stop(text: str) -> bool:
    return bool(STOP_RE.search(text))


def apply_guards(text: str, interp: Interpretation) -> Interpretation:
    flags = interp.flags

    if not has_explicit_stop(text):
        if INJECTION_RE.search(text):
            # an instruction aimed at the system: never trusted, nothing in the reply is used
            flags.append("instruction_in_reply")
            interp.intent, interp.plus_ones, interp.dietary = "UNCLEAR", 0, []
            return interp
        rev = REVERSAL_RE.search(text)
        if rev and interp.intent in ("YES", "NO", "UNCLEAR"):
            dec = DECLINE_RE.search(text, rev.start())
            if dec and not YES_RE.search(text[rev.end():]):
                # "Yes. Actually no, I can't make it": the last thing they said wins
                flags.append("reversed_to_decline")
                interp.intent, interp.plus_ones = "NO", 0
                return interp
        if interp.intent in ("YES", "NO") and REVERSAL_RE.search(text) and YES_RE.search(text):
            flags.append("contradictory_reply")
            interp.intent, interp.plus_ones = "UNCLEAR", 0
            return interp

    if has_explicit_stop(text):
        if interp.intent != "STOP":
            flags.append("stop_enforced")
        interp.intent = "STOP"
    elif interp.intent == "STOP":
        flags.append("stop_from_interpreter")  # trusted: wrongly contacting someone who asked to stop is worse

    elif DECLINE_RE.search(text):
        remainder = strip_matches(text, DECLINE_RE)
        yes_evidence = bool(YES_RE.search(remainder))
        tentative = bool(MAYBE_RE.search(remainder))
        if yes_evidence and interp.intent in ("YES", "NO", "UNCLEAR"):
            if interp.intent != "UNCLEAR":
                flags.append("contradictory_reply")
            interp.intent = "UNCLEAR"
        elif tentative and interp.intent != "NO":
            interp.intent = "UNCLEAR"
            flags.append("tentative_with_decline")
        elif interp.intent != "NO":
            flags.append("decline_enforced")
            interp.intent = "NO"

    elif interp.intent == "YES":
        if MAYBE_RE.search(text):
            interp.intent = "UNCLEAR"
            flags.append("tentative_reply")
        elif not YES_RE.search(text):
            interp.intent = "UNCLEAR"
            flags.append("yes_without_evidence")

    elif interp.intent == "NO" and not NO_CUE_RE.search(text):
        interp.intent = "UNCLEAR"
        flags.append("no_without_evidence")

    if interp.intent in ("NO", "STOP"):
        interp.plus_ones = 0
    return interp
