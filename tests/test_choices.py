"""Where a command sends the text, and which commands the pill offers."""

import pytest

from ai_toolbox import config, styles
from ai_toolbox.config import Command, Model
from ai_toolbox.styles import AppRule


@pytest.mark.parametrize("model", [Model("claude", "haiku"), Model("mine", "luna", kind="codex")])
def test_the_command_line_providers_are_external(model):
    assert model.external


@pytest.mark.parametrize(("url", "external"), [
    ("http://localhost:11434/v1", False), ("http://LOCALHOST/v1", False), ("http://127.0.0.1:1234/v1", False),
    ("https://127.9.8.7", False), ("http://[::1]:8080/v1", False),
    ("https://api.example.com/v1", True), ("http://192.168.0.10:11434/v1", True), ("http://0.0.0.0/v1", True),
    ("http://localhost.example.com/v1", True), ("http://127.0.0.1.example.com/v1", True),
    ("http://localhost@example.com/v1", True), ("http://example.com/?localhost", True),
    ("localhost:11434/v1", True), ("", True), (None, True), ("http://[::1", True)])
def test_a_server_is_local_only_on_this_computer(url, external):
    assert Model("server", "x", kind="openai", base_url=url).external is external


def _command(command_id, diff=True):
    return Command(command_id, command_id.title(), "", "p", "window", Model("claude", "haiku"), diff)


COMMANDS = {name: _command(name, diff) for name, diff in (
    ("explain", False), ("fix", True), ("shorten", True), ("summarize", False), ("tone", True))}
RULES = (AppRule("Slack", "tone"), AppRule("foot", ""), AppRule("x", "gone"),
         AppRule("off", "summarize", enabled=False), AppRule("y", "explain"))


@pytest.mark.parametrize(("chosen", "rules", "default", "expected"), [
    ("", (), "", ("", "fix", "shorten", "tone")),
    ("fix", (), "", ("fix", "", "shorten", "tone")),
    ("tone", (), "tone", ("tone", "", "fix", "shorten")),
    ("shorten", RULES, "summarize", ("shorten", "", "tone", "explain", "summarize", "fix")),
    ("", RULES, "gone", ("", "tone", "explain", "fix", "shorten")),
    ("gone", (), "", ("", "fix", "shorten", "tone")),  # it goes out as spoken
    ("summarize", (), "", ("summarize", "", "fix", "shorten", "tone"))])
def test_the_pill_offers_the_chosen_command_then_the_likely_ones(chosen, rules, default, expected):
    assert styles.offered(chosen, rules, default, COMMANDS) == expected


def test_without_commands_there_is_only_as_spoken():
    assert styles.offered("", (), "", {}) == ("",)


# ── The commands as Settings edits them ────────────────────────────────────

RAW = {"providers": {"claude": {"model": "haiku"}, "codex": {"model": "luna"}}, "default_provider": "codex"}


def test_the_commands_being_edited_resolve_like_the_saved_ones():
    found = config.resolve(RAW, {"a": {"name": "A", "prompt": "p"},
                                 "b": {"prompt": "p", "provider": "claude", "model": "opus", "diff": False}})
    assert found["a"] == Command("a", "A", "document-edit-symbolic", "p", "window", Model("codex", "luna"))
    assert (found["b"].model, found["b"].diff) == (Model("claude", "opus"), False)


@pytest.mark.parametrize("broken", [
    {"name": "no prompt"}, {"prompt": "p", "provider": "nobody"}, {"prompt": "p", "output": "popup"}])
def test_a_command_that_would_not_load_is_left_out(broken):
    assert list(config.resolve(RAW, {"bad": broken, "good": {"prompt": "p"}})) == ["good"]


def test_without_a_provider_there_are_no_commands():
    assert config.resolve({}, {"a": {"prompt": "p"}}) == {}
    assert config.resolve({**RAW, "default_provider": "nobody"}, {"a": {"prompt": "p"}}) == {}
