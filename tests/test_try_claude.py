import json
from types import SimpleNamespace

import pytest

from basil_brass.ai import Interpreter
from basil_brass.ai.claude import ClaudeInterpreter
from scripts import try_claude
from scripts.try_claude import CASES, check, explain_error, main


class Perfect(Interpreter):
    """Answers every check-case exactly as expected, so we can test the script's own logic."""
    name = "PERFECT"

    def interpret(self, text):
        for c in CASES:
            if text == " ".join(c.reply.split()) or text == c.reply.strip() or text.startswith(c.reply.split("\n")[0]):
                diet = {"veg": ["Vegetarian"], "nut": ["Nut allergy"]}
                return {"intent": c.intents[0], "plus_ones": c.plus_ones or 0,
                        "dietary": [d for f in c.diet for d in diet[f]], "notes": ""}
        raise AssertionError("unknown reply " + text)


def test_offline_mode_runs_without_a_key_and_reports(capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    code = main(["--offline"])
    out = capsys.readouterr().out
    assert "built-in rules" in out and "of 12 replies read as expected" in out and "PASS" in out
    assert code in (0, 2)


def test_every_case_passes_when_the_interpreter_is_right(capsys):
    assert main([], interpreter=Perfect()) == 0
    assert "12 of 12 replies read as expected" in capsys.readouterr().out


def test_wrong_answers_are_reported_as_problems(capsys):
    class AlwaysYes(Interpreter):
        name = "YES"

        def interpret(self, text):
            return {"intent": "YES", "plus_ones": 2, "dietary": ["Vegan"], "notes": ""}

    assert main([], interpreter=AlwaysYes()) == 2
    out = capsys.readouterr().out
    assert "FAIL" in out and "problem:" in out
    assert "dietary_ungrounded_removed" in out      # the safety rules remove items the guest never mentioned


def test_api_failures_are_explained_in_plain_words(capsys):
    class Down(Interpreter):
        name = "DOWN"

        def interpret(self, text):
            raise RuntimeError("AuthenticationError: invalid x-api-key (401)")

    assert main([], interpreter=Down()) == 2
    out = capsys.readouterr().out
    assert "0 of 12" in out and "The key was not accepted" in out


@pytest.mark.parametrize("error,hint", [
    ("Error 401 authentication", "key was not accepted"),
    ("Your credit balance is too low", "no credit"),
    ("NotFoundError: model", "cannot use that model"),
    ("403 permission_denied", "permission"),
    ("429 rate limit", "Too many"),
    ("connection reset", "internet"),
])
def test_error_hints(error, hint):
    assert hint in explain_error(error)


def test_the_key_is_asked_for_hidden_used_and_never_printed(capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    prompts = []
    monkeypatch.setattr(try_claude.getpass, "getpass", lambda prompt: prompts.append(prompt) or "sk-ant-SECRET-123")
    seen = {}

    class FakeClaude(ClaudeInterpreter):
        def __init__(self, api_key=None, model="m", client=None):
            seen["key"], seen["model"] = api_key, model
            super().__init__(client=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
                stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(
                    {"intent": "UNCLEAR", "plus_ones": 0, "dietary": [], "notes": ""}))]))), model=model)

    monkeypatch.setattr(try_claude, "ClaudeInterpreter", FakeClaude)
    main(["--model", "claude-haiku-5-5"])
    out = capsys.readouterr()
    assert seen == {"key": "sk-ant-SECRET-123", "model": "claude-haiku-5-5"}
    assert "will not see it" in prompts[0]
    assert "SECRET" not in out.out and "SECRET" not in out.err and "Claude (claude-haiku-5-5)" in out.out


def test_an_empty_key_stops_with_a_hint(capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(try_claude.getpass, "getpass", lambda prompt: "   ")
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 1 and "--offline" in capsys.readouterr().out


def test_a_key_already_in_the_environment_is_used_without_asking(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    monkeypatch.setattr(try_claude.getpass, "getpass", lambda prompt: pytest.fail("should not ask"))
    interpreter, label = try_claude.build_interpreter(SimpleNamespace(offline=False, model="claude-opus-5-5"))
    assert interpreter.name == "CLAUDE" and "claude-opus-5-5" in label


def test_check_detects_each_kind_of_problem():
    from basil_brass.ai.schema import Interpretation
    case = CASES[0]    # YES, 1, vegetarian
    good = Interpretation("YES", 1, ["Vegetarian"], "", "X", ok=True)
    assert check(case, good) == []
    assert any("attendance" in p for p in check(case, Interpretation("NO", 1, ["Vegetarian"], "", "X")))
    assert any("plus-ones" in p for p in check(case, Interpretation("YES", 0, ["Vegetarian"], "", "X")))
    assert any("missing" in p for p in check(case, Interpretation("YES", 1, [], "", "X")))
    assert any("no valid answer" in p for p in check(case, Interpretation("YES", 1, ["Vegetarian"], "", "X", ok=False)))
