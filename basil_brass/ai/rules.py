"""Development stand-in for Claude: simple keyword rules, no network, no cost.

This is the DEFAULT interpreter so the system runs without an API key. It is deliberately
modest; real replies should be read by Claude (BASIL_BRASS_AI_MODE=claude).
"""
import re

from .base import Interpreter
from .text import DECLINE_RE, MAYBE_RE, NUMBER_WORDS, STOP_RE, YES_RE, strip_matches

_SINGULAR = ("wife|husband|spouse|partner|girlfriend|boyfriend|fianc[ée]e?|son|daughter|friend|colleague|"
             "kid|child|mother|father|mom|dad|sister|brother|date|companion|"
             "patni|biwi|bivi|pati|shauhar|beta|beti|dost|bayko|navra|mulga|mulgi|"
             "bhai|bhaiya|behen|behan|bahen|didi|bhabhi|papa|mummy|aai|baba")   # Hindi / Marathi in English letters
_PLURAL = ("guests|people|persons|friends|colleagues|kids|children|others|family members|members|relatives|"
           "team mates|teammates|bachche|bacche|bachhe|dost log")
_NUM = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"

_COUNTED = re.compile(rf"\b{_NUM}\s+(?:more\s+|other\s+|additional\s+)?({_PLURAL}|{_SINGULAR})\b", re.I)
_SINGLE = re.compile(rf"\b({_SINGULAR})\b", re.I)
_PLUS_ONE = re.compile(r"\bplus[\s-]?one\b|\+\s?1(?!\d)", re.I)
_PLUS_N = re.compile(r"\+\s?([2-9]|10)\b")                                   # "+2"
_OF_US = re.compile(rf"\b{_NUM}\s+of\s+us\b|\b(?:party|group|table)\s+of\s+{_NUM}\b"
                    rf"|\b{_NUM}\s+(?:people\s+|persons\s+)?in\s+total\b|\bwe(?:['’]re|\s+are)\s+{_NUM}\b", re.I)
_GROUP = re.compile(rf"\b(?:the|my|our|a\s+few|some|few|several)?\s*({_PLURAL}|family|parents|team)\b", re.I)
_BARE_NO = re.compile(r"\s*(no|nope|nah|nahi|nahin|nako)\b(?!\s+(diet|allerg|restrict|preference|special|requirement|particular))", re.I)
_WITH_SOMEONE = re.compile(r"\b(ke\s+sa+th|ke\s+sath|saath\s+mein|sath\s+mein|sobat|barobar)\b", re.I)
_ALONE = re.compile(r"\b(alone|by\s+myself|just\s+me|only\s+me|solo|without\s+(my\s+)?\w+)\b", re.I)

_DIET = [
    (r"\bvegan\b", "Vegan"), (r"\bvegetarian\b|\bveggie\b|\bshakahari\b|\bshaakahari\b", "Vegetarian"), (r"\bjain\b", "Jain"),
    (r"\bhalal\b", "Halal"), (r"\bkosher\b", "Kosher"), (r"\bgluten\b|\bceliac\b|\bcoeliac\b", "Gluten-free"),
    (r"\blactose\b", "Lactose intolerant"), (r"\bdairy\b", "Dairy-free"),
    (r"\bpescatarian\b", "Pescatarian"), (r"\bshellfish\b", "Shellfish allergy"),
    (r"\b(peanut|nut)s?\b", "Nut allergy"), (r"\begg\s+allerg\w*", "Egg allergy"),
    (r"\bno\s+pork\b", "No pork"), (r"\bno\s+beef\b", "No beef"), (r"\bdiabetic\b", "Diabetic"),
]


class RuleBasedInterpreter(Interpreter):
    name = "RULES"
    model = None

    def interpret(self, text: str) -> dict:
        notes = []
        if STOP_RE.search(text):
            return {"intent": "STOP", "plus_ones": 0, "dietary": [], "notes": "asked not to be contacted"}

        dietary = self._dietary(text)
        plus, vague = self._plus_ones(text)

        if DECLINE_RE.search(text):
            remainder = strip_matches(text, DECLINE_RE)
            intent = "UNCLEAR" if YES_RE.search(remainder) else "NO"
        elif _BARE_NO.match(text):
            intent = "UNCLEAR" if YES_RE.search(text) else "NO"
        elif MAYBE_RE.search(text):
            intent = "UNCLEAR"
        elif YES_RE.search(text):
            intent = "YES"
        else:
            intent = "UNCLEAR"

        if intent == "YES" and vague:
            intent = "UNCLEAR"
            notes.append("attending, but the number of people they are bringing was not stated")
        if intent in ("NO", "UNCLEAR") and not plus:
            plus = 0
        return {"intent": intent, "plus_ones": min(plus, 10), "dietary": dietary, "notes": "; ".join(notes)}

    @staticmethod
    def _plus_ones(text: str) -> tuple[int, bool]:
        if _ALONE.search(text) and not _COUNTED.search(text) and not _PLUS_ONE.search(text):
            return 0, False
        # a stated party size ("3 of us", "party of 4") counts everyone, the guest included
        m = _OF_US.search(text)
        if m:
            n = next(g for g in m.groups() if g).lower()
            size = int(n) if n.isdigit() else NUMBER_WORDS.get(n, 1)
            return max(size - 1, 0), False
        total, work = 0, text
        for m in _PLUS_N.finditer(work):
            total += int(m.group(1))
        work = _PLUS_N.sub(" ", work)
        for m in _COUNTED.finditer(work):
            n = m.group(1).lower()
            total += int(n) if n.isdigit() else NUMBER_WORDS[n]
        work = _COUNTED.sub(" ", work)
        if _PLUS_ONE.search(work):
            total += 1
            work = _PLUS_ONE.sub(" ", work)
        total += len(_SINGLE.findall(work))
        work = _SINGLE.sub(" ", work)
        vague = bool(_GROUP.search(work))
        # "... ke saath" (with ...) but nobody we could count: someone is coming, the number is unknown
        if total == 0 and _WITH_SOMEONE.search(text):
            vague = True
        return total, vague

    @staticmethod
    def _dietary(text: str) -> list[str]:
        scrubbed = re.sub(r"\bno\s+(dietary|diet|food)?\s*(requirements?|restrictions?|allerg\w*|preferences?|needs?)\b", " ", text, flags=re.I)
        scrubbed = re.sub(r"\bnot\s+(a\s+)?(vegan|vegetarian)\b", " ", scrubbed, flags=re.I)
        found = []
        for pattern, label in _DIET:
            if re.search(pattern, scrubbed, re.I) and label not in found:
                found.append(label)
        return found
