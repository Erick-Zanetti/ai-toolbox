"""Which command, if any, runs on a dictation, and why.

In this order, the first that applies decides alone (at most one command runs):
  1. `--then` given on the command line (empty: none)
  2. the first enabled [[dictation.apps]] rule that matches the window
  3. `then` in [dictation]
  4. nothing: the transcript as spoken
An empty command in 1 or 2 means "as spoken" and keeps 3 from running."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from .i18n import t

if TYPE_CHECKING:
    from .config import Command

MAX_RULES = 100


@dataclass(frozen=True)
class AppRule:
    """`app` is the window's app_id or class, case aside; `*` stands for any text."""

    app: str
    command: str  # a command id; "" = as spoken
    enabled: bool = True

    def matches(self, app_id: str) -> bool:
        pattern = re.escape(self.app).replace(r"\*", ".*")
        return bool(app_id) and re.fullmatch(pattern, app_id, re.IGNORECASE | re.DOTALL) is not None


@dataclass(frozen=True)
class Choice:
    command: str  # a command id; "" = as spoken
    origin: str  # then | app | global | none
    app: str = ""  # the rule's `app`, when a rule decided


def check(rule: AppRule, others: Iterable[AppRule] = ()) -> None:
    """ValueError when `rule` cannot be used beside `others`."""
    if not rule.app.strip():
        raise ValueError(t("an app rule needs the app_id or class of the window"))
    if rule.enabled and any(o.enabled and o.app.casefold() == rule.app.casefold() for o in others):
        raise ValueError(t("two app rules for '{app}'", app=rule.app))


def read(item) -> AppRule:
    """One [[dictation.apps]] table, alone: `check` compares it with the others."""
    if not isinstance(item, dict):
        raise ValueError(t("app rules must be [[dictation.apps]] tables"))
    if unknown := set(item) - {f.name for f in fields(AppRule)}:
        raise ValueError(t("app rules: unknown keys {keys}", keys=sorted(unknown)))
    app, command, enabled = item.get("app", ""), item.get("command"), item.get("enabled", True)
    if not isinstance(app, str) or not isinstance(enabled, bool):
        raise ValueError(t("app rules: app is text, enabled is true or false"))
    if not isinstance(command, str):
        raise ValueError(t("app rule '{app}' needs a command (\"\" = as spoken)", app=app))
    return AppRule(app.strip(), command, enabled)


def parse(raw) -> tuple[AppRule, ...]:
    """The [[dictation.apps]] tables of config.toml, in their order."""
    if not isinstance(raw, list):
        raise ValueError(t("app rules must be [[dictation.apps]] tables"))
    if len(raw) > MAX_RULES:
        raise ValueError(t("{count} app rules, the limit is {limit}", count=len(raw), limit=MAX_RULES))
    found = []
    for item in raw:
        rule = read(item)
        check(rule, found)
        found.append(rule)
    return tuple(found)


def choose(then: str | None, app_id: str, rules: Iterable[AppRule], default: str) -> Choice:
    """`then` is None when `--then` was not given."""
    if then is not None:
        return Choice(then, "then")
    rule = next((r for r in rules if r.enabled and r.matches(app_id)), None)
    if rule is not None:
        return Choice(rule.command, "app", rule.app)
    return Choice(default, "global") if default else Choice("", "none")


def offered(chosen: str, rules: Iterable[AppRule], default: str,
            commands: Mapping[str, Command]) -> tuple[str, ...]:
    """What can be picked by hand for one dictation, the likely ones first: the command that
    was chosen, "" for as spoken, the ones the rules and `then` name, and the rest of those
    that rewrite a text (`diff`)."""
    named = [rule.command for rule in rules if rule.enabled]
    rest = [command_id for command_id, command in commands.items() if command.diff]
    return tuple(dict.fromkeys(command_id for command_id in (chosen, "", *named, default, *rest)
                               if not command_id or command_id in commands))
