"""What a dictation would become, without dictating: the "Try it" box of Settings.
Nothing here talks to a provider; `request` is what one would get."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from . import prompts, snippets, styles
from .config import Command, Dictation
from .i18n import t


@dataclass(frozen=True)
class Preview:
    kind: str  # empty | snippet | command | spoken
    text: str = ""  # what is pasted, or what the command gets
    trigger: str = ""  # of the snippet
    command: Command | None = None
    choice: styles.Choice = styles.Choice("", "none")  # who decided the command


def preview(spoken: str, app_id: str, settings: Dictation, commands: Mapping[str, Command]) -> Preview:
    """The same steps as flow.compose, up to the point where a command would run."""
    spoken = spoken.strip()
    if not spoken:
        return Preview("empty")
    if snippet := snippets.find(spoken, settings.snippets):
        return Preview("snippet", snippet.text, snippet.trigger)
    choice = styles.choose(None, app_id.strip(), settings.apps, settings.then)
    command = commands.get(choice.command)
    return Preview("command" if command else "spoken", spoken, command=command, choice=choice)


def title(found: Preview) -> str:
    if found.kind == "empty":
        return t("Write a sentence to see what happens to it")
    if found.kind == "snippet":
        return t("Pastes this snippet, exactly as saved: {trigger}", trigger=found.trigger)
    if found.kind == "command":
        model = found.command.model
        return t("Runs {command} · {provider} · {model}", command=found.command.name,
                 provider=model.provider, model=model.model)
    return t("Pastes it as spoken")


def detail(found: Preview) -> str:
    """The text of the snippet, or who decided."""
    if found.kind in ("empty", "snippet"):
        return found.text
    if found.choice.command and found.command is None:
        return t("The command '{name}' does not exist", name=found.choice.command)
    if found.choice.origin == "app":
        return t("The rule for {app} decides", app=found.choice.app)
    if found.choice.origin == "global":
        return t("No rule matches this app: “After transcribing” decides")
    return t("No rule matches this app and no command is set")


def request(command: Command, text: str, glossary: tuple[str, ...], context: str) -> tuple[str, str]:
    """The system and user prompts of `command` for a made-up `text`. What is on the
    clipboard stays out: it was not written for a test."""
    user = prompts.render(command.prompt, text, context, read_clipboard=False)
    return prompts.command_system(glossary), user
