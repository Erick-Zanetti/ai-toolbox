"""What the Dictation page checks before it changes config.toml. No GTK here.

The page edits the tables of the file as they are: these functions take them and give new
ones back, or raise a ValueError that says why not."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import hotwords, parakeet, snippets, styles
from .config import Command, Dictation
from .i18n import t
from .snippets import Snippet
from .styles import AppRule

SURE_TERMS = 60  # hotwords that fit in the 223 tokens Whisper has for them, unless they are long


# ── Lists of tables: snippets and app rules ────────────────────────────────

@dataclass(frozen=True)
class Kind:
    """How a list of tables is read and checked."""

    read: Callable[[Any], Any]
    check: Callable[[Any, list], None]
    parse: Callable[[Any], tuple]
    table: Callable[[Any], dict]


def _off(value: Snippet | AppRule) -> dict:
    return {} if value.enabled else {"enabled": False}


SNIPPETS = Kind(snippets.read, snippets.check, snippets.parse,
                lambda s: {"trigger": s.trigger.strip(), "text": s.text, **_off(s)})
RULES = Kind(styles.read, styles.check, styles.parse,
             lambda r: {"app": r.app.strip(), "command": r.command, **_off(r)})


@dataclass(frozen=True)
class Item:
    value: Any  # a Snippet or an AppRule; None when the table cannot be read
    problem: str = ""  # why it does not work


def wrong_list(kind: Kind, raw) -> str:
    """Why there is no list to edit, "" when there is one."""
    if isinstance(raw, list):
        return ""
    try:
        kind.parse(raw)
    except ValueError as err:
        return str(err)
    return ""


def items(kind: Kind, raw) -> list[Item]:
    """One for each table, the wrong ones too."""
    found: list[Item] = []
    for table in raw if isinstance(raw, list) else []:
        value = None
        try:
            value = kind.read(table)
            kind.check(value, [item.value for item in found if item.value])
            found.append(Item(value))
        except ValueError as err:
            found.append(Item(value, str(err)))
    return found


def put(kind: Kind, raw: list, index: int | None, value: Snippet | AppRule) -> list:
    """`raw` with `value` in the place `index`, or at the end."""
    value = kind.read(kind.table(value))  # as it will be read back
    others = [item.value for n, item in enumerate(items(kind, raw)) if item.value and n != index]
    kind.check(value, others)
    if index is not None:
        return [*raw[:index], kind.table(value), *raw[index + 1:]]
    if len(others) == len(raw):  # nothing damaged: the limit is all that is left to break
        kind.parse([*raw, kind.table(value)])
    return [*raw, kind.table(value)]


def moved(raw: list, index: int, step: int) -> list:
    """`raw` with one item a place up (-1) or down (1)."""
    other = index + step
    if not 0 <= other < len(raw):
        return list(raw)
    swapped = {index: raw[other], other: raw[index]}
    return [swapped.get(n, item) for n, item in enumerate(raw)]


# ── Single values ──────────────────────────────────────────────────────────

def put_terms(terms: list[str], index: int | None, new: list[str]) -> list[str]:
    """`terms` with `new` instead of the one at `index`, or at the end."""
    new = [" ".join(term.split()) for term in new if term.strip()]
    if not new:
        raise ValueError(t("write a term"))
    others = [term for n, term in enumerate(terms) if n != index]
    seen = {str(term).casefold() for term in others}
    for term in new:
        if term.casefold() in seen:
            raise ValueError(t("'{term}' is in the list already", term=term))
        seen.add(term.casefold())
    if index is None:
        return list(hotwords.clean([*terms, *new]))
    return list(hotwords.clean([*terms[:index], *new, *terms[index + 1:]]))


def language(typed: str) -> str:
    code = typed.strip().lower()
    if code and not re.fullmatch(r"[a-z]{2,3}", code):
        raise ValueError(t("a language is a code such as pt or en; empty detects it"))
    return code


def parakeet_dir(typed: str) -> str:
    """The path as typed: the one of a folder that has what Parakeet needs, or "" for ours."""
    typed = typed.strip()
    if not typed:
        return ""
    folder = Path(typed).expanduser()
    if not folder.is_absolute():
        raise ValueError(t("write the whole path of the folder, from / or ~"))
    if not folder.is_dir():
        raise ValueError(t("{folder} is not a folder", folder=folder))
    if missing := parakeet.lacks(folder):
        raise ValueError(t("{folder} lacks {file}", folder=folder, file=missing))
    return typed


def hotwords_note(settings: Dictation, count: int, whisper_takes: bool | None) -> str:
    """Why the chosen engine does not use all the `count` hotwords, "" when it does.
    `whisper_takes` is None while Whisper is not installed: the one that will be does."""
    if not count:
        return ""
    if settings.engine == "parakeet" and not parakeet.takes_hotwords(settings):
        return t("The model folder has no {file}: Parakeet ignores the hotwords.",
                 file=parakeet.HOTWORDS_FILE)
    if settings.engine == "whisper" and whisper_takes is False:
        return t("The installed version of faster-whisper ignores the hotwords.")
    if settings.engine == "whisper" and count > SURE_TERMS:
        return t("Whisper takes about 60 to 100 of them and leaves out the last ones.")
    return ""


# ── Where the text goes ────────────────────────────────────────────────────

def where(command: Command) -> str:
    provider, model = command.model.provider, command.model.model
    if command.model.external:
        return t("Sends the transcript to {provider} · {model}", provider=provider, model=model)
    return t("Runs on this computer: {provider} · {model}", provider=provider, model=model)


def to_confirm(before: AppRule | None, rule: AppRule, commands: Mapping[str, Command]) -> Command | None:
    """The command somebody has to agree with before `rule` takes the place of `before`:
    one that is about to send the transcripts of an app out of this computer."""
    command = commands.get(rule.command)
    if not rule.enabled or rule == before or command is None or not command.model.external:
        return None
    return command
