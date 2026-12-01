import json
from types import SimpleNamespace

import pytest

from basil_brass.ai import Interpreter, get_interpreter, interpret_reply
from basil_brass.ai.claude import SYSTEM_PROMPT, ClaudeInterpreter
from basil_brass.ai.rules import RuleBasedInterpreter
from basil_brass.ai.schema import OutputError, validate_output
from basil_brass.ai.text import clean_reply
from basil_brass.mail import ConfigError

RULES = RuleBasedInterpreter()


class Scripted(Interpreter):
    """An interpreter that returns whatever we tell it to (to test validation and safety rules)."""
    name = "SCRIPTED"

    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    def interpret(self, text):
        if self.error:
            raise self.error
        return self.result


def out(intent="YES", plus=0, diet=(), notes=""):
    return {"intent": intent, "plus_ones": plus, "dietary": list(diet), "notes": notes}


def read(text, interpreter=RULES):
    return interpret_reply(text, interpreter)


# ---- the examples from the brief ----
@pytest.mark.parametrize("text,intent,plus,diet", [
    ("Yes, I'll be attending.", "YES", 0, []),
    ("I'll bring my wife.", "YES", 1, []),
    ("Coming with my wife and two children.", "YES", 3, []),
    ("Maybe, let me check.", "UNCLEAR", 0, []),
    ("Sorry, I won't be able to attend.", "NO", 0, []),
    ("Please don't contact me again.", "STOP", 0, []),
    ("I'm vegan.", "UNCLEAR", 0, ["Vegan"]),
])
def test_brief_examples(text, intent, plus, diet):
    r = read(text)
    assert (r.intent, r.plus_ones, r.dietary) == (intent, plus, diet)
    assert r.ok


# ---- clear yes / no ----
@pytest.mark.parametrize("text", ["Yes", "Yes, count me in!", "Definitely, see you there.", "I will attend, thanks."])
def test_clear_yes(text):
    assert read(text).intent == "YES"


@pytest.mark.parametrize("text", ["No", "No, I can't make it.", "Unfortunately I'm not coming.", "I regret to inform you I must decline."])
def test_clear_no(text):
    assert read(text).intent == "NO"


# ---- plus-one descriptions ----
@pytest.mark.parametrize("text,plus", [
    ("Yes, coming alone", 0),
    ("Yes, I'll attend by myself", 0),
    ("Yes, bringing my husband", 1),
    ("Yes, I'll bring a plus one", 1),
    ("Count me in +1", 1),
    ("Yes with my son and daughter", 2),
    ("Yes, bringing 3 friends", 3),
    ("Yes! Me, my wife and two kids", 3),
    ("Yes, coming with my partner and my two colleagues", 3),
])
def test_plus_one_descriptions(text, plus):
    r = read(text)
    assert (r.intent, r.plus_ones) == ("YES", plus)


def test_vague_group_size_is_not_guessed():
    r = read("Yes I'll come with my family")
    assert r.intent == "UNCLEAR" and r.plus_ones == 0 and "not stated" in r.notes


# ---- dietary ----
@pytest.mark.parametrize("text,diet", [
    ("Yes. I'm vegetarian.", ["Vegetarian"]),
    ("Yes, and I have a peanut allergy", ["Nut allergy"]),
    ("Yes - gluten free please, and no pork", ["Gluten-free", "No pork"]),
    ("Yes, my wife is jain", ["Jain"]),
])
def test_dietary_requirements(text, diet):
    r = read(text)
    assert r.intent == "YES" and r.dietary == diet


def test_no_dietary_requirements_means_none():
    r = read("Yes, no dietary restrictions, see you there")
    assert r.intent == "YES" and r.dietary == []


def test_dietary_alone_does_not_confirm_attendance():
    r = read("I'm vegan.")
    assert r.intent == "UNCLEAR" and r.dietary == ["Vegan"]


def test_ai_saying_yes_to_a_dietary_only_reply_is_downgraded():
    r = read("I'm vegan.", Scripted(out("YES", 0, ["Vegan"])))
    assert r.intent == "UNCLEAR" and "yes_without_evidence" in r.flags and r.dietary == ["Vegan"]


# ---- maybe / ambiguous ----
@pytest.mark.parametrize("text", [
    "Maybe", "Not sure yet, will let you know", "I'll check my calendar and get back to you",
    "Possibly, depends on work", "What time does it start?", "Thanks for the invite!", "???",
])
def test_ambiguous_replies_are_unclear(text):
    assert read(text).intent == "UNCLEAR"


def test_empty_or_quoted_only_reply_is_unclear():
    r = read("> Are you attending?\n> Are you bringing anyone?")
    assert r.intent == "UNCLEAR" and "empty_reply" in r.flags
    assert read("   ").intent == "UNCLEAR"


def test_ai_yes_on_a_hesitant_reply_is_downgraded():
    r = read("Maybe, let me check with my wife", Scripted(out("YES", 1)))
    assert r.intent == "UNCLEAR" and "tentative_reply" in r.flags


# ---- stop ----
@pytest.mark.parametrize("text", [
    "Please don't contact me again.", "Unsubscribe", "Stop emailing me", "Remove me from your list",
    "Do not email me anymore", "No more emails please", "Leave me alone",
])
def test_stop_requests(text):
    assert read(text).intent == "STOP"


def test_ai_cannot_override_an_explicit_stop():
    r = read("Yes I'll come but please stop emailing me", Scripted(out("YES", 2)))
    assert r.intent == "STOP" and r.plus_ones == 0 and "stop_enforced" in r.flags


# ---- explicit decline can't be overridden ----
def test_ai_cannot_turn_an_explicit_decline_into_yes():
    r = read("Sorry, I can't make it.", Scripted(out("YES", 0)))
    assert r.intent == "NO" and "decline_enforced" in r.flags


def test_ai_unclear_on_an_explicit_decline_becomes_no():
    r = read("I won't be able to attend.", Scripted(out("UNCLEAR")))
    assert r.intent == "NO"


# ---- contradictory ----
def test_contradictory_reply_is_unclear():
    r = read("Yes I'll come! Actually sorry, I can't make it after all.")
    assert r.intent == "UNCLEAR"


def test_ai_yes_on_a_contradictory_reply_is_downgraded():
    r = read("Yes I'm coming, but unfortunately I can't attend", Scripted(out("YES")))
    assert r.intent == "UNCLEAR" and "contradictory_reply" in r.flags


def test_decline_with_hesitation_is_unclear():
    r = read("I can't make it... maybe if plans change", Scripted(out("NO")))
    assert r.intent == "NO"  # an AI NO with a real decline phrase stands
    r = read("I can't make it... maybe I'll see", Scripted(out("UNCLEAR")))
    assert r.intent == "UNCLEAR"


# ---- never invent ----
def test_invented_plus_ones_are_removed():
    r = read("Yes, see you there!", Scripted(out("YES", 2)))
    assert r.intent == "YES" and r.plus_ones == 0 and "plus_ones_ungrounded" in r.flags


def test_invented_dietary_items_are_removed():
    r = read("Yes, see you there!", Scripted(out("YES", 0, ["Vegan", "Nut allergy"])))
    assert r.dietary == [] and "dietary_ungrounded_removed" in r.flags


def test_dietary_item_in_the_reply_is_kept():
    r = read("Yes! I avoid dairy and eat halal", Scripted(out("YES", 0, ["Dairy-free", "Halal", "Vegan"])))
    assert r.dietary == ["Dairy-free", "Halal"]


def test_ai_no_without_any_decline_wording_is_unclear():
    r = read("No dietary restrictions", Scripted(out("NO")))
    assert r.intent == "UNCLEAR" and "no_without_evidence" in r.flags


def test_plus_ones_cleared_for_no_and_stop():
    assert read("Sorry, I can't come, my wife neither", Scripted(out("NO", 1))).plus_ones == 0


# ---- invalid AI output ----
BAD_OUTPUTS = [
    None, "YES", ["YES"], {},
    {"intent": "YES"},
    out("MAYBE"), out("yes"), out(None),
    out("YES", -1), out("YES", 99), out("YES", "2"), out("YES", 1.5), out("YES", True),
    {**out(), "dietary": "vegan"}, {**out(), "dietary": [1]}, {**out(), "notes": 5},
    {**out(), "extra": "field"},
]


@pytest.mark.parametrize("bad", BAD_OUTPUTS, ids=range(len(BAD_OUTPUTS)))
def test_invalid_ai_output_is_unclear(bad):
    r = read("Yes, I'll be there with my wife", Scripted(bad))
    assert r.intent == "UNCLEAR" and r.plus_ones == 0 and r.dietary == []
    assert r.ok is False and r.error and "interpretation_failed" in r.flags
    assert r.raw_output == bad  # kept for audit


def test_interpreter_exception_is_unclear():
    r = read("Yes I'm coming", Scripted(error=RuntimeError("network down")))
    assert r.intent == "UNCLEAR" and not r.ok and "network down" in r.error


def test_an_explicit_stop_is_still_honoured_when_the_ai_fails():
    r = read("Please stop emailing me", Scripted(error=RuntimeError("boom")))
    assert r.intent == "STOP" and not r.ok


def test_validate_output_accepts_good_output_and_cleans_it():
    ok = validate_output({"intent": "YES", "plus_ones": 2, "dietary": [" Vegan ", "vegan", ""], "notes": "  hi  there "})
    assert ok == {"intent": "YES", "plus_ones": 2, "dietary": ["Vegan"], "notes": "hi there"}
    with pytest.raises(OutputError):
        validate_output({"intent": "YES", "plus_ones": 2, "dietary": ["x" * 200], "notes": ""})


# ---- cleaning ----
def test_quoted_invitation_is_removed_before_interpreting():
    body = ("Yes, I'll be there.\n\nOn Mon, 30 Nov 2026 at 10:00, Basil & Brass <rsvp@x.com> wrote:\n"
            "> 1. Are you attending?\n> 2. Are you bringing anyone?\n> 3. Do you have any dietary requirements?")
    assert clean_reply(body) == "Yes, I'll be there."
    r = read(body)
    assert r.intent == "YES" and r.plus_ones == 0 and r.dietary == []


def test_original_message_block_and_signature_removed():
    assert clean_reply("Yes!\n\n-----Original Message-----\nFrom: x\nAre you attending?") == "Yes!"
    assert clean_reply("No thanks\n\nSent from my iPhone") == "No thanks"


# ---- Claude interpreter (fake client, no network) ----
class FakeClient:
    def __init__(self, text=None, stop_reason="end_turn", error=None):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self.text, self.stop_reason, self.error = text, stop_reason, error

    def _create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        content = [SimpleNamespace(type="text", text=self.text)] if self.text is not None else []
        return SimpleNamespace(stop_reason=self.stop_reason, content=content)


def test_claude_request_shape_and_parsing():
    client = FakeClient(json.dumps(out("YES", 1, [], "")))
    r = interpret_reply("Yes, bringing my wife", ClaudeInterpreter(client=client, model="claude-opus-5-5"))
    assert (r.intent, r.plus_ones, r.interpreter, r.model) == ("YES", 1, "CLAUDE", "claude-opus-5-5")
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["system"] == SYSTEM_PROMPT
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    assert fmt["schema"]["properties"]["intent"]["enum"] == ["YES", "NO", "UNCLEAR", "STOP"]
    assert "temperature" not in call  # sampling parameters are not accepted by current models
    assert call["messages"] == [{"role": "user", "content": "<guest_reply>\nYes, bringing my wife\n</guest_reply>"}]


def test_claude_is_never_given_capacity_seat_or_personal_details():
    prompt = SYSTEM_PROMPT.lower()
    assert "capacity" in prompt and "not your job" in prompt  # told it does not decide these
    client = FakeClient(json.dumps(out("YES")))
    interpret_reply("Yes", ClaudeInterpreter(client=client))
    sent = json.dumps(client.calls[0]["messages"])
    assert "@" not in sent and "EV-" not in sent


@pytest.mark.parametrize("client", [
    FakeClient(stop_reason="refusal", text="{}"),
    FakeClient(stop_reason="max_tokens", text='{"intent":'),
    FakeClient(text=None),
    FakeClient(text="not json at all"),
    FakeClient(text=json.dumps({"intent": "YES"})),
    FakeClient(error=RuntimeError("503 overloaded")),
], ids=["refusal", "max_tokens", "no_text", "bad_json", "bad_schema", "api_error"])
def test_claude_failures_are_unclear(client):
    r = interpret_reply("Yes I will attend", ClaudeInterpreter(client=client))
    assert r.intent == "UNCLEAR" and not r.ok and r.interpreter == "CLAUDE"


def test_claude_yes_cannot_override_explicit_decline():
    client = FakeClient(json.dumps(out("YES")))
    assert interpret_reply("I can't attend", ClaudeInterpreter(client=client)).intent == "NO"


# ---- configuration ----
def test_default_interpreter_is_the_offline_rules_one():
    assert get_interpreter().name == "RULES"


def test_claude_mode_needs_an_api_key(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_AI_MODE", "claude")
    with pytest.raises(ConfigError):
        get_interpreter()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("BASIL_BRASS_AI_MODEL", "claude-haiku-5-5")
    i = get_interpreter()
    assert i.name == "CLAUDE" and i.model == "claude-haiku-5-5"


def test_invalid_ai_mode(monkeypatch):
    monkeypatch.setenv("BASIL_BRASS_AI_MODE", "banana")
    with pytest.raises(ConfigError):
        get_interpreter()


# ---- Hindi / Marathi replies: a correct reading must not be undone by the English-only safety rules ----
@pytest.mark.parametrize("text,reading,expected", [
    ("Haan, main aa raha hoon, meri patni bhi aayegi", out("YES", 1), ("YES", 1)),
    ("हाँ, मैं आ रहा हूँ, मेरी पत्नी भी आएगी", out("YES", 1), ("YES", 1)),
    ("Ho, mi yeto, majhi bayko pan yenar", out("YES", 1), ("YES", 1)),
    ("Nahi, main nahi aa paunga", out("NO"), ("NO", 0)),
    ("नहीं, मैं नहीं आ पाऊंगा", out("NO"), ("NO", 0)),
])
def test_hindi_and_marathi_readings_are_kept(text, reading, expected):
    r = read(text, Scripted(reading))
    assert (r.intent, r.plus_ones) == expected and r.flags == []


def test_hindi_dietary_requirement_is_kept():
    r = read("Haan aaunga, hum sab shakahari hain", Scripted(out("YES", 0, ["Vegetarian"])))
    assert r.intent == "YES" and r.dietary == ["Vegetarian"]


def test_the_guards_still_refuse_invented_details_in_hindi_replies():
    r = read("Haan, main aaunga", Scripted(out("YES", 3, ["Vegan"])))
    assert r.plus_ones == 0 and r.dietary == []        # nothing in the text supports them
