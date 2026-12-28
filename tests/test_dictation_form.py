"""What the Dictation page checks before it changes config.toml, and its "Try it" box."""

import pytest

from ai_toolbox import dictation_form as form
from ai_toolbox import parakeet, preview, providers
from ai_toolbox.config import Command, Dictation, Model
from ai_toolbox.dictation_form import RULES, SNIPPETS
from ai_toolbox.flow import compose
from ai_toolbox.snippets import Snippet
from ai_toolbox.styles import AppRule


def _command(command_id, model):
    return Command(command_id, command_id.title(), "", "p", "window", model)


COMMANDS = {
    "fix": _command("fix", Model("claude", "haiku")),
    "local": _command("local", Model("ollama", "llama3.2", kind="openai", base_url="http://localhost:11434/v1")),
}


# ── Lists of tables ────────────────────────────────────────────────────────

RAW = [{"trigger": "oi", "text": "olá"}, {"trigger": "sig", "text": "Eu\n", "enabled": False}]


def test_each_table_of_a_list_is_read_and_a_wrong_one_says_why():
    raw = [*RAW, "text", {"trigger": "x"}, {"trigger": "Oi.", "text": "y"},
           {"trigger": "z", "text": "z", "n": 1}]
    good, off, *bad = form.items(SNIPPETS, raw)
    assert (good.value, good.problem) == (Snippet("oi", "olá"), "")
    assert (off.value, off.problem) == (Snippet("sig", "Eu\n", False), "")
    assert [bool(item.problem) for item in bad] == [True] * 4
    assert "table" in bad[0].problem and bad[0].value is None
    assert "no text" in bad[1].problem and bad[1].value == Snippet("x", "")  # still editable
    assert "two snippets" in bad[2].problem
    assert "unknown keys" in bad[3].problem


@pytest.mark.parametrize("raw", [None, "text", 3, {"a": 1}])
def test_something_that_is_not_a_list_has_no_items_and_is_reported(raw):
    assert form.items(RULES, raw) == []
    assert form.wrong_list(RULES, raw)
    assert not form.wrong_list(RULES, []) and not form.wrong_list(RULES, [{"app": 1}])


def test_adding_and_editing_give_a_new_list_and_leave_the_old_one_alone():
    before = [dict(item) for item in RAW]
    assert form.put(SNIPPETS, RAW, None, Snippet("new", " a\n")) == [*RAW, {"trigger": "new", "text": " a\n"}]
    assert form.put(SNIPPETS, RAW, 0, Snippet("oi", "novo", False)) == [
        {"trigger": "oi", "text": "novo", "enabled": False}, RAW[1]]
    assert form.put(RULES, [], None, AppRule(" Slack ", "")) == [{"app": "Slack", "command": ""}]
    assert RAW == before


@pytest.mark.parametrize(("kind", "raw", "index", "value", "reason"), [
    (SNIPPETS, RAW, None, Snippet("OI!", "x"), "two snippets"),
    (SNIPPETS, RAW, 1, Snippet("oi", "x"), "two snippets"),
    (SNIPPETS, RAW, None, Snippet("", "x"), "trigger"),
    (SNIPPETS, RAW, None, Snippet("new", ""), "no text"),
    (SNIPPETS, RAW, None, Snippet("n" * 101, "x"), "longer"),
    (SNIPPETS, [{"trigger": f"t{n}", "text": "x"} for n in range(200)], None, Snippet("new", "x"), "limit"),
    (RULES, [{"app": "Slack", "command": ""}], None, AppRule("slack", "fix"), "two app rules"),
    (RULES, [{"app": "Slack", "command": ""}], None, AppRule(" Slack ", "fix"), "two app rules"),
    (RULES, [], None, AppRule("  ", "fix"), "app_id"),
    (RULES, [{"app": f"a{n}", "command": ""} for n in range(100)], None, AppRule("new", ""), "limit")])
def test_a_wrong_edit_is_refused_with_the_reason(kind, raw, index, value, reason):
    with pytest.raises(ValueError, match=reason):
        form.put(kind, raw, index, value)


def test_an_edit_does_not_conflict_with_itself_or_with_what_is_off():
    assert form.put(SNIPPETS, RAW, 0, Snippet("Oi", "x"))[0]["trigger"] == "Oi"
    assert len(form.put(SNIPPETS, RAW, None, Snippet("sig", "x"))) == 3
    full = [{"trigger": f"t{n}", "text": "x"} for n in range(200)]
    assert len(form.put(SNIPPETS, full, 3, Snippet("t3", "y"))) == 200


def test_a_damaged_neighbour_does_not_block_an_edit():
    raw = [{"app": 3}, {"app": "Slack", "command": "fix"}]
    assert form.put(RULES, raw, 1, AppRule("Slack", "")) == [{"app": 3}, {"app": "Slack", "command": ""}]


@pytest.mark.parametrize(("index", "step", "expected"), [
    (0, 1, "bac"), (1, 1, "acb"), (2, -1, "acb"), (0, -1, "abc"), (2, 1, "abc")])
def test_moving_an_item_swaps_it_with_its_neighbour(index, step, expected):
    raw = list("abc")
    assert form.moved(raw, index, step) == list(expected) and raw == list("abc")


# ── Hotwords and language ──────────────────────────────────────────────────

def test_terms_are_added_and_edited_clean():
    assert form.put_terms(["Solr"], None, [" Hypr  land ", "", "Codex"]) == ["Solr", "Hypr land", "Codex"]
    assert form.put_terms(["Solr", "x"], 0, ["solr"]) == ["solr", "x"]


@pytest.mark.parametrize(("terms", "index", "new", "reason"), [
    (["Solr"], None, ["SOLR"], "already"), (["a", "b"], 0, ["B"], "already"), (["a"], None, [" "], "term"),
    ([], None, ["x" * 61], "longer"), ([f"t{n}" for n in range(100)], None, ["one more"], "limit"),
    ([], None, ["a", "A"], "already")])
def test_a_wrong_term_is_refused_with_the_reason(terms, index, new, reason):
    with pytest.raises(ValueError, match=reason):
        form.put_terms(terms, index, new)


@pytest.mark.parametrize(("typed", "kept"), [("", ""), (" pt ", "pt"), ("EN", "en"), ("yue", "yue")])
def test_a_language_code_is_kept_short(typed, kept):
    assert form.language(typed) == kept


@pytest.mark.parametrize("typed", ["português", "pt-BR", "p", "p t", "12"])
def test_anything_else_is_not_a_language(typed):
    with pytest.raises(ValueError, match="pt"):
        form.language(typed)


@pytest.fixture
def folder(tmp_path):
    """A model folder made by another app: complete, but without the vocabulary."""
    for file in parakeet.MODEL_FILES:
        if file.name != parakeet.HOTWORDS_FILE:
            (tmp_path / file.name).touch()
    return tmp_path


def test_a_model_folder_is_taken_as_typed(folder, monkeypatch):
    monkeypatch.setenv("HOME", str(folder.parent))
    typed = f"~/{folder.name}"
    assert form.parakeet_dir(f" {typed} ") == typed and form.parakeet_dir(str(folder)) == str(folder)
    assert form.parakeet_dir("  ") == ""


def test_a_folder_that_parakeet_cannot_use_is_refused(folder):
    for typed, reason in (("models/x", "whole path"), (str(folder / "gone"), "not a folder"),
                          (str(folder / "tokens.txt"), "not a folder")):
        with pytest.raises(ValueError, match=reason):
            form.parakeet_dir(typed)
    (folder / "joiner.int8.onnx").unlink()
    with pytest.raises(ValueError, match="lacks joiner.int8.onnx"):
        form.parakeet_dir(str(folder))


def test_the_page_says_when_the_engine_ignores_the_hotwords(folder):
    whisper = Dictation()
    assert form.hotwords_note(whisper, 9, True) == form.hotwords_note(whisper, 9, None) == ""
    assert "faster-whisper" in form.hotwords_note(whisper, 9, False)
    assert form.hotwords_note(whisper, 0, False) == ""
    assert "last ones" in form.hotwords_note(whisper, 61, True)
    assert form.hotwords_note(Dictation(engine="parakeet"), 99, False) == ""
    borrowed = Dictation(engine="parakeet", parakeet_dir=str(folder))
    assert "bpe.vocab" in form.hotwords_note(borrowed, 9, True)
    (folder / parakeet.HOTWORDS_FILE).touch()
    assert form.hotwords_note(borrowed, 9, True) == ""


# ── Consent ────────────────────────────────────────────────────────────────

ON, OFF = AppRule("Slack", "fix"), AppRule("Slack", "fix", False)


@pytest.mark.parametrize(("before", "rule", "asks"), [
    (None, ON, True), (OFF, ON, True), (AppRule("Slack", "local"), ON, True),
    (AppRule("Teams", "fix"), ON, True),
    (ON, ON, False), (ON, OFF, False), (None, OFF, False), (None, AppRule("Slack", "local"), False),
    (None, AppRule("Slack", ""), False), (None, AppRule("Slack", "gone"), False)])
def test_only_switching_on_a_command_that_leaves_the_computer_asks(before, rule, asks):
    assert form.to_confirm(before, rule, COMMANDS) == (COMMANDS["fix"] if asks else None)


def test_where_a_command_sends_the_text():
    assert form.where(COMMANDS["fix"]) == "Sends the transcript to claude · haiku"
    assert form.where(COMMANDS["local"]) == "Runs on this computer: ollama · llama3.2"


# ── Try it ─────────────────────────────────────────────────────────────────

SETTINGS = Dictation(then="fix",
                     snippets=(Snippet("assinatura", "  Eu {clipboard}\n"), Snippet("off", "x", False)),
                     apps=(AppRule("Slack", "local"), AppRule("foot", ""), AppRule("bad", "gone")))


@pytest.fixture(autouse=True)
def no_provider(monkeypatch):
    """Nothing here may reach a provider."""
    monkeypatch.setattr(providers, "start", lambda *_: pytest.fail("a provider was called"))


@pytest.mark.parametrize(("spoken", "app", "title", "detail"), [
    ("Assinatura.", "Slack", "Pastes this snippet, exactly as saved: assinatura", "  Eu {clipboard}\n"),
    ("oi", "slack", "Runs Local · ollama · llama3.2", "The rule for Slack decides"),
    ("oi", "Teams", "Runs Fix · claude · haiku", "No rule matches this app: “After transcribing” decides"),
    ("oi", "", "Runs Fix · claude · haiku", "No rule matches this app: “After transcribing” decides"),
    ("off", "foot", "Pastes it as spoken", "The rule for foot decides"),
    ("oi", "bad", "Pastes it as spoken", "The command 'gone' does not exist"),
    ("  ", "Slack", "Write a sentence to see what happens to it", "")])
def test_the_box_says_what_would_happen(spoken, app, title, detail):
    found = preview.preview(spoken, app, SETTINGS, COMMANDS)
    assert (preview.title(found), preview.detail(found)) == (title, detail)


def test_without_settings_it_is_as_spoken():
    found = preview.preview("oi", "Slack", Dictation(), {})
    assert preview.title(found) == "Pastes it as spoken"
    assert preview.detail(found) == "No rule matches this app and no command is set"


@pytest.mark.parametrize("app", ["Slack", "foot", "bad", "other", ""])
@pytest.mark.parametrize("spoken", [" Assinatura ", "off", "some words"])
def test_the_box_agrees_with_a_real_dictation(spoken, app):
    found = preview.preview(spoken, app, SETTINGS, COMMANDS)
    ran = []
    outcome = compose(spoken, SETTINGS.snippets, found.command,
                      lambda command, _text: ran.append(command) or "done")
    assert found.kind == {"snippet": "snippet", "corrected": "command", "spoken": "spoken"}[outcome.kind]
    assert (outcome.text == found.text) or ran == [found.command]


# ── Running it ─────────────────────────────────────────────────────────────

def test_the_made_up_text_runs_only_when_asked_and_without_the_clipboard(monkeypatch):
    """A test must not send what happens to be on the clipboard."""
    from ai_toolbox import prompts

    monkeypatch.setattr(prompts, "clipboard", lambda: pytest.fail("read the clipboard"))
    command = Command("c", "C", "", "Fix {selection} for {context}, not {clipboard}.", "window",
                      Model("claude", "x"))
    system, user = preview.request(command, "oi", ("Titan",), "me")
    assert user == "Fix oi for me, not ." and "Titan" in system


def test_a_provider_that_breaks_in_an_unexpected_way_still_ends_the_request(monkeypatch):
    import threading

    def broken(*_):
        raise BrokenPipeError("claude left")

    monkeypatch.setattr(providers, "start", broken)
    ended, done = [], threading.Event()
    providers.stream_in_thread(Model("claude", "x"), "s", "u", lambda _chunk: None,
                               lambda err: (ended.append(err), done.set()))
    assert done.wait(5) and ended == ["claude left"]


def test_the_reasons_follow_the_language_of_the_interface(monkeypatch):
    from ai_toolbox import i18n

    monkeypatch.setattr(i18n, "_TABLE", i18n._PT)
    with pytest.raises(ValueError, match="gatilho"):
        form.put(SNIPPETS, [], None, Snippet("", "x"))
